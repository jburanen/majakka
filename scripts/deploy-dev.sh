#!/usr/bin/env bash
# Sync the working tree to the dev host, then build and start the stack there.
#
# Reads DEV_SSH_HOST / DEV_DEPLOY_DIR / DEV_COMPOSE_PROJECT from the untracked
# deploy/dev-host.env. Configuration (.env, config/*.yaml, secrets/) is
# provisioned ON the dev host once and is never synced from here.
#
# Usage: scripts/deploy-dev.sh [--local] [up|down|logs|ps|test|build|bootstrap|apt|nginx]
#   test   lint, types and tests in a throwaway Python container
#   build  build the Docker image, then run the tests that need its native
#          libraries (SAML/xmlsec) inside it
#   bootstrap  create service accounts on throwaway Linux containers
#   apt    try the apt plugin with the real apt of throwaway Debian and Ubuntu containers
#   nginx  try the nginx plugin with the real nginx of a throwaway Debian container
#
#   --local  run ON the dev host, in this checkout: nothing is synced and no SSH is
#            used. For a dev host you reach only through a shell (for example via a
#            jump host): git pull there, then run the same actions. The checkout is
#            the deploy directory, so .env, docker-compose.yml, config/ and secrets/
#            live in it (git ignores them). deploy/dev-host.env is optional and only
#            read for DEV_COMPOSE_PROJECT.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT/deploy/dev-host.env"

LOCAL=0
ARGS=()
for arg in "$@"; do
  if [[ "$arg" == --local ]]; then LOCAL=1; else ARGS+=("$arg"); fi
done
set -- "${ARGS[@]+"${ARGS[@]}"}"

if (( LOCAL )); then
  # shellcheck disable=SC1090
  if [[ -f "$ENV_FILE" ]]; then source "$ENV_FILE"; fi
  DEV_SSH_HOST=localhost DEV_DEPLOY_DIR="$ROOT"
  : "${DEV_COMPOSE_PROJECT:=majakka}"
  command -v docker >/dev/null || { echo "--local needs docker on this machine" >&2; exit 1; }
  # Same commands as over SSH, run here: drop the host and hand the rest to bash.
  ssh() { shift; bash -c "$*"; }
else
  [[ -f "$ENV_FILE" ]] || { echo "missing $ENV_FILE (copy from dev-host.env.example, or use --local on the dev host)" >&2; exit 1; }
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  : "${DEV_SSH_HOST:?}" "${DEV_DEPLOY_DIR:?}" "${DEV_COMPOSE_PROJECT:=majakka}" "${DEV_SSH_BIN:=ssh}"
  ssh() { "$DEV_SSH_BIN" "$@"; }
fi

ACTION="${1:-up}"
REMOTE="cd '$DEV_DEPLOY_DIR' && docker compose -p '$DEV_COMPOSE_PROJECT'"

sync_tree() {
  # Ship tracked + new-but-not-ignored files only (git decides what is safe).
  ssh "$DEV_SSH_HOST" "mkdir -p '$DEV_DEPLOY_DIR'"
  # Skip files deleted here but not committed yet: git still lists them.
  (cd "$ROOT" && git ls-files -co --exclude-standard -z \
    | while IFS= read -r -d '' f; do if [[ -e "$f" ]]; then printf '%s\0' "$f"; fi; done) \
    | tar --null -C "$ROOT" -czf - -T - \
    | ssh "$DEV_SSH_HOST" "tar -xzf - -C '$DEV_DEPLOY_DIR'"
}
# With --local the checkout already is the deploy directory.
if (( LOCAL )); then sync_tree() { :; }; fi

# The commit to show in the sidebar, with -dirty if files differ from it.
commit() {
  local sha
  sha=$(git -C "$ROOT" rev-parse HEAD 2>/dev/null) || return 0
  if [[ -n $(git -C "$ROOT" status --porcelain --untracked-files=no 2>/dev/null) ]]; then sha+="-dirty"; fi
  printf '%s' "$sha"
}

case "$ACTION" in
  up)
    sync_tree
    ssh "$DEV_SSH_HOST" "$REMOTE build --build-arg COMMIT='$(commit)' && $REMOTE up -d --remove-orphans && $REMOTE ps"
    ;;
  test)
    sync_tree
    # Source is mounted read-only and copied inside the container, so the run
    # never leaves root-owned caches in the deploy directory.
    ssh "$DEV_SSH_HOST" "cd '$DEV_DEPLOY_DIR' && docker run --rm -v \"\$PWD\":/src:ro python:3.12-slim \
      sh -c 'cp -a /src /work && cd /work && pip install -q --root-user-action=ignore -e .[dev] \
        && ruff check . && ruff format --check . && mypy && pytest -q -p no:cacheprovider'"
    ;;
  build)
    sync_tree
    ssh "$DEV_SSH_HOST" "cd '$DEV_DEPLOY_DIR' && docker build -q --build-arg COMMIT='$(commit)' -t majakka:dev . \
      && docker run --rm --user root -e MAJAKKA_TEST_SAML=1 -v \"\$PWD/tests\":/src/tests:ro --entrypoint sh majakka:dev \
        -c 'pip install -q --root-user-action=ignore pytest pytest-asyncio \
          && cp -r /src/tests /tmp/tests && cd /tmp && python -m pytest -q -p no:cacheprovider tests/test_saml.py'"
    ;;
  bootstrap)
    sync_tree
    ssh "$DEV_SSH_HOST" "cd '$DEV_DEPLOY_DIR' && bash scripts/test-bootstrap.sh"
    ;;
  apt)
    sync_tree
    for image in python:3.12-slim ubuntu:24.04; do
      echo "== $image"
      ssh "$DEV_SSH_HOST" "cd '$DEV_DEPLOY_DIR' && docker run --rm -i -v \"\$PWD\":/src:ro \
        -e MAJAKKA_TEST_APT=1 $image sh -s" <<'IN_CONTAINER'
set -e
if ! command -v pip >/dev/null; then
  { apt-get update -qq && apt-get install -qq -y python3-venv; } >/dev/null 2>&1
  python3 -m venv /venv
  PATH=/venv/bin:$PATH
fi
cp -a /src /work
cd /work
pip install -q --root-user-action=ignore -e '.[dev]'
python -m pytest -q -p no:cacheprovider tests/test_apt_real.py </dev/null
IN_CONTAINER
    done
    ;;
  nginx)
    sync_tree
    ssh "$DEV_SSH_HOST" "cd '$DEV_DEPLOY_DIR' && docker run --rm -i -v \"\$PWD\":/src:ro \
      -e MAJAKKA_TEST_NGINX=1 python:3.12-slim sh -s" <<'IN_CONTAINER'
set -e
{ apt-get update -qq && apt-get install -qq -y nginx curl openssl procps; } >/dev/null 2>&1
cp -a /src /work
cd /work
pip install -q --root-user-action=ignore -e '.[dev]'
python -m pytest -q -p no:cacheprovider tests/test_nginx_real.py </dev/null
IN_CONTAINER
    ;;
  down) ssh "$DEV_SSH_HOST" "$REMOTE down" ;;
  logs) ssh "$DEV_SSH_HOST" "$REMOTE logs --tail=200 -f" ;;
  ps)   ssh "$DEV_SSH_HOST" "$REMOTE ps" ;;
  *) echo "usage: $0 [--local] [up|down|logs|ps|test|build|bootstrap|apt|nginx]" >&2; exit 2 ;;
esac
