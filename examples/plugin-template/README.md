# Majakka plugin template

Copy this folder to start a new plugin. There are two ways to install a plugin.

1. **As a drop-in.** Copy the `majakka_example/` package directory into the
   plugins volume (`/plugins` in the container). Majakka imports
   `majakka_example/__init__.py` and reads its `PLUGIN` attribute.
2. **As a pip package.** Build and install it alongside Majakka. It registers
   itself through the `majakka.plugins` entry point in `pyproject.toml`.

Replace this README with your own: what the plugin does, what it needs, and what it changes.
Set `source_url` in the manifest, so that the Plugins page links to it.

See [docs/plugins.md](../../docs/plugins.md) for the full plugin API.
