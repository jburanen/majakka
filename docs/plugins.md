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
        api_version="1.0",  # PLUGIN_API_VERSION this was written for
        requires=[],  # other plugin ids that must load first
    )

    async def setup(self) -> None: ...  # optional
    async def teardown(self) -> None: ...  # optional
    def router(self): ...  # optional FastAPI APIRouter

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
| `ctx.secrets` | `get(name)` returns `SecretValue` (call `.reveal()` only at the point of use). `path(name)` returns the file path |
| `ctx.transports` | `await ctx.transports.open(target)` returns a `Transport`. Use it as `async with`, then `await t.run(cmd, sudo=True)` |
| `ctx.events` | `subscribe(prefix, handler)`, `await publish(Event(...))` |
| `ctx.logger` | structlog logger bound to the plugin id |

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

Create a dedicated account on each target, with key-based auth and the narrowest sudo rule that works, for example:

```
# /etc/sudoers.d/majakka
majakka ALL=(root) NOPASSWD: /usr/bin/apt-get, /usr/sbin/shutdown
```

See [examples/plugin-template](../examples/plugin-template) for a full working example.
