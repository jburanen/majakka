# Drop-in plugins

Docker Compose mounts this directory read-only at `/plugins`. Put a plugin
package here, for example `plugins/my_plugin/__init__.py` exposing
`PLUGIN = MyPlugin`. Majakka loads it at startup.

Git ignores everything in this directory except this README. Plugins you
want to share belong in their own repository or under `src/majakka/plugins/`.
