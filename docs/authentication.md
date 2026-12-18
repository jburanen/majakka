# Authentication and access control

Majakka can patch and reboot your machines, so every page and API call
requires a signed-in user. People sign in with one of these methods:

| Method | How users sign in | Configure in |
|---|---|---|
| **LDAP / Active Directory** | Directory username + password on the Majakka sign-in form | Wizard or *Authentication* |
| **OpenID Connect (OIDC)** | "Sign in with …" button, redirected to your IdP | Wizard or *Authentication* |
| **SAML 2.0** | "Sign in with …" button, redirected to your IdP | Wizard or *Authentication* |
| **Local accounts** | Username + password stored in Majakka | Wizard or *Authentication* |

**Use a directory or identity provider where you have one.** Majakka will then
follow your organisation's joiners and leavers, password policy and MFA. Local
accounts are a fallback for labs without one, and give you break-glass access
when the IdP is down.

## Roles

| Role | Can |
|---|---|
| **read-only** | View everything: dashboard, targets, jobs, plugins, the API's `GET` endpoints |
| **read-write** | Everything above, plus start jobs, change settings, and manage sign-in and users |

For LDAP, OIDC and SAML users, the role comes from **group membership**. Each
login method has two lists: *read-only groups* and *read-write groups*.

- A user in a group from either list gets that role.
- A user in groups from **both** lists gets **read-write**, because the higher
  role wins.
- A user in neither list **cannot sign in**.

Group names match case-insensitively. For LDAP you can use a group's name
(`Lab Admins`) or its full DN (`CN=Lab Admins,OU=Groups,DC=example,DC=lan`).
For OIDC and SAML, use whatever the groups claim or attribute contains. Entra ID,
for example, sends group object IDs.

Roles are worked out **at sign-in**. If you change someone's groups, it applies
the next time they sign in. Sessions expire after `MAJAKKA_SESSION_HOURS`
(8 by default). Local accounts are rechecked on every request, so disabling
or deleting one takes effect at once.

> Per-module roles (a different role per plugin) are on the roadmap. The access
> checks already pass the module to the role lookup, so adding them won't
> change existing behaviour.

## First run

1. Start the container. Find the one-time setup token in its log:
   `docker compose logs majakka | grep setup_token`
   (or set `MAJAKKA_SETUP_TOKEN` yourself).
2. Open Majakka. Every page redirects to `/setup` until setup is complete.
3. Enter the token, then create the **local administrator**. This account
   always has read-write access and is flagged *break-glass*.
4. Choose a login method and preset, fill in the form, and map groups to roles.
   For LDAP, **Test connection** checks the settings before you save. Give it
   a username to see that user's groups and the role they would get. You can
   also skip this step and use local accounts only, but the wizard and the UI
   will keep recommending that you connect one.
5. Finish, then sign in.

You can change all of this later under **Authentication** (read-write users only).

## LDAP / Active Directory

Two presets fill in sensible defaults. You can then change any field.

| | **Active Directory** | **Generic LDAP** |
|---|---|---|
| For | Microsoft AD, Samba AD | OpenLDAP, 389 DS, FreeIPA, LLDAP, … |
| Encryption | LDAPS (636) | StartTLS (389) |
| Sign in with | `sAMAccountName` or UPN (`user@domain`) | `uid` |
| Disabled accounts | Refused (`userAccountControl` bit) | n/a |
| Groups | Nested groups, via `LDAP_MATCHING_RULE_IN_CHAIN` | `groupOfNames` / `groupOfUniqueNames` |

### Discover

Enter your domain (`example.lan`) under **Discover** and Majakka fills in the
connection settings:

1. **Servers** come from DNS: the SRV records Active Directory publishes for its
   domain controllers (`_ldap._tcp.dc._msdcs.<domain>`), or `_ldap._tcp.<domain>`
   for other directories. They are listed in the order DNS prefers, up to five.
2. **Base DN** comes from the server's RootDSE (`defaultNamingContext`, or
   `namingContexts` for other directories). Anyone may read it, so no account is
   needed. If it can't be read, Majakka derives it from the domain name.
3. **Encryption:** Majakka tries LDAPS with the form's certificate settings. If that
   fails and the server offers StartTLS, it uses StartTLS. It never chooses
   *none* on its own.

You can also enter a server URI (`ldap://ldap.example.lan`) to skip DNS.
Discovery only fills in the form. Review the values, add the service account,
then use **Test connection** before saving. DNS answers aren't authenticated, so
keep **Verify server certificate** on.

The Majakka container must be able to resolve your domain. If the Docker host
doesn't use your domain's DNS servers, add them in the compose file:

```yaml
services:
  majakka:
    dns: [192.0.2.53]
```

How a sign-in works:

1. Majakka binds with the **service account**. Leave it blank for an
   anonymous search, where the directory allows that.
2. It finds the user with the user filter. Exactly one entry must match.
3. It binds as that user with the password they typed.
4. It reads their groups.

Notes:

- **Use LDAPS or StartTLS.** `none` sends passwords in clear text. If your
  directory uses a private CA, mount the CA's PEM file (for example
  `/config/ldap-ca.pem`) and set *CA certificate file*.
- List several servers (one per line) to fail over between domain
  controllers. Only connection errors fail over. A wrong password is not
  retried on the next server, because each retry counts toward AD account
  lockout.
- Usernames are escaped before going into the LDAP filter, and empty passwords
  are refused, because an empty-password bind counts as anonymous on many servers.
- The service account only needs read access to users and groups.
- If you have several LDAP login methods, password sign-ins try them in order.

## OpenID Connect

Presets: **Generic OIDC**, **Authentik** and **Microsoft Entra ID**.

1. Create an OAuth2/OIDC application ("confidential client") in your IdP.
2. In Majakka, enter its **discovery URL**, **client ID** and **client
   secret**, then save.
3. Copy the **redirect URI** Majakka shows into the IdP application:
   `https://<majakka>/auth/oidc/<id>/callback`
4. Make sure the IdP sends a groups claim (default name `groups`). Dotted
   names reach nested claims, for example `realm_access.roles` for Keycloak roles.

Majakka uses the authorization code flow with PKCE. If the ID token has no
groups claim, it also asks the IdP's userinfo endpoint.

## SAML 2.0

Presets: **Generic SAML 2.0**, **Authentik** and **Microsoft Entra ID**. The
Authentik and Entra ID presets fill in the right attribute names for username,
email and groups.

1. In Majakka, add a SAML login method. Either enter the IdP's **metadata
   URL**, and Majakka fills in the entity ID, SSO URL and certificate on save,
   or enter those three values yourself.
2. Save. Majakka then shows its own **metadata URL** and **ACS URL**. Give one
   of them to the IdP:
   `https://<majakka>/auth/saml/<id>/metadata`
3. Have the IdP send a groups attribute. The default is
   `http://schemas.xmlsoap.org/claims/Group`.

Signed assertions are required by default. SAML needs the native xmlsec
library. The Docker image includes it; for a plain `pip install`, use
`majakka[saml]`. SAML needs HTTPS (`MAJAKKA_BASE_URL=https://…`) so the
sign-in request can be matched to the response.

## Authentik blueprints

With the **Authentik** preset, Majakka can generate an Authentik
[blueprint](https://docs.goauthentik.io/docs/customize/blueprints/) that
creates the provider and the application for you. Majakka needs no Authentik
API token for this, and the file holds no secrets.

1. Add an OIDC or SAML login method with the Authentik preset. Enter the
   **Authentik host**, as `host` or `host:port` (HTTPS is assumed; put
   `http://` in front to override). Map your groups to roles and save.
   Majakka builds the IdP URL from the host:
   - OIDC discovery URL:
     `https://<host>/application/o/majakka/.well-known/openid-configuration`.
     Keep the client ID `majakka` and leave the client secret empty.
   - SAML metadata URL: `https://<host>/application/saml/majakka-saml/metadata/`.
     Leave the IdP fields empty. Authentik does not serve the metadata until the
     blueprint is imported, so Majakka saves the method anyway and reminds you
     to save again.
2. Click **Download Authentik blueprint**. You can find it on the login
   method's page, and on the last page of the setup wizard.
3. In the Authentik admin interface, open **Customization › Blueprints**,
   click **Import**, choose **File upload**, select the file, and click
   **Import**. Authentik applies it right away, creating the
   **Majakka (OIDC)** or **Majakka (SAML)** provider and the **Majakka**
   application. Authentik's guide,
   [Working with blueprints](https://docs.goauthentik.io/docs/customize/blueprints/working_with_blueprints/),
   covers the other ways to apply a blueprint (a monitored blueprint, or a file
   in the `/blueprints` folder).
4. Finish in Majakka:
   - OIDC: copy the provider's **Client Secret** from Authentik into the
     login method and save.
   - SAML: open the login method and click **Save** again. Majakka reads the
     entity ID, SSO URL and signing certificate from Authentik's metadata.
5. Optional: in Authentik, bind the mapped groups to the **Majakka**
   application so nobody else sees its tile. Majakka refuses users outside
   the mapped groups either way.

The blueprint needs Authentik 2024.10 or newer. It uses Authentik's default
authorization and invalidation flows, the *authentik Self-signed Certificate*
and the built-in property mappings. Importing it again updates the same
objects and keeps the OIDC client secret. Import it again whenever
Majakka's address changes.

## Local accounts

- Passwords are at least 12 characters and stored as Argon2id hashes.
- **Break-glass** accounts are for emergencies. Majakka always keeps at least
  one enabled read-write break-glass account, so a broken IdP can never lock
  everyone out.
- Once a login method is enabled, you can set **Local sign-in** to *Only
  break-glass accounts*. Day-to-day users then have to come through your
  directory or IdP.
- If a username exists both locally and in LDAP, the local account takes precedence.

## Secrets

Secrets typed into the UI, such as the LDAP service account password, the OIDC
client secret and the SAML SP private key, are **encrypted** into the vault at
`/data/vault`. The database only stores a reference to them, and they are never
shown again. To use a Docker secret instead, enter `secret:<name>` in the field
(for example `secret:ldap_bind_password`). See [secrets.md](secrets.md).

## Protections

- Session cookies are signed, `HttpOnly`, `SameSite=Lax`, and `Secure` when
  `MAJAKKA_BASE_URL` is https. You get a new session at sign-in.
- Every form has a CSRF token, and every page sends anti-framing headers.
- Failed sign-ins are throttled: after 5 failures in 5 minutes, that username
  or client is locked out for 5 minutes.
- After sign-in, users are only ever redirected to a path on Majakka itself,
  never to another site.
- Sign-ins, failures, users that match no role, and changes to login methods
  and users are logged.
