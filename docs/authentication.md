# Authentication and access control

Majakka can patch and reboot your machines, so every page and API call
requires a signed-in user. People sign in with one of these methods:

| Method | How users sign in | Configure in |
|---|---|---|
| **LDAP / Active Directory** | Directory username + password on the Majakka sign-in form | Wizard or *Settings → Authentication* |
| **OpenID Connect (OIDC)** | "Sign in with …" button, redirected to your IdP | Wizard or *Settings → Authentication* |
| **SAML 2.0** | "Sign in with …" button, redirected to your IdP | Wizard or *Settings → Authentication* |
| **Local accounts** | Username + password stored in Majakka | Wizard or *Settings → Authentication* |

**Use a directory or identity provider where you have one.** Majakka will then
follow your organisation's joiners and leavers, password policy and MFA. Local
accounts are a fallback for labs without one, and give you break-glass access
when the IdP is down.

With an OIDC or SAML method enabled, the sign-in page shows its button first. The form for LDAP and local accounts is
below it, under **Use a username and password**. Without one, the page shows the form directly.

## Roles

| Role | Can |
|---|---|
| **read-only** | View everything: dashboard, hosts, workflows, jobs, activity log, plugins, the API's `GET` endpoints. Not the audit log or sign-in settings |
| **operator** | Everything above, plus the day-to-day work: add and change hosts and their logins, start jobs, change and run workflows, and use the buttons and forms of plugins. Not the audit log |
| **administrator** | Everything above, plus what changes Majakka itself or something for all users: enable, disable and set up plugins, show or hide them in the sidebar, change settings, manage sign-in and users, and see the audit log |

Operators see the settings of plugins, but cannot change them. Under **Settings** they only have
**Host credentials**, the Windows domain accounts that Majakka signs in to hosts with.

Before 0.2.1, administrator was called *read-write*. Users and groups with that role are administrators now.

For LDAP, OIDC and SAML users, the role comes from **group membership**. Each
login method has three lists: *read-only groups*, *operator groups* and *administrator groups*.

- A user in a group from one of the lists gets that role.
- A user in groups from **several** lists gets the highest of those roles.
- A user in none of the lists **cannot sign in**.

Group names match case-insensitively. For LDAP you can use a group's name
(`Lab Admins`) or its full DN (`CN=Lab Admins,OU=Groups,DC=example,DC=lan`).
For OIDC and SAML, use whatever the groups claim or attribute contains. Entra ID,
for example, sends group object IDs.

Roles are worked out **at sign-in**. If you change someone's groups, it applies
the next time they sign in. Sessions expire after the
length set under **Settings → General** (8 hours by default). Local accounts are
rechecked on every request, so disabling or deleting one takes effect at once.

> Per-module roles (a different role per plugin) are on the roadmap. The access
> checks already pass the module to the role lookup, so adding them won't
> change existing behaviour.

## First run

1. Start the container. Find the one-time setup token in its log:
   `docker compose logs majakka | grep setup_token`
   (or set `MAJAKKA_SETUP_TOKEN` yourself).
2. Open Majakka. Every page redirects to `/setup` until setup is complete.
3. Enter the token, then create the **local administrator**. This account
   is an administrator, and is flagged *break-glass*.
4. Choose how people sign in (LDAP, OIDC or SAML), then your provider. Where
   Majakka can do most of the work, it does: a
   [blueprint](#authentik-guided-setup) for Authentik, and [discovery](#discover)
   for LDAP and Active Directory. **Advanced** opens the full form instead. You
   can also skip this step and use local accounts only, but the wizard and the
   UI will keep recommending that you connect a directory or provider.
5. Finish, then sign in.

You can change all of this later under **Settings → Authentication** (administrators only).

## Majakka's address

Redirect URLs, ACS URLs and blueprints contain the address people open in their
browser. Behind a reverse proxy, that is the proxy's https address. Majakka asks
for it when you add an OIDC or SAML login method and suggests the address you
have open. The saved address applies to all login methods and takes precedence
over `MAJAKKA_BASE_URL`, which is the default until you save one. If you change
it later, import the blueprint again, or update the URLs in your identity provider.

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

The guided setup asks for your domain (`example.lan`), then for a service account
and your groups. **Test and connect** checks the connection before saving. Give it
your own username too, and it also checks that the groups you entered would let you
in. The advanced form has the same **Discover** and **Test connection** tools next
to every setting.

Discovery works like this:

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
Discovery only suggests values; nothing is saved until you connect. DNS answers aren't authenticated, so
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

## What sign-in tells about a user

Every login method can tell a user's name and email: LDAP from its email
attribute, OIDC from its email claim, SAML from its email attribute. Majakka
shows them in the user's own settings (click your name in the sidebar), where
each user can enter their own name and email instead, choose whether Majakka
keeps what sign-in tells or uses it only during the session, upload a picture,
and see and delete everything Majakka keeps about them.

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
`majakka[saml]`. SAML needs an https [Majakka address](#majakkas-address) so the
sign-in request can be matched to the response.

A response is only accepted if it answers a sign-in that the same browser started
at Majakka in the last 10 minutes, and only once. If your IdP starts the sign-in
itself, such as from a list of apps, let that app open Majakka's address, or turn
on **Allow sign-in that did not start at Majakka**. That is less safe: someone could
make another person's browser sign in with the wrong account. Signatures with
SHA-1 are refused.

## Authentik: guided setup

Majakka generates an Authentik
[blueprint](https://docs.goauthentik.io/docs/customize/blueprints/) that
creates the provider and the application for you. Majakka needs no Authentik
API token for this, and the file holds no secrets.

1. Choose **SAML** or **OIDC**, then **Authentik**. SAML needs Majakka on https, and there is
   nothing to copy back. OIDC also works without https, and you paste one
   client secret.
2. Answer three questions: [Majakka's address](#majakkas-address), Authentik's
   address (`host` or `host:port`; https is assumed), and which Authentik
   groups get which role.
3. Download the blueprint. In the Authentik admin interface, open
   **Customization › Blueprints**, click **Import**, choose **File upload**,
   select the file, and click **Import**. Authentik's guide,
   [Working with blueprints](https://docs.goauthentik.io/docs/customize/blueprints/working_with_blueprints/),
   covers the other ways to apply a blueprint.
4. Back in Majakka, click **Connect to Authentik**. For OIDC, first paste the
   provider's **Client Secret**. Majakka checks that Authentik answers, and for
   SAML reads the entity ID, sign-in URL and certificate. Only then does the
   method appear on the sign-in page.

If you stop before step 4, the method shows as *not connected* under
**Settings → Authentication**, with a link to continue. If Authentik uses a certificate the
container doesn't trust, connecting fails with an error.

To change attribute names, the client ID or other details, use the Authentik
preset's **Advanced** link. Optionally, bind the mapped groups to the **Majakka**
application in Authentik so nobody else sees its tile. Majakka refuses users
outside the mapped groups either way.

The blueprint needs Authentik 2024.10 or newer. It uses Authentik's default
authorization and invalidation flows, the *authentik Self-signed Certificate*
and the built-in property mappings. Importing it again updates the same
objects and keeps the OIDC client secret. Import it again whenever
Majakka's address changes.

## Local accounts

- Passwords are at least 12 characters and stored as Argon2id hashes.
- **Break-glass** accounts are for emergencies. Majakka always keeps at least
  one enabled administrator break-glass account, so a broken IdP can never lock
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

- Session cookies are signed, `HttpOnly` and `SameSite=Lax`. They are `Secure` when
  `MAJAKKA_BASE_URL` is https, and on requests for a saved https
  [Majakka address](#majakkas-address) when the proxy passes on the `Host` header. You get a new session at sign-in.
- Signing out ends the session for every copy of its cookie. A new password for a local account,
  or disabling it, ends all of its sessions, except the one in which someone sets their own password.
- Roles of a login method are read at sign-in. If you change which groups have which role, its users
  sign in again. A change of someone's groups at the directory or IdP counts from their next sign-in.
- Every form has a CSRF token, and every page sends anti-framing headers. The API has no token:
  it refuses changes that a page of another site makes the browser send, also one on the same domain.
  If your proxy changes the `Host` header, save [Majakka's address](#majakkas-address).
- A Content-Security-Policy only lets scripts from Majakka itself run, and pages only connect to Majakka and to jsDelivr. A plugin
  can have an address that [large files](plugins.md#direct-uploads) go to: an administrator enters it in its settings, and pages may then connect to exactly
  that origin, while the plugin is enabled and for users who can use it.
- Requests can be 1 MB before sign-in and for the API, and 10 MB on pages after it. Only what takes
  uploads allows more.
- The description of the API (`/docs`, `/openapi.json`) needs sign-in.
- Majakka does not send HSTS: browsers apply it to every port of a host name, so it would also block
  the plain-http port, which is the way back in if a certificate is wrong, and other services on
  that machine. If Majakka has a name of its own, turn HSTS on in your reverse proxy.
- Failed sign-ins are throttled: after 5 failures in 5 minutes, that username
  or client is locked out for 5 minutes.
- After sign-in, users are only ever redirected to a path on Majakka itself,
  never to another site.
- Sign-ins, failures, users that match no role, and changes to login methods
  and users are logged.
