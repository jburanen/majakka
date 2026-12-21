#!/usr/bin/env bash
# Test creating service accounts on real Linux systems: starts throwaway containers
# with an SSH server on a private Docker network, and removes them afterwards.
# Run it from the repository root, on a machine with Docker.
set -euo pipefail

RUN="majakka-bootstrap-$$"
PASSWORD="$(head -c 18 /dev/urandom | base64 | tr -d '/+=')"
cleanup() {
  docker ps -aq --filter "label=$RUN" | xargs -r docker rm -f >/dev/null
  docker network rm "$RUN" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker network create "$RUN" >/dev/null

ADMIN='echo "root:$PASSWORD" | chpasswd'
SERVE='ssh-keygen -A >/dev/null; mkdir -p /run/sshd; exec /usr/sbin/sshd -D -e -o PermitRootLogin=yes -o PasswordAuthentication=yes'
start() { # name image commands
  docker run -d --name "$RUN-$1" --network "$RUN" --network-alias "$1" --label "$RUN" \
    -e PASSWORD="$PASSWORD" "$2" sh -c "$3; $SERVE" >/dev/null
}
# An administrator who needs a password for sudo, and root.
BOSS='useradd -m boss && echo "boss:$PASSWORD" | chpasswd && echo "boss ALL=(ALL) ALL" > /etc/sudoers.d/boss'
start debian debian:stable-slim "apt-get update -qq && apt-get install -qq -y openssh-server sudo >/dev/null && $BOSS" &
start nosudo ubuntu:24.04 "apt-get update -qq && apt-get install -qq -y openssh-server sudo >/dev/null && useradd -m boss && echo \"boss:\$PASSWORD\" | chpasswd && echo 'boss ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/boss" &
# As Proxmox VE: only root, and no sudo.
start bare debian:stable-slim "apt-get update -qq && apt-get install -qq -y openssh-server >/dev/null && $ADMIN" &
start rocky rockylinux:9 "dnf install -q -y openssh-server sudo >/dev/null 2>&1 && $ADMIN" &
start suse opensuse/leap:15.6 "zypper -q -n install openssh sudo shadow >/dev/null 2>&1 && $ADMIN" &
start alpine alpine:3 "apk add -q openssh sudo && $ADMIN" &
wait

machine() { printf '{"os_type":"linux","address":"%s","username":"%s","password":"%s"}' "$1" "$2" "$PASSWORD"; }
BARE="$(machine bare root)"
MACHINES="[${BARE%\}},\"no_sudo\":true},$(machine debian boss),$(machine nosudo boss),$(machine rocky root),$(machine suse root),$(machine alpine root)]"

docker run --rm --network "$RUN" --label "$RUN" -v "$PWD":/src:ro -e MAJAKKA_TEST_MACHINES="$MACHINES" \
  python:3.12-slim sh -c '
    cp -a /src /work && cd /work && pip install -q --root-user-action=ignore -e .[dev] || exit 1
    for host in debian nosudo bare rocky suse alpine; do
      python - "$host" <<"E" || exit 1
import socket, sys, time
for _ in range(120):
    try:
        with socket.create_connection((sys.argv[1], 22), 2) as s:
            sys.exit(not s.recv(4))
    except OSError:
        time.sleep(2)
sys.exit(f"{sys.argv[1]} did not start")
E
    done
    pytest -q -p no:cacheprovider tests/test_bootstrap_real.py' || {
  for c in debian nosudo bare rocky suse alpine; do echo "== $c"; docker logs --tail 8 "$RUN-$c" 2>&1 || true; done
  exit 1
}
