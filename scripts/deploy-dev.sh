#!/usr/bin/env bash
# Sync the working tree to the dev host, then build and start the stack there.
#
# Reads DEV_SSH_HOST / DEV_DEPLOY_DIR / DEV_COMPOSE_PROJECT from the untracked
# deploy/dev-host.env. Configuration (.env, config/*.yaml, secrets/) is
# provisioned ON the dev host once and is never synced from here.
#
# Usage: scripts/deploy-dev.sh [up|down|logs|ps|test|build|bootstrap]
#   test   lint, types and tests in a throwaway Python container
#   build  build the Docker image, then run the tests that need its native
#          libraries (SAML/xmlsec) inside it
#   bootstrap  create service accounts on throwaway Linux containers
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT/deploy/dev-host.env"
[[ -f "$ENV_FILE" ]] || { echo "missing $ENV_FILE (copy from dev-host.env.example)" >&2; exit 1; }
# shellcheck disable=SC1090
source "$ENV_FILE"
: "${DEV_SSH_HOST:?}" "${DEV_DEPLOY_DIR:?}" "${DEV_COMPOSE_PROJECT:=majakka}" "${DEV_SSH_BIN:=ssh}"
ssh() { "$DEV_SSH_BIN" "$@"; }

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

case "$ACTION" in
  up)
    sync_tree
    ssh "$DEV_SSH_HOST" "$REMOTE up -d --build --remove-orphans && $REMOTE ps"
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
    ssh "$DEV_SSH_HOST" "cd '$DEV_DEPLOY_DIR' && docker build -q -t majakka:dev . \
      && docker run --rm --user root -v \"\$PWD/tests\":/src/tests:ro --entrypoint sh majakka:dev \
        -c 'pip install -q --root-user-action=ignore pytest pytest-asyncio \
          && cp -r /src/tests /tmp/tests && cd /tmp && python -m pytest -q -p no:cacheprovider tests/test_saml.py'"
    ;;
  bootstrap)
    sync_tree
    ssh "$DEV_SSH_HOST" "cd '$DEV_DEPLOY_DIR' && bash scripts/test-bootstrap.sh"
    ;;
  down) ssh "$DEV_SSH_HOST" "$REMOTE down" ;;
  logs) ssh "$DEV_SSH_HOST" "$REMOTE logs --tail=200 -f" ;;
  ps)   ssh "$DEV_SSH_HOST" "$REMOTE ps" ;;
  *) echo "usage: $0 [up|down|logs|ps|test|build|bootstrap]" >&2; exit 2 ;;
esac
