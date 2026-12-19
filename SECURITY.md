# Security policy

Majakka holds credentials that can change many machines, so treat it as a
sensitive system.

## Reporting a vulnerability

Please do not open a public issue. Report it privately through GitHub's
**Security → Report a vulnerability** on this repository.

## Deployment recommendations

- Put Majakka behind a reverse proxy with TLS, and set `MAJAKKA_BASE_URL` to
  its `https://` address so session cookies are marked Secure.
- Connect LDAP / Active Directory, OIDC or SAML. Then set local sign-in to
  *break-glass only* and keep that account's password offline.
- Provide the master key as the `majakka_secret_key` Docker secret, and back it
  up separately from the `/data` volume.
- Give the SSH account Majakka uses the least privilege it needs. Allow
  passwordless sudo only for the package-manager commands, not `ALL`.
- Mount secrets read-only through Docker secrets. Compare SSH host key
  fingerprints before you accept them, and leave host key checking on.
- Run the container with the example's hardening flags (`read_only`,
  `cap_drop: ALL`, `no-new-privileges`).
