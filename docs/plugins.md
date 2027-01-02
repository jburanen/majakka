# Writing plugins

A plugin is a subclass of `majakka.core.plugins.Plugin`. It has a `manifest`
that says what it is, with the [capabilities](#capabilities) it has. There is nothing to
register beyond the plugin itself.

- **Start:** [Your first plugin](#your-first-plugin) · [The plugin class](#the-plugin-class) · [Rules](#rules) · [Testing](#testing)
- **What it is:** [Capabilities](#capabilities) · [README and source](#readme-and-source) · [The icon](#the-icon)
- **Hosts:** [What a plugin gets: `self.ctx`](#what-a-plugin-gets-selfctx) · [Using hosts](#using-hosts) · [Patch providers](#patch-providers) · [Inventory sources](#inventory-sources) · [OS types](#os-types) · [HTTPS APIs](#https-apis) · [Host prerequisites (SSH-based providers)](#host-prerequisites-ssh-based-providers)
- **Work and data:** [Actions](#actions) · [Jobs](#jobs) · [Cache](#cache) · [Store](#store) · [Ping](#ping) · [Events](#events) · [Notifications](#notifications)
- **In the web UI:** [The settings page](#the-settings-page) · [A page in the sidebar](#a-page-in-the-sidebar) · [Dashboard panels](#dashboard-panels) · [Drawers](#drawers) · [Direct uploads](#direct-uploads) · [Consoles](#consoles) · [Widgets](#widgets) · [Toasts](#toasts)
- **Beyond the web UI:** [API routes of your own](#api-routes-of-your-own)
- **Publishing:** [Installing](#installing) · [Importing](#importing)

## Your first plugin

1. Copy the package `majakka_example/` from the [plugin template](../examples/plugin-template) and rename it. It is a full
   working example: a panel, an action for workflows and an API route.
2. In its manifest, change at least `id`, `short_name`, `long_name`, `author`, `homepage`, `source_url`, `icon` and
   `capabilities`. The `id` can never change later: settings and workflows are stored with it.
3. Write the plugin. Read [Rules](#rules) first, then the section for what you need:

   | Your plugin | Start with |
   |---|---|
   | installs updates | [Patch providers](#patch-providers) |
   | runs commands on hosts | [Using hosts](#using-hosts), [Actions](#actions) |
   | uses the API of a system or service | [HTTPS APIs](#https-apis), and [OS types](#os-types) if that system is a host |
   | shows something | [Dashboard panels](#dashboard-panels), [A page in the sidebar](#a-page-in-the-sidebar) |
   | lets users add or change things | [Drawers](#drawers) |
   | sends notifications | [Notifiers](#notifiers) |
   | supplies hosts | [Inventory sources](#inventory-sources) |

4. [Test it](#testing), with Majakka installed next to it: `pip install -e .` in a clone of Majakka.
5. Run `majakka plugin-manifest <folder>`, pack the folder, and [import it](#importing) on the Plugins page.

## The plugin class

These are the main parts of a plugin. Leave out what you do not need:

```python
from majakka.core.models import Host, PatchOptions, PatchResult, PendingUpdate
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    Capability,
    PanelContent,
    Plugin,
    PluginManifest,
    PluginTier,
)


class MyPlugin(Plugin):
    manifest = PluginManifest(
        id="my_plugin",  # lowercase, [a-z0-9_]
        short_name="my-plugin",  # in the logs, and where the long name does not fit
        long_name="My plugin",  # everywhere else; may be the same
        icon='<path d="M4 12h16M12 4v16"/>',  # see "The icon"
        version="0.1.0",
        capabilities=[Capability.PATCHING],  # required, see "Capabilities"
        author="Your name",  # required, shown on the Plugins page
        homepage="https://tool.example.com",  # required: the website of what it works with
        source_url="https://github.com/example/my-plugin",  # optional, see "README and source"
        tier=PluginTier.MODULAR,  # CORE is only for plugins that ship with Majakka
        api_version="9.11",  # see "The version of the plugin API"
        requires=[],  # other plugin ids that must load first
        uses_hosts=True,  # only if it works with hosts
        default_tag="my-tag",  # optional, see "Using hosts"
        actions=[  # everything the plugin can do, see "Actions"
            ActionSpec(short_name="check", name="Check for updates", uses_hosts=True),
            ActionSpec(short_name="apply", name="Install updates", uses_hosts=True),
        ],
    )

    async def setup(self) -> None: ...  # optional
    async def teardown(self) -> None: ...  # optional
    def router(self): ...  # optional FastAPI APIRouter

    # Dashboard panels: only if the manifest declares some
    async def panel(self, panel_id: str) -> PanelContent: ...
    async def panel_action(self, panel_id, action, params) -> ActionResult: ...

    async def panel_upload(
        self, panel_id, action, params, files
    ) -> ActionResult: ...  # see "Uploads"

    # Actions that workflows can use: only if the manifest has some
    async def run_action(self, action, host, inputs) -> ActionResult: ...

    # PatchProvider, for Capability.PATCHING
    async def supports(self, host: Host) -> bool: ...
    async def check(self, host: Host) -> list[PendingUpdate]: ...
    async def apply(self, host: Host, options: PatchOptions) -> PatchResult: ...


PLUGIN = MyPlugin  # needed for drop-in loading
```

The short name has up to 24 lower case letters and hyphens, such as `my-plugin`, and starts and ends with a letter.
With any other character the plugin does not load. Neither does it if
another one has the same short name, or if it is the first part of one of Majakka's own
[log names](architecture.md#logs), such as `host` or `auth`. The id `import` is reserved too.

`setup()` runs each time the plugin is loaded: when Majakka starts, when someone enables it, and after an import. If it raises,
the plugin does not load, and the Plugins page says why. `teardown()` runs when it is disabled, replaced or removed, and when
Majakka stops: end background tasks there. A plugin that does not load never stops Majakka or other plugins.

### The version of the plugin API

`PLUGIN_API_VERSION` is `major.minor`. The minor number goes up when something is added, and the major one when a plugin
may have to change. "Since plugin API 9.6" below means that it was added then. The [changelog](../CHANGELOG.md) says
what changed.

Set `api_version` to the version that you wrote the plugin for, and raise it when you use something newer. A plugin with
another major number does not load. To be [imported](#importing), its minor number cannot be higher than that of Majakka either.

### Doing the same as another plugin

A plugin may do the same work as another one, also as a core plugin. Give it its own `id`:
the ids of core plugins cannot be taken. Users can then disable the one they do not want on
the Plugins page.

- With the same short name or the same OS types, only one of the two can be enabled. The
  other one loads as soon as the first is disabled. With names of their own, both can be used.
- The same `default_tag` is fine. Both then claim the same hosts, so if both are enabled,
  both work on them.
- Workflows refer to plugins by id. Those that use the other plugin need to be edited.

## Capabilities

`PluginManifest.capabilities` says what the plugin is for (since plugin API 8.0). It is required: name at least one, and
all that fit. Users see them on the Plugins page, and click one to show only the plugins that have it too.

| Capability | `Capability.` | For a plugin that | It implements |
|---|---|---|---|
| `patching` | `PATCHING` | finds and installs updates on hosts | `PatchProvider` |
| `dhcp` | `DHCP` | manages DHCP servers, scopes or reservations |  |
| `dns` | `DNS` | manages DNS zones or records, also at a registrar |  |
| `proxy` | `PROXY` | manages proxies and reverse proxies |  |
| `virtualization` | `VIRTUALIZATION` | manages hypervisors and virtual machines |  |
| `containers` | `CONTAINERS` | manages containers |  |
| `web server` | `WEB_SERVER` | manages web servers and the sites on them |  |
| `networking` | `NETWORKING` | manages switches, routers or other parts of the network |  |
| `backup` | `BACKUP` | makes, checks or restores backups, see [Backups of hosts](#backups-of-hosts) |  |
| `authentication` | `AUTHENTICATION` | manages directories or identity providers, not sign-in to Majakka |  |
| `monitoring` | `MONITORING` | checks the health or state of systems, also through `HealthChecker` |  |
| `storage` | `STORAGE` | manages storage, such as a NAS, pools or shares |  |
| `firewall` | `FIREWALL` | manages firewalls and their rules |  |
| `secrets` | `SECRETS` | manages or reads password and secret stores |  |
| `home automation` | `HOME_AUTOMATION` | manages smart home systems |  |
| `source control` | `SOURCE_CONTROL` | manages code repositories and their hosts |  |
| `certificates` | `CERTIFICATES` | manages TLS certificates, or watches when they expire |  |
| `majakka.auth` | `MAJAKKA_AUTH` | adds ways to sign in to Majakka | nothing yet, see below |
| `majakka.notifier` | `MAJAKKA_NOTIFIER` | delivers Majakka's notifications, see [Notifiers](#notifiers) | `Notifier` |
| `majakka.hosts` | `MAJAKKA_HOSTS` | adds hosts to Majakka's inventory | `InventorySource` |

Those that start with `majakka.` add something to Majakka itself. Majakka calls the plugin through the protocol in the last column.
A plugin that declares such a capability without implementing its protocol does not load, and neither does one that
implements the protocol without declaring it.

`majakka.auth` is reserved: login methods are part of core, and there is no protocol for plugins to add one yet.
Majakka does not use `HealthChecker` until the health-check framework is there, so `monitoring` does not require it.

The list is fixed, so that plugins for the same thing have the same name for it. If none fits, propose another one: it is
added to `core/plugins/capabilities.py`, and to this table.

## Patch providers

A plugin that installs updates has `Capability.PATCHING`, `uses_hosts=True` and the actions `check` and `apply`. Core
calls these three methods, for one host at a time, in the jobs that users start and the steps of workflows:

```python
async def supports(self, host: Host) -> bool:
    return host.os_type == "linux"  # from what is known: do not connect


async def check(self, host: Host) -> list[PendingUpdate]:
    async with await self.ctx.transports.open(host) as t:
        found = await t.run("my-tool list --updates")
    if not found.ok:  # also found.stdout, found.stderr and found.exit_status
        raise RuntimeError(found.stderr.strip() or "my-tool failed")
    return [
        PendingUpdate(package=n, current_version=old, available_version=new)
        for n, old, new in (line.split() for line in found.stdout.splitlines())
    ]


async def apply(self, host: Host, options: PatchOptions) -> PatchResult:
    names = [shlex.quote(n) for n in options.packages or []]  # None: all updates
    simulate = "--simulate" if options.dry_run else ""
    async with await self.ctx.transports.open(host) as t:
        done = await t.run(f"my-tool update {simulate} {' '.join(names)}", sudo=True, timeout=1800)
    return PatchResult(
        host_id=host.id,
        success=done.ok,
        output=done.stdout,
        error=None if done.ok else done.stderr,
    )
```

- If several patch providers may use a host, core takes the first one whose `supports()` returns `True`.
- `PendingUpdate.severity` is an `UpdateSeverity`: `SECURITY`, `BUGFIX`, `ENHANCEMENT` or `UNKNOWN`.
- **Options:** with `dry_run`, change nothing. With `security_only`, install only security updates. Without `allow_reboot`,
  never restart the host: set `reboot_required` if it needs that. If you did restart it, set `rebooted`. Core
  takes `allow_reboot` away outside the [maintenance window](#what-a-plugin-gets-selfctx) of the host.
- Raise in `check()` if the host cannot be read. An empty list means that it is up to date.
- Report the numbers as [data points](#data-enrichment) too, so that they are on the Hosts page.

## Inventory sources

A plugin that supplies hosts has `Capability.MAJAKKA_HOSTS` and returns them from `discover()`:

```python
async def discover(self) -> list[Host]:
    return [
        Host(
            id="nas-01",  # permanent: jobs and settings are stored with it
            name="nas-01.example.lan",
            connection=Connection(address="192.0.2.20", username="majakka"),
            tags=["storage"],
            source=self.manifest.id,
        )
    ]
```

`Host` and `Connection` are in `majakka.core.models`. Core calls it at startup, on every refresh of the inventory and when a
plugin is enabled or disabled, and keeps the hosts only in memory. Users cannot edit them. If it raises, the source has no hosts until
the next refresh. A host that a user added wins from one with the same id. The
[static inventory plugin](../src/majakka/plugins/static_inventory/README.md) does this.

## The settings page

Every plugin has a page under **Plugins → Settings**, also without any settings. It has the categories **Summary**,
**Hosts and Refresh**, **Actions Available** and **Data Enrichment**, and below a line those of the settings of the plugin. Users can choose
another icon there. The summary shows the `description`, the `homepage`, the `author` and the full `source_url`, and Actions Available
all `actions` with their descriptions, so write those for users. The Plugins page shows the author too, or "core" for
plugins that ship with Majakka as core.

A plugin can have settings of its own there, for all users:

```python
# in the manifest:
settings = [
    InputField(name="ping", label="Ping the entries", type=FieldType.BOOL, default=True),
    InputField(
        name="limit", label="Limit", type=FieldType.NUMBER, min=1, max=50, category="Advanced"
    ),
]

# in the plugin:
if self.ctx.settings().get("ping"):
    ...
```

`category` is the title of the category that a setting is in. Without one, it is in "General". Since plugin API
7.23, `group` puts settings of a category in a box with that title. Without one, the box has the title of the
category. `group_help` in the manifest says below the title what a group is for, by its title:

```python
settings = [
    InputField(name="ping", label="Ping the entries", type=FieldType.BOOL, group="Ping"),
    InputField(name="interval", label="Ping interval", type=FieldType.NUMBER, group="Ping"),
]
group_help = {"Ping": "Majakka pings the address of each entry, to show whether it answers."}
```

A text or number field can have `presets`, links below it that fill it in: `presets={"1m": 60, "1h": 3600}`.

Majakka draws the fields, checks the input, saves it and logs changes in the audit log. The types are those
under [OS types](#os-types), without SSH keys and `when`, and `FieldType.HOST` (since plugin API 8.11): one of the hosts
in Majakka, see `ctx.host_setting`. A setting without a value or default is left out of
`ctx.settings()`. Call it each time you need it, since users can change settings at any moment. In the API they are at
`PUT /api/plugins/<id>/settings`. To change some of them from a page of the plugin, such as a setup, use
`await self.ctx.save_settings({"username": "..."})`: the others stay as they are. Give that panel
`admin_only=True`, since only administrators may change settings.

### Secret settings

A setting of the type `SECRET` (one line) or `SECRET_TEXT`, such as the API key of a service, is not in the database
and not in `ctx.settings()`. Majakka keeps it encrypted in a vault of the plugin's own, `/data/plugin-vault/<id>/`, with
a key of the plugin's own: **only that plugin can read it**, and `ctx.secrets` never reaches it.

```python
# in the manifest:
settings = [InputField(name="api_key", label="API key", type=FieldType.SECRET, max_length=50)]

# in the plugin:
key = self.ctx.secret("api_key")  # a SecretValue, or None if it has none
if key is not None:
    headers = {"Authorization": f"Bearer {key.reveal()}"}

# from a Form on a page of the plugin, with a SECRET field:
await self.ctx.save_setting_secret("api_key", params["api_key"])
```

The settings page shows only whether it is set. Left empty, it stays as it is, and **Clear** removes it. The audit
log has the name, never the value. `PUT /api/plugins/<id>/settings` does not take secrets. A `Form` in a panel may have
one-line `SECRET` fields for this. They are empty each time, and their values are never logged: never put one in a
message. Both functions raise `ValueError` for a name that is not a secret setting of the plugin.

## README and source

Put a `README.md` next to the plugin's `__init__.py`. Every plugin that ships with Majakka has
one, and it is recommended for yours. Cover:

- what the plugin does, and for which systems
- what it needs: access, permissions, configuration
- its panels and actions, and what they change on a host
- what it stores, and which outside services it contacts

Set `homepage` (required since plugin API 9.0) to the website of the tool, system or service that the plugin works with, or
to its repository or documentation, such as `https://github.com/ytti/oxidized`. It is not about the plugin itself: that is
the `source_url`.

Set `source_url` to the place with that README. The Plugins page links to it, with the icon of
GitHub, GitLab, Bitbucket or Codeberg, or a general one for another site.

## The icon

Every plugin needs an `icon`. It stands for the plugin in the sidebar and on the Hosts page.
It is the inside of an `<svg>` on a 24x24 grid, not a file name. Majakka draws it as outlines
in the colour of the text, like its own icons. Allowed are the shapes `path`, `circle`,
`ellipse`, `line`, `polyline`, `polygon`, `rect` and `g`. `fill` and `stroke` can only be
`none` or `currentColor`: use `fill="currentColor" stroke="none"` for a solid icon.

## What a plugin gets: `self.ctx`

| Attribute | Use |
|---|---|
| `ctx.plugin_id` | The id of the plugin |
| `ctx.config` | This plugin's block from `plugins.config.<id>` in `majakka.yaml`. For new plugins, use [settings](#the-settings-page) instead: users can change those in the web UI |
| `ctx.secrets` | `get(name)` returns `SecretValue` (call `.reveal()` only at the point of use). For a host's secret: `get(host.secret_refs["password"])` |
| `ctx.transports` | `await ctx.transports.open(host)` returns a `Transport`. Use it as `async with`, then `await t.run(cmd, sudo=True, timeout=300)`, which returns a result with `ok`, `exit_status`, `stdout` and `stderr`. On Windows hosts, `cmd` is PowerShell and `sudo` has no effect. With `stdin=b"..."` (since plugin API 8.12, not on Windows hosts) the command reads that: use it for passwords, as others on the host can see a command, and for files |
| `ctx.transports.open_api()` | The HTTPS API of a host, see [HTTPS APIs](#https-apis) |
| `ctx.transports.open_server_api()` | The HTTPS API of a server from the plugin's settings, also on the local network, see [HTTPS APIs](#https-apis) |
| `ctx.transports.open_web_api()` | The HTTPS API of a public service, by its name, see [HTTPS APIs](#https-apis) |
| `ctx.save_secret` | `await save_secret(host, name, value)` saves a secret that the plugin made on a host, see [HTTPS APIs](#https-apis) |
| `ctx.hosts()` | The hosts this plugin is to use now, see [Using hosts](#using-hosts) |
| `ctx.record` | `await record(action, host=None, success=True, **detail)` adds an entry to the activity log, by Majakka, or with `by_user=True` by the user who pressed the button, see [Actions](#actions) |
| `ctx.record_exception` | `await record_exception(host, issues, accepted=True, reason="")` adds issues that a user accepted, in words, to the exception log and notifies who wants to know. The plugin keeps which ones in its [store](#store), and no longer reports them |
| `ctx.start_job` | `await start_job(action, hosts, inputs)` runs one of the plugin's actions as a job and returns its id, see [Jobs](#jobs) |
| `ctx.cache` | `await get(key)`, `set(key, value)`, `delete(key)` and `keys()`, see [Cache](#cache) |
| `ctx.store` | The same, for the little that the plugin cannot read again, see [Store](#store) |
| `ctx.settings()` | The settings of the plugin now, by name, see [The settings page](#the-settings-page) |
| `ctx.save_settings` | `await save_settings(values)` changes some of those settings |
| `ctx.secret` | `secret(name)` returns a secret setting of this plugin as `SecretValue`, or `None`, see [Secret settings](#secret-settings) |
| `ctx.save_setting_secret` | `await save_setting_secret(name, value)` saves one, such as from a form |
| `ctx.ping` | `await ping(address)` returns a `PingReply`, see [Ping](#ping) |
| `ctx.enrich` | `await enrich(host, {DataPoint.UPDATES: 12, ...})` reports data points about a host, see [Data enrichment](#data-enrichment) |
| `ctx.events` | `subscribe(prefix, handler)` and `await publish(Event(...))`, see [Events](#events) |
| `ctx.toast` | `toast(message, level=ToastLevel.INFO, persistent=False)` shows a short message in the web UI, see [Toasts](#toasts) |
| `ctx.may_reboot` | `may_reboot(host)` says whether the host may be restarted now, by its maintenance window. Ask right before restarting it: the window can close while a job runs. If not, leave the host running, and say so (`PatchResult.reboot_held`). Outside a window that applies to all jobs, core only runs actions that change nothing: set `reads_only=True` on those in the manifest, and `simulates_with="dry_run"` on one that only simulates with that input (both since 8.2). Since plugin API 8.1 |
| `ctx.impact` | `await impact(host)` says what else stops when the host restarts, see [Linked items](#linked-items). Since plugin API 8.4 |
| `ctx.host_of` | `await host_of(item)` is the name of the host in Majakka that a `LinkedItem` is itself, or `""`. Since plugin API 8.6. Link to its details with `/hosts/named/<name>`, the name through `urllib.parse.quote` |
| `ctx.linked_host` | `await linked_host(item)` is the same host as a `LinkedHost` with its `id` and `name`, such as for `Button(reboot=...)`, or `None`. Since plugin API 9.6 |
| `ctx.host_setting` | `host_setting(name)` is the host that an administrator chose in a setting of the type `HOST`, or `None`. The plugin may connect to it, also if it uses no hosts. Since plugin API 8.11 |
| `ctx.logger` | structlog logger bound to the plugin id |
| `ctx.current_user()` | The username of who asked for what runs now, see [Who asked for it](#who-asked-for-it). Since plugin API 9.17 |
| `ctx.time_zone()` | Majakka's time zone, such as `"Europe/Helsinki"`. For a schedule of the plugin's own, check the crontab expression that a user gives with `check_cron(value)`, which raises `ValueError` with a message for the user, and find when it next runs with `next_run(cron, ctx.time_zone(), after)`. Since plugin API 7.17 |

### Who asked for it

If your plugin works with a tool that has a log of its own, that log only knows the account of Majakka. Tell it who it was
with `ctx.current_user()` (since plugin API 9.17):

```python
async def run_action(self, action, host, inputs):
    reason = f"Majakka, for {self.ctx.current_user()}"
```

| Called in | Returns |
|---|---|
| `panel_action()`, `drawer_action()`, and the two for uploads | The username of who pressed the button |
| `run_action()`, and the methods of a patch provider, in a job or a step of a workflow | The username of who started it |
| The same, started by a schedule or an event | `"system"` |
| A handler of `ctx.events`, `deliver()` of a notifier for an event, `setup()`, and background work started in those | `"system"` |

Call it when you need the name, and do not keep it: the next call can be for someone else.

**The name is only for logs. Never use it to decide what someone may do.** It is text, not proof: a user can have the same name in
two login methods, or be called `system`. Core checks the roles before it calls the plugin. For what only administrators may
do, set `admin_only=True` on the panel or drawer.

## Using hosts

A plugin that works with hosts sets `uses_hosts=True` in its manifest. Patch
providers and health checkers must, or they do not load. Other plugins, such as
notifiers, leave it out. They are then not offered on hosts and have no tag.

The user decides which hosts a plugin gets. One of these is enough:

- The plugin is ticked on the host.
- The host has the plugin's tag, which claims it. There is one tag per plugin, set
  under **Plugins → Settings**. Until the user changes it, it is `default_tag`.
  Leave that out to ship without one.
- The host has an [OS type](#os-types) that the plugin adds.

Call `self.ctx.hosts()` when you need them, not in `setup()`: the list is still
empty then, and changes later. Core only passes a plugin hosts it is to use. A patch
provider is then asked with `supports()` whether it can.

### What is known about a host

A `Host` has what the user entered, such as `name`, `os_type`, `tags` and `connection.address`, but
never the value of a secret. What Majakka itself found out is in `host.facts`, so do not read it
from the host again. That is also true for the OS: if Majakka gets it wrong, correct it with
`read_os` (see [OS types](#os-types)).

| Key | Value |
|---|---|
| `os` | Name and version of the OS, such as `"Ubuntu 24.04"`, `"Windows 11 26H2"` or `"Server 2025 24H2"` |
| `up_since` | When the host started, as a `datetime` |
| `login` | Whether Majakka can sign in: `"working"` or `"refused"` |
| `sudo` | The same for sudo, or on Windows for administrator rights |
| `ping` | `"up"` or `"down"` |
| `data` | The sums of the [data points](#data-enrichment) that plugins report, such as `{"updates": 12, "security.critical": 1}` |

This is the same as on the Hosts page. A key is missing while its value is not known, so use
`host.facts.get("os")`. The facts are those of the moment you call `ctx.hosts()`: do not keep them.
An inventory source can add other facts to the hosts it supplies.

### Data enrichment

Plugins can add a few numbers to what is known about each host: the same ones for every OS, so that core and other
plugins can put them together, such as all updates of Debian, Ubuntu and Windows hosts. Core defines these data points.
A plugin cannot add others, or choose names of its own: one that is needed for more plugins is a change to core.

| Data point | `DataPoint` | What it counts |
|---|---|---|
| `updates` | `UPDATES` | Updates that can be installed now |
| `security.critical` | `SECURITY_CRITICAL` | Security updates whose worst CVE has a CVSS score from 9 |
| `security.high` | `SECURITY_HIGH` | The same, from 7 to 8.9 |
| `security.medium` | `SECURITY_MEDIUM` | The same, from 4 to 6.9 |
| `security.low` | `SECURITY_LOW` | The same, below 4 |
| `security.unknown` | `SECURITY_UNKNOWN` | Security updates without a score: the update is labeled as security, but no CVE or score is known |
| `backups` | `BACKUPS` | Backups of the host that run on a schedule: 0 if it has none. Only for plugins with the capability `backup`. Since plugin API 8.7. Of virtual machines: see [Backups of hosts](#backups-of-hosts) |
| `reboot` | `REBOOT` | Whether the host has to restart to finish an update: 1 if so, or else 0. Since plugin API 9.4 |

Count an update once: as security if it is labeled so or resolves a CVE, under the score of the worst CVE it resolves.
So the security points add up to the security updates, and are part of `updates`. `DATA_POINTS` has these meanings as
text, as the settings page shows them.

Name the data points the plugin reports in its manifest, and report them for a host each time you have read it:

```python
from majakka.core.plugins import DataPoint

manifest = PluginManifest(
    ...,
    uses_hosts=True,
    enriches=[DataPoint.UPDATES, DataPoint.SECURITY_CRITICAL, DataPoint.SECURITY_UNKNOWN],
)

await self.ctx.enrich(
    host, {DataPoint.UPDATES: 12, DataPoint.SECURITY_CRITICAL: 1, DataPoint.SECURITY_UNKNOWN: 0}
)
```

- Report all of them each time, also those that are 0: one that is left out is no longer known for that host.
  `ctx.enrich(host, {})` takes back all of the plugin's values for it.
- Values are whole numbers from 0. A data point that is not in `enriches`, or any other value, raises `ValueError`.
- Core keeps the last report of each plugin for each host, also across restarts, and forgets it when the host is deleted.
  It adds up those of the plugins that use the host now, so a plugin that is disabled or no longer has the host does
  not count. Read the sums in `host.facts["data"]`: a data point that no plugin reported is not there.
- The settings page of each plugin has the category **Data Enrichment**, with its data points, on how many hosts it has
  them and their totals. Users can turn off all data of a plugin there, or single data points. Those are then left out of
  the sums, but still kept, so keep reporting them. The settings of each host have Data Enrichment too: what each plugin
  reported for it. The Hosts table shows the sums as the columns Patches (`updates`), Crit (`security.critical`),
  High (`security.high`) and Reboot (`reboot`), while a plugin provides them, and Backups (`backups`) once it is known for a
  host. Critical and high security updates and a pending reboot also count for the Status of the host there.

### Linked items

A plugin that knows what runs on a host, such as virtual machines or containers, tells core (since plugin API 8.4). Then
everyone can see what else stops when the host restarts, whichever plugin restarts it:

```python
from majakka.core.plugins import LinkedItem


async def linked_items(self, host: Host) -> list[LinkedItem]:
    return [
        LinkedItem(id="project:web", kind="Docker project", name="web", href="/plugins/example"),
        LinkedItem(id="3f2a", kind="Docker container", name="web-app", parent="project:web"),
        LinkedItem(
            id="101", kind="virtual machine", name="db", names=("db",), addresses=("192.0.2.7",)
        ),
    ]
```

- Core calls it when pages load, for the hosts that the plugin uses. Answer from what the plugin has, without contacting
  the host: core waits three seconds, and stores nothing.
- `kind` is for people, in the singular. `parent` is the id of the item it is part of.
- What runs on none of the plugin's hosts goes in `async def other_items(self)` (since plugin API 8.11), such as switches
  whose configuration a server backs up. No restart affects them, but if one is a host in Majakka, its `backups` count
  there. A plugin without `uses_hosts` may have `DataPoint.BACKUPS` in `enriches` for this.
- Include what is stopped, with `running=False`. It is shown in the settings of the host, but a restart does not
  affect it, nor its parts.
- Give `names` and `addresses` only to what has an OS of its own. Core looks for the host with one of these addresses,
  also in DNS, or else by the names, and goes on with what runs on that host. If several hosts fit, it takes none.

Some plugins only know the address of what they look after, such as a server that may be a container on any host. Core can find
the host and the container (since plugin API 9.12), also when another plugin knows the container:

```python
from majakka.core.plugins import LinkedItem, Place


async def other_items(self) -> list[LinkedItem]:
    at = Place(address="proxy.example.lan", port=443)
    return [
        LinkedItem(id="ui", kind="web server", name="Proxy", at=at),
        LinkedItem(id="site:web", kind="site", name="web", parent="ui"),
    ]
```

- The host is the one with that address, also in DNS. On it, core takes the running item with the port in its `ports`, or
  the address in its `aliases`. If no host has the address, it can be a name in a network of containers, on any host.
- If several fit, core takes none. It cannot see that an address is that of another proxy, so let users choose: `Place(host=...)` takes the
  id of a host, from a setting of the type `HOST`, and `item` the name of the container.
- `await self.ctx.place_of(place)` has the host and the item, to show them, or is None.
- A plugin whose items can have others in them gives those `ports` (the TCP ports of the host) and `aliases` (its names in its network).
- After a job that changed the host, core also starts the `refresh` of the plugin, although it does not use the host.

The Topology page draws the linked items. If the plugin knows the network interfaces of a host too, it can add them (since plugin
API 9.10), and say with `LinkedItem.networks` which ones an item is on:

```python
from majakka.core.plugins import LinkedInterface


async def interfaces(self, host: Host) -> list[LinkedInterface]:
    return [
        LinkedInterface(id="vmbr0", kind="network bridge", name="vmbr0", on=("eno1",)),
        LinkedInterface(id="eno1", kind="network interface", name="eno1", active=False),
    ]
```

`on` has the ids of the interfaces that it uses, such as the ports of a bridge. As above, answer from what the plugin has.

`await self.ctx.impact(host)` has all that runs now, also on the hosts among it: `summary`, such as "2 Docker projects, 1
Docker container", `lines()`, and `items`. An action that may restart its hosts names the input that allows it in
`ActionSpec.restarts_with`, and returns `ActionResult(..., restarted=True)` if it did. Core then says what stops before a
workflow runs, and in the job.

### Backups before updates

A plugin that can make a backup of its linked items, such as a snapshot of a virtual machine, implements
`BackupProvider` (since plugin API 8.6). Before a job installs updates on a host (a patch provider, or an action with
`patches=True`), core finds the linked items that are that host, and asks their plugins:

```python
def backs_up_before_updates(self) -> bool:
    return self.ctx.settings().get("backup_first") is True


async def back_up(self, host: Host, item: str) -> ActionResult:
    await self._snapshot(host, item)
    return ActionResult(message=f"Took a snapshot of {item}.")
```

- `host` is the one that the item runs on, which the plugin uses, and `item` is the `LinkedItem.id`.
- Let users turn it on, in the settings of the plugin. That is only the usual choice: core lets them choose for each job,
  and each step of a workflow, and may then ask for a backup although it is off.
- Wait until the backup is there. With `ok=False`, or an exception, nothing is installed. For an item that cannot have a
  backup at all, return `ok=True` and say so in the message, which the job shows.
- Core asks once for each job and host, not when updates are only simulated, and records it as `<short name>.backup`.
- A plugin that backs up the hosts it uses does something else, see [Backups of hosts](#backups-of-hosts).

### Reboots from outside

A plugin that can restart its linked items, such as a virtual machine through its hypervisor, implements `RebootProvider`
(since plugin API 9.6). The [drawer to reboot a host](#rebooting-a-host) that is one of them then has a second button, **Reboot via
<long name>**, which also works if Majakka cannot sign in to the host:

```python
async def reboot_item(self, host: Host, item: str) -> ActionResult:
    await self._restart(host, item)
    return ActionResult(message=f"{item} restarted.")
```

- `host` is the one that the item runs on, which the plugin uses, and `item` is the `LinkedItem.id`. Only items that run are offered.
- Wait until the restart is done, and return `ok=False` with the reason if it failed.
- Core does it in the job `host.reboot`, and checks the maintenance windows of both hosts first.

### Backups of hosts

A plugin with the capability `backup` that backs up the hosts it uses should do two things (since plugin API 8.7):

- **Say whether a host has backups:** report the data point `DataPoint.BACKUPS`, with how many backups of the host run on
  a schedule. Leave out those that are turned off, and report 0 if there are none: the Hosts page then warns. Everyone
  can read it in `host.facts["data"]`. Without a report, nothing is known.
- **Offer to make one:** set `backs_up=True` on the action that makes a backup of its host now. It needs
  `uses_hosts=True` and `workflow=True`, so that every workflow can use it, and has no required inputs: what to back up is
  set up beforehand. Return once the backup is there, and `ok=False` if it failed or is incomplete.
  Core also runs it for the step **Back up hosts** of workflows, and before updates if a user asks for a backup.
- **Let users make it before all updates:** implement `UpdateBackups` (since plugin API 9.7), which is only
  `backs_up_before_updates()`, and return what the setting for that says. Core then runs the action with `backs_up`.

```python
enriches = [DataPoint.BACKUPS]
actions = [
    ActionSpec(short_name="backup", name="Back up", uses_hosts=True, workflow=True, backs_up=True),
]
```

A plugin with `backs_up` and without the capability `backup` does not load.
The [Restic plugin](../src/majakka/plugins/restic/README.md) does both.

**Backups of virtual machines:** a plugin whose backups or snapshots are of the items on its hosts does not report them for
its own hosts. It says for each [linked item](#linked-items) how many of them run on a schedule (since plugin API 8.10), and
has `DataPoint.BACKUPS` in `enriches`:

```python
LinkedItem(
    id="101", kind="virtual machine", name="db", names=("db",), addresses=("192.0.2.7",), backups=1
)
```

Core finds the host that the item is, and adds them to its backups, although the plugin does not use that host. `0` means
that there is none, for which the Hosts page warns. Leave out `backups`, or give `None`, if it is not known. Do not
count those that are turned off. The [Proxmox VE plugin](../src/majakka/plugins/proxmox/README.md) does this. To make one
before updates, see [Backups before updates](#backups-before-updates).

### Keeping data about hosts up to date

Name the action that reads your hosts again, and core runs it regularly as a job:

```python
refresh = RefreshSpec(action="list")  # along with the regular refresh of the hosts
refresh = RefreshSpec(action="list", schedule="0 */6 * * *")  # or by default on its own
```

The action needs `uses_hosts=True` and no required inputs, and should only read. In a plugin that uses no hosts, neither
does the action (since plugin API 8.11): implement `can_refresh()` to return `False` until there is something to read,
such as before an administrator entered the server. Keep what it
finds in `self.ctx.cache`. Users can change the schedule on the settings page of the plugin,
in either direction. Along with the host refresh, only hosts that Majakka could just sign in to
are read.

Core also runs it after each job that may have changed one of your hosts, whichever plugin the job was of, and once a host
that a job restarted is back. So say what your actions do: set `reads_only` or `simulates_with` on those that change nothing,
and return `ActionResult(restarted=True)` or `PatchResult(rebooted=True)` after a restart. After an action without hosts,
your plugin reads its own data again. For changes that you make without a job, read the host yourself.

## Actions

List everything the plugin can do in `actions`. The activity log names each action
`<plugin short name>.<action short name>`, for example `apt.check`.

```python
# in the manifest:
actions = [
    ActionSpec(
        short_name="add_record",  # lowercase, [a-z0-9_], a verb first
        name="Add a DNS record",
        description="Shown in the list of actions for workflows",
        uses_hosts=True,  # runs once per host; without it, once and with host=None
        workflow=True,  # can be a step in workflows
        inputs=[
            InputField(name="hostname", label="Hostname", required=True),
            InputField(name="ttl", label="TTL", type=FieldType.NUMBER, default=3600, min=60),
        ],
        timeout_seconds=60,  # per host; an hour by default
    ),
    ActionSpec(short_name="rescan", name="Scan again"),  # only for a panel button
]


# in the plugin, for the ones with workflow=True:
async def run_action(self, action, host, inputs):
    ...  # inputs are already checked against the fields
    return ActionResult(message="Added.", output="Optional longer text for the job page")
```

- **Workflows** offer the actions with `workflow=True`. To stop a workflow, return
  `ActionResult(ok=False, message=...)` or raise.
- **Inputs** use the fields described under [OS types](#os-types), but cannot be
  secrets: use the credentials of the host. If an earlier step of a workflow has an
  input with the same `name` and type, also from another plugin, its value is filled
  in. Use the common names `hostname`, `domain`, `ip_address`, `username` and `port` so
  that this works between plugins.
- **References:** in workflows, users can put variables in inputs. Core fills them in first, so the plugin only gets values.
- **Suggestions** (since plugin API 9.7): fields named `hostname` and `ip_address` suggest the hosts in Majakka. For
  what only the plugin knows, set `suggest=Suggest.PLUGIN` on a text or number field, and `several=True` if a text field takes
  values separated by commas. Return the values from `suggestions()`, from what was read before, not from the host.
  Users can still enter something else:

  ```python
  async def suggestions(self, action, field, hosts):
      if field != "container":
          return []
      return [Suggestion(value=c.name, label=h.name) for h in hosts for c in self._known(h)]
  ```
- **Lists** (since plugin API 9.9): a variable of a workflow that is one of a list can take its choices from a plugin. Name the lists in
  the manifest, and return what is in one now from `list_values()`, from what was read before. Users see `label` beside the value, and
  the steps get the `value`. Majakka asks again when a run starts, and refuses a value that is not in the list then. Raise an
  exception if you do not know what is in it. Do not change the `id` of a list: workflows are stored with it.

  ```python
  # in the manifest:
  lists = [ListSpec(id="rules", name="Rules", description="Who gets in to a site.")]


  async def list_values(self, list_id):
      return [Suggestion(value=r.name, label=r.networks) for r in self._rules]
  ```
- **Conditions** (since plugin API 9.8): an action that finds out whether something is so can be a condition of **If** in workflows.
  Say in `answers` what is so if the answer is yes, and return it as `ActionResult.answer`. Leave that `None` if you could not find
  out: then the workflow goes neither way. As a step, the action can fail if the answer is no. Name the switch for that in
  `fails_with`: conditions do not ask for it, and get `False`.

  ```python
  ActionSpec(
      short_name="check_record",
      name="Check that a DNS record is there",
      workflow=True,
      reads_only=True,  # needed: a condition changes nothing
      answers="a DNS record is there",
      fails_with="must",
      inputs=[
          ...,
          InputField(name="must", label="Fail if it is missing", type=FieldType.BOOL, default=True),
      ],
  )

  return ActionResult(ok=there or not inputs["must"], message="...", answer=there)
  ```
- **Logging:** core logs workflow steps, panel buttons, and checks and updates by
  patch providers. Call `ctx.record()` for what the plugin does by itself, such as on an
  event. The action must be in the manifest. Inputs and messages are
  logged, so never put secrets in them.
- A patch provider must list the actions `check` and `apply`.
- **Updates:** set `patches=True` (since plugin API 8.3) on each action that installs updates, whatever they are of:
  packages, Windows, or the images of containers. The dashboard panel **Last patched** shows when each host last had one
  that worked. Runs that only simulate, by `simulates_with`, do not count.

## Jobs

Use a job for anything that takes longer than a few seconds, or that has output someone
may want to read. A plugin can start its own actions, on hosts it is set to use:

```python
async def panel_action(self, panel_id, action, params):
    job = await self.ctx.start_job("install", self.ctx.hosts(), {"packages": "htop"})
    return ActionResult(message="Started.", job_id=job)  # the message links to the job
```

Core checks the inputs against the action's fields, calls `run_action()` for each host with
the usual limits, and keeps the results on the Jobs page. The job is in the name of the user
who pressed the button, and `ctx.current_user()` in it is that name. The action needs no `workflow=True`. Mistakes raise `ValueError`.
Never start a job from `panel()` or `panel_view()`: read-only users can load those.

## Cache

`ctx.cache` keeps data that the plugin can read again from where it came from, so that it
is there after a restart. `get()` returns `None` or an entry with `value` and `updated_at`.

- Values are what JSON can hold, up to 4 MB each and 100 MB for the plugin. Beyond that,
  `set()` raises `ValueError`.
- Entries that were not written for 90 days are deleted. Never keep the only copy of
  something here, and never a secret.

## Store

`ctx.store` works like `ctx.cache`, with the same limits, but Majakka never deletes what is in it. Use it for
the little that cannot be read again, such as what users chose on the pages of the plugin, or when something was last
seen. Majakka is not a data store: whatever another system knows belongs in the cache. Never put secrets in it.

## Ping

```python
reply = await self.ctx.ping("192.0.2.10")  # or a name
if reply.ok:
    print(reply.latency_ms)
```

`ok` is `False` without an answer, with the reason in `message`, and `None` if Majakka is not allowed to ping.
It tries a few times, which takes up to about ten seconds, so do this in the background and never in `panel()`.
Start as many as you like at once: core runs up to 50 at a time, for all plugins together. For whether a host in Majakka
answers, use `host.facts["ping"]`.

## A page in the sidebar

With `sidebar=True` the plugin gets an entry in the sidebar, under its long name, or the short one if that does not fit. It can be hidden there with the eye on the **Plugins** page, or by editing the sidebar, both for all users.
Users can choose to see categories there: then the plugin is a tab in each of its `capabilities`. Its
page shows all the plugin's [panels](#dashboard-panels), so it needs at least one. Use
it if people will open the plugin often. Users can customize that page as they do their dashboard,
each for themselves: move, resize, remove and add its panels, also more than once with `multiple`, with their
own title and settings. If your layout should stay as it is, set `customizable=False` in the manifest.
That also goes for the [pages of hosts](#a-page-for-each-host), but not for the dashboard.

### A page for each host

A panel with `per_host=True` is about one host. It is not on the dashboard or the page of the plugin,
but on a page for each host that the plugin uses, at `/plugins/<plugin id>/hosts/<host id>`. All
such panels of the plugin are there. It needs `sidebar=True`, `uses_hosts=True` and at least one other panel.

```python
PanelSpec(id="host", title="Packages", per_host=True, actions=["apply"])


async def panel_view(self, panel_id, view):
    host = next((h for h in self.ctx.hosts() if h.id == view.get("host")), None)
```

Core puts the id of the host in `view["host"]`. Like all of `view`, it comes from the browser, so look
it up in `ctx.hosts()`. Put the id in the `params` of buttons too: `panel_action()` does not get `view`.
Link to the page with `Cell(text=host.name, href=...)`, with the id through `urllib.parse.quote`. Beside the name of the host, the page
has an icon that opens its details:

### Host details

Core has one drawer about a host: **Host details**. It shows what is known about it, and the [linked items](#linked-items) that it is
contained in and contains, also on the hosts that run on it. Opened from a plugin, it also has the settings that this plugin has for the host. This is the
design standard: never make a page or a drawer of your own for those. What Majakka itself keeps for a host, such as its
address and login, is not in it. Tables and other data go on [the page for the host](#a-page-for-each-host).

The settings are a drawer with `host_settings=True` (since plugin API 9.4), see [Drawers](#drawers). A plugin has one at
most, and needs `uses_hosts=True`:

```python
drawers = [DrawerSpec(id="host", title="Settings", actions=["save_host"], host_settings=True)]


async def drawer_view(self, drawer_id, view):
    host = next((h for h in self.ctx.hosts() if h.id == view.get("host")), None)
    ...
    return DrawerContent(
        columns=[[DrawerGroup(title="Folders", parts=[Fields(fields=[...])])]],
        save=Button(action="save_host", label="Save", params={"host": host.id}),
    )
```

Open it with `Cell(text=host.name, href=host_href("docker", host.id))`, over the page where the link is, or with
`Button(drawer="host", params={"host": host.id})`. Users who can only read see it too, without the settings. If `drawer_view()` raises
`ValueError`, its message is in place of the settings.

For a few facts and buttons that belong to the settings, such as when the last scan was, give a panel `per_host=True` and
`in_details=True` (since plugin API 9.5): it is above the settings, and not on the page for the host.
For something else about the host, such as a table, add `details_group="open"` or `"folded"` (since plugin API 9.13): the
panel is then in a group of its own, with its title, above the group with the settings. A folded one is loaded once a
user opens it.

## OS types

Every host has an OS type: `linux`, `windows`, or one from a plugin. It lists the
settings a host needs. Majakka draws the form, checks the input (also from the
API) and stores the secrets encrypted.

```python
from majakka.core.plugins import FieldType, InputField, OSTypeSpec

# in the manifest:
os_types = [
    OSTypeSpec(
        id="nas",
        label="NAS",
        description="Uses the HTTPS API.",
        transport="https",
        fields=[
            InputField(
                name="auth",
                label="Sign in with",
                type=FieldType.SELECT,
                choices={"token": "API token", "password": "Password"},
                default="token",
            ),
            InputField(
                name="token",
                label="API token",
                type=FieldType.SECRET,
                required=True,
                when={"auth": "token"},  # only asked for with this choice
            ),
            InputField(name="username", label="Username", required=True, when={"auth": "password"}),
            InputField(
                name="password",
                label="Password",
                type=FieldType.SECRET,
                required=True,
                when={"auth": "password"},
            ),
            InputField(
                name="port", label="Port", type=FieldType.NUMBER, default=443, min=1, max=65535
            ),
        ],
    )
]

# in the plugin:
if host.os_type == "nas":
    port = host.settings["port"]
    token = self.ctx.secrets.get(host.secret_refs["token"]).reveal()
```

- `help` is a sentence below the field, and `placeholder` an example in it.
- Field types: `TEXT`, `NUMBER`, `BOOL`, `SELECT`, and the secrets `SECRET`,
  `SECRET_TEXT` (more than one line) and `SSH_KEY` (a private key, checked on entry).
- Fields named `username`, `port` and `auth`, and the first secret, also fill
  `host.connection`. An OS type with `transport="ssh"` and the same field names as
  Linux (`ssh_key` and `password`) therefore works with `ctx.transports`.
- **The OS that Majakka shows** comes from `/etc/os-release`, or from Windows. If that is wrong for your OS type, such
  as for a system based on Debian, set `read_os`: a command for the shell of the host, without sudo, that prints
  `NAME="My NAS"` and `VERSION_ID="4.2"` on two lines. Majakka runs it along with its own check, and everyone gets
  the result, also your own plugin: in `host.facts["os"]`. For the transports `ssh` and `winrm`.
- **The logo in the list of hosts** is `logo`: SVG shapes on a 24x24 grid like the icon of a plugin, but filled, and
  with colours such as `#1793d1`. Use `currentColor` for black or white parts, so that they show on every theme. Without
  one, Majakka goes by the name of the OS: it knows Windows and the common Linux distributions.
- A plugin does not load if one of its OS types already exists, so use a specific id.
- A new field type is a core change: see `core/plugins/fields.py`.

### Majakka's own account on your OS type

If your OS type is a kind of Linux, start with the fields of Linux, and set `service_account`.
Majakka can then create its account there, and plugins that use SSH, such as apt, work on it too:

```python
from majakka.core.plugins import LINUX

OSTypeSpec(
    id="nas",
    label="NAS",
    transport="ssh",
    service_account="linux",  # or "windows", with the transport "winrm"
    fields=[*LINUX.fields, InputField(name="api_token", label="API token", type=FieldType.SECRET)],
)
```

Secrets of your own are then never used to sign in, and cannot be required.

## HTTPS APIs

`open_api()` returns a client for the API of a host. It does not follow redirects, and always checks
the certificate:

```python
token = self.ctx.secrets.get(host.secret_refs["api_token"]).reveal()
headers = {"Authorization": f"Bearer {token}"}
async with self.ctx.transports.open_api(host, port=8443, headers=headers) as api:
    r = await api.request("GET", "/v1/status")  # params=, data= (a form), timeout=
    if r.ok:  # also r.status, r.reason, r.text and r.headers (names in lower case)
        status = r.json()
```

- Without `certificate`, the host needs one that the system trusts. For a self-signed one, pass
  that certificate as PEM: only exactly that one is accepted. Get it in a way that can be trusted, such
  as over SSH, and never from the connection that it is to protect.
- `request()` raises `CertificateError` before anything is sent, or `ConnectionError` if there is
  no answer.
- If the plugin creates its own API token, keep it with `await self.ctx.save_secret(host, "api_token",
  token)`. It is encrypted in the host vault, and deleted with the host. This only works for optional secret fields of
  the plugin's own OS types. It returns the host with the new entry in `secret_refs`.

The [Proxmox plugin](../src/majakka/plugins/proxmox/README.md) does all of this.

For a public service that is not a host, such as the API of a registrar, use `open_web_api()` with its DNS name. It
works the same, but its certificate must be one that the system trusts. It refuses addresses and names that are only for
local networks, such as `nas.lan`: reach those as hosts.

```python
async with self.ctx.transports.open_web_api("api.example.com", headers=headers) as api:
    r = await api.request("POST", "/v1/records", data={"name": "www"})
```

Keep its credentials as [secret settings](#secret-settings). The
[Namecheap plugin](../src/majakka/plugins/namecheap/README.md) does this.

For a server that an administrator enters in the settings of the plugin, which may be on the local network, use
`open_server_api(address, port=, headers=, certificate=)` (since plugin API 8.1). With `tls=False` it is plain HTTP, for a server that has nothing
else (since plugin API 8.11): send no secrets that way. For a self-signed certificate, add a
setting for it, with `lines=6` and `fetch_certificate=True`: administrators paste the certificate, or fetch the one that
the server shows and compare its fingerprint. Say where it comes from, and give it to `open_server_api()` through `pem()`:

```python
async def certificate_source(self, field, values):
    return CertificateSource(host=values["server"], port=443)  # starttls=True for a mail server


certificate = pem(self.ctx.settings().get("certificate", ""))  # None if there is none
```

The [ntfy plugin](../src/majakka/plugins/ntfy/README.md) does this.

**WebSockets** (since plugin API 8.14): some APIs tell how something goes while it runs. `open_socket()` opens a WebSocket on
the same server, with the same headers and the same check of its certificate:

```python
async with asyncio.timeout(600), api.open_socket("/v1/deploy") as socket:
    await socket.send('{"name": "web"}')
    async for message in socket:  # until the server closes the connection
        ...
```

It raises `SocketRefusedError`, with the `status` and `text` of the answer, if the server does not open one. That and
`CertificateError` are in `majakka.core.plugins`, and are ConnectionErrors too. For a server that sends bytes, read them with
`socket.chunks()`, and send bytes with `send()`. `open_socket(path, compress=False)` is for one that does not take compressed
messages (both since plugin API 9.14).

## Events

Majakka and its plugins tell each other what happens with events. Subscribe in `setup()`, by the start of the type. The
subscriptions end by themselves when the plugin is disabled:

```python
async def setup(self) -> None:
    self.ctx.events.subscribe("job.failed", self._on_failed)


async def _on_failed(self, event: Event) -> None:
    self.ctx.logger.info("my_plugin.saw_failure", title=event.data["title"])
```

An `Event` has a `type`, a `source` (`"core"` or the id of a plugin), a `host_id` if it is about one host, `data` and
`occurred_at`. Those of core have a `title` in `data`:

| Type | When |
|---|---|
| `job.succeeded`, `job.partial`, `job.failed` | A job ended. `data` has its `job_id` and `kind` |
| `host.down`, `host.up` | A host that is pinged stopped answering, or answers again |
| `host.maintenance` | The maintenance window of a host begins |
| `exception.accepted`, `exception.withdrawn` | Someone accepted an issue on a host, or no longer does |
| `auth.failed` | A sign-in failed |

A handler that raises is logged, and stops nothing else. Core waits for the handlers, so start long work in the background. To
publish events of your own, declare them: see [Events that users can be told of](#events-that-users-can-be-told-of).

## Notifications

Core decides who is told of what: by the rules on **Settings › Notifications**, and by what each user chooses in
their own settings. Plugins take part in two ways.

### Events that users can be told of

Declare them in `PluginManifest.events`, with types that start with the short name and a dot, and publish them on
the event bus:

```python
manifest = PluginManifest(
    ...,
    short_name="apt",
    events=[EventSpec(type="apt.updates", label="Updates are available", throttle_seconds=3600)],
)

await self.ctx.events.publish(
    Event(
        type="apt.updates",
        source=self.manifest.id,
        host_id=host.id,
        data={
            "title": f"{host.name} has 12 updates",  # one line
            "body": "3 of them are security updates.",  # plain text, optional
            "link": "/plugins/apt",  # a path in Majakka, optional
            "key": host.id,  # what makes two the same for throttle_seconds, optional
        },
    )
)
```

`EventSpec` also has `urgency` (`Urgency.INFO`, `WARNING` or `CRITICAL`), a `description` and `writers_only`,
for events that only operators and administrators may get, or `admin_only`, for administrators alone. Events that no rule or user asked for cost nothing.

### Notifiers

A notifier delivers notifications: by email, to a chat, as a push message. It implements `Notifier` and declares
`PluginManifest.notifier`. Core hands it a `Notification` (title, body, urgency, link as a full address) and the
addresses to deliver to. Its capabilities include `majakka.notifier`:

```python
class ChatPlugin(Plugin):
    manifest = PluginManifest(
        ...,
        notifier=NotifierSpec(label="Chat", address=AddressKind.NONE),
        settings=[InputField(name="webhook", label="Webhook URL", type=FieldType.SECRET)],
    )

    async def deliver(self, notification: Notification, to: Sequence[str]) -> None:
        # Raise ValueError or ConnectionError with a message for the user.
        ...
```

`AddressKind` says what `to` holds: `EMAIL` (for a user, the address in their profile), `TEXT` (users enter their
own, labelled `address_label` and explained in `address_help`, such as an ntfy topic) or `NONE` (one place, set in the plugin's settings: `to` is
empty, and users cannot choose it for themselves). Keep the server and credentials as [settings](#the-settings-page).
Send through `ctx.transports`: email with `send_mail()`, which checks the server's certificate (or with
`certificate=` trusts only that one, for a self-signed server), and web hooks with `open_web_api()`. The
[Email (SMTP) plugin](../src/majakka/plugins/smtp/README.md) does this, with a `TEXT` setting of `lines=6` for the
certificate: a box of lines that keeps the line breaks.

A plugin can only publish the events in its manifest: any other raises `ValueError`. Majakka sets the `source` to the
plugin itself, whatever the event says, so no plugin can publish in the name of another one or of Majakka.

Users and rules choose the plugins they want events from. A job counts for the plugins whose actions it ran, and an
event a plugin publishes for that plugin. Users can also take only
the events they caused: put the username of whoever did in `data["by"]`, or leave it out if no one did, and the event
goes to them either way.

## Dashboard panels

A plugin can offer panels for the dashboard. Declare them in the manifest, and
return their content from `panel()`. Without `panels`, the plugin has none.

```python
from majakka.core.plugins import (
    ActionResult,
    Button,
    Buttons,
    Chart,
    PanelContent,
    PanelSpec,
    Series,
)

# in the manifest:
panels = [
    PanelSpec(
        id="usage",
        title="Disk usage",
        description="Shown in the list of panels to add",
        min_width=320,  # pixels: never drawn narrower than this
        width=4,
        height=4,  # size when added: columns out of 12, and rows. Halves and thirds such as 2.5 or 2.3333 work too
        # fit=True: shrink to the content, until a user chooses another size
        # fit="height" or "window": see "Heights that adapt"
        # hide_tools=True (since 7.22): the row with the search of its tables is hidden at first,
        # and comes back when a user selects a row, as the buttons for the selected rows are in it
        refresh_seconds=60,  # optional: reload while the dashboard is open
        actions=["rescan"],  # what its buttons can trigger, from the manifest's actions
        kind="ring",  # its icon among the panels to add: ring, chart, table, glance, form, text, diagram or diff
    )
]


# in the plugin:
async def panel(self, panel_id):
    return PanelContent(
        blocks=[
            Chart(
                kind="line",
                title="Used",
                unit="GB",
                labels=["Mon", "Tue"],
                series=[Series(name="nas", values=[410, 418])],
            ),
            Buttons(items=[Button(action="rescan", label="Scan again")]),
        ]
    )


async def panel_action(self, panel_id, action, params):
    ...
    return ActionResult(message="Scan started.")
```

While the plugin is loaded, every user can add its panels with **Customize** (the pencil) on
the dashboard, and arrange and resize them. If the plugin is disabled its panels
disappear. They return to the same users' dashboards when it is enabled again.

On the page of the plugin, each panel has a button to add it to the dashboard, with its default size and
the defaults of its settings. For a panel that only makes sense on that page, set `dashboard=False`:
it then has no such button, and **Customize** does not offer it. That needs `sidebar=True`.

A panel with `usual=False` is not on its page at first: users add it there when they customize the page. For panels
that some want and most do not, such as the rings Updates by Host and Updates by OS of Windows Update. The order of
`panels` is the order on the page, and a panel goes on the first row that has room for it: put a tall panel before
those that go in a column beside it.

| Block | Shows |
|---|---|
| `Text` | A paragraph, with an optional heading and status icon. With `hint=True` it is smaller and gray. With `code=True` (since plugin API 7.17) it is in a fixed-width font with its lines and spaces kept, such as a file, and scrolls sideways if a line is too long. With a `label` (since plugin API 8.14), that comes before it on the same line, small and gray, such as the name of a field before what was entered |
| `Stats` | Headline numbers side by side, with optional notes, status and links. Since plugin API 7.17, `buttons=[...]` puts buttons to their right, in two rows |
| `Table` | Rows of text, numbers, dates, or `Cell`s with a status icon or link, and a `note` after it that is not part of the link. With `dot=True` only a coloured dot, and the text as its tooltip (`color=` gives it a colour that means more than the status, as in `Chart.colors`; since plugin API 9.13, plain text without a status can have one too), with `muted=True` grey text for a value that is not its own, such as an inherited one, and with `tooltip=` text on hover, or with `icon=True` only the status icon. With `os_logo=host.id`, the logo of the OS of that host is before the text. With `filter`, the text is a filter, see below. A `Button` in a row is about that row |
| `Chart` | `line`, `area` or `bar` graph (bars can be stacked), up to 8 series. Or a `ring`: one series, any number of parts. |
| `Diff` | Two versions of a text side by side in a fixed-width font, as a diff shows them: removed lines in red on the left, added ones in green on the right. Whole, or with `context=3` only the lines around each change. `before_title` and `after_title` are above them. Since plugin API 7.17 |
| `Divider` | A line across the panel between its parts, such as a status and a form, which then need no panels of their own. Since plugin API 7.17 |
| `Group` | A titled box around parts that belong together, as on the pages of Settings: `title`, `hint` (what it is for) and `blocks`, of `Text`, `Stats`, `Buttons`, `Form` and `Divider`. For a panel with settings on more than one subject, each with a form of its own. Since plugin API 8.5 |
| `Diagram` | Boxes (`nodes=[Node(id="a", label="A")]`) joined by arrows (`edges=[Edge(source="a", target="b")]`), laid out left to right. Each column of boxes is as wide as its longest label, up to about 50 characters. With `vertical=True` (since plugin API 9.13), it goes from top to bottom, such as for a long chain. `Node(lines=[NodeLine(label="B")])` (since plugin API 9.14) puts things that belong together in one box, below its label |
| `Buttons` | Buttons that call `panel_action()`, with an optional question first. `icon` shows an icon in place of the label, `last` adds a time to the tooltip; `icon="bug"` (since plugin API 7.17) is for a scan for vulnerabilities, `shield` and `barrier` (since 8.13) are for protection and maintenance, and `delete_settings` and `delete_linked` (since 9.11) are for deleting something with its settings, or with what needs it. With `icon="power"` and `on=True` or `False` it is a green or gray power button. `disabled=True` shows one that cannot be pressed: say why in its label. `status` makes one that is on orange with a "!" if it is a warning, and `note` says more in its tooltip |
| `Filters` | Fields that choose what the panel shows, see below. With `buttons=True`, `BOOL` fields are buttons that are on or off |
| `Form` | Fields with a button. `panel_action()` gets the values in `params`, as text (`"true"` or `"false"` for `BOOL`). `BOOL` fields at the end are next to the button. Since plugin API 7.17: `more=[...]` adds up to three buttons that send the same fields, and `instant=True` sends the form as soon as a field changes, with no button shown, for a choice that is saved at once. Since 7.22, `inline=True` puts the button beside one short field, such as a name and Update, in place of below it. A `Button` with `danger=True` is red, for what deletes or interrupts something, and one with `outline=True` is outlined in the theme colour, the second choice next to a `primary` one |

**Columns:** users can choose the columns of every table, and drag them into another order. You define the defaults: set
`hidden=["Description"]` to the titles of those that most users don't need, and they stay
hidden until a user turns them on. Without `hidden`, all are shown. A column without a title
(for buttons) is always shown, and keeps its place. Keep the titles the same from one load to the next, since the
choices are kept by title, and by the place of the table in the panel. A search also looks in
hidden columns.

Columns of only numbers, percentages (since plugin API 9.14) or dots are centered by themselves, and so are those with icons. Put the titles of
columns with short things, such as a status or a number, in `fixed=["Status"]`: they are only as wide as they need
to be, and the other columns share the rest.

**Heights that adapt:** on the pages of your plugin, a panel with `fit="height"` keeps its width, and is as low as it
can be without a scroll bar. Those next to each other get the same height. One with `fit="window"` takes what is
left of the window: put it last, for a long table that scrolls by itself. Both only apply until a user chooses another
size, but one with `fit="height"` and no table or graph still grows where it would scroll, such as in the next step of a
form. On the dashboard, the panel has its usual `width` and `height`.

**Graphs:** a panel with a `Chart` and no `Table` or `Diagram` never gets a scroll bar. Users cannot make it
smaller than its graphs need, and on a small screen the graphs shrink.

**Long tables:** pass all rows, with `search=True` and `page_size=50`. Core searches and
pages them, and sends only the visible rows to the browser.

**Favorites:** `favorites=True`, with `keys`, puts a star at the start of each row. Users click it to keep that row
at the top, in the order of the sort, whatever the order of `rows`. Core keeps each user's favorites by key, and
sorts them: the plugin does nothing else.

**Tools of a table:** `tools=[Button(action="read", label="Read again", icon="refresh", last=read_at)]` puts buttons
about the whole table next to its search box. One with `last` says when, in the browser's time zone, next to it:
"Refreshed 90 minutes ago, at" and the time, for a button with the icon `refresh`. Read-only users see the time, but not
the button.

**Note of a table:** `note="Kept for 30 days."` shows a short hint after the search box and the tools, up to 200
characters. Since plugin API 7.15.

**Hints and changes in a cell:** `Cell(text="example.com", hint="Refreshed 5m ago")` adds small grey text after
the text. `Cell(text="1.2.0", to="1.3.0", to_href=changelog)` shows what replaces
the text on a second line, after an arrow, such as the version an update installs. Give such a table `lines=2`, so
that every row is two lines tall, also those without a second line. Since plugin API 7.16.

**Advice about a cell:** `Cell(text="web", info="The name comes from the first service.")` puts an info icon, a
circle with an i, right after the text, with that as its tooltip. `Cell(text="web", below="Running services: web, db")` puts
small grey text on a second line, at the bottom of the row, which may run on below the cells to its right: the other
cells of the row keep to the first line. `below_more="Stopped or exited services: db"` adds more of that line, after a
bar, in the theme colour, for what needs attention. `below_marked="1.27"` continues the line right after `below`,
without a bar, in the theme colour, such as the tag after `below="docker.io/library/nginx:"`, and `below_after` goes
on in grey after that (since 7.20). Give the table `lines=2`. With `below_wraps=True` the second line
stays in its own cell instead and shows all of it, wrapped to the cell's width, for a longer text such as a finding:
give that cell a wide column. Since plugin API 7.17.

**Sorted at first:** `Table(sort="+State")` sorts the table by that column, up (`+`) or down (`-`), until a user sorts
it, in place of the order of `rows`. Since plugin API 7.17.

**A refresh button with the tools:** a tool with `icon="refresh"` goes beside the title of the panel, with how long ago it
was last used. With `refresh_in_tools=True` (since plugin API 9.11), it stays after the search box, and says that in its tooltip.

**Filters next to the tools:** `Table(filters=[InputField(name="running", label="Running", type=FieldType.BOOL,
default=True)])` puts buttons that are on or off after the tools of the table, as `Filters(buttons=True)` does above
it. A field of the type `SELECT` is a menu there instead, without a label beside it, so make its choices say what
they show ("All containers (12)"). `panel_view()` gets a button as `"true"` or `"false"` and a menu as its chosen key,
and leaves out the rows they hide. Since plugin API 7.17. With `buttons=True` a `SELECT` field is a row of buttons
instead, of which one is pressed at a time, such as the time of the jobs on the Jobs page (since 7.21). Its label is
the name of the group for screen readers. Since 8.14, a `Form` can have such a field too, with its label above the buttons.
Without a `default`, its first choice is pressed.

**Sizes:** a column of sizes has no unit in its title: "Size", not "Size (MB)". Each cell is a whole number with its
unit, such as `"22 MB"` or `"732 GB"`, and something that has a size is never 0: show at least 1. Keep one unit in a
column, as the table sorts by the number in the text.

**Groups of columns:** `groups={"Version change": ["Major", "Minor", "Patch"]}` shows columns that belong together with
the title of the group centred above them, and a line on each side. Put the columns of a group next to each other: users can still hide and move them. A column is in one group at
most. By Host of apt has two, to keep what is about security apart from how far the versions go.

**Selecting certain rows at once:** `picks=[Pick(name="security", label="Select all security updates", keys=[...],
status=HealthStatus.WARNING)]` adds a button next to those in `select`. It shows and selects only the rows with these
keys, and a second click undoes that. Leave it out while there are no such rows.

**Sorting:** users can sort every table by clicking the title of a column, and Majakka keeps that for each user. Until then, the rows are in
your order. If they are sorted by a column, its title has the arrow from the start. Use numbers and `datetime`s rather than text for what they are, and dots sort from good to bad.

**Selecting rows:** give a `Table` buttons in `select`, and a unique key for each row in
`keys`. `panel_action()` gets the keys of the ticked rows in `params["selected"]`, one per line.

To ask for more at the same time, put `InputField`s in `fields`: they are next to the buttons, and
their values are in `params` too.

**Filters:** implement `panel_view(panel_id, view)` instead of `panel(panel_id)`. `view` has
the values by name, as text, and is empty at first. Return each field with its current value
as `default`. After an action, `ActionResult(view={...})` sets them.

```python
async def panel_view(self, panel_id, view):
    size = view.get("size") if view.get("size") in SIZES else "all"
    field = InputField(name="size", label="Size", type="select", choices=SIZES, default=size)
    return PanelContent(blocks=[Filters(fields=[field]), self._table(size)])
```

**Rings with many parts:** give all of them, the largest first. The ring shows as many as fit in the panel, up to
eight, and adds the rest up in one last part, such as "3 others". Up to four are always shown.

**Colours that mean something:** a ring can give each part a colour of the theme in `colors`, one per label: `red`,
`orange`, `yellow`, `green`, `blue` or `grey`. Use them only where the colour says something, such as how severe it
is: the Security ring of apt has red for Critical, orange for High, yellow for Medium, green for Low and grey for
Unknown. Without them, the parts have the usual colours. A ring of two parts, one of which is wanted and the other
not, always has `green` and `red`, such as Running and Stopped in the rings of Proxmox VE.

**Rings as filters:** with `filter="kind"` and a key for each part in `keys`, a click on a part
puts its key in `view["kind"]`, and a second click clears it. If someone clicks the part with the others, the value
says which ones those are. `chosen_keys(view.get("kind", ""), keys)` understands both: it returns the set of the
chosen keys, or `None` if nothing is chosen.

**Filters for more than one panel:** list the names in `PanelSpec.shares`. If one changes, in a
ring or in `Filters`, every panel of the plugin on that page that shares the name gets it too,
as long as it has the same settings. A shared ring only reacts to clicks if there is such a panel.

**Rows as filters:** with `Cell(text=host.name, filter="host", value=host.id, chosen=host.id == now)`, a click on the
text, or anywhere else in its row except on another button or link, puts the value in `view["host"]`. A click elsewhere in
the row only does that if the row has no other filter. The row of the chosen one stands out. With a `status`, the text
is in its colour, such as orange for `HealthStatus.WARNING`, and with `muted=True` it is grey and not underlined (since
plugin API 7.17), for a row that is the filter more than its text is. If the address of the page has that name
after its `?`, it changes too.

**Times:** a `datetime` in a table cell is shown in the time zone of the browser. In text that a plugin writes, such as
a `Text`, a note or a tooltip, write a time with `utc_text(at)` (since plugin API 7.19): "2026-12-23 17:14:01 UTC". The
browser shows every time in that form in its own time zone and the format that the user chose. Never write a time in Majakka's time zone or the server's.

**Numbers:** give a number as an `int` or `float`, not as text: the `value` of a `Stat`, the points of a `Chart`, and the
value of a widget are then written in the format that the user chose. In a table cell only the decimal mark follows it,
because the number may be a port or an id. Numbers in text that a plugin writes stay as they are.

**A symbol in a cell:** `Cell(text="debian-13.iso", symbol="disc", status=HealthStatus.OK)` shows only that symbol, in
the colour of the status, or grey without one, with the text as its tooltip. The symbols: `console` and `disc`, and
since plugin API 7.19 `spinner`: a turning blue circle for something that is being done now, such as in the state
column of a host that an action is working on (`Cell(text="Installing updates", symbol="spinner")`); since 7.22
`list`, for something about layout that is not urgent; and since 9.14 `info`, which with an `href` is the button for
details that the Hosts page has too. With an
`href`, the symbol is the link, in the colour of links if it has no status.

**A symbol before the text:** `Cell(text="Public", mark="globe")` (since plugin API 8.13) shows the symbol in the theme
colour and then the text. Use it for something to notice that is neither good nor bad, and a `status` for what is. The
symbols are the same, and `globe` is new.

**A link that opens a window:** with `window=True`, a link to another site opens in a window of its own, and not in a
tab, such as `Cell(text="Open the console", symbol="console", href="https://...", window=True)`. If the browser blocks
that, it opens in a tab.

**A meter in a cell:** `Cell(text="45 of 50", meter=0.9, status=HealthStatus.CRITICAL)` shows a bar that is that
full before the text, in the colour of the status.

**Links to other sites:** any `href` that starts with `https://` or `http://` opens in a new tab, and gets the external link icon
after its text by itself. Do not add one.

**Links in a cell:** `Links(links=[Link(text="CVE-2026-1", href="https://...", pill="9.8", status=...)], sort=9.8)` is a cell
with any number of links, each with a pill before it if you want. The first three are shown, and the others after a click.
`sort` is the number that the column is sorted by. Since plugin API 7.18, a `Link` without `href` is plain text, such
as a port; `shown=1` shows that many and then "N more", in place of as many as fit on two lines; and `tooltip` is shown
on hover, such as all of them. Since 7.20, `fit=True` shows them all on one line while the table fits in its panel; if
it would be wider, as many as fit on that line (at least `shown`, or one) and "N more", for the longest lists first.
Since 8.13, `Link(text="shop.example.com", open="https://shop.example.com")` has a button after its text that opens that
in a new tab.

**Forms that follow a choice:** in a `Form`, fields can use `when` as in an OS type: they are only there, and only sent,
for that choice of an earlier `SELECT` field. `placeholders={"type": {"A": "192.0.2.10", "TXT": "Any text"}}` changes the
example in a text field with the choice. `narrow=True` makes a `SELECT` field only as wide as its choices.

**Uploads** (since plugin API 8.12): a `Form` can have one field of the type `FILES`, for one or more files that users choose
or drag and drop. If they chose any, core calls `panel_upload()` in place of `panel_action()`, with up to 210 MB and five
minutes:

```python
Form(
    fields=[InputField(name="files", label="Files", type=FieldType.FILES)],
    button=Button(action="upload", label="Upload", primary=True),
)


async def panel_upload(self, panel_id, action, params, files):
    for f in files:  # UploadedFile: f.name and f.data, which come from the browser: check them
        ...
    return ActionResult(message=f"Uploaded {len(files)} files.")
```

Majakka keeps no uploaded files: pass them on, such as with `stdin` to a command on a host. The
[nginx plugin](../src/majakka/plugins/nginx/README.md) does this. For larger files, see [Direct uploads](#direct-uploads).

**A title that says what is shown:** `PanelContent(title=f"Zones on {host.name}")` replaces `PanelSpec.title`, unless
the user gave the panel a title of their own. `PanelContent(subtitle=...)` puts small grey text after the title, such
as the path of the file that the panel shows. Since plugin API 7.17.

**Settings, and panels that can be added more than once:** `settings` are fields that users fill
in when they customize their dashboard, next to a title of their own. `panel_view()` gets them in
`view`, as text. With `multiple=True` a panel can be added again with other settings, such as a
status panel for one group of servers. On the page of the plugin, the defaults apply.

```python
PanelSpec(
    id="status",
    title="Status",
    settings=[InputField(name="tags", label="Only hosts with one of these tags")],
    multiple=True,
    shares=["kind"],
)
```

On the dashboard, Majakka shows the long name of the plugin below the title of each of its panels.
On the page of the plugin it does not. So a title does not need to name the plugin.

**More pages:** declare a `PageSpec` in `PluginManifest.pages`, and name it in `PanelSpec.page` of the
panels that are on it. The page is at `/plugins/<plugin id>/pages/<page id>`, and is not in the
sidebar. Link to it, or go there after a button with `ActionResult(href=...)`. `panel_view()` gets what
follows `?` in the address in `view`, so a page can be about something, such as `?id=42`.

```python
pages = [PageSpec(id="install", title="Install packages")]
panels = [..., PanelSpec(id="found", title="Found", page="install")]
```

With `PageSpec(id="zone", title="Zone", about="zone")`, the page at `?zone=example.lan` has the title "Zone example.lan".
All pages about one of many things have such a title: what it is, and then its name in the colour of the theme.
So let `title` say what the page is about, and `about` which one. Do not put the name in `title` or in a panel.

**While something is going on:** with `PanelContent(reload_seconds=2)` the panel loads again after 2
seconds, also if someone is using it. Leave it out of the contents once the work is done.

**Since plugin API 8.8:** `Button(icon=..., with_label=True)` shows its label after the icon, `Buttons(hint=...)` has a
small text after the buttons, `Form(stacked=True)` puts each field below the one before, and
`PanelContent(title_hint=...)` is a small text beside the title, such as a version.

**Since plugin API 9.3:** `Button(reboot=host.id)` opens the drawer to [reboot a host](#rebooting-a-host).

**Since plugin API 9.2:** `Button(icon="github")` shows the GitHub logo.

**Since plugin API 8.9:** `Group(collapsible=True)` is closed until the user clicks its title, or open at first with
`open=True`. Use it for settings that are seldom needed.

**Schedules** (since plugin API 8.10): `InputField(cron=True)` in a form is for a schedule in crontab format. When the user
leaves the field, it is shown in words below it. Every field for such a schedule should have it.

**Asking first, with what changes** (since plugin API 8.10): `Button.confirm` is a fixed question. If the question depends
on what is there now, leave it out, and return `ActionResult(message=..., ask=Question(...))` from `panel_action()` without
doing anything. `Question(text=..., changes=[Change(name=..., before=..., after=...)], options=[...])` shows a table of what
changes, with an arrow to the new version, and checkboxes (`FieldType.BOOL`). If the user goes on, `panel_action()` is called
again with the same `params`, the checkboxes as `"true"` or `"false"`, and `confirmed` as `"true"`. It has 30 seconds each time. With `choices=[Choice(value=..., label=..., hint=...)]` (since plugin API
9.14), the user has to choose one of them to go on, and `params["chosen"]` is its value. A long list has a search box. Check
the value, as a browser can send anything.

**After a job:** when the actions of a plugin that ran in a job have ended, all of its panels on open pages load again.

Panels return data, never HTML. Majakka draws it, so it follows the user's
theme and text from a host cannot inject anything. A new block type is a core
change: see `core/plugins/panels.py`.

- `panel()` runs every time someone's dashboard loads the panel, with a 10
  second limit. Return data you already have instead of contacting hosts.
- Only operators and administrators see buttons and can trigger actions. Each press goes in
  the activity log, with the names of its `params` but not their values.
- `PanelSpec(admin_only=True)` keeps the buttons and forms of a panel for administrators. Use it for a
  panel that changes the plugin for all users, such as a setup that calls `ctx.save_settings()`.
- `params` comes from the browser, so check it before use.
- `panel_action()` has a 30 second limit. Start longer work in the background.
- If a panel fails, only that panel shows an error.

## Drawers

A drawer slides in from the right edge, over the page, to add or edit one thing, such as a zone. Use panels for tables and
graphs, and a drawer for what users fill in. Only operators and administrators can open one. Since plugin API 9.1; it
needs `sidebar=True`. It opens at once, with a spinner until `drawer_view()` returns, so that may read from a host.

```python
# in the manifest:
drawers = [
    DrawerSpec(id="add_zone", title="Add a zone", actions=["add_zone"], button="Add Zone"),
    DrawerSpec(id="zone", title="Zone", columns=2, actions=["edit_zone", "remove_zone"]),
]


# in the plugin:
async def drawer_view(self, drawer_id, view):
    zone = self._zone(view)  # raise ValueError with a message for the user if it is not there
    return DrawerContent(
        name=zone.name,
        columns=[
            [
                DrawerGroup(
                    title="Zone",
                    parts=[
                        Text(label="Server", text=zone.server),
                        Fields(fields=[InputField(name="ttl", label="TTL", default=zone.ttl)]),
                    ],
                )
            ],
            [DrawerGroup(title="Servers", parts=[SERVERS])],  # Rows, see below
        ],
        save=Button(action="edit_zone", label="Save", params=view),
        delete=Button(action="remove_zone", label="Delete zone", params=view, confirm="Delete it?"),
    )


async def drawer_action(self, drawer_id, action, params):
    if not params["ttl"].isdecimal():
        return ActionResult(ok=False, message="", errors={"ttl": "Give a number of seconds."})
    servers = rows_of(params, SERVERS)
    ...
    return ActionResult(message="Saved the zone.")
```

To open one:

- `DrawerSpec.button` puts a button in the title bar of the main page, or of `page`: with `icon="add"` on the right, left
  of the pencil that customizes the page, in the theme colour with its text, and with another icon beside the name of what the page is about. `drawer_view()` gets what
  follows "?" in the address of the page, and the values that its panels share.
- `Button(drawer="zone", label="Edit example.lan", icon="pencil", params={...})` in a panel, usually in the row of a table.
- `drawer_href("dns", "zone", {...})` for `Cell.href`. Users who cannot open it see plain text.

| Part of a group | Shows |
|---|---|
| `Text` | As in a panel. With a `label`, it is one line of facts |
| `Fields` | `InputField`s, as in a form, and also `SECRET_TEXT`, see [below](#secrets-in-a-drawer) |
| `Rows` | Rows of one or more text fields that users add, change and remove, such as ports. A column can be a `SECRET`: give `None` as its values. `rows_of(params, rows)` reads what they sent. A value of `None` is not shown, such as a password, and comes back as `None` if it stays as it is |
| `Switch` | Chooses which `Fields` and `Rows` are shown: those with this `shown_for`, such as those of one service. The others are still sent. A group with nothing to show for the choice is hidden. All groups with a `shown_for` are drawn in one frame with the switch, whichever column they are in, and those with rows of several fields get its full width |

**Save** is at the bottom left and sends all fields. `more=[...]` adds up to two buttons that send them too, and `delete`
is at the right end and sends only its own `params`. If the result is `ok=False`, the drawer stays open, with `message`
at the bottom and `errors` at the fields: by the name of the field or of the `Rows`, or `"ports.0"` for the first row that
was sent. Otherwise it closes and the panels of the plugin load again, or the page at `href` opens. That can also be
another drawer. `ask` and `job_id` work as for `panel_action()`.

A `FILES` field works as in a form. If the user chose files, `drawer_upload(drawer_id, action, params, files)` is called in place
of `drawer_action()`, and again with the same files after a question. For files of more than 210 MB, see
[Direct uploads](#direct-uploads).

#### Secrets in a drawer

A drawer can ask for a `SECRET` (one line) and, since plugin API 9.17, for a `SECRET_TEXT`, such as an SSH private key to pass on to
another system. A `Form` in a panel can only have a `SECRET`.

```python
Fields(fields=[InputField(name="private_key", label="Private key", type=FieldType.SECRET_TEXT)])
```

- The field is empty each time the drawer opens. Show in a `Text` or the `help` whether there is a key already, and read an empty
  value as "keep it".
- `params["private_key"]` has the text as it was entered, with its line breaks as `\n`, also the last one. Majakka does not trim,
  check or store it, and the browser does not enforce `max_length`, as it would cut off a key without a word. Check it yourself.
- Core logs the names of the fields, never their values, and does not send them back. That is then up to the plugin: never put the value
  in an `ActionResult`, a toast, a log, `ctx.cache` or `ctx.store`. Keep it out of exceptions too, as core logs and shows those.
- Never give it to `ctx.start_job()`: the inputs of jobs are in the database and the logs. Use it in `drawer_action()`, or save it
  with `ctx.save_setting_secret()` and read it in the job with `ctx.secret()`. That leaves out the line break at the end, which
  some tools want after a key.

Check in `drawer_action()` that what the user saw is still so, if a change made elsewhere meanwhile would be lost.

### Rebooting a host

Core has one drawer to reboot a host, for its own pages and those of plugins (since plugin API 9.3). It shows the
[linked items](#linked-items) that stop along with the host, whichever plugins know of them, and the jobs that still work on it.
Do not make your own. A plugin can open it for the hosts that it uses, and (since plugin API 9.6) for those that one of its linked items is, see `ctx.linked_host`. It needs no `DrawerSpec` or action for it:

```python
Button(reboot=host.id, label=f"Reboot {host.name}", icon="restart")  # in a panel
Cell(text="Restart needed", href=reboot_href("apt", host.id))  # or a link
```

Core signs in to the host and reboots it in a job, `host.reboot`, unless its maintenance window is closed. Only operators and
administrators see the button. In a table, others see its `note` as a dot, and the link as plain text. For any other host, the
drawer does not open. An action that restarts a host as part of its own work, such as after updates, still does that itself,
with `restarts_with` and `ctx.may_reboot()`.

## Direct uploads

Since plugin API 9.18. Files that are too large for Majakka can go from the browser straight to a server that the plugin
works with. Majakka only passes on a ticket: none of the file goes through it, so its limits do not count. Users see the
usual control for files, with progress and a button to cancel, and a question if they leave the page meanwhile.

```python
# in the manifest:
settings = [
    InputField(name="server", label="Address for Majakka", required=True),
    InputField(name="browser", label="Address for browsers", browser_address=True),
    InputField(name="token", label="API token", type=FieldType.SECRET),
]


# in the plugin, in a Form of a panel or the Fields of a drawer:
InputField(name="files", label="Files", type=FieldType.FILES, direct=True)


async def upload_ticket(self, upload):  # DirectUpload, for each file
    if not upload.name.endswith(".tgz"):  # place, action, params, name and size: check them
        raise ValueError("Choose a .tgz file.")
    made = await self.ask_server("POST", "/tickets", {"name": upload.name, "size": upload.size})
    self.sent[upload.id] = made["id"]
    return UploadTicket(
        address=f"{self.ctx.settings()['browser']}/upload/{made['id']}",
        ticket=f"Bearer {made['ticket']}",
    )


async def upload_done(self, upload):
    found = await self.ask_server("GET", f"/files/{self.sent.pop(upload.id)}")
    if not found["complete"]:
        return ActionResult(ok=False, message=f"{upload.name} did not arrive.")
    return ActionResult(message=f"Uploaded {upload.name}.")


async def upload_failed(self, upload, problem):  # UploadProblem
    await self.ask_server("DELETE", f"/files/{self.sent.pop(upload.id)}")
```

A complete plugin, with a small server to try it with, is in
[examples/direct-upload](../examples/direct-upload/README.md).

**The address for browsers.** Majakka often reaches a server by a name that browsers cannot open, so that is a setting of its
own: one text field with `browser_address=True`. It takes an origin only, such as `https://files.example.lan:8443`, without
a path and not as an IPv6 address. While the plugin is enabled, pages of Majakka may connect to exactly that origin, for users who can use the
plugin. Only an administrator can set it, on the settings page or in the API: it has no default, and `ctx.save_settings()` refuses to change it.

**The ticket.** `upload_ticket()` is called after core checked that the user may use the panel or drawer, which has the button
that was pressed. Use a ticket that is for this one file, by its name and size, for one use, and that expires soon if
the upload does not begin. `ticket` is the whole value of the `Authorization` header. The user can read it, so never use the API token of
the plugin: core refuses a ticket with the value of a secret setting in it. It also refuses an address with another origin than
the one in the settings. The ticket is never logged. Raise `ValueError` with a message for the user to refuse a file.

**Afterwards**, `upload_done()` or `upload_failed()` is called with the same `DirectUpload`. Done only means that the browser says so: ask the server whether the
file is there and complete. Its result is as for `panel_action()` or `drawer_action()`, but it cannot `ask` anything. If the
user chose several files, they are sent one after the other, each with a ticket of its own, until one fails. Neither is called if the browser
crashes, the user's session ends or Majakka restarts during the upload, so the server has to clean up by itself too.

**What the server has to do:**

- Take a `PUT` with the file as the body, `Content-Type: application/octet-stream`, a `Content-Length` and the ticket in `Authorization`. There are no
  cookies. Any status from 200 to 299 means that it has the file.
- Allow pages of Majakka to do that (CORS). Browsers first send `OPTIONS` without the ticket. Answer it with `Access-Control-Allow-Origin`
  (the origin at which users open Majakka), `Access-Control-Allow-Methods: PUT` and
  `Access-Control-Allow-Headers: Authorization, Content-Type`.
- Send `Access-Control-Allow-Origin` with errors too. Majakka then tells the user what the status means, such as 413 or 507.
  Without it, browsers say nothing about why it failed.
- Have a certificate that browsers trust. If users open Majakka over HTTPS, browsers send nothing to an `http` address.
- Do not redirect to another origin: the browser blocks that. A proxy in front of it has to allow bodies that large.

Majakka tells users in plain words what went wrong, and gives the plugin the reason as `UploadProblem`: `CANCELLED`, `REFUSED`,
`UNREACHABLE`, `CERTIFICATE`, `OUTDATED` (the address changed after the page was opened) or `UNREADABLE` (the file changed on the
user's computer). Browsers do not tell a page why a connection failed. If yours cannot reach the server at all,
Majakka looks at the certificate itself, so `CERTIFICATE` is its best guess.

## Consoles

A plugin can show the screen or the terminal of something on a host, in a window of its own (since plugin API 9.14). The
plugin connects with its own login, and core does the rest: the page, the WebSocket to the browser, and the check of who may
use it. Only operators and administrators can. Name the action that it is in the activity log in the manifest, with
`console_action="console"`, and give a panel a button:

```python
Button(
    console=True, label="Open the console", icon="console", params={"host": host.id, "vm": "101"}
)
```

`params` needs the id of the host as `host`. `open_console()` gets them, and gives a `Console`:

```python
class Shell(Console):
    kind = "terminal"  # or "screen", for VNC

    async def send(self, data: bytes) -> None: ...  # what the user typed
    async def resize(self, columns: int, rows: int) -> None: ...  # only for a terminal
    async def output(self) -> AsyncIterator[bytes]: ...  # until it ends


@asynccontextmanager
async def open_console(self, view: dict[str, str]) -> AsyncIterator[Console]:
    async with self._connect(view) as shell:  # raise ValueError if there is no such thing
        yield shell
```

`name` is what it is of, for the title and the activity log. If VNC asks for a password, give it as `password`: the browser
gets it, so use one that is only for this connection. If the system shares its clipboard over VNC, set `clipboard = True`
(since plugin API 9.16): users can then copy and paste both ways, and otherwise only have a text typed. Everyone who may use the plugin gets the console with the rights of the
plugin's login. Say so in the README.

If the web interface of the host has consoles of its own, it can show one to the user's own account there (since plugin API
9.15). The button stays the same:

```python
async def native_console(self, view: dict[str, str]) -> NativeConsole | None:
    if not self._in_web_interface(view):
        return None  # open_console() does it
    return NativeConsole(
        name="web (101)", url="https://web.example.lan/console", sign_in_lasts=3600
    )


async def console_sign_in(self, view: dict[str, str]) -> str:
    return await self._begin_sign_in(view)  # such as the address of an identity provider
```

Core sends the window to `console_sign_in()` first, if the user did not do that in the last `sign_in_lasts` seconds, and then
asks them to go on to the console. Without `sign_in_lasts`, it goes there at once. Majakka cannot see whether the sign-in
worked, or what is done in the console: only that it was opened is in the activity log. For such a console, core never calls
`open_console()`.

## Widgets

A widget is a number in the title bar of a page, to the left of its buttons: a short title, and an integer below it,
as in a glance. Users choose which widgets a page has when they customize it, from those of every plugin, and drag
them to change their order. Since plugin API 7.19.

```python
from majakka.core.plugins import WidgetSpec, WidgetValue

manifest = PluginManifest(
    ...,
    widgets=[
        WidgetSpec(
            id="outdated",
            title="Outdated",
            description="Hosts with updates to install.",
            usual=True,
        ),
    ],
)


class MyPlugin(Plugin):
    async def widget_value(self, widget_id: str) -> WidgetValue:
        if widget_id == "outdated":
            return WidgetValue(value=len(self._outdated), href="/plugins/my_plugin")  # the id
        raise ValueError(widget_id)
```

- **The title is short:** one or two words, up to 24 characters, such as "Hosts" or "Failed jobs". It is shown small,
  above the number. Say more in `description`, which users see when they choose widgets.
- **The value is an integer**, a count of something: not text, a percentage or a time. Use a panel for those.
- **`href`** is where a click on the title goes, such as the page with the things counted.
- **Return quickly:** `widget_value()` is called when a page with the widget loads, and again every
  `refresh_seconds` (30 by default). Count what the plugin already has; never contact hosts there. After 5 seconds
  the widget shows "?".
- **`usual=True`:** the widget is on the main page of the plugin at first, before Majakka's Active, Failed and Done
  jobs, which count the jobs of the plugin. The dashboard has Majakka's own at first:
  Hosts, Active jobs, Done jobs, Failed jobs and Plugins.
- **`unit`** (since 8.1): what the number is in or of, up to 12 characters, such as "GB" or "/ 7d". It is shown small and
  grey right after the number.
- **`total`** (since 7.22): of how many, shown as "2 of 3", such as the containers that run.

**A widget about one of the plugin's pages** (since plugin API 7.22): with `page`, the id of one of its `PageSpec`s,
the widget is only on that page, and `usual=True` puts it there at first. Implement `widget_view()`, which gets what
follows "?" in the address of the page, such as which project it is about. It comes from the browser: check it.

```python
WidgetSpec(id="running", title="Running", page="project", usual=True)


async def widget_view(self, widget_id: str, view: dict[str, str]) -> WidgetValue:
    project = self._find(view.get("host", ""), view.get("path", ""))
    if project is None:
        raise LookupError("There is no such project.")
    return WidgetValue(value=project.running, total=project.containers)
```

**A link on the pages of hosts** (since plugin API 8.9): with `host_link=True`, the widget is a link in place of a number,
in the title bar of the page that the plugin has for each host. It looks like the Link widget that users can add.
`usual=True` puts it there at first, also for users who changed that page before; they can remove it. Implement
`host_link()`, which returns quickly from what the plugin has. The icon is a name such as `sh-restic`, `si-github` or
`mdi-book`, which the browser of the user loads from a public CDN. The link opens in a new tab.

```python
WidgetSpec(id="docs", title="Restic docs", usual=True, host_link=True)


async def host_link(self, widget_id: str, host_id: str) -> WidgetLink:
    version = self._version(host_id)
    return WidgetLink(
        text=f"Docs for {version}", href=f"https://example.com/{version}/", icon="mdi-book"
    )
```

## Toasts

A toast is a short message in the corner of the page. The plugin decides how
long it stays:

- **Transient** (the default) fades after a few seconds. Use it for news nobody
  has to act on.
- **Persistent** (`persistent=True`) stays on every page until the user
  dismisses it. Use it for something they should not miss.

Both stay in the notifications, behind the bell in the title bar, until the user dismisses them.
Transient ones with the level `SUCCESS` are gone from there after the user signs out, or the session ends. The bell has a dot for the levels
`WARNING` and `ERROR` only.

```python
from majakka.core.models import ToastLevel

# Anywhere in the plugin, also in background work. Shown at once to every
# signed-in user who can see the plugin.
self.ctx.toast("Scan finished.", level=ToastLevel.SUCCESS)
self.ctx.toast("nas01 is almost full.", level=ToastLevel.WARNING, persistent=True)

# As the result of a panel button. Only shown to the user who pressed it.
return ActionResult(message="Scan started.", persistent=False)
```

The bell in the title bar lists what changed something or needs the user. Return `ActionResult(message="")` if a button only
opens something: that shows no toast. `changed=False` shows the toast, but keeps it out of that list, such as for "Nothing was
changed." The same goes for actions with `reads_only=True`. Persistent toasts are always in it.

Levels are `INFO`, `SUCCESS`, `WARNING` and `ERROR`. Never put secrets in a
toast: read-only users see them too. Toasts are kept in memory, the latest 20
per plugin, and are gone after a restart.

## API routes of your own

Return a FastAPI router from `router()`, for scripts and other systems. It is at `/api/plugins/<id>` while the plugin is loaded:

```python
def router(self) -> APIRouter:
    r = APIRouter()

    @r.get("/zones")  # GET /api/plugins/my_plugin/zones
    async def zones() -> list[str]:
        return self._zones

    return r
```

Core checks who asks: `GET` needs the role read-only, and everything else operator. For what only an administrator may do,
use a panel with `admin_only=True`. The web UI does not need routes: panels and drawers have their own.

## Testing

A plugin is a normal class, so test it without Majakka running. Everything in `PluginContext` that is not given does nothing,
or raises if there is no harmless answer:

```python
from unittest.mock import AsyncMock, MagicMock

from majakka.core.plugins import PluginContext

from majakka_example import ExamplePlugin


async def test_greet():  # with pytest-asyncio, and asyncio_mode = "auto"
    ctx = PluginContext(
        "example",
        {},
        secrets=MagicMock(),
        events=AsyncMock(),
        transports=MagicMock(),
        logger=MagicMock(),
    )
    result = await ExamplePlugin(ctx).run_action("greet", None, {"who": "you"})
    assert result.ok
```

Pass what the test needs, such as `hosts=lambda: [host]`, `settings=lambda: {"ping": True}` or `start_job=AsyncMock()`. For a
transport, give a class with an `async def run()` that returns what the real command printed. `majakka plugin-manifest <folder>`
checks the manifest and the imports, and `majakka plugins` lists the plugins that a running installation finds, with their errors.

## Rules

- Import only from `majakka.core.plugins` and `majakka.core.models`. An import from anywhere else in Majakka can break with any release.
- Reach hosts and servers only through `ctx.transports`, which checks host keys and certificates. Never open connections or run programs yourself.
- Read secrets only with `ctx.secrets` and `ctx.secret()`, never from files, and call `.reveal()` where you use the value.
- What users can set goes in [settings](#the-settings-page), not in files or environment variables.
- Never log secret values, and never put them in a `PatchResult` or an `Event`.
- Validate anything that goes into a shell command (see `SAFE_PACKAGE` in the
  apt plugin). Quote everything else with `shlex.quote`.
- Use the platform's own tools or API. Don't copy packages around yourself.
- If a plugin fails, it should raise or return a failed result. It must
  never crash the process.

## Installing

- **Bundled:** `src/majakka/plugins/<id>/`, plus an entry point in the root `pyproject.toml`
  and a label for pull requests in `.github/labeler.yml`.
- **Pip package:** declare `[project.entry-points."majakka.plugins"]` in your own package.
- **Drop-in:** put the package directory in the `/plugins` volume.
- **Import:** an administrator uploads it on the **Plugins** page, or links to it on GitHub. See [Importing](#importing).

Enable and disable plugins on the **Plugins** page. It takes effect at once: core calls
`teardown()`, ends event subscriptions and removes the plugin's pages and API routes.
Enabling makes a new instance and calls `setup()`. A newly installed plugin needs a restart, except for an imported one.

## Importing

The import button on the **Plugins** page takes a `.tgz` or `.tar.gz` file of up to 10 MB, or a link to a public repository on
GitHub, or to a branch, tag, commit, release or folder in it. Majakka first checks the plugin without running any of its code, and
shows the administrator what it offers. Only when that is confirmed, it writes the files to `plugins/` in its data directory, runs
the code and loads the plugin.

For that, the package has a `manifest.json` next to its `__init__.py`: a copy of the manifest that can be read without running the
plugin. Do not write it by hand. Make it again whenever the manifest changes, and commit it:

```sh
majakka plugin-manifest my_plugin          # writes my_plugin/manifest.json, and checks the plugin
majakka plugin-manifest --check my_plugin  # for CI: fails if the file is not up to date
tar czf my-plugin.tgz my_plugin
```

An archive or repository can have other files too, but only one plugin: the only folder with both an `__init__.py` and a
`manifest.json`. To import one of several in a repository, link to its folder. Majakka lists everything that is wrong:

- `api_version` has the same major number as the `PLUGIN_API_VERSION` of Majakka, and a minor number that is not higher.
  Set it in the manifest: without it, the file says the version of the Majakka that wrote it.
- `manifest.json` is a valid manifest, and says the same as the plugin itself. Majakka compares them when the plugin first loads.
- `__init__.py` defines `PLUGIN`, and its class has the methods that the manifest needs, such as `run_action()` for actions in workflows.
- It imports only from `majakka.core.plugins`, `majakka.core.models`, its own package (with relative imports, such as
  `from .api import Client`), the standard library and the packages that come with Majakka. It cannot bring packages of its own.
- It does not import modules that make connections or run programs, such as `socket`, `subprocess` or `httpx`: use `ctx.transports`.
- There is no compiled code in it, and there are no links.
- Its id, short name and OS types are not taken, and the plugins that it `requires` are enabled.

The checks find mistakes. They do not make a plugin safe: once it is confirmed, its code runs inside Majakka with the same access.

Importing another version of an imported plugin replaces it, and keeps its settings and data. If the new one does not load, the
one from before is put back. Removing an imported plugin deletes its files, settings, secrets, cache and store.

### Publishing an update

Raise the `version` in the manifest, make `manifest.json` again, and push both. Majakka looks once a day, and when an administrator
presses the button on the **Plugins** page, at where a plugin from GitHub came from:

| Imported from | Gets |
|---|---|
| The repository | The last commit of the default branch |
| A branch | The last commit of that branch |
| A release or tag | The latest release of the repository, but no pre-releases. Nothing if it has no releases |
| A commit, or a file | Nothing: import the new version |

It is an update only if its version is higher, so commits without a new version are not offered. If a version has more in it than numbers and
dots, any other version counts as higher. An administrator sees the same review as for an import before the update is installed.

## Host prerequisites (SSH-based providers)

Let Majakka [create its account](secrets.md#service-accounts) on the host, or create one
yourself with key-based auth and a sudo rule:

```
# /etc/sudoers.d/majakka
majakka ALL=(root) ALL
```

Majakka then needs the account's password for sudo, so save it for the host too. If
Majakka only has the SSH key, sudo must not ask for a password. The key alone then gives
root access:

```
majakka ALL=(root) NOPASSWD: ALL
```

A rule that lists single commands, such as `/usr/bin/apt-get`, does not work: Majakka runs
`sudo sh -c '<command>'`. Allowing only `sh` is no safer, because a shell can run anything.
Check the file with `visudo -cf <file>`, then use the refresh button of the host on the Hosts page.

See [examples/plugin-template](../examples/plugin-template) for a full working example.
