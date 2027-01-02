# Architecture

## Concepts

- A **host** is a system with an OS that Majakka connects to. It has a name, an
  address, an OS type, credentials, tags, a choice whether to ping it, and the
  plugins that may use it.
- A **plugin** defines actions on hosts, or on systems and platforms that run on them.
  It can have one tag that claims hosts. Plugins that do not work with hosts have none.
- A **workflow** is an ordered list of plugin actions on one or more hosts.
- The **exception log** has issues on hosts that someone accepted as they are.
- The **audit log** has changes to Majakka and sign-ins. The **activity log** has what
  was done to hosts.

## Layout

```
src/majakka/
├── main.py              ASGI app factory; mounts the API, UI and plugin routers
├── cli.py               `majakka serve | plugins | plugin-manifest`
├── config.py            Settings (env > YAML > defaults); never holds secret values
├── log.py               structlog setup
├── api/                 REST API (/api/...)
├── core/                CORE: always present
│   ├── runtime.py       Builds and owns the services below
│   ├── models.py        Shared domain models (part of the plugin API)
│   ├── plugins/         base.py (Plugin, manifest, context), actions.py, fields.py,
│   │                    os_types.py, panels.py, capabilities.py, data.py, manager.py
│   ├── inventory.py     Hosts: defined in the web UI or API, plus those from plugins
│   ├── os_types.py      OS types: Linux, Windows and those from plugins
│   ├── host_use.py      Which plugins use which hosts: ticked, or claimed by tag or OS type
│   ├── impact.py        What else stops when a host restarts, from what plugins know to run on it
│   ├── topology.py      Hosts, what runs on them and their networks, for the Topology page
│   ├── reboot.py        Reboots a host, over SSH or WinRM
│   ├── host_data.py     The data points that plugins report about hosts, and their sums
│   ├── bootstrap.py     Creates service accounts on hosts
│   ├── doc_site.py      What is on the documentation website, for the search
│   ├── os_releases.py   Newer major versions of the OS of hosts, from endoflife.date
│   ├── host_keys.py     Trusted SSH host keys: stored, imported, known_hosts file
│   ├── links.py         The links in the Links panels of the dashboard
│   ├── workflows.py     Workflows: saved and checked, and the actions plugins offer
│   ├── workflow_spec.py What a workflow is: variables, steps, conditions, references
│   ├── workflow_triggers.py Starts workflows on a schedule or when something happens
│   ├── jobs.py          Job engine: patch jobs, workflow runs, actions plugins start
│   ├── job_results.py   What finished jobs updated, and what failed in them
│   ├── plugin_switch.py Enabling and disabling plugins
│   ├── plugin_import.py Importing plugins from a file or GitHub, and removing them
│   ├── plugin_updates.py Newer versions of the plugins that came from GitHub
│   ├── plugin_package.py Checks the package of a plugin without running its code
│   ├── github.py        Downloads public repositories, for that
│   ├── plugin_cache.py  The caches and stores of plugins, in the database
│   ├── plugin_options.py The settings that plugins declare themselves
│   ├── schedule.py      The regular refresh of the hosts
│   ├── plugin_refresh.py The same for what plugins know about their hosts
│   ├── refresh_after.py That again after jobs that changed something
│   ├── events.py        Async pub/sub event bus
│   ├── live.py          Tells open pages what changed
│   ├── maintenance.py   When hosts may be restarted, or worked on
│   ├── secrets.py       SecretStore (Docker secrets / vault / env), encrypted vault
│   ├── auth/            Login methods (LDAP, OIDC, SAML, local), RBAC, AuthService
│   ├── dashboard.py     Dashboard panels: built-in and from plugins; each user's layout
│   ├── toasts.py        Short messages from plugins, shown in the web UI
│   ├── logbook.py       Audit, activity and exception logs: entries, retention, size
│   ├── tls.py           The certificate for HTTPS: from the web UI, or files
│   ├── syslog.py        Sends them to a syslog server as well
│   ├── job_retention.py How long finished jobs are kept
│   ├── migrations/      Alembic database migrations
│   ├── transport/       SSH, WinRM and HTTPS transports
│   └── db.py            Operational state and settings; runs migrations
├── plugins/             Bundled plugins, all core: see the list in the README
└── web/                 UI: pages, first-run wizard, sign-in routes, sessions/CSRF, templates
```

## Live updates

Signed-in pages keep `/live` open, a stream of server-sent events (`core/live.py`, `web/live_routes.py`). It only says
what changed: toasts, which jobs run, or that a job went on. `majakka.js` then asks for that as always, so permissions
are checked in one place. Pages also ask regularly, more often while the stream is down. The stream checks the session
every 20 seconds, and starts again after 10 minutes. Hidden tabs close theirs. It works within one process, as the event bus.
A reverse proxy must not buffer it: Majakka sends `X-Accel-Buffering: no`, which nginx follows.

## Consoles

`web/console_routes.py` shows a console that a plugin opens (`core/plugins/console.py`), on a page of its own. The plugin
connects to the host, and Majakka passes the bytes on over a WebSocket, to noVNC or xterm.js in the browser (both in
`static/vendor`, unchanged). Only operators and administrators can open one, never a page of another site. It is in the
activity log, and what goes over it is not. Every 20 seconds, Majakka checks that the user may still use it.

A plugin can also say that the web interface of the host shows a console itself (`NativeConsole`). Majakka then only sends the
window there, first to a sign-in if the last one in this browser is too long ago, and the WebSocket refuses that console. The
page of Majakka that opened the window asks when to go on, as it cannot see what happens on a page of another site.

## Web UI

Pages are server-rendered Jinja templates that extend `web/templates/base.html`.
Signed-in users get the sidebar; sign-in and setup pages do not. To add a page
to the sidebar, add a `NavItem` in `web/nav.py` with the role it needs, and an
icon in `templates/_icons.html`. Plugins with `sidebar=True` get an entry by
themselves, for a page with their panels, and can have a page for each host below it. Users can change the order
within a section and hide entries, stored in the `sidebars` table, except of the dashboard and of System. Users who chose categories under
**Personalization** see the capabilities of the plugins there, and the plugins of the open one as tabs (`web/categories.py`). On screens up to 640 pixels
wide, a bar at the bottom takes the place of the sidebar, the dashboard and Hosts show only panels of the kinds `ring`, `chart` and
`links`, and a table in a `.phone-list` is a list of its cells with `data-phone` ("phones" in `static/majakka.css`). Use the color variables at the top of
`static/majakka.css` in styles, never literal colors, so that themes can replace
them.

Conventions:
- Names in tables are plain text or a link, never bold.
- Buttons are icons where an icon is clear: use `icon_button` and `icon_link` from
  `_icons.html`, whose label is the tooltip. Keep words for the button that submits a form,
  and where an icon cannot tell the choices apart.
- Columns that show a status circle or a number are centered: `mark` for circles, `center` for
  numbers. In the tables of panels that happens by itself.
- Start every table with `table_head` from `_tables.html`, imported `with context`. It adds the
  titles that sort the table when clicked, and the button to choose the columns and their order; `hidden` has those that are off by default.
- A page below another one has `crumbs` from `_crumbs.html` as its title. Add `?from={{ here | urlencode }}` to a
  link to it if it can be opened from several pages.
- A link to another site opens in a new tab and has the external link icon after its text, in the size and colour of the
  text. `majakka.css` and `majakka.js` do that by its address. A link with only an icon gets none: give it an `aria-label`.
  If a link has more in it than its text, give the text the class `external`. The two links at the bottom of the
  sidebar are an exception, with the class `no-external`.
- What a button does to one row is in that row, not at the top of the page.

The dashboard consists of panels, from plugins plus a few built in. Each one loads
separately (`/dashboard/panels/<plugin>/<panel>`), so a slow or broken plugin only
affects its own panels. The pages of plugins are made of the same panels, and users customize them in the
same way: what works on one works on the other, through the same code (`_panels.html`, `dashboard.js` and
`DashboardService`). The Hosts page has panels of core itself, which work the same. Layouts are stored per page, user and login method, in the `layouts` table, and the columns
that users chose for tables, and how they sorted them, in `table_columns`.

## Access control

Every page and API call needs a signed-in user, except `/api/health`. Until
first-run setup is complete, everything else redirects to `/setup`. API reads
need the **read-only** role, and changes need **operator**. What changes Majakka itself, or something
for all users, needs **administrator**: `require_page(Role.ADMINISTRATOR)` for pages, and
`dependencies=ADMIN` for API routes. Plugin routers are mounted behind the first check. See [authentication.md](authentication.md).

## Request and job flow

1. Startup: `Runtime.start()` sets up the DB, `PluginManager.load_all()`
   discovers and sets up the plugins, and then the inventory loads the
   hosts in the database and those from every `InventorySource`.
2. `POST /api/jobs {kind, hosts, params}` → `JobEngine.submit()` writes a
   job record and starts an asyncio task.
3. For each host, the engine picks the first `PatchProvider` whose
   `supports(host)` returns true. It then calls `check()` or `apply()`,
   with at most `max_concurrency` hosts running at once.
4. Results are saved on the job record, and a `job.<status>` event goes out
   on the `EventBus`. `Notifications` (`core/notifications.py`) sends it to whoever a
   rule or their own choice says, by the notifier plugins.
5. The activity log gets an entry for the job, and one per host with the result.

## Workflows

A workflow is stored in the database as its variables, its triggers and a tree of steps
(`core/workflow_spec.py`). `core/workflows.py` checks and saves it. There are three kinds of steps:

- **Action:** a plugin, one of its actions, hosts and inputs. Plugins offer actions for it with
  `workflow=True`, see [plugins.md](plugins.md#actions), and `GET /api/actions` lists them.
- **Back up hosts:** with every plugin that can, see [plugins.md](plugins.md#backups-of-hosts).
- **If:** a group of conditions, with steps for if so and for otherwise. Groups hold for all (AND), any (OR) or
  none (NOT) of their conditions, and can contain groups. Conditions compare variables, and what came of earlier
  steps: `steps.<id>.status`, `.message` or `.output`. A condition can also be a **check**: an action of a plugin that answers a question
  (`ActionSpec.answers`), such as whether a DNS record is there. It runs when the condition is reached, and only if what comes before it does
  not decide already. On several hosts, the answer has to be yes on each. Without an answer, the step fails and neither branch runs.

**Variables** have a fixed value, or are asked for at each run. One of a list has choices of its own, or takes them from a list of a plugin
(`source`, see `core/variable_lists.py`), which is read again for each run and never stored. Hosts and inputs refer to them as `{{name}}`,
`{{name.address}}` for a host, and `{{this_host.name}}` or `{{this_host.address}}` for the host that the step runs on.
A reference is filled in once, when its step runs, and what comes out is checked like any input. What a value contains
is never read as a reference. Variables are stored and logged as they are, so they are not for secrets.

**Triggers** (`core/workflow_triggers.py`) start a workflow on a schedule, in the time zone of Majakka, or when an event
happens that users can also be notified of. An event can count for some hosts only (`HostFilter`): by name, with `*` and `?`,
tag, plugin that may use them, and OS type. One of each kind that is given has to fit. An event can fill in a variable with its host. Everything else that is asked for then
needs a value of its own. A scheduled run is left out while the last one still runs. A workflow is not started by
what it caused itself, and not again within 5 minutes by the same event on the same host.

The event `host.maintenance` comes from `MaintenanceWatch` (`core/maintenance.py`), when the maintenance window of a host
begins, once for each host. Majakka looks once a minute. There is no event for a window that is open already when it is set or changed, or
that began while Majakka was off.

The editor (`static/workflow.js`) is a page of its own, `/workflows/new` or `/workflows/<id>/edit`: the one exception to the rule
that forms are in a [drawer](#extension-points), as it needs the space. Its name, description, variables and triggers are in a drawer of the page itself,
which keeps them there until the workflow is saved. Each step and condition is a row, and the one that is selected has its fields in a panel beside
the steps. They are added from a dialog, by host or tag (which chooses the hosts that have it then), by action or as a block (If, And, Or, Not), and are moved by dragging or with the menu of the row.
Variables are chosen from suggestions in the fields. An input of the same name and type as a
variable, or as one in an earlier step, is filled in with that value, and follows it until it is edited. So are the hosts, as
far as the plugin may use them. This happens in the editor only: the API stores what it is sent.

`POST /api/workflows/<id>/run` starts a job, with the values of variables in `{"variables": {...}}`. Its steps run one after
another, and each step runs on its hosts at once, up to `max_concurrency`. If a step fails on
any host, the remaining steps are skipped, unless it has `on_failure` set to `continue`. Before each step, Majakka checks again that the
plugin is enabled, that it may use the host, and that the inputs are valid.

## Extension points

| Extension point   | Purpose                                      | Example plugins |
|-------------------|----------------------------------------------|-----------------|
| `InventorySource` | Supply extra, read-only hosts                | static_inventory |
| `PatchProvider`   | List and apply updates on a type of host     | apt, msft_wu |
| `HealthChecker`   | Produce health checks for a host             | none yet: core does not use it so far |
| `Notifier`        | Deliver notifications that core addressed    | smtp, ntfy |
| Plugin `actions`  | Offer steps for workflows, see [plugins.md](plugins.md#actions) | any |
| Plugin `os_types` | Add OS types with their own settings         | proxmox |
| Plugin `panels`   | Offer dashboard panels, see [plugins.md](plugins.md#dashboard-panels) | any |
| Plugin `router()` | Add API endpoints under `/api/plugins/<id>`  | any |

Plugins declare what they are for in `PluginManifest.capabilities`, see [plugins.md](plugins.md#capabilities).
Adding a new capability or protocol is a **core** change. Implementing one is
**modular**.

## Hosts

Hosts are defined on the Hosts page, or with `POST`, `PUT` and `DELETE` on
`/api/hosts`, and stored in the database. The id is permanent, because job
history refers to it. It is made from the name, unless the API request sets it.

A host has a name, an address, an OS type, a choice whether to ping it, and optional
tags. The **OS type** decides which other settings it takes. Core has `linux` (SSH
username, and a key or password) and `windows` (username and password for WinRM). Plugins add more in their manifest, see
[plugins.md](plugins.md#os-types). `GET /api/os-types` lists them all.
`POST /api/hosts/tags` adds tags to several hosts or removes them, as the tick boxes on the Hosts page do.
If a plugin is not loaded, hosts with its OS types stay, but cannot be connected to.

The database holds the settings, and for secrets only a reference name. The values
are in the host vault, see [secrets.md](secrets.md).

**Drawers** (`web/drawers.py`, `web/drawer_routes.py`, `static/drawer.js`): forms to add or edit one thing, but for workflows, slide in over the
page from the right. A drawer has an address, `/hosts/new` or `/drawers/<plugin>/<drawer>?...`. The script asks for it
with the header `X-Majakka-Drawer` and gets only the contents. Without that header, the address redirects to its page with
`?drawer=<address>`, which opens it there, so links, Back and a reload work.

**Host details** (`web/host_details_routes.py`): one drawer, `/hosts/<id>/details`, with what is known about a host, and the
[linked items](plugins.md#linked-items) that it is contained in and contains. Plugins open it with `?plugin=<id>`, and it then has the settings
of that plugin for the host too. Tables of a plugin about a host are on `/plugins/<plugin>/hosts/<id>`.

**The status of a host** (`core/host_status.py`) is the worst of its ping, login, host key, critical and high security updates,
and a pending reboot. The last three are [data points](plugins.md#data-enrichment) from plugins. Nothing is stored.

**Service accounts** (`core/bootstrap.py`): a host can be saved without credentials
(`credentials_later`), and `POST /api/hosts/<id>/bootstrap` then creates an account
on it with an administrator's login. This works for Linux, Windows, and OS types of plugins
that are based on one of these (`service_account`), see
[secrets.md](secrets.md#service-accounts).

**Plugins** use a host if they are ticked on it, or if it has the plugin's tag
or an OS type that the plugin adds (`core/host_use.py`). Only plugins that declare `uses_hosts` can be chosen or have a
tag. The host form shows which ones are selected by a tag or the OS type. The API shows the result as
`used_by`, and `PUT /api/plugins/<id>/tag` with `{"tag": "web"}` sets the tag (`null`
for none).

**Ping** (`core/ping.py`) sends ICMP echo requests every minute to the hosts that
ask for it, and right after a change. A host is down after three without an
answer. The latest result is kept in memory only. It uses unprivileged ICMP
sockets, which need no capability but must be allowed by the kernel setting
`net.ipv4.ping_group_range`. Docker allows them by default. Where they are not
allowed, such as on Windows, the status is *unavailable* rather than *down*.

**Access** (`core/access.py`) is whether Majakka's own login works on a host, and whether
that account can use sudo. Each `ctx.transports.open()` updates the first. Creating a service
account, the refresh button of a host on the Hosts page and the regular refresh update both. This is the last known state, stored in
the database. Only a login or sudo that the host refused counts as bad. If an attempt cannot
tell, because the host is out of reach or its host key is not trusted, the earlier result
stays and the attempt is added to it. A changed login or address starts over. OS types with
another transport than SSH or WinRM have no state. On Windows, whether the account is an administrator takes the place of sudo.
The Hosts page shows both as one circle: green, yellow if only sudo is refused, or red. If a host
presents another SSH key than the trusted one, that is kept too, until a key is accepted.

The button and the refresh also read the **uptime** and the **name and version of the OS**, from
`/proc/uptime` and `/etc/os-release` on Linux, and with PowerShell on Windows. An OS type
of a plugin can bring its own command for the OS (`read_os`): Proxmox VE says there that it is Debian.
Only core reads the OS, so that it is the same everywhere. What cannot be
read stays as it was last read. The OS type is shown until the version is known.

Plugins get all of this with each host, in `Host.facts` (`core/facts.py`): the OS, when the host
started, whether the login and sudo work, and whether it answers to a ping. And `data`: the sums of the data points
that plugins report (`core/host_data.py`). Core defines these in `core/plugins/data.py`, the same for every OS, such as
the updates of a host and its security updates by CVSS severity. Plugins can only report those, and only those they
name in their manifest. A new one is a core change.

**Linked items** (`core/impact.py`): plugins say what runs on a host (`Plugin.linked_items()`). Core finds the items that
are hosts in Majakka themselves, by address or else by name, and goes on with those. So the impact of a restart reaches
from a hypervisor to the containers in its virtual machines. Nothing is stored: plugins answer from what they last read,
so the impact is as current as that.
Items whose plugin only knows an address (`LinkedItem.at`), such as Nginx UI, are put on the host and in the container that answer there.

**Topology** (`core/topology.py`, `web/topology_routes.py`): the same items, and the interfaces from `Plugin.interfaces()`, as one
graph, without what the user may not see. A guest that is a host in Majakka is one node. `static/topology.js` draws it, `static/topology-groups.js` finds groups by their connections and places them, and `static/topology-tree.js` divides columns and rows into the lines that fill the window best. A box around several selects them to be moved together. Where a user dragged things is
in their preferences, and so are their groups: named boxes around nodes, independent of what these run on. By connections, the places are for what was shown when everything
was last arranged (`arranged`): what is opened later gets new rows (`makeRoom()`), so that folding never rearranges the rest.

**Search** (`web/search_routes.py`, `core/doc_site.py`): a drawer that searches in what the user may open. Nothing is indexed: it reads what core and
the plugins have in memory, and workflows from the database. The documentation website is read page by page, by its links from `/docs`, when someone searches, and kept
in memory for a day. The search in it happens in Majakka. A new page there is found by itself, with its headings (`h1` to `h3`), and an `id` on a heading makes the result lead to it.

**Rebooting a host**: one drawer, `/hosts/<id>/reboot` (`web/reboot_routes.py`), shows the impact and starts a job of the kind
`host.reboot`. Plugins open it with `?plugin=<id>`, and only for hosts that they use or that one of their linked items is: the drawer and the job both check that. Plugins that are a
`RebootProvider` can also reboot such an item from outside, such as through its hypervisor.

**Refresh** (`core/schedule.py`) does the same for all hosts that have a login on a schedule, daily at 1:00
by default. **Settings → General** has the schedule, as a crontab expression, and its time zone,
which is UTC until it is changed. Two runs are at least 15 minutes apart. Runs that were due while
Majakka was not running are skipped. Then the plugins with a `refresh` in their manifest read
their hosts again, as jobs, unless they have their own schedule (`core/plugin_refresh.py`).

**After a job** that may have changed a host, also if it failed, all plugins with a `refresh` that use the host read it again
(`core/refresh_after.py`). If the job restarted the host, they wait until it is back: until its uptime says that it has started
since, for up to two hours. The same goes for the hosts that ran on it. Jobs that only read or simulate start nothing.

A host can have a **maintenance window** (`core/maintenance.py`), in the same time zone. Outside it, plugins may not
restart the host (`ctx.may_reboot()`), or, if the window applies to all jobs, the job engine
only runs what changes nothing on it: actions with `reads_only`, simulations, and the regular refresh.

`InventorySource` plugins can supply more hosts. Those are read-only in
Majakka, kept in memory and read again on every refresh. The bundled
`static_inventory` plugin reads `/config/inventory.yaml` if that file exists. If a
plugin supplies an id that is also defined in Majakka, Majakka's definition wins.
To move a host out of the file, delete it there, refresh, and add it again.

## Logs

There are three (`core/logbook.py`):

| Log | Has | Who can see it |
|---|---|---|
| **Audit log** | Changes to Majakka's configuration, sign-ins | administrators |
| **Activity log** | Actions on hosts, by Majakka and its plugins | everyone; client addresses only operators and administrators |
| **Exception log** | Issues on hosts that someone accepted as they are, such as a missed backup, and those no longer accepted | as the activity log |

Adding or changing a host is a change to Majakka, so it is in the audit log.
Connecting to the host to create an account is in the activity log.

Every action is named `<area>.<verb>`, short and lower case: `host.add`, `auth.login`,
`workflow.run`. Actions of plugins are `<plugin short name>.<action short name>`:
`apt.check`. Whether it worked is in the outcome, not in the name.

Services call `audit.record()` or `activity.record()` themselves, after the change is
saved, so it is logged whether it came from a page, the API or a schedule. The user and
client address come from the request context. Any new core action needs a `record()`
call, and a line in `AUDIT_ACTIONS` or `ACTIVITY_ACTIONS`. A test checks this. Never put
secret values in the details.

Entries of the exception log are `<plugin short name>.accept` and `.withdraw`, by
`ctx.record_exception()`. Each also publishes `exception.accepted` or `exception.withdrawn`, which users can be notified
of. The plugin keeps what is accepted, so that does not end when its entry is deleted.

The page **Logs** shows them together, with a button to filter on each. They stay in tables of their
own, and only administrators see the audit log.

Entries older than the retention limit (90 days by default, a year for the exception log, set for each log under **Settings →
Logging**, 0 = forever) are deleted at startup and every six hours. Finished jobs have a limit of
their own there, which keeps them forever by default (`core/job_retention.py`). With SQLite the
freed space is reused, but the database file itself does not shrink.

**Syslog** (`core/syslog.py`): **Settings → Syslog** sends each new entry of the chosen logs to a syslog server as
well, over UDP, TCP or TLS. Messages follow RFC 5424: `MSGID` is the name of the action, and the structured data
`majakka@32473` has `log`, `action`, `actor`, `outcome` and, where known, `subject`, `client`, `host`, `job` and `detail`
(JSON, without values that are too long). TCP and TLS put the length before each message (RFC 6587, RFC 5425). Failures
have the severity warning, other audit entries notice, and other activity info. TLS trusts the authorities of the system,
or the certificate in the settings: that of the server itself, whatever its name, or that of an authority, and then the
name has to match. Up to 10,000 entries wait in memory while the server cannot be reached. They are lost if Majakka
restarts, but are still in its own logs. A syslog server confirms nothing, so a few can be lost when a connection breaks.

Times are stored in UTC, and the API returns UTC. The web UI shows all times in the
browser's time zone: templates use the `local_time` filter, or `utc` in the title of an
element with `data-local-title`, and `majakka.js` converts them, in the date and time format that
the user chose under **Personalization**. Plugins put a `datetime`
in a table cell of a panel, not a formatted time in a text.

Numbers follow the format of the user too: templates use the `number` and `size` filters, and scripts
`window.majakka.numberFormat()`. Tables sort and search the numbers themselves, not how they are written.

Behind a reverse proxy, the address comes from the `X-Forwarded-For` header. The
sign-in lockout uses the same address. **Settings → Reverse proxy** sets which
proxies are trusted to send it:

- only listed addresses or networks (recommended). List every proxy if there are
  several in a row;
- any private or loopback address. This is the default, so that a proxy works at
  once, but people who can reach Majakka's port directly could send a made-up address;
- nobody, if there is no proxy.

The page also shows where your own request came from. Versions before 0.1.5 used
the environment variable `FORWARDED_ALLOW_IPS`. Its value is taken over at the
first start, and the variable is not read after that.

## HTTPS

Majakka always listens for plain HTTP on port 8080, for a reverse proxy, the health check of the container, and as the
way in if a certificate is wrong. With a certificate it also serves HTTPS on port 8443 (`web/https.py`), without a
restart. The certificate (`core/tls.py`) is imported under **Settings → HTTPS**, or comes from the files in
`MAJAKKA_TLS_CERT_FILE` and `MAJAKKA_TLS_KEY_FILE`. Those win, and are read again every five minutes: if a new file is
wrong, the last good certificate stays in use.

Plain requests can be sent on to HTTPS. An administrator can only turn that on over HTTPS, and the address they use then
is where people are sent, so it is known to work. Requests from the container itself are left alone, and it stops when
HTTPS does. Session cookies are marked Secure over HTTPS: a browser that has one does not send it to the plain port of
the same host name, so sign in over HTTPS there.

## Persistence

SQLite in `/data` by default. PostgreSQL is optional (compose profile
`postgres`). Only operational state and Majakka's own settings, such as
the hosts you define, are stored. Hosts from plugins are not. Plugins can keep a cache
of what they can read again, up to 100 MB each. Entries not written for 90 days are
deleted at startup. What they cannot read again, such as a choice that a user made on their page, is in their
store (table `plugin_store`), which Majakka never cleans up.
