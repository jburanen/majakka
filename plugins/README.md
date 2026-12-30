# Drop-in plugins

Docker Compose mounts this directory read-only at `/plugins`. Put a plugin
package here, for example `plugins/my_plugin/__init__.py` exposing
`PLUGIN = MyPlugin`. Majakka loads it at startup.

An administrator can also import a plugin on the **Plugins** page, without access to the
server. Those are kept in the data directory, not here.

Git ignores everything in this directory except this README. Plugins you
want to share belong in their own repository or under `src/majakka/plugins/`.
