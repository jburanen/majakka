# Static inventory

Adds hosts from a YAML file, next to those that you add in Majakka. Use it if you already
keep your hosts in a file. It is a core plugin: it ships with Majakka, and can be disabled.

Hosts from the file are read-only in Majakka: change them in the file, then use **Refresh
inventory** on the Hosts page. If you disable the plugin, its hosts are gone until you enable
it again.

## Configuration

The file is `/config/inventory.yaml`, or what you set in `majakka.yaml`:

```yaml
plugins:
  config:
    static_inventory:
      path: /config/inventory.yaml
```

Without the file, the plugin does nothing.

## The file

```yaml
defaults:
  connection: { transport: ssh, username: majakka }
  tags: [lab]

hosts:
  - id: web01
    name: web01.example.lan
    os_type: linux
    tags: [apt]
    connection: { address: 192.0.2.10 }
```

`defaults` apply to every host: a host can replace parts of the connection, and its tags are
added to the default ones. See
[inventory.example.yaml](../../../../config/inventory.example.yaml) for all settings. Never
put passwords or keys in this file: refer to secrets by name.
