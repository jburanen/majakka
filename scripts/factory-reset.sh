#!/usr/bin/env bash
# Factory-reset Majakka on the Docker host it runs on, then start it again at
# the first-run wizard.
#
# Deletes this Compose project's volumes: users, login methods, the secret
# vault, job history and settings. There is no undo.
# Keeps .env, docker-compose.yml, config/, plugins/, secrets/ and the image.
# A database outside this Compose project is not touched.
#
# Usage: bash scripts/factory-reset.sh [--yes]
#   --yes  do not ask for confirmation
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

case "${1:-}" in
  "") CONFIRMED=false ;;
  --yes) CONFIRMED=true ;;
  *) echo "usage: $0 [--yes]" >&2; exit 2 ;;
esac

# The postgres profile is included so its volume is removed too, if it is used.
compose() { docker compose --profile postgres "$@"; }

# Check that Majakka can start again before deleting anything.
[[ -f docker-compose.yml ]] || { echo "no docker-compose.yml in $PWD" >&2; exit 1; }
compose config --quiet
IMAGE="$(docker compose config --images majakka)"
docker image inspect "$IMAGE" >/dev/null 2>&1 \
  || { echo "image $IMAGE is not on this host; build or pull it first" >&2; exit 1; }

if ! $CONFIRMED; then
  echo "This deletes all Majakka data on this host: users, login methods, stored"
  echo "secrets, job history and settings. Config files and secrets/ are kept."
  read -r -p "Type 'reset' to continue: " answer || true
  [[ "${answer:-}" == "reset" ]] || { echo "Cancelled. Nothing was changed."; exit 1; }
fi

compose down --volumes
docker compose up -d --no-build --wait --wait-timeout 120

TOKEN="$(docker compose logs --no-log-prefix majakka 2>&1 \
  | sed -nE 's/.*"?setup_token"?[=:] ?"?([A-Za-z0-9_-]+).*/\1/p' | tail -n 1)"
echo
echo "Majakka is reset. Open it in your browser to start the setup wizard."
echo "Setup token: ${TOKEN:-not found, see: docker compose logs majakka}"
