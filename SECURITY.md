# Security policy

Majakka holds credentials that can change many machines, so treat it as a
sensitive system.

## Reporting a vulnerability

Please do not open a public issue. Report it privately through GitHub's
**Security → Report a vulnerability** on this repository.

## Deployment recommendations

- Bind to `127.0.0.1` and put Majakka behind a reverse proxy with TLS and
  authentication until built-in auth lands.
- Give the SSH account Majakka uses the least privilege it needs. Allow
  passwordless sudo only for the package-manager commands, not `ALL`.
- Mount secrets read-only through Docker secrets. Keep `known_hosts` up to date.
- Run the container with the example's hardening flags (`read_only`,
  `cap_drop: ALL`, `no-new-privileges`).
