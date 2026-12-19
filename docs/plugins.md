# Writing plugins

A plugin is a subclass of `majakka.core.plugins.Plugin`. It has a `manifest`
and implements one or more **capability** protocols. Core finds out what a
plugin can do with structural `isinstance` checks, so there is nothing to
register beyond the plugin itself.

```python
from majakka.core.models import Target, PendingUpdate, PatchOptions, PatchResult
from majakka.core.plugins import Plugin, PluginManifest, PluginTier


class MyPlugin(Plugin):
    manifest = PluginManifest(
        id="my_plugin",  # lowercase, [a-z0-9_]
        name="My plugin",
        version="0.1.0",
        tier=PluginTier.MODULAR,  # or CORE for plugins that ship as core features
        api_version="3.0",  # PLUGIN_API_VERSION this was written for
        requires=[],  # other plugin ids that must load first
        uses_targets=True,  # only if it works with targets
        suggested_tag="my-tag",  # optional, see "Using targets"
    )

    async def setup(self) -> None: ...  # optional
    async def teardown(self) -> None: ...  # optional
    def router(self): ...  # optional FastAPI APIRouter

    # Dashboard panels: only if the manifest declares some
    async def panel(self, panel_id: str) -> PanelContent: ...
    async def panel_action(self, panel_id, action, params) -> ActionResult: ...

    # PatchProvider capability
    async def supports(self, target: Target) -> bool: ...
    async def check(self, target: Target) -> list[PendingUpdate]: ...
    async def apply(self, target: Target, options: PatchOptions) -> PatchResult: ...


PLUGIN = MyPlugin  # needed for drop-in loading
```

## What a plugin gets: `self.ctx`

| Attribute | Use |
|---|---|
| `ctx.config` | This plugin's block from `plugins.config.<id>` in `majakka.yaml` |
| `ctx.secrets` | `get(name)` returns `SecretValue` (call `.reveal()` only at the point of use). For a target's secret: `get(target.secret_refs["password"])` |
| `ctx.transports` | `await ctx.transports.open(target)` returns a `Transport`. Use it as `async with`, then `await t.run(cmd, sudo=True)`. On Windows targets, `cmd` is PowerShell and `sudo` has no effect |
| `ctx.targets()` | The targets this plugin is to use now, see [Using targets](#using-targets) |
| `ctx.events` | `subscribe(prefix, handler)`, `await publish(Event(...))` |
| `ctx.toast` | `toast(message, level=ToastLevel.INFO, persistent=False)` shows a short message in the web UI, see [Toasts](#toasts) |
| `ctx.logger` | structlog logger bound to the plugin id |

## Using targets

A plugin that works with targets sets `uses_targets=True` in its manifest. Patch
providers and health checkers must, or they do not load. Other plugins, such as
notifiers, leave it out and are not offered on targets.

The user decides which targets a plugin gets. Either is enough:

- It is ticked under **Used by** on the target.
- The target has one of the plugin's tags, set under **Plugins → Settings**. Until
  the user changes them, `suggested_tag` is the only one. Leave it out to suggest none.

Call `self.ctx.targets()` when you need them, not in `setup()`: the list is still
empty then, and changes later. Core only passes a patch provider targets it is to
use, and then asks `supports()` whether it can.

## Target kinds

Every target has a kind: `linux`, `windows`, or one from a plugin. A kind lists the
settings a target needs. Majakka draws the form, checks the input (also from the
API) and stores the secrets encrypted.

```python
from majakka.core.plugins import FieldType, KindField, TargetKindSpec

# in the manifest:
target_kinds = [
    TargetKindSpec(
        id="nas",
        label="NAS",
        description="Uses the HTTPS API.",
        transport="https",
        fields=[
            KindField(
                name="auth",
                label="Sign in with",
                type=FieldType.SELECT,
                choices={"token": "API token", "password": "Password"},
                default="token",
            ),
            KindField(
                name="token",
                label="API token",
                type=FieldType.SECRET,
                required=True,
                when={"auth": "token"},  # only asked for with this choice
            ),
            KindField(name="username", label="Username", required=True, when={"auth": "password"}),
            KindField(
                name="password",
                label="Password",
                type=FieldType.SECRET,
                required=True,
                when={"auth": "password"},
            ),
            KindField(
                name="port", label="Port", type=FieldType.NUMBER, default=443, min=1, max=65535
            ),
        ],
    )
]

# in the plugin:
if target.kind == "nas":
    port = target.settings["port"]
    token = self.ctx.secrets.get(target.secret_refs["token"]).reveal()
```

- Field types: `TEXT`, `NUMBER`, `BOOL`, `SELECT`, and the secrets `SECRET`,
  `SECRET_TEXT` (more than one line) and `SSH_KEY` (a private key, checked on entry).
- Fields named `username`, `port` and `auth`, and the first secret, also fill
  `target.connection`. A kind with `transport="ssh"` and the same field names as
  Linux (`ssh_key` and `password`) therefore works with `ctx.transports`.
- A plugin does not load if one of its kinds already exists, so use a specific id.
- A new field type is a core change: see `core/plugins/kinds.py`.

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
        height=4,  # size when added: columns out of 12, and rows
        refresh_seconds=60,  # optional: reload while the dashboard is open
        actions=["rescan"],  # every action its buttons can trigger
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

While the plugin is loaded, every user can add its panels with **Customize** on
the dashboard, and arrange and resize them. If the plugin is disabled its panels
disappear. They return to the same users' dashboards when it is enabled again.

| Block | Shows |
|---|---|
| `Text` | A paragraph, with an optional heading and status icon |
| `Stats` | Headline numbers side by side, with optional notes, status and links |
| `Table` | Rows of text, numbers, dates, or `Cell`s with a status icon or link |
| `Chart` | `line`, `area` or `bar` graph (bars can be stacked), up to 8 series |
| `Diagram` | Boxes joined by arrows, laid out left to right |
| `Buttons` | Buttons that call `panel_action()`, with an optional question first |

Panels return data, never HTML. Majakka draws it, so it follows the user's
theme and text from a host cannot inject anything. A new block type is a core
change: see `core/plugins/panels.py`.

- `panel()` runs every time someone's dashboard loads the panel, with a 10
  second limit. Return data you already have instead of contacting hosts.
- Only read-write users see buttons and can trigger actions. Each press goes in
  the audit log, with the names of its `params` but not their values.
- `params` comes from the browser, so check it before use.
- `panel_action()` has a 30 second limit. Start longer work in the background.
- If a panel fails, only that panel shows an error.

## Toasts

A toast is a short message in the corner of the page. The plugin decides how
long it stays:

- **Transient** (the default) fades after a few seconds. Use it for news nobody
  has to act on.
- **Persistent** (`persistent=True`) stays on every page until the user
  dismisses it. Use it for something they should not miss.

```python
from majakka.core.models import ToastLevel

# Anywhere in the plugin, also in background work. Shown within about 10
# seconds to every signed-in user who can see the plugin.
self.ctx.toast("Scan finished.", level=ToastLevel.SUCCESS)
self.ctx.toast("nas01 is almost full.", level=ToastLevel.WARNING, persistent=True)

# As the result of a panel button. Only shown to the user who pressed it.
return ActionResult(message="Scan started.", persistent=False)
```

Levels are `INFO`, `SUCCESS`, `WARNING` and `ERROR`. Never put secrets in a
toast: read-only users see them too. Toasts are kept in memory, the latest 20
per plugin, and are gone after a restart.

## Rules

- Import only from `majakka.core.plugins` and `majakka.core.models`.
- Never log secret values, and never put them in a `PatchResult` or an `Event`.
- Validate anything that goes into a shell command (see `_SAFE_PKG` in the
  apt plugin). Quote everything else with `shlex.quote`.
- Use the platform's own tools or API. Don't copy packages around yourself.
- If a plugin fails, it should raise or return a failed result. It must
  never crash the process.

## Installing

- **Bundled:** `src/majakka/plugins/<id>/`, plus an entry point in the root `pyproject.toml`.
- **Pip package:** declare `[project.entry-points."majakka.plugins"]` in your own package.
- **Drop-in:** put the package directory in the `/plugins` volume.

Choose which plugins load in `majakka.yaml`, using `plugins.enabled` and
`plugins.disabled`.

## Target prerequisites (SSH-based providers)

Let Majakka [create its account](secrets.md#service-accounts) on the target, or create one
yourself with key-based auth and the narrowest sudo rule that works, for example:

```
# /etc/sudoers.d/majakka
majakka ALL=(root) NOPASSWD: /usr/bin/apt-get, /usr/sbin/shutdown
```

See [examples/plugin-template](../examples/plugin-template) for a full working example.
