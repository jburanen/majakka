# Changelog

This file records every closed feature and fixed bug. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/). Planned work is tracked in the
roadmap in [README.md](README.md).

Every functional change raises the third version number and gets its own section here.
Cosmetic changes (looks, wording, docs) do not.

Each entry is tagged **[core]** or **[modular:&lt;plugin-id&gt;]**.

## [0.5.12] - 2027-01-02

### Added

- **[core]** Updates of plugins that were imported from GitHub. Majakka looks once a day for a newer version on the same branch, or for
  a newer release if the plugin was imported from a tag or release, and marks it on the **Plugins** page. A button there looks at once, and one in the
  row installs the update, after the same checks and the same review as an import. Nothing is installed by itself. An update
  that needs a newer Majakka says so. The daily look can be switched off in the general settings.

## [0.5.11] - 2027-01-01

### Added

- **[core]** Plugin API 9.18: direct uploads. Files of any size can go from the browser straight to the server of a plugin, and not
  through Majakka, with progress, a button to cancel, and a question before the page is left. If it fails, Majakka says why in plain words. A `FILES` field asks for it with
  `direct`, and the plugin makes a ticket for each file in `upload_ticket()`, and hears how it ended in `upload_done()` or `upload_failed()`.
- **[core]** Plugin API 9.18: a setting with `browser_address` is where browsers reach the server of a plugin. While the plugin
  is enabled, pages may connect to exactly the origin that an administrator saved there.
- **[core]** An example of both, a plugin and a small server, is in `examples/direct-upload`.

## [0.5.10] - 2027-01-01

### Added

- **[core]** Plugin API 9.17: `ctx.current_user()` is the name of the user who pressed the button, or started the job or workflow,
  for the logs of other systems. It is `system` for schedules, events and what a plugin does by itself.
- **[core]** Plugin API 9.17: drawers can have `SECRET_TEXT` fields, for a secret of more than one line, such as an SSH private key.

### Changed

- **[core]** What a plugin does because of an event, or by itself after an administrator enabled it, is logged as done by `system`, and
  no longer by the user whose job or click came before it.

## [0.5.9] - 2026-12-31

### Added

- **[core]** Consoles have copy and paste. Majakka can type a text into any screen, key by key, for the keyboard layouts US, UK,
  German, and Swedish and Finnish. If the system shares its clipboard over VNC, that works both ways.
- **[modular:proxmox]** The pencil in the row of a virtual machine also turns its shared clipboard on and off. This needs a new API
  token, with the privilege `VM.Config.HWType`: create one with the key in the row of the host.
- **[core]** Plugin API 9.16: `Console.clipboard` says whether a screen shares its clipboard.

## [0.5.8] - 2026-12-31

### Added

- **[modular:proxmox]** Consoles can open in Proxmox VE itself, in its own window and with the user's own account, signed in with
  single sign-on (OpenID Connect). Proxmox VE then decides what they may do, and logs it under their name. An administrator
  chooses that for each host, in the Host details. Majakka's own console is then off for that host.
- **[core]** Plugin API 9.15: with `Plugin.native_console()` and `Plugin.console_sign_in()`, a console can be one that the web
  interface of the host shows, after a sign-in there.

## [0.5.7] - 2026-12-31

### Added

- **[core]** Topology: groups, such as an app or a system, whatever their parts run on. Select several things and press the new button, or press it
  first and draw a box. A group is a box with a name behind what is in it. Drag the box to move them all, click it to select them, and click its name to
  rename it. If something else would be in the box, the parts are brought together. The search finds groups by name. Each user has groups of their own.
- **[core]** Topology: arrange in rows, with what runs on a host below it and its network interfaces above it. Each arrangement now has a button of its own.

### Changed

- **[core]** Topology: showing or hiding what is in something no longer rearranges everything. It stays where it is, what is opened appears next to it, and
  the rest makes room, visibly. The same goes for hiding a kind. The button that puts everything back also closes the gaps.
- **[core]** Topology: with the pointer on something, everything in it stands out, however deep, with the lines between them.
- **[core]** Topology: in columns and in rows, everything is arranged to fill the window: what is in something goes on as many lines as that takes, with the
  thing itself at their middle. What was dragged in columns before goes back to its usual place, once.

## [0.5.6] - 2026-12-31

### Added

- **[core]** Plugin API 9.14: a plugin can show the screen or terminal of something on a host in the browser, with
  `PluginManifest.console_action`, `Plugin.open_console()` and `Button.console`. A WebSocket of an API can send bytes. With noVNC 1.7.0
  and xterm.js 6.0.0, now bundled. A reverse proxy in front of Majakka has to pass on WebSockets for it.
- **[core]** Also in plugin API 9.14: `Question.choices` lets the user choose one of a list in a modal, `Node.lines` puts several things
  in one box of a diagram, the cell symbol `info` is the button for details of the Hosts page, and table columns with only percentages
  are centered, as those with only numbers are.

### Changed

- **[modular:proxmox]** The console of a guest opens in Majakka, without signing in to Proxmox VE. It is only for operators and
  administrators, and who opened it is in the activity log. This needs a new API token, with the privilege `VM.Console`: create one with
  the key in the row of the host.
- **[modular:proxmox]** The boot sequence shows the guests with the same order in one box, as Proxmox VE starts them together.
- **[modular:proxmox]** The ISO image to put in a CD drive is chosen in a modal, and no longer on a page of its own.
- **[modular:docker]** The cron jobs for Docker are only those that run the docker command, themselves or in a shell script, and no
  longer those with "docker" somewhere in a path or name.

## [0.5.5] - 2026-12-31

### Added

- **[modular:docker]** The Host details have two new groups above the Docker settings: the orphaned volumes and images, which belong to
  no container and no compose project, and the cron jobs whose command or script mentions Docker.
- **[core]** Plugin API 9.13: with `PanelSpec.details_group`, a panel in the Host details is in a group of its own.
- **[core]** Panels can be collapsed to their title bar, with a button among their tools or a double-click on the title. That is kept for
  each place of a panel. A collapsed panel loads nothing until it is expanded.
- **[modular:proxmox]** The guests have a column **Start at boot**, and a drawer to change it with the order and delays. The Host details
  show the boot sequence of a Proxmox host. This needs a new API token: create one with the key in the row of the host. It has the
  privileges `VM.Config.Options` and `Sys.Modify` too. The README of the plugin says why.
- **[modular:proxmox]** The panel Proxmox hosts shows how much of the RAM and CPU cores of each host is configured for guests, in
  yellow or red if that is a lot. The settings of the plugin say from which percentages.
- **[core]** Plugin API 9.13: `Diagram.vertical` draws a diagram from top to bottom, and `Cell.color` also colours plain text.
- **[modular:msft_dns]** A ring with the entries per reverse zone of the chosen server.

### Changed

- **[core]** Every link to another site opens in a new tab, and has an icon after its text that says so.
- **[modular:msft_dns]** The ring Entries per zone is now Entries per forward zone. The four rings share one row.
- **[modular:msft_dns]** The buttons Forward, Reverse and Forwarder are beside the search box of the zones, not above it.
- **[modular:proxmox]** Storage and Networking moved from the page and the dashboard to the Host details of each Proxmox host. A button in
  the panel Proxmox hosts opens them, and so do the interfaces on the Topology page.
- **[modular:proxmox]** The name in the column **Majakka host** of the guests is a link that opens the Host details of that host.

### Fixed

- **[core]** Resizing a panel near the bottom of the window no longer makes it grow and scroll out of control. The page only scrolls
  while the pointer is held at the very edge of the window, slowly.

## [0.5.4] - 2026-12-31

### Added

- **[modular:nginx_ui]** Majakka finds the host and the container that Nginx UI runs in. Nginx UI and its enabled sites are then in the
  Host details, on the Topology page, in the search, and in what a restart of the host also stops. If Majakka finds the wrong one, or
  none, choose them in the settings of the plugin.
- **[core]** After a job changed or restarted that host, the plugin reads its sites again too.
- **[core]** Plugin API 9.12: a plugin that does not know where something runs gives its address as `LinkedItem.at`, and core finds the
  host and the item of another plugin that it is in, by `LinkedItem.ports` and `aliases`. `ctx.place_of()` tells the plugin.
- **[modular:docker]** Containers are linked items with their published ports and their names, so that others can be found in them.

## [0.5.3] - 2026-12-31

### Added

- **[core]** After a job that may have changed a host, all plugins that use the host read it again, in jobs of their own. After a
  restart by Majakka, they do that once the host is back, and the same goes for the hosts that ran on it, such as virtual machines.
  Jobs that only read or simulate start nothing. The page of such a job says after which one it ran.

## [0.5.2] - 2026-12-31

### Added

- **[modular:apt]** Two rings on the page of a host, which filter its packages: Updates by Type, and Fixable by Severity, the CVEs that
  its updates resolve.
- **[core]** Plugin API 9.11: `Table.refresh_in_tools` keeps the refresh button with the other tools of a table, and buttons have two new
  icons, `delete_settings` and `delete_linked`.

### Changed

- **[modular:apt]** On the page of a host, the buttons to remove a package are in its row, in place of selecting packages first. Every
  removal is simulated before it asks, and the question lists all packages that would go. The button for only a simulation is gone.
- **[modular:apt]** There, the search, the refresh button and the menu of what to show are on one line, and the column Type is hidden at first.
- **[core]** The button to go on is red in every question of a red button, also in those that a plugin asks after it checked something.

## [0.5.1] - 2026-12-30

### Fixed

- **[core]** Connections over plain HTTP, such as to an Nginx UI without HTTPS, open faster: they no longer read all certificate
  authorities that they never use.

## [0.5.0] - 2026-12-30

The first beta release, which completes the v0.5 milestone. APIs and config can still change.

### Added

- **[core]** Docker images to download, `ghcr.io/jburanen/majakka`: Majakka no longer has to be built from its source. `latest` is the
  newest release, and each release also has its own tag, such as `v0.5.0`. For x86-64.

### Changed

- **[core]** The example compose file uses that image, and no longer needs an SSH key file. To build from source, uncomment `build:`
  in it. Compose files that you already have work as before.
- **[core]** The link to the documentation in the sidebar is now majakka.dev, beside the version. The build number is below the version, and a click on it copies
  it. Released images do not show one.

### Security

- **[core]** An independent AI security review of the code is complete. What came out of it is in the versions before this one.

## [0.4.33] - 2026-12-30

### Fixed

- **[modular:nginx_ui]** A malformed certificate file no longer keeps Majakka busy for seconds.
- **[core]** The same for the trusted certificates in settings, and for the text of an SVG that is pasted as an icon.

## [0.4.32] - 2026-12-30

### Security

- **[core]** The Docker image is built from fixed versions: base images by digest, and Python packages by hash, from `uv.lock`.

## [0.4.31] - 2026-12-30

### Security

- **[core]** Requests have a maximum size: 1 MB before sign-in and for the API, 10 MB for pages after it, and more only where files are
  uploaded.
- **[core]** API: changes that a page of another site makes the browser send are refused, also from the same domain. Scripts and other
  programs work as before.
- **[core]** Pages have a Content-Security-Policy: scripts only run if they come from Majakka itself.
- **[core]** `/docs` and `/openapi.json` need sign-in, and `/docs` loads a fixed version of Swagger UI that the browser checks.
- **[core]** The master key file that Majakka generates is never readable for others, not even while it is made.

### Fixed

- **[core]** `GET /api/jobs` refuses a `limit` below 1.

## [0.4.30] - 2026-12-30

### Security

Everyone has to sign in once more after this update.

- **[core]** Signing out ends the session itself, not only the cookie in that browser. A new password, or disabling an account, ends all
  sessions of that account, and other roles for a login method end those of its users.
- **[core]** SAML: a response only signs someone in if it answers a sign-in that the same browser started, and only once. For an identity
  provider that starts the sign-in itself, turn on **Allow sign-in that did not start at Majakka** in the login method.
- **[core]** SAML: signatures with SHA-1 are refused.
- **[core]** Sign-in takes as long for unknown usernames with every combination of login methods, and the lockout forgets old names.

### Fixed

- **[core]** After a wrong password, the page that was asked for keeps all of its parameters.

## [0.4.29] - 2026-12-30

### Security

- **[core]** Changing the address or port of a host, or turning off the check of its host key or certificate, asks for its credentials
  again. Saved ones stay with the machine that they were entered for.
- **[core]** Only administrators can choose a Docker secret (`secret:<name>`) as a credential of a host. Hosts that have one keep it.
- **[core]** Login methods refuse the master key as a secret, as hosts already did.

## [0.4.28] - 2026-12-30

### Added

- **[core]** Topology: drag a box around several things to select them, and drag one of them to move them all. Shift adds to the selection or takes
  one out of it, and Esc or a click beside them clears it.

### Changed

- **[core]** Topology: hold Space, or use the middle mouse button, to move the view by dragging. On touch screens one finger still does.

## [0.4.27] - 2026-12-30

### Changed

- **[core]** In a drawer with a switch, everything that the switch is about is in one frame with it, and the switch stays in view.
- **[modular:docker]** Edit project shows the image, ports, mounts and environment of the chosen service in one frame. The variables in `.env`
  and the environment have more room.
- **[modular:docker]** The volumes of a project are a line in Project Controls, below its folder and type, no longer a number under Services.
- **[modular:docker]** The page of a project has a new layout at first, with Variables in .env file on it. Pages that users
  arranged keep their layout, and get that panel if it was never on them.

### Fixed

- **[modular:docker]** Running vs compose file no longer shows a difference for ports that the file publishes on `0.0.0.0` when they run that way.
- **[modular:docker]** Variables with AUTH in their names, such as `RADIUS_AUTH_PORT`, are no longer hidden as secrets, unless another word in
  the name says that they are one, such as `AUTH_TOKEN`.

## [0.4.26] - 2026-12-30

### Added

- **[core]** Import plugins on the Plugins page, from a .tgz file or a link to a public repository on GitHub. Majakka checks the plugin without
  running any of it, lists everything that does not comply and how to correct it, and shows its capabilities, data enrichment, actions and
  settings before an administrator confirms. It then loads without a restart. Importing another version replaces the one that is there, and if
  a plugin does not load, everything is as before. Imported plugins can be removed again, with their settings, secrets and data.
- **[core]** `majakka plugin-manifest <folder>` writes the `manifest.json` that a plugin needs to be imported, and checks the plugin.

### Changed

- **[core]** A plugin that does not load says everything that is wrong with it at once, not only the first problem. The plugin id `import` and the
  short name `plugin` are reserved.

## [0.4.25] - 2026-12-30

### Changed

- **[core]** Topology puts things with many connections among each other together, and fills the window. A button arranges them in columns, as before.
  Each arrangement keeps what the user dragged.

## [0.4.24] - 2026-12-30

### Added

- **[core]** Search over everything, beside the bell on every page, or with Ctrl+K or `/`: hosts and what runs on them, workflows, dashboards, pages, panels, settings and
  the documentation website. It opens in a drawer. Majakka reads the documentation from majakka.dev once a day when someone searches; what they type is not sent there.

## [0.4.23] - 2026-12-30

### Changed

- **[core]** While the panels of a dashboard or another page are edited, its title bar stays in view, with Save, Cancel and Reset.

## [0.4.22] - 2026-12-30

### Added

- **[core]** Topology, a page below Operate: hosts with the virtual machines, projects and containers on them, and their network
  interfaces. Zoom, drag things to another place, fold them, find them by name, and hide kinds. Each user has an arrangement of their own.
  Plugin API 9.10: `Plugin.interfaces()`, `LinkedInterface` and `LinkedItem.networks`.
- **[modular:proxmox]** The Topology page shows the bridges, bonds, VLANs and ports of a host, and the guests on them.

## [0.4.21] - 2026-12-30

### Added

- **[modular:nginx_ui]** A new site can be a placeholder page with a title and a text, also in workflows. The drawer of the site and the
  workflow step **Change placeholder pages** change what it says.

## [0.4.20] - 2026-12-30

### Added

- **[core]** Several dashboards, as tabs: add, name, order and delete them with the button at the top of the dashboard. Other pages ask
  to which one a panel goes.

## [0.4.19] - 2026-12-30

### Added

- **[modular:docker]** The drawer of a project also edits the shared sections of its compose file: those at the top that start with `x-`,
  which services use with an anchor.

## [0.4.18] - 2026-12-30

### Added

- **[core]** The table of workflows has a search, also for their steps, and a button for each plugin that shows only the workflows with it.

### Changed

- **[core]** The table of workflows only draws the steps if there are a few, from left to right or from top to bottom, as they fit. A
  button opens a drawer with the graph from top to bottom, also for those that do not fit. An If has its conditions in it. The columns for plugins and runs are narrow.

## [0.4.17] - 2026-12-30

### Added

- **[modular:msft_dns]** Workflows: a step or a condition can check that a DNS zone is there.
- **[core]** Workflows: a variable that is one of a list can take its choices from a plugin. Plugin API 9.9: `PluginManifest.lists` and
  `Plugin.list_values()`.
- **[modular:nginx_ui]** Workflows: the rules for access to sites are such a list.

### Changed

- **[core]** The description of a workflow can have several lines, and is shown with them.
- **[core]** Workflows: what starts a workflow by itself is in **Workflow Settings**, and actions and conditions can also be added by tag, for
  the hosts that have it then. An If shows the icons of the plugins that are used in it.
- **[core]** The table of workflows draws the steps as a graph, with a branch for each way of an If, and shows each plugin with the hosts that
  it is used on, and has when
  a workflow starts by itself and its next run in one column, **Runs**.

## [0.4.16] - 2026-12-30

### Added

- **[core]** Workflows: actions and conditions are added from a dialog, by host, by action, or as a block: If, And, Or and Not. Steps and
  conditions can be duplicated, and conditions can be dragged, also into and out of blocks.
- **[core]** The table of workflows shows which plugins each one uses.

### Changed

- **[core]** The workflow editor has a row for each step and condition, with its fields in a panel beside it. Blocks can be folded. The
  name, the description and the variables are in a drawer, behind **Workflow Settings**, which opens first for a new workflow. Variables are
  chosen in the fields, and are no longer dragged.
- **[core]** Notifications that something worked are gone after the session ends, and the bell has a dot for warnings and errors only.

## [0.4.15] - 2026-12-29

### Added

- **[core]** Workflows: a condition of If can have a plugin look something up, such as whether a DNS record is there, and go one way or
  the other. If it cannot find out, the workflow goes neither way. Plugin API 9.8: `ActionSpec.answers`, `ActionSpec.fails_with` and
  `ActionResult.answer`.
- **[modular:msft_dns]** **[modular:namecheap]** The checks for a record, and for the records of a list, can be such a condition. The field for
  the list has an example of each usual type.

## [0.4.14] - 2026-12-29

### Added

- **[core]** Workflows: a workflow can start when the maintenance window of a host begins. Users can be notified of it too.
- **[core]** Workflows: a trigger on an event can count for some hosts only, by name, tag, plugin and OS type. The editor shows
  which hosts that are now.
- **[modular:nginx]** **[modular:nginx_ui]** **[modular:npm]** Workflows: a step can add a site.
- **[modular:msft_dns]** **[modular:namecheap]** Workflows: steps read the records of a zone, check that a record is there, and
  compare a zone with a list.

### Changed

- **[core]** Workflows are added and edited on a page of their own instead of in a drawer. It asks before you leave with changes
  that are not saved. An input for several lines has a larger field.

## [0.4.13] - 2026-12-29

- **[core]** Workflows have variables: text, a number, yes or no, one of a list, a host, or hosts. Each has a fixed value, or is asked for at
  each run. Use them in the hosts and inputs of steps as `{{name}}`, `{{name.address}}` for a host, and `{{this_host.name}}`.
- **[core]** Workflow editor: drag a variable onto a field, press `{ }`, or type. Fields suggest the variables, and what Majakka and its plugins
  know, such as hosts, containers and projects. Renaming a variable renames it in all steps.
- **[core]** Workflows have conditions: groups with AND, OR and NOT, in each other if needed, that compare variables and the status, message or
  output of earlier steps. Each has steps for if so and for otherwise.
- **[core]** A step can say that the workflow goes on if it fails.
- **[core]** Workflows can start by themselves: on a schedule (at most every 15 minutes), or when something happens, also with the host that it is
  about. A workflow never starts itself, and not twice in 5 minutes for the same event and host.
- **[core]** Workflows: the step **Back up hosts** uses every plugin that can back up a host, without naming one.
- **[core]** Backups before updates are also made by plugins that back up the host itself, once for each job and host.
- **[modular:restic]** New setting **Make a backup before installing updates**, off at first.
- **[core]** API: `POST /api/workflows/<id>/run` takes `{"variables": {...}}`.
- **[core]** Plugin API 9.7: `InputField.suggest` and `several`, `Plugin.suggestions()`, and `UpdateBackups`.
- **[modular:docker]** Suggests projects and containers in workflows.
- **[modular:proxmox]** Suggests guests in workflows.
- **[modular:msft_dns]** Suggests zones in workflows.
- **[modular:msft_dhcp]** Suggests scopes in workflows.
- **[modular:namecheap]** Suggests domains in workflows.
- **[modular:npm]** Suggests proxy hosts in workflows.
- **[modular:nginx_ui]** Suggests sites and rules in workflows.
- **[modular:oxidized]** Suggests nodes in workflows.
- **[core]** Links panel: the preview of an icon is inside its field again.

## [0.4.12] - 2026-12-29

- **[modular:proxmox]** Restarting a guest that is a host in Majakka opens the drawer to reboot that host, with what else stops.
- **[modular:proxmox]** Starting a guest asks first too.
- **[core]** The drawer to reboot a host that is a virtual machine or container has a second button, such as **Reboot via Proxmox VE**. It
  works without a login for the host too. Plugins offer it with `RebootProvider` (plugin API 9.6).
- **[modular:proxmox]** Reboots guests that are hosts from that drawer.
- **[core]** Docker projects are folded at first in the lists of what a reboot affects and of what a host contains. Containers without a
  project are beside them.
- **[core]** Buttons of plugins ask their question in a window of Majakka, not in that of the browser. For what is dangerous, its button is red.
- **[core]** Plugin API 9.6: `ctx.linked_host()` gives the id and name of the host that a linked item is, and `Button.reboot` and `reboot_href()`
  also work for such hosts.

## [0.4.11] - 2026-12-29

- **[core]** Host details: **Contains** is a tree that goes on with the hosts that run on the host, such as the Docker projects and containers
  in the virtual machines of a Proxmox VE host. What is on a host that is off counts as not running.

## [0.4.10] - 2026-12-29

- **[core]** Plugins have their pages for each host again, with the layouts that users made of them. An icon beside the
  name of the host opens its **Host details**.
- **[core]** Host details: only the facts about the host, what it is contained in and contains, and the settings of the plugin that it
  was opened from. It no longer has the groups of other plugins, or their tables. From Hosts, it has no settings.
- **[core]** Plugin API 9.5: panels with `per_host=True` are on the page of the host again, or with `in_details=True` in the drawer.
  `DrawerSpec(host_settings=True)` can have all that a drawer can.
- **[modular:apt]** The packages of a host are on its page again.
- **[modular:msft_wu]** The same for its updates.
- **[modular:restic]** The same for the schedule, setup, issues, sizes and snapshots. **Edit** in Setup opens the host details, with
  the settings.
- **[modular:docker]** The settings of a host stay in its details.

## [0.4.9] - 2026-12-29

- **[core]** Hosts: a **Status** column before the name, with one dot for all that Majakka knows about the host. It is red if the
  host does not answer a ping, its login or host key is refused, or it has security updates that are Critical; yellow if it has
  some that are High, a reboot is pending, no host key is trusted yet, or the account has no administrator rights; and else green.
  The tooltip says why. **Ping**, **Login** and **Host key** are hidden at first: turn them on with the button of the columns.
- **[core]** Hosts: a **Reboot** column, for hosts with a plugin that knows whether they have to restart.
- **[core]** A **Host details** drawer, for all users: what is known about a host, what it contains and is contained in, and for
  each plugin that uses it, its panels and settings for that host, with one Save. It opens from the row of a host, and from
  the plugins. It replaces the pages that plugins had for each host, also those that users customized. Old links lead to it.
- **[core]** The drawer of a host's settings: every group can be folded.
- **[core]** Plugin API 9.4: `host_href()` opens the Host details drawer, `DrawerSpec(host_settings=True)` puts the settings that a
  plugin has for a host in it, panels with `per_host=True` are there too, and `DataPoint.REBOOT` says that a host has to
  restart.
- **[modular:apt]** The packages of a host are in its details, and Hosts shows which hosts need a restart.
- **[modular:msft_wu]** The same for its updates.
- **[modular:docker]** The settings of a host are in its details, in place of a page and a drawer of their own.
- **[modular:restic]** The same, with the schedule, snapshots and issues of the host.

## [0.4.8] - 2026-12-29

- **[core]** Hosts: a button in each row reboots the host. It opens the **Host reboot** drawer, which shows the linked items that
  stop along with it, such as virtual machines and their containers, and the jobs that still work on the host. The reboot
  is a job, `host.reboot`, also in the API, and is refused outside the maintenance window of the host.
- **[core]** Plugin API 9.3: plugins open the same drawer with `Button(reboot=host.id)` or `reboot_href()`, for the hosts
  that they use.
- **[modular:apt]** By Host: where a restart is needed, the Restart column has a button for that drawer in place of the dot.
- **[modular:msft_wu]** The same.
- **[core]** Customizing a page: the x that removes a panel is in the corner, and no longer against the grip that moves it.
  The list of panels to add shows two rows, and scrolls.

## [0.4.7] - 2026-12-28

- **[core]** User settings, Personalization: choose how numbers are written, such as 1,234,567.89 or 1.234.567,89. It applies to
  graphs, widgets, totals and sizes. Ports and ids in tables stay without anything between the thousands.

## [0.4.6] - 2026-12-28

- **[core]** On phones, Majakka shows what is useful there. A bar at the bottom has the dashboard, hosts, workflows, jobs, and a
  menu with everything else, in place of the sidebar. The dashboard and Hosts have only their graph and link panels, unless
  a page has none. The hosts are a list with their ping, updates, OS and uptime, and the workflows one with a button to
  run each. Widgets and customizing are left out, and what is left out is not loaded.

## [0.4.5] - 2026-12-28

- **[core]** User settings, Personalization: show the plugins in the sidebar as a list, or as categories, such as DNS or
  Backups. The plugins of a category are tabs at the top of their pages, in place of the title. Each user can
  order and hide the categories, as the other entries. If a list is so long that the sidebar scrolls, an icon beside
  **Plugins** links to the setting.
- **[modular:oxidized]** Its only capability is backup, no longer also networking.

## [0.4.4] - 2026-12-28

- **[core]** User settings, Personalization: choose how dates are written, such as 31.12.2026 or Dec 31, 2026, and a 24-hour
  or 12-hour clock. It applies to every date with a time, on all pages. A date alone, such as the day a domain expires,
  stays as 2026-12-31.
- **[core]** Saving Personalization without changing the look keeps following the default look.

## [0.4.3] - 2026-12-28

- **[core]** Sign-in page: with an OpenID Connect or SAML login method, its button is the default, and the username and
  password are in a collapsed section below it. The section is open again after a failed attempt.

## [0.4.2] - 2026-12-28

- **[modular:docker]** Projects that build their images have a **Pull** button in Project Controls: `git pull` with sudo in
  the folder of the project. Also as the action `docker.git_pull`, for workflows.
- **[core]** Plugin API 9.2: buttons can have the icon `github`.

## [0.4.1] - 2026-12-28

- **[core]** Drawers: what you add or edit slides in from the right edge, over the page, with its groups side by side and one
  Save for all of them. The page behind it is dimmed and cannot be used meanwhile. Drag the left edge to resize it. It
  opens at once, with a spinner while its contents are read, such as from a host. What is wrong is said at the field, and
  closing asks first if something is not saved. Back, a reload and a copied link work.
- **[core]** Hosts: adding and editing a host, trusting its SSH host key and creating its service account are drawers. The
  old addresses still work.
- **[core]** Logs is in the System group of the sidebar again. Below the user are a link to the documentation and
  the version, with a button to copy the full build number. The link replaces those to the API docs and to plugin authoring.
- **[core]** Notifications: a bell in the title bar of every page opens the messages that were shown in the corner, also
  those that faded, until you dismiss them. It has a dot while there are any. As before, they are gone after a restart. Only
  what changed something, or needs you, is there: opening or reading something is not.
- **[core]** Link widgets in the title bar have an icon that says that they open another site.
- **[core]** Plugin API 9.1: `PluginManifest.drawers`, `Plugin.drawer_view()`, `drawer_action()` and `drawer_upload()`, `Button.drawer`,
  `drawer_href()`, and `ActionResult.errors` to say what is wrong at a field. `ActionResult(message="")` shows no toast, and
  `changed=False` keeps one out of the notifications.
- **[core]** Links panels are edited in a drawer.
- **[modular:msft_dns]** Add and edit zones and entries in drawers. New: change where a zone is replicated to, and which
  dynamic updates it takes. Three rings: ping results, entries by type, and entries per zone.
- **[modular:nginx_ui]** Sites, rules, certificates and users are added and edited in drawers, in place of pages and forms:
  click a name to open its drawer. New:
  one Save for who gets in to every server and location of a site and for its certificate. Adding a site has no steps any more.
- **[modular:oxidized]** Add and edit nodes in drawers, also from the table of nodes.
- **[modular:nginx]** Servers, locations, components and access lists are edited in drawers too, by a click on their name, in
  place of pages. One Save covers the components and other settings of a server, and the users of a list.
- **[modular:msft_dhcp]** Add and edit scopes, reservations and server options in drawers.
- **[modular:namecheap]** Add and edit records, the mail settings and the credentials in drawers.
- **[modular:restic]** Edit crontab lines and the setup of a host in drawers.
- **[modular:docker]** The settings of a host are in one drawer with one Save.
- **[modular:nginx]** Add sites, servers, locations and components in drawers. A site is added in one go, on any host. Then
  come the two steps for its certificate, if you want a new one.
- **[core]** Workflows: the editor is a drawer. Closing it asks first if steps are not saved.
- **[modular:docker]** Edit a compose project in one drawer, opened by its pencil: its name, type and location, every
  service with its image, ports, mounts and variables, and the variables in `.env`. One Save checks and writes all of it
  together, and shows first which versions change. **Save and recreate** also applies it. This replaces the page of a
  service, and the forms in Project Controls and Variables in .env file.
- **[modular:docker]** Edit the build arguments of a service that builds its image, in the drawer of its project.
- **[modular:docker]** **Add Project** creates a compose project on a host, and starts it if you want.

## [0.4.0] - 2026-12-28

This completes the milestone v0.4: Core Plugins. A list of the unused volumes and images of Docker, and of crontab jobs
that use it, moves to the later ideas.

- **[modular:docker]** In Compose projects, the path of a project is on the second line, below its host and the buttons,
  in place of a column.
- **[core]** Two second lines in one row of a table no longer cover each other.

## [0.3.25] - 2026-12-28

- **[core]** Plugin API 9.0 (breaking): every plugin has to name the website of what it works with, its repository or
  another resource about it, as `homepage` in the manifest. Plugins written for API 8 do not load until they have one, and
  `api_version="9.0"`. The summary on the settings page of a plugin links to it. All bundled plugins have one.

## [0.3.24] - 2026-12-28

- **[modular:nginx_ui]** **Certificates**: each one that Nginx UI has, when it ends, who renews it and the sites that use it,
  with a warning for those without a site.
- **[modular:nginx_ui]** Add certificates that Let's Encrypt does not manage, such as a wildcard of your own authority, and
  replace, rename or delete them. PEM, DER and PKCS #12 (.pfx) work, also with a password. Sites go on with the new one.
- **[modular:nginx_ui]** The panel Nginx UI shows the versions of Nginx UI and nginx, in place of numbers of sites.
  **Nginx Sites** (those enabled) and **Public Sites** are widgets for the title bar of the plugin and the dashboard.
- **[modular:nginx_ui]** **Add a site** in three steps: the site, who gets in, and its certificate, which is one that is there,
  one that you upload, or a new one from Let's Encrypt. The page of a site can set its certificate or turn on HTTPS too.
- **[core]** Plugin API 8.14: `open_socket()` of an HTTPS API opens a WebSocket, with the same headers and check of the
  certificate. `SocketRefusedError` says how the server refused it. `websockets` is now a dependency of its own.
  A `SELECT` field with `buttons=True` can also be in a form. A `Text` can have a `label`, small and gray before it.
- **[core]** A panel with a form or text that fits its height still grows where it would scroll, after a user chose its size.

## [0.3.23] - 2026-12-27

- **[modular:nginx_ui]** Put sites in **maintenance**, also from workflows: visitors see the maintenance page of Nginx UI.
  Enable a site to end it.
- **[modular:nginx_ui]** Rules can also be for **only networks** or **only a password**, next to networks or a password.
  Snippets like that which are there already are now rules too.
- **[modular:nginx_ui]** New rings **Sites by Access** (public, or by rule, access list or password file) and **Sites by
  Type** (reverse proxy, files or redirect). Click a part to see only those sites.
- **[modular:nginx_ui]** The Rules table fits in a narrow panel: who gets in and the password file are on a second line.
- **[modular:nginx_ui]** Rename a rule, and the sites that use it follow.
- **[modular:nginx_ui]** A rule of only networks takes the place of the access list of a site, with a warning if they let
  in other networks.
- **[modular:nginx_ui]** Each name of a site has a button that opens it in a new tab.
- **[modular:nginx_ui]** Public sites have a globe in the theme colour and no longer a warning, as that is often on purpose.
- **[core]** Plugin API 8.13: a table cell can show a symbol in the theme colour before its text (`mark`). There is a new
  symbol, `globe`, and buttons can have the icons `shield` and `barrier`. A link in a table cell can have a button that opens
  an address in a new tab (`Link.open`).

## [0.3.22] - 2026-12-27

- **[modular:nginx_ui]** New core plugin **Nginx UI**, for [nginxui.com](https://nginxui.com/) and its nodes, through its
  API. It shows each site and who gets in, and which sites are public, and turns sites on and off.
- **[modular:nginx_ui]** **Rules** let some networks in without a password, while everyone else signs in. Protect whole
  sites, one server or one location, after a preview, also from workflows. Manage the users of their password files. Rules and
  sites of the plugin Access Gate for Nginx UI are read and changed as they are.
- **[core]** Forms in panels show a field with several lines as a box with that many lines, and keep its line breaks.

## [0.3.21] - 2026-12-27

- **[modular:nginx]** **Add a site** goes step by step, up to a certificate from Let's Encrypt. It shows which DNS records
  there must be, and looks up which are there. Let's Encrypt can visit the site on port 80, or look for a DNS record: that
  also works for wildcards, and for sites that are not reachable from the internet.
- **[modular:nginx]** Two actions for workflows: check the DNS records for Let's Encrypt, and get a certificate.
- **[core]** In the tables of jobs, those that wait or run have the turning blue circle, and no longer a clock. It also turns
  if the browser asks for less motion, where it stood still in the sidebar.

## [0.3.20] - 2026-12-27

- **[modular:nginx]** The page of a site shows its **servers and locations**, also those of a site that Majakka did not
  make, and the text of its configuration file with secrets hidden. Add, change and delete each with a form. A form changes
  only its own lines, and does nothing if the file changed since the page was opened.
- **[modular:nginx]** **Components** are parts that any server or location can use: access lists, redirects, body sizes,
  response headers and proxy settings. A change to one counts wherever it is used.
- **[modular:nginx]** Read the text files of a static site, and get a certificate for any server, also in sites from
  elsewhere. Any site can be deleted.

## [0.3.19] - 2026-12-27

- **[modular:nginx]** nginx **in a container** is managed too, on any host with Docker that Majakka reaches over SSH.
  Majakka never needs the network of the container, or to run on the same host. Sites, files, access lists and
  certificates are written in the folders and volumes that the container has from its host, so they stay when it is made
  again. A host can have several, next to an nginx of its own.
- **[modular:nginx]** A site with an access list cannot share its files with a site that lets others in, and a list that
  allows the gateway of Docker has a warning.
- **[modular:nginx]** The icon is the logo of nginx.

## [0.3.18] - 2026-12-27

- **[modular:nginx]** New core plugin **Nginx**, for nginx on Linux hosts, over SSH:
  - **Sites:** add, change, turn off and delete static sites and reverse proxies. nginx tests every change before it is
    loaded, and a change that it refuses is put back. Sites that Majakka did not make are listed too: turn them on or off,
    choose their access list and manage their files, while the rest of their configuration stays as it is.
  - **Files:** upload files or a whole site as an archive, in place of what is there or next to it, and delete, rename
    and list them.
  - **Access lists** by address or range, by password, or both. With **Any**, who comes from one of the addresses gets
    in without a password, and everyone else with one.
  - **Certificates** from Let's Encrypt with the certbot of the host, and when all certificates end.
- **[core]** Plugin API 8.12: `FieldType.FILES`, for forms in panels that upload files, with `panel_upload()`, and
  `stdin` for commands on hosts, for passwords and files.

## [0.3.17] - 2026-12-27

- **[modular:oxidized]** The page of a node lists the **versions** of its configuration that Oxidized keeps. Show one, see
  what it changed, or compare any two side by side. What looks like a secret is hidden, and a hidden value that changed says
  so. Majakka reads them when a page shows them, and keeps none.
- **[core]** Comparing long texts, such as files with thousands of lines, takes a fraction of a second. It took many seconds,
  in which Majakka did not answer.

## [0.3.16] - 2026-12-27

- **[modular:oxidized]** New core plugin **Oxidized**: the nodes it backs up, with their status, first and last backup,
  last change and statistics, read from its API. Back up nodes now, and with the Docker host in its settings, add, change
  and remove them in the `router.db` that Oxidized reads. Passwords in that file never reach Majakka. Nodes that are hosts
  in Majakka link to them, and count in their **Backups**.
- **[core]** Plugin API 8.11, for plugins whose server is no host in Majakka: `open_server_api(tls=False)` for plain HTTP,
  a regular `refresh` without hosts, `other_items()` for what they look after elsewhere, and settings of the type `HOST`
  with `ctx.host_setting()`.
- **[core]** Plugins can link to a host by its name, with `/hosts/named/<name>`.

## [0.3.15] - 2026-12-27

- **[core]** A button that you press turns into a **spinner** until there is an answer: those of panels, such as while
  Docker looks up which versions change before it asks, and those of forms, such as testing a connection, fetching a
  host key, signing in, saving and uploading.

## [0.3.14] - 2026-12-27

- **[modular:docker]** The question before versions change shows the **real version** behind a tag of a registry image,
  such as `latest (1.31.10)` to `latest (1.31.11)`, if its publisher put it in the image. Otherwise it shows the
  digest, as before.

## [0.3.13] - 2026-12-27

- **[modular:docker]** Compose projects that **build their images** are detected by `build` in their file, or set with
  **Project type** in Project Controls. They always start with `--build`, and start, restart, and pull and recreate ask
  whether to **force recreate**. In workflows, every project can have `--force-recreate`.
- **[modular:docker]** Start, restart, pull and recreate, the update of a whole host, and moving a project first show
  **which versions change**, service by service, and ask you to confirm. The host and the registries are read at that moment.
- **[modular:docker]** In Compose projects, an info icon after the path of a project that is not in the preferred
  project folder of its host.
- **[core]** A schedule in crontab format is shown **in words** below its field when you leave it, such as "At 01:00 every
  day": the host refresh, the refresh of a plugin, scans of Docker images and the crontab lines of Restic. Plugins get
  it with `InputField(cron=True)`.
- **[modular:proxmox]** The **backup jobs of Proxmox VE count as backups of the hosts** that its guests are, in the column
  Backups of the Hosts page.
- **[core]** Plugins for virtual machines can say how many backups of each run on a schedule, with `LinkedItem.backups` in
  plugin API 8.10. They count for the host that the virtual machine is.
- **[core]** Selecting a row of a table shows the row with its search and buttons, if that was hidden.
- **[core]** Plugin API 8.10: a button can ask before it does anything, with a table of what changes and checkboxes
  (`ActionResult.ask`, `Question`, `Change`).

## [0.3.12] - 2026-12-26

- **[modular:restic]** The schedule in the list of hosts has two lines: when backups run, and when `restic forget` does.
  The rings of sizes are now called **Backup size by host** and **Backup size by path**.

## [0.3.11] - 2026-12-26

- **[modular:restic]** The page of a host has a **link to the documentation** for its version of restic in the title bar.
- **[core]** Plugins can put a link in the title bar of their pages of hosts, as the Link widget: `WidgetSpec.host_link` and
  `Plugin.host_link()`, in plugin API 8.9.
- **[modular:restic]** The panel Expected snapshots is now called **Issue resolution**, and the rings of sizes show
  whole numbers.

## [0.3.10] - 2026-12-27

- **[modular:restic]** The settings of a host became the panel **Setup**. It says what Majakka found there: what schedules the
  backups, such as the crontab of root, and where they go.
  The settings are folded away below, and open only if something is not clear.
- **[modular:restic]** **Change or remove a crontab line** with the pencil in the schedule, for administrators. The host
  changes only that line, refuses if it is not as shown any more, and keeps a copy of the crontab from before.
- **[core]** A third log, the **exception log**: issues on hosts that someone accepted as they are, with who and why. It is on
  the Logs page and at `/api/exceptions`, is kept for a year unless you change that, and can go to syslog. If you send logs to
  syslog already, it is sent too: turn it off under Settings → Syslog. Two new events notify of it.
- **[modular:restic]** **Accept issues** in Expected snapshots, one by one or several with a reason, such as a backup that was
  missed: they no longer turn the host yellow or a line red. New ones still do. Each issue has a row of its own.
- **[modular:restic]** The hosts have a **Total size**, with a ring **Size by host** below the table. These, and Size by path,
  are now what the snapshots take in the repository, and not the size of the newest backup. Setup shows the **destination** of the backups, without a login in it.
- **[core]** Plugin API 8.9: groups in a panel that fold (`Group.collapsible`),
  `ctx.record_exception()`, `ctx.record(by_user=True)`, and the button icons `check` and `undo`.

## [0.3.9] - 2026-12-27

- **[modular:msft_dns]** **[modular:msft_dhcp]** Turn pings on or off for **several entries or
  addresses at once**: select them, and press one of the two power buttons above the table.
- **[core]** The Hosts page shows when the **support of an OS version ends** in less than a year, such as `EoS 2027-Jun`, and
  the icon for a newer version is red then. That is the end of the free security updates. For Windows 10 and 11 it
  depends on the edition, which is read with the next refresh of the hosts. In the API: `os_support_ends`.
- **[modular:restic]** Majakka learns from the host **which snapshots there should be**: from the schedule, and the rules of
  `restic forget` in crontabs, scripts and services. The new panel **Expected snapshots** shows gaps, and old snapshots
  that were not removed, and warns if forget starts at the same time as a backup. The list of hosts shows it too.
- **[modular:restic]** The schedule shows for each line **whether its last run worked**, in place of whether it is active
  and of the text above it. Timers and scripts that only remove snapshots are listed too.

## [0.3.8] - 2026-12-26

- **[core]** Fixed: after a job of a plugin, only the panel with the button that started it showed the result. Now **all
  panels of the plugin load again** when it is done, such as the snapshots of a host after its backups are read.
- **[modular:restic]** Snapshots are listed without any settings: if the variables of restic are not found on a host,
  Majakka just runs `restic snapshots` in a login shell, as its account and then as root. The settings say that they are
  only needed to change this.
- **[modular:restic]** **Run a line of the schedule** now, or all of them: crontab lines, scripts and services. Backups from
  Majakka and in workflows now run what is scheduled, so they need no settings.
- **[modular:restic]** New panel **Size by path**. Versions of restic that do not keep sizes are asked for that of the
  newest snapshot of each path.
- **[modular:restic]** The version of restic is in the list of hosts, and in the settings of a host.
- **[core]** The Hosts page marks an OS with a **newer major version**, such as Ubuntu 26.04 for 24.04, and says which when
  you point at it. The releases come from endoflife.date, once a day: only the names of the operating systems in use are
  sent. Switch it off in the general settings. In the API: `os_upgrade`.
- **[core]** Plugin API 8.8: a button with an icon and its label (`Button.with_label`), the icon `run_all`, a hint beside
  buttons (`Buttons.hint`), forms with their fields below each other (`Form.stacked`), and a small text beside the title
  (`PanelContent.title_hint`).

## [0.3.7] - 2026-12-26

- **[core]** Tags of several hosts at once: tick hosts on the Hosts page, and add tags to all of them or remove them. In the
  API: `POST /api/hosts/tags`. Hosts that a plugin supplies cannot be ticked, as their tags are not kept in Majakka.
- **[modular:restic]** Majakka finds **the variables of restic on the host**: those of the service, crontab line or script
  that makes the backups, or of the login profile of root. They are read there each time and stay there, with the
  password. An environment file is only needed if there are none.
- **[modular:restic]** The schedule shows the **command** of each crontab line with restic, without the secrets in it, and
  lists the lines that only remove snapshots or check the repository too.

## [0.3.6] - 2026-12-26

- **[core]** The Hosts page has the column **Backups**: how many backups of each host run on a schedule, in yellow if there
  are none. It is there once a plugin reported this for a host.
- **[core]** Plugin API 8.7: the data point `DataPoint.BACKUPS`, and `ActionSpec.backs_up` for an action that makes a backup
  of its host, which workflows can use.
- **[modular:restic]** New core plugin **Restic**, for Linux hosts over SSH: the snapshots in the repository of each host,
  the timers and crontab lines that make backups, and the last backup that worked or failed. Make a backup now, also in
  workflows, and remove snapshots. The password of the repository stays on the host.

## [0.3.5] - 2026-12-26

- **[core]** **A backup before updates can be chosen for each job**: the question of every button that installs updates has
  a box for it, and each step of a workflow that does so has a choice. Both start as the settings of the plugins say. In
  the API, a step has `backup`, and so do the params of `patch.apply`: `"yes"` or `"no"`.
- **[core]** Linked items are matched with hosts by what **DNS** says too: a host that is entered by name is found by the
  address of the virtual machine, and one without a known address by what its name has in DNS. An item is no longer taken
  for a host with the same name if their addresses differ.
- **[modular:proxmox]** The table of guests has the column **Majakka host**: which host a guest is, or the button to add it.
- **[modular:proxmox]** Addresses that are set in Proxmox VE, for containers and with cloud-init, count for guests that do
  not run or have no guest agent.
- **[modular:docker]** Choose the **name of the new folder** when you move a project. If the project was named after its
  folder, the move writes that name to its compose file, so that it keeps its volumes.

## [0.3.4] - 2026-12-26

- **[core]** **Backups before updates**: before a job installs updates on a host, Majakka asks the plugins that know that
  host as an item of another one, such as a virtual machine, for a backup. If it fails, nothing is installed. Once for
  each job, and the job says what was made.
- **[core]** Plugin API 8.6: `BackupProvider` and `ctx.host_of(item)`.
- **[core]** A link to the form for a new host can fill in its name, address, OS type and tags.
- **[modular:proxmox]** **Snapshots before updates**, of guests that are hosts in Majakka too: turn it on under
  **Plugins → Settings**. Majakka keeps the newest three of those it made, or as many as you set. Create a new API token
  with the key in the row of the Proxmox host first: older ones may not make snapshots.
- **[modular:proxmox]** The action `pve.snapshot` takes snapshots of guests, also in workflows.
- **[modular:proxmox]** **Add as host**: a button in the row of each guest that is not a host in Majakka yet opens the form
  for a new host, with what Proxmox VE knows of it filled in.

## [0.3.3] - 2026-12-26

- **[modular:docker]** **Move a project** to the preferred project folder of its host, with a button on its page or the
  action `docker.relocate`. It stops the project, moves its folder, checks that compose reads the same configuration
  there, and starts it again. If anything fails, the project goes back to where it was.
- **[modular:docker]** Majakka looks for projects in the preferred project folder too.

## [0.3.2] - 2026-12-26

- **[core]** Plugin API 8.5: `Group`, a titled box in a panel around settings that belong together.
- **[core]** A panel with only forms and text is as high as they are, however long, and no longer scrolls inside.
- **[modular:docker]** The settings of a host are one panel again, with a group for each subject: project storage, CVE
  scanning and syslog. Syslog has a button to read the host if that was not done yet.

## [0.3.1] - 2026-12-26

- **[core]** Every upload takes a file that is **dragged and dropped** too: certificates, keys, icons, pictures, logos and
  host keys. The button to choose a file looks like the others, and the name of the chosen file has a button to undo it.
- **[core]** The boxes for certificates and keys are as wide as their group, in the settings of plugins too.
- **[core]** **Settings → HTTPS** says whether a reverse proxy already serves Majakka over HTTPS.
- **[modular:docker]** The settings of a host can send the logs of its containers to a **syslog server**, through the log
  driver of Docker, and restart Docker to apply it.
- **[modular:docker]** The settings of a host are in groups, each a panel: project storage, CVE scanning and syslog. If
  you changed the panels of that page, add the new ones there with the pencil.

## [0.3.0] - 2026-12-26

This completes the milestone v0.3: syslog export, HTTPS, and linked items.

- **[core]** **Linked items**: plugins say what runs on a host, and Majakka shows **what else a restart stops**. It finds
  the items that are hosts themselves, by address or name, and goes on with what runs on those: a Proxmox host, its
  virtual machine, and the Docker projects in it.
  - Before a workflow runs, the question to confirm names the hosts that it may restart, and what that stops.
  - A job that restarted a host lists what the restart stopped.
  - The settings of a host have **Linked Items**, and the API `GET /api/hosts/{id}/impact`.
- **[core]** Plugin API 8.4: `Plugin.linked_items()`, `LinkedItem`, `ctx.impact(host)`, `ActionSpec.restarts_with` and
  `ActionResult.restarted`.
- **[modular:docker]** Links its projects and containers to their host.
- **[modular:proxmox]** Links its virtual machines and containers to their host.
- **[modular:apt]** **[modular:msft_wu]** Where a restart is needed, its tooltip says what else that stops.

## [0.2.10] - 2026-12-26

- **[core]** Majakka can serve **HTTPS** itself, on port 8443 of its container next to plain HTTP on 8080. Administrators
  import a certificate under **Settings → HTTPS**, as PEM or PKCS#12 (.pfx), and can replace it without a restart. The
  private key is stored encrypted. Or set `MAJAKKA_TLS_CERT_FILE` and `MAJAKKA_TLS_KEY_FILE` in `.env`: Majakka then
  uses these files, and reads them again after a renewal. To use it, publish port 8443 in your compose file.
- **[core]** Optionally, requests to the plain port are sent on to HTTPS. This can only be turned on over HTTPS.

## [0.2.9] - 2026-12-26

- **[core]** **Syslog export**: the audit log and the activity log can go to a syslog server too, over UDP, TCP or TLS,
  in the format of RFC 5424. **Settings → Syslog** has the server, which logs to send, and whether it works, for
  administrators. While the server cannot be reached, up to 10,000 entries wait in memory.

## [0.2.8] - 2026-12-26

- **[core]** New dashboard panel **Last patched**: when each host last got updates through Majakka, for each plugin that
  installs them, with the longest ago on top. Updates with apt, Windows updates and updates of Docker compose projects
  all count, also in workflows. Simulations and failed updates do not.
- **[core]** New dashboard panel **Failures**: what failed in the jobs of the last 7 days, on which host, and why.
- **[core]** Plugin API 8.3: `ActionSpec.patches` for an action that installs updates.
- **[modular:apt]** **[modular:docker]** **[modular:msft_wu]** They say which of their actions install updates.
- **[core]** The settings of a user are in fewer groups: **You** has the profile, personalization and notifications.
- **[core]** In the settings of a host, the end of the maintenance window is right beside its start.

## [0.2.7] - 2026-12-25

- **[core]** Maintenance windows that apply to all jobs no longer stop those that only read, such as a check for
  updates, the regular refresh or a simulated upgrade: these run at any time.
- **[core]** Plugin API 8.2: `ActionSpec.reads_only`, and `ActionSpec.simulates_with` for the input with which an action
  only simulates. An action without them counts as one that changes the host, except the one for the regular refresh.
- **[modular:apt]** **[modular:docker]** **[modular:msft_dhcp]** **[modular:msft_dns]** **[modular:msft_wu]**
  **[modular:npm]** **[modular:proxmox]** They say which of their actions only read. For Docker, that includes reading
  logs and scanning images for CVEs.

## [0.2.6] - 2026-12-25

- **[core]** The **Done jobs** and **Failed jobs** widgets say which time they count, such as `/ 7d`. It is the time
  chosen on the Jobs page, now on the dashboard too, where they always counted the last 24 hours.
- **[core]** Widgets can show a unit, small and grey right after the number (`WidgetValue.unit`, plugin API 8.1).

## [0.2.5] - 2026-12-25

- **[modular:ntfy]** New core plugin **ntfy**: notifications as push messages, through ntfy.sh or your own server, for
  rules and for each user's own topics. Warnings and critical ones have a higher priority, and a tap opens Majakka.
- **[core]** Settings of plugins: a trusted certificate can be **fetched** from the server, and **updated** after it got
  a new one, as well as pasted. Majakka shows its fingerprint to compare, and saves nothing by itself.
- **[modular:smtp]** Its trusted certificate can be fetched and updated that way too, also over STARTTLS.
- **[core]** Plugin API 8.1: `ctx.transports.open_server_api()` for the HTTPS API of a server that is not a host, also
  on the local network; `InputField.fetch_certificate`, `Plugin.certificate_source()`, `CertificateSource` and `pem()`.

## [0.2.4] - 2026-12-25

- **[core]** Hosts can have a **maintenance window**: days and times, in Majakka's time zone, when plugins may restart
  them. It applies to **only restarts**, so that jobs run at any time but leave the host running, or to **all jobs**, so
  that none runs on the host outside the window. The regular refresh then skips the host without a failed job.
- **[core]** Plugin API 8.1: `ctx.may_reboot(host)`, `Host.maintenance` and `PatchResult.reboot_held`.
- **[modular:apt]** **[modular:msft_wu]** They ask right before a restart, and say if it was held back.

## [0.2.3] - 2026-12-25

- **[core]** **Live updates**: the server tells open pages what changed (server-sent events), so toasts, the spinners in
  the sidebar and the page of a job follow within a second. Only what changed is sent, never its contents. If the
  updates do not get through, such as with a proxy that holds them back, pages ask regularly, as before.
- **[core]** The page of a running job no longer reloads: only the parts that changed are replaced, and what was opened
  stays open.
- **[core]** Events `job.started` and `job.step` on the event bus. A plugin that subscribes to `job.` gets them too.
- **[core]** Fixed: on pages without the sidebar, such as sign-in and setup, part of the page's script did not run.

## [0.2.2] - 2026-12-25

- **[core]** Map: the hosts on a map, by their physical location, as numbered circles of the hosts at each place,
  green if they answer to a ping, red if one does not, grey if none is pinged. A click lists them, linked to their
  settings for those who can edit. On a new **Map** page between Hosts and Workflows, only the map, as large as the
  window, hidden in the sidebar until a user shows it; and as a panel that can be added to the dashboard. Maps show
  regions, not streets: they open at about the size of a state, and zoom in to a city at most. The map
  keeps the user's view while the places refresh every minute.
- **[core]** Locations are placed offline, from public-domain tables of US places (US Census Bureau) and airports
  (OurAirports) built by `scripts/build_geodata.py`, and plus codes are decoded, short ones near the place after them.
  Nothing about a host leaves Majakka.
- **[core]** Settings › General › Map: what maps show below the hosts. A **tile server**, OpenStreetMap unless one
  of your own, drawn by Leaflet 1.9.4, now bundled; tile requests send Majakka's origin, never the path, as
  OpenStreetMap's tile policy asks, while other requests still send no referrer elsewhere, and maps keep one ring of
  tiles around the view. Or **outlines** of countries, US states and Canadian provinces that come with Majakka
  (Natural Earth, public domain, built by `scripts/build_outlines.py`), in the colours of the theme, with no
  internet needed. The attribution of each is always shown and cannot be changed.
- **[core]** Locations ignore case: `minneapolis, mn`, `msp`, `xphp+42`. A state must be one of the US states, DC
  or the territories, and an airport code in lower case must be a known one, so `lab` is Lab Lab Airport but
  `qqq` is free text.
- **[core]** Host settings: a small map of the physical location in the space beside it, as tall as the fields, and the line of the
  recognized format in the theme colour, both as you type.

## [0.2.1] - 2026-12-25

- **[core]** **Operators**, a new role for the day-to-day work: hosts and their logins, jobs, workflows, the activity
  log, and the buttons and forms of plugins. They cannot change Majakka itself, or anything for all users: enabling,
  disabling and setting up plugins, showing them in the sidebar, settings, login methods and users, and they
  do not see the audit log or get notifications of failed sign-ins. Login methods have a list of groups for them.
- **[core]** The read-write role is now called **administrator**. Users and mapped groups keep their access. In the API,
  `GET /api/auth/me` says `administrator` instead of `read-write`, and changes to plugins need that role.
- **[core]** **Plugins** page: click a capability to show only the plugins that have it, and again to show all, as with
  tags on the Hosts page. It works together with the search. Descriptions are shown by default.
- **[core]** Plugin API 8.0, a **breaking change**: plugins have to declare `PluginManifest.capabilities`, at least one
  from a fixed list in [docs/plugins.md](docs/plugins.md#capabilities). `patching`, `majakka.notifier` and
  `majakka.hosts` replace `patch_provider`, `notifier` and `inventory_source`, also in the API. Plugins for API 7 do not
  load until they are updated.
- **[modular:apt]** 0.3.26, **[modular:docker]** 0.1.15, **[modular:msft_dhcp]** 0.1.7, **[modular:msft_dns]** 0.1.13,
  **[modular:msft_wu]** 0.1.4, **[modular:npm]** 0.1.1, **[modular:proxmox]** 0.1.14, **[modular:smtp]** 0.1.1,
  **[modular:static_inventory]** 0.1.7: they declare their capabilities.
- **[core]** Plugins can only publish the events that their manifest declares, and only in their own name: before, one
  could send notifications as another plugin or as Majakka. `EventSpec.admin_only` is for events that only administrators
  may get.
- **[core]** Plugin API 8.0 also has `PanelSpec.admin_only`, for a panel with buttons and forms that only administrators can
  use, such as one that saves the settings of the plugin.
- **[core]** A shorter Settings menu: **Notifications** is under Logging, **Reverse proxy** is under Security, and
  **Domain accounts** is now called **Host credentials**. Their addresses stay the same.
- **[modular:namecheap]** 0.1.6: only administrators can change the credentials on the setup page. It declares its capability.

## [0.2.0] - 2026-12-25

The v0.2 milestone: Notifications are complete. Its other items, workflows, the scheduler, health checks
and live updates, move to v0.3, now named Core Enhancements.

- **[core]** **Notifications.** Majakka tells people what happened, by notifier plugins:
  - **Settings › Notifications**: the notifiers, each with a link to its settings and a button that sends a test,
    and **rules**: these events go to these addresses by this notifier. Addresses must be at a domain that
    Settings › Organization allows.
  - **User settings › Notifications**, for every role: rules of their own, by each notifier that can deliver to a
    person, for the events of all users or only those they caused, such as jobs they started. Email goes to the
    address in their profile, or another they enter; a button by the address sends a test there. Their rules are listed under **Your data**, which can
    delete them.
  - Events of Majakka itself: a job failed, worked on only some of its hosts, or finished; a host stopped answering
    pings, or answers again; a sign-in failed (only for read-write users, at most every ten minutes from the same
    address). Plugins add their own.
  - Rules choose the plugins too, on a grid of buttons: All, also plugins added later, or only some, with Majakka
    itself as one of them. A job counts for the plugins whose actions it ran.
  - Rules are turned on and off by their box in the Enabled column of the list.
  - Majakka keeps the rules and choices, and no notification once it is sent. It sends at most 30 a minute.
- **[modular:smtp]** 0.1.0: **Email (SMTP)**, a core plugin that delivers notifications by email through your SMTP
  server, with STARTTLS, TLS or none, for a relay on the local network. Recipients see only themselves. A mail
  server with a self-signed certificate works once its certificate is pasted under Trusted certificate.
- **[core]** Plugin API 7.25: `PluginManifest.events` (`EventSpec`), the events that a plugin publishes for
  notifications; `PluginManifest.notifier` (`NotifierSpec`, `AddressKind`); `Notifier.deliver(notification, to)`, which
  replaces `Notifier.notify(event)`: core never called that one, so no plugin could use it; `Notification` and
  `Urgency` in `majakka.core.models`; and `ctx.transports.send_mail()`, which sends an email through an SMTP server
  and checks its certificate, or trusts only the one given; `InputField(lines=...)`, a text setting of more than one
  line, for a certificate for instance.

## [0.1.97] - 2026-12-25

- **[modular:docker]** 0.1.14: **Newer images without pulling.** Containers and Services say when the registry has a
  newer image under the tag that a container runs, such as `latest` or `16` ("nginx:latest has a newer image in its
  registry"). Majakka compares the digest that the tag has in its registry now, from a HEAD request that downloads
  nothing and that Docker Hub does not count as a pull, with the digest of the image on the host. Any public
  registry with Docker's API, not only Docker Hub, GitHub and Quay. This completes Docker on the v0.4 roadmap.
- **[modular:docker]** A scan for CVEs no longer downloads the image to move to when it is the one that already
  runs: the same tag, unchanged in its registry. Before, Trivy read every such image from its registry on every scan.
- **[modular:docker]** An image counts as built on the host only if its compose service has `build`. Before, one whose
  name in the compose file had variables, such as `ghcr.io/goauthentik/server:${AUTHENTIK_TAG}`, counted as built,
  so its fixable CVEs said "rebuild" instead of looking at its registry.
- **[core]** Plugin API 7.24: `ApiResponse.headers`, the headers of an answer from `open_api()` or `open_web_api()`,
  by their names in lower case.

## [0.1.96] - 2026-12-25

- **[modular:namecheap]** A domain page opened before its records were read updates by itself once they are: the
  Add a record and Mail panels and the page of a record show that the records are being read, and load again until
  they are, instead of staying on "not read yet" (or "no longer there" for a record) until the page was reloaded.

## [0.1.95] - 2026-12-24

- **[core]** A **Links panel with only icon links** drops its title row (its icon, title and name) when it is
  resized too short or too narrow for it. The tools that show on hover keep their room in the corner: the first line
  of icons ends before them, or starts below them when no icon fits beside them. Such a panel can be made as narrow as one icon, down to a third of a column; other
  panels still stop at one column.
- **[core]** The tools in a panel's title bar and its search icon sit on the line of the title, with icons as tall as
  its letters, no longer between the title and the name below it. Until they show on hover they take no room, so
  the title is shortened only then.

## [0.1.93] - 2026-12-24

- **[core]** **User settings**, opened by clicking your name in the sidebar, in the same layout as Settings, for
  every role:
  - **Profile**: the name to show and an email address. Both come from the login method at sign-in (LDAP, OIDC and
    SAML already read an email attribute), and each can be changed, or left empty to use what sign-in tells. Shows
    the username, login method and role. A switch decides whether Majakka keeps what sign-in tells, or uses it only
    during the session.
  - **Picture**: click it to upload a PNG, JPEG, GIF or WebP of up to 512 kB, then cut out the square to show. It
    is shown in the sidebar in place of the initial, and served only to its owner.
  - **Personalization**, moved from Settings: dark or light and the theme colour, and **Use the default** to
    follow the default again.
  - **Your data**: everything Majakka keeps about the user (profile, what sign-in told, picture, look, choices on
    pages, panels, sidebar, table columns), each with a delete button, and **Delete everything**.
- **[core]** Settings › **Organization**, in Basics:
  - **User defaults**: the look that users get until they choose their own, in place of the button on
    Personalization.
  - **Logo**: an SVG, PNG, JPEG, GIF or WebP of up to 512 kB, shown in the sidebar below the user's name, as wide
    as the sidebar and no taller than the name. After choosing a file, cut out what to show in that shape, or use the
    whole picture. An SVG is checked as icons are.
  - **Email notifications**: which addresses notifications may go to: Any, the domain Majakka is served on (its
    address without the host name), or Specified, a comma-separated list of domains (with those below them). Users can only
    enter such an address in their profile.
- **[core]** Settings is now for read-write users only.
- **[core]** The sidebar scrolls as one, everything between its title and the user, in place of the plugin pages only.
- **[core]** Audit log: `account.edit` and `account.forget`. They name the fields changed, never their values.

## [0.1.91] - 2026-12-24

- **[core]** Settings are in groups: a box with only its title in the line around it, in the bright text colour, and
  what the group is for below the title. In every category of the system settings (such as Name, Schedule and time
  and Icons in General, Retention in Logs and jobs), of a host (Host, Metadata, the login of the OS type, Plugins;
  pinging is in Host, as a pair of Ping and Don't ping buttons, and Metadata has room for a map of the location) and of a plugin (Appearance, Hosts, Refresh). Each domain account is such a group.
- **[core]** Settings › General: **Host ping interval**, 1m, 5m, 1h or Disabled for all hosts, in place of every
  minute. A host's settings say how often, or that pinging is disabled.
- **[core]** Save and Cancel of every settings page are in a bar across the bottom of the card, as on the settings
  of a host. Authentication has one Save, for the session length and local sign-in.
- **[core]** Plugin API 7.23: `InputField.group`, the group of a setting in its category, and
  `PluginManifest.group_help`, what each group is for. A setting without a group is in a box with the title of its
  category.
- **[modular:apt]** 0.3.25, **[modular:msft_wu]** 0.1.3, **[modular:msft_dns]** 0.1.12, **[modular:msft_dhcp]** 0.1.6:
  their settings are in groups, such as Ping and Display.

## [0.1.90] - 2026-12-23

- **[modular:docker]** 0.1.13: after pulling new images and recreating the containers of a project, or of every
  project of a host, Majakka scans them for CVEs in a job of its own (the project's images, or the whole host), so
  the CVE columns are right at once. Only if the pull worked and the host is scanned.
- **[modular:docker]** Services on the page of a project: the start order only if a service depends on another; the
  table looks like Containers (state, name with its image, Exposed ports, CVEs, host, row buttons, selection),
  with Mounts, Variables and Restart hidden at first; a click on a service shows only it in CVEs and Best practice;
  the networks, volumes and secrets are counts with their names, below the table.
- **[core]** Plugin API 7.22: `WidgetSpec.page`, a widget about one of the plugin's pages, only on that page and
  given what follows "?" in its address through the new `Plugin.widget_view()`; `WidgetValue.total`, shown as
  "2 of 3"; the cell symbol `list`, for layout that is not urgent; `Form.inline`, one field with its button beside it;
  `PanelSpec.hide_tools`, the row with the search of its tables hidden at first.
- **[modular:docker]** The page of a project has three widgets at first: Running, CVEs and Fixable CVEs. Project
  settings, now Project Controls, no longer shows those numbers, and has its buttons in one row below its title,
  and a shorter name field with Update beside it in place of Update and Update and Restart. Best practice marks a
  matter of layout with a grey list, not a green check.
- **[modular:docker]** CVEs on the page of a project: **Fixable**, **No fix** and **All** buttons, at first Fixable
  (the CVEs that a newer image fixes); the version below the package; "N more" in Package fixed in, which names the newer image, such as nginx:1.27.4, for a fixable CVE without a
  fixed version; when it was
  scanned and the next scan as rounded times ("3 hours ago", "in 4 days"). Variables is now "Variables in .env file",
  with a search hidden at first; so is the search of Running vs compose file, with Show what is the same beside it.
  Services has a search, left of its buttons.
- **[core]** Column groups keep their lines when the column next to them is hidden, such as the line after CVEs in
  Docker's Services, whose next columns are hidden at first.
- **[core]** `Links.fit`: a list folded because the table was too wide shows as many as fit in its column before
  "N more", not only the first. In Docker's Containers, Exposed ports uses the room of its column.

## [0.1.89] - 2026-12-23

- **[core]** Jobs: buttons after the search show the jobs of the last 1d, 7d, 30d or 120d, or Show All. The table,
  the rings and the job widgets in the title bar all count the jobs of that time, which stays each user's own until
  they choose another: Show All at first. How long jobs are kept is now in the title bar of the panel.
- **[core]** A Done jobs widget: the jobs that succeeded. The Jobs page and the main page of every plugin have the
  Active, Failed and Done jobs widgets at first. On the pages of a plugin, the job widgets count only the jobs of that plugin, in the time the user chose
  on the Jobs page; on the dashboard, those of the last 24 hours.
- **[core]** Jobs in the sidebar shows how many jobs are running to the left of its spinner. The plugins keep only
  the spinner.
- **[core]** Links panels: the icon of a link is a link too. A link needs an icon, a title, or both: those with only
  an icon that are next to each other go side by side, as words, and wrap when the panel is narrower, with the
  subtitle as their tooltip. If such an icon is deleted, the link shows its address.
- **[core]** A Link widget on the pages of every plugin: while customizing, add it to the title bar and give it an
  icon, a text, or both, and the address they go to. A page can have several, each user their own, and the pencil
  on one changes it. The dashboard and other pages do not offer it.
- **[core]** Icons of your own can be uploaded as PNG too, of up to 74 kB, in Settings › General and with the
  arrow of any icon field. They keep their own colours.
- **[core]** Icons moved back to Settings › General, with their fields together in one part, without lines between
  them. Read-only users still add icons in any icon field. In Personalization, the theme colours are round again and
  take the room they need.
- **[core]** Plugin API 7.21: `InputField.buttons`, a `SELECT` field in `Table.filters` as a row of buttons, one
  pressed at a time.
- **[modular:apt]** 0.3.24: in By Host, the Security updates are Crit, High and ≤ Med, the updates whose worst CVE is
  below High or has no score, in place of Security, the count of all of them. With CVE lookups off, Security stays.
- **[modular:docker]** 0.1.12: Compose projects has a Restart button in each row, as on the page of a project.
- **[modular:docker]** 0.1.11: a project that does not run starts under the name `docker compose` gives it at the
  host (the file's `name:`, `COMPOSE_PROJECT_NAME` in `.env`, or its folder), not after its first service, so
  `docker compose up` and `down` in its folder reach its containers again. Restart creates the containers again
  under that name.

## [0.1.88] - 2026-12-23

- **[modular:docker]** 0.1.10: in Containers, the tag of each image is in the theme colour, and for a tag that is a
  version, such as 2026.11, the newest version in the registry if it is newer: "2026.11 and 2026.12.1 is the latest
  version available". Exposed ports shows all of a container's ports while the table fits in its panel, and only
  then the first and "N more".
- **[core]** Plugin API 7.20: `Cell.below_marked`, more of a cell's second line right after it, in the theme colour,
  and `Cell.below_after`, grey again after that;
  `Links.fit`, all links on one line while the table fits in its panel, and else only `shown` and "N more".

- **[core]** Settings › Basics › Personalization, which read-only users can open too:
  - Dark or light and the theme colour are now each user's own, moved here from General. Read-write users can make
    their choice the default for all users who have not chosen their own.
  - Upload or paste SVG icons, and see all that anyone uploaded, with the name to enter on hover. Read-write users can
    delete one: wherever it was used, for a plugin or in a Links panel, the usual icon comes back.

## [0.1.87] - 2026-12-23

- **[core]** When customizing a page, each panel to add has an icon before its title for what it shows: a ring, a
  table, a glance and so on. Plugins say it with `PanelSpec.kind`; without one, Majakka learns it once the panel has
  been shown.

- **[core]** Widgets: numbers in the title bar of a page, left of its buttons, as in a glance: a dim title and a
  bright integer below it. Add, remove and drag them while customizing the page, as panels. The dashboard has Hosts,
  Active jobs, Failed jobs and Plugins at first, in place of the Overview panel, which can still be added. Plugins offer their own with `PluginManifest.widgets` and
  `widget_value()` (plugin API 7.19).
- **[core]** Settings › General: choose dark or light, and the theme colour, for all users. Six colours to click, or
  any other as hex. On light pages the colour is shown a little darker, so that text in it can be read. Dark and amber
  stay the default.
- **[core]** Icons of your own: paste an SVG into any icon field, or upload one with the arrow beside it. Majakka
  checks it (no scripts, no links to other files), keeps it for all users as `my-<name>`, and offers it in the
  suggestions. An icon in one colour is drawn in the colour of the text, like those of Material Design Icons.
- **[core]** Hosts: an optional physical location under General, as free text. Majakka recognises `City, ST`,
  latitude and longitude, airport codes and plus codes, for later use, and says which one it found. In the API and
  to plugins as `Host.location` (plugin API 7.19).
- **[core]** Sidebar: when it is taller than the window, only Plugins scrolls, with a shade and an arrow where there
  is more. The section is called Plugins, not Plugin pages. The footer shows the commit Majakka was built from next to
  its version, as a link to it on GitHub, and Logs is there too, with the other small links, with `+` if there were changes not committed yet. `scripts/deploy-dev.sh`
  and the Dockerfile pass it in (`COMMIT` build argument, `MAJAKKA_COMMIT`).
- **[core]** The sidebar shows the turning blue circle on a plugin while one of its actions runs in a job, as it does
  on Jobs.
- **[core]** Every time on a page is in the browser's time zone, also those in text and tooltips that plugins write.
  Plugin API 7.19: `utc_text()` writes a time so, and the cell symbol `spinner` shows that something is being done.
- **[modular:apt]**, **[modular:msft_wu]** By Host: a host that an action works on has the turning blue circle and
  what is being done in its state column, in place of a line "In progress" above the table. Windows Update shows
  when an update was installed in local time, not as a date in UTC.
- **[modular:docker]** Fixable CVEs (w/Fix, and the ring Fixable CVEs per Project) are now those you can fix
  yourself: a scan also looks at the newest image you could move to, the newest tag in the same line of versions or
  else the same tag as it is in its registry now, and a CVE is fixable only if that image no longer has it. Of an
  image built on the host, those with a fixed package. The rest is No fix, also a fix that no published image has
  yet. The tooltips and the page of a project say what to do for each image: move to a tag, pull again, or rebuild.
  The column of package versions on the page of a project is now "Package fixed in".
- **[modular:docker]** The last and next CVE scan of a host are in the browser's time zone, not Majakka's.
- **[modular:apt]** The time a preview of an upgrade was made is in the browser's time zone, not UTC.
- **[modular:msft_dhcp]**, **[modular:msft_dns]** When a server last answered a ping is in the browser's time zone,
  with the time of day.

## [0.1.86] - 2026-12-23

### Added
- [modular:docker] Sev, first in the group CVEs of Compose projects, Containers and Hosts: a dot in the colour of the
  worst CVE of the row (red critical, orange high, yellow medium, blue low, green none). Hidden at first in Hosts.

## [0.1.85] - 2026-12-23

### Changed
- [modular:docker] On the Docker page, every panel follows every filter: a host, project or container chosen in a
  table or a ring narrows all the other tables and rings, such as the CVE rings to the host chosen. The panel that
  chose still shows all to choose from. Tables say so when another panel chose.

### Fixed
- [core] A ring no longer stays grey after a row of a table that chose one of its parts is clicked again.

## [0.1.84] - 2026-12-23

### Added
- [modular:docker] Fixable CVEs per Project: a ring of the CVEs of each compose project that a newer version of a
  package fixes, as in the column w/Fix. It is on the Docker page at first in place of CVEs per Project, which can still
  be added. The page's default layout is now Compose projects with the rings beside it, and Containers and Hosts below.

## [0.1.83] - 2026-12-23

### Added
- [core] Plugin API 7.18: in a `Links` cell, a `Link` without `href` is plain text; `Links(shown=...)` shows that many
  and then "N more", in place of as many as fit on two lines; and `Links(tooltip=...)` is shown on hover.

### Changed
- [modular:docker] Exposed ports are as narrow as they can be: "9301/tcp 1812/udp" for a TCP and a UDP port at most,
  and with more, the first and "N more"; all of them on hover.
- [core] The note of a table, such as which project it shows, is on a line of its own below the search, and stays when
  the search bar is hidden.

## [0.1.82] - 2026-12-23

### Changed
- [modular:docker] In Containers, Ports is now Exposed ports: only the ports of the host that a container publishes,
  each once and by protocol, such as "TCP 80, 443 · UDP 53", in place of all that Docker says, which is on hover.

## [0.1.81] - 2026-12-23

### Added
- [core] Every panel with a table has a magnifier in its title bar, next to the button that adds it to the dashboard,
  that hides or shows the row above its tables: the search, filters and buttons. As with the names of rings, each
  place of a panel keeps its own choice.

## [0.1.80] - 2026-12-23

### Added
- [modular:docker] `docker.update`: on one host, pull new images for every running compose project and recreate its
  containers whose image changed, and pull those of running containers outside projects (which use them once created
  again). A button in each row of Hosts starts it, after asking, and one beside it scans the host's images for CVEs.

### Changed
- [modular:docker] Hosts and Containers count CVEs as Compose projects does: a group, CVEs, of w/Fix and No fix, with
  how severe they are in the tooltips. Containers no longer has a dot in the colour of the worst CVE. In Hosts, the
  Docker and compose versions are on a second line, below the name, in place of a column of their own.

## [0.1.79] - 2026-12-23

### Changed
- [modular:docker] In Compose projects, the CVE column is now a group, CVEs, of two: w/Fix counts the CVEs that a newer
  version of a package fixes, and No fix those that no version fixes yet. Each CVE counts once, as fixed if any of its
  packages has a fix.

## [0.1.78] - 2026-12-23

### Added
- [core] Every panel with a ring, on the dashboard and on the pages of plugins, has a button next to the move and
  resize handles that puts the names and numbers of its parts in a legend beside the ring, as before, or on the ring
  itself. On the ring, it fills the panel, which can then be smaller. A part too small for its name and number shows
  only the number, and one too small for that nothing, but its tooltip still tells. Each place of a panel keeps its
  own choice: the same panel on the dashboard and on the page of its plugin can differ.

## [0.1.77] - 2026-12-23

### Added
- [modular:docker] A Hosts panel on the Docker page: every Docker host with its state, how many projects and
  containers run, its CVEs and its Docker and compose versions. Click a row to see only that host in the other
  tables, and again to see all. A menu shows all hosts or only those needing attention.

## [0.1.76] - 2026-12-23

### Fixed
- [core] When Majakka starts, jobs left queued or running are marked failed, with "Majakka restarted while it ran":
  no job runs across a restart, so they no longer show as running for ever. Their running step fails and later
  steps are skipped.

## [0.1.75] - 2026-12-22

### Added
- [modular:docker] 0.1.0: a new core plugin, Docker, for containers and compose projects on Linux hosts, over SSH,
  with the Docker logo as its icon. Rings show, by host, the projects and containers that run, and the running
  containers outside projects, and filter the tables by host. It lists every container, with a warning on those that
  run an older image than their image's name now has, to start, stop, restart (with docker compose if it is in a
  project), remove or see the log of, and every compose project: those that Docker knows, and those in the folders
  that each host has in its settings (one level deep, and without hidden folders unless chosen), with the services
  that run, and a power button that starts each with `docker compose up -d`. Restart is `down`, then `up -d`, so that
  a project runs as its file now says. A project is named by the `name:` in its file, or else after its first service,
  and renaming it writes the file. The page of a project shows the compose file, as it is or with its variables
  resolved, with secrets hidden. It shows its services and what they depend on, what runs next to what the file says,
  setting by setting, best practice, and the variables of its `.env` and env files. The page of a service sets its
  image and tag (chosen from the registry for Docker Hub, GitHub and Quay), restart policy, container name, ports,
  mounts and variables. Files are changed through forms, never edited as text: one change at a time, with comments and
  layout kept, checked by compose before it is written, and with a copy of the old file. A standard layout for a
  compose file is shown line by line, and applied only on request. Up, down, restart, pull, start, stop, remove and
  prune are actions for workflows. It finds CVEs in the images of containers, with their dependencies, by running
  Trivy in a container on each host that allows it in its settings, on a schedule of its own (at first Sundays at
  01:00) or on request: a dot in the colour of the worst CVE of each container, rings of the CVEs per project and
  per container, how many each project has, the high and critical ones of a project, and on its page a panel with
  its packages with CVEs, in place of Variables at first. A project's images can also be scanned alone, from its row or its page.
- [core] Plugin API 7.17: `Cell(info=...)`, an info icon (a circle with an i) after the text, with that as its
  tooltip; `Cell(below=...)`, small grey text on the second line of a row, which may run on below the cells to its
  right, with `below_more=...` after a bar in the theme colour, or `below_wraps=True` to show all of it, wrapped;
  `Table(sort=...)`, the column that a table is sorted by until a user sorts it; `Table(filters=...)`, buttons that
  are on or off, or menus, after its tools; `Cell(muted=True)` for a filter cell; `Text(code=True)`, text in a
  fixed-width font, such as a file; `Form(more=...)`, more buttons that send its fields, and `Form(instant=True)`,
  sent as soon as a field changes; `Button(outline=True)`, outlined in the theme colour; `Divider`, a line between the
  parts of a panel; `Stats(buttons=...)`, buttons to the right of the numbers; `Diff`, two versions of a text side by
  side as a diff shows them; `PanelContent(subtitle=...)`, small grey text after the title; and `ctx.time_zone()`,
  `check_cron` and `next_run`, for schedules of a plugin's own in Majakka's time zone; and a `bug` icon for buttons.
- [core] Jobs in the sidebar shows a spinning circle while jobs are queued or running.
- [core] Every button fills on hover: filled ones get lighter, and those without a fill get one, so it is clear
  what a click hits.
- [core] Diagrams: each column of boxes is as wide as its longest label, so labels are whole, and boxes have no
  tooltip. Tables with filters keep their search, tools and columns when the filters hide every row.
- [core] Dependency: ruamel.yaml, to change YAML files without losing their comments and layout.

## [0.1.74] - 2026-12-22

### Added
- [core] Hosts: a click on a tag shows only the hosts with that tag, and highlights it. A click on a highlighted tag
  shows all hosts again.
- [core] A Links panel can have its own subtitle, in place of Majakka Core, and its own icon, from the same sources as
  the icons of its links.
- [core] Roadmap items completed: plugin management in the web UI (enable, disable, the tag that claims hosts, the
  refresh schedule and the settings of each plugin); the system settings page for administrators; and fact gathering
  (OS and version, uptime, and whether login, sudo and ping work, given to plugins in `Host.facts`).
- [core] Plugin API 7.16: `Cell(hint=...)`, small grey text after the text; `Cell(to=..., to_href=...)`, what
  replaces the text, on a second line after an arrow; and `Table(lines=2)`, every row two lines tall.
- [modular:namecheap] 0.1.4: each row of Domains says when its records were last read ("Refreshed 5m ago"), and has
  a button at the end that reads them again.

### Changed
- [core] The Overview panel is tall enough for the line below each number. By Host of apt is as tall as its rows on
  the page of the plugin.
- [core] Screenshots in the README, made by `scripts/readme_screenshots.py` from a made-up lab.
- [core] A ring and its legend stay at the left of a wider panel, so that rings in panels above each other line up.
- [core] Jobs: the Status column comes first and shows only its icon; the id of a job is small and grey after its
  name.
- [modular:apt] 0.3.22: Updates and the packages of a host have one Version column, with the installed version and
  below it, after an arrow, the one available. Every row is two lines tall. By Host no longer says after the name of
  a host how many updates it has: its columns say that. In By Package, Remove unneeded packages is next to the search
  box, and asks first with the packages it removes from each host.

## [0.1.73] - 2026-12-22

### Added
- [core] The Jobs page has a Plugin column: the plugin that started each job, or Majakka Core. Above the table, four
  rings count the jobs by plugin, host, outcome and who requested them. A click on a part of one shows only those jobs
  in the table and the other rings. The table has a search box, and a hint says how long jobs are kept.
- [core] Jobs can be deleted after a number of days, as the logs can: Settings › Logging, "Keep jobs for". 0, the
  default, keeps them forever, as before. Jobs that are queued or running are never deleted.
- [core] Settings › Logging: the log level and how long the activity log, the audit log and jobs are kept, with the
  size of each on disk, how many entries it has and the oldest, and the size of the whole database.
- [core] Plugin API 7.15: `Table(note=...)`, a short hint after the search box and the tools of a table.
- [modular:namecheap] 0.1.3: a click on a part of Domain expiration shows only those domains in Domains.

### Changed
- [core] Session length moved from Settings › General to Settings › Authentication. The log level and the retention of
  the logs moved to Settings › Logging.

## [0.1.72] - 2026-12-22

### Added
- [core] **Patches available** on the Hosts page: a ring of the hosts by how many updates they have available to
  install, as in the Patches column. The five panels of the Hosts page fit on one row.
- [core] Add a panel: buttons next to the search show only the panels of the plugins chosen, by their icon. The name
  of the plugin shows when you point at one.

### Changed
- [core] On the dashboard, the title, icon and plugin name of a panel from a plugin link to the page of that plugin.

## [0.1.71] - 2026-12-22

### Added
- [core] Favorites: a star at the start of each row of the Hosts table marks the host as a favorite of the user.
  Favorites stay at the top of the table, in the order of the sort, and the star is filled in the theme colour.
- [core] Plugin API 7.14: `Table(favorites=True)` gives the rows of a table those stars. It needs `keys`, which are
  kept for each user. Read-only users can have favorites too.
- [modular:namecheap] 0.1.2: the domains of the Domains table can be favorites.
- [modular:msft_dns] 0.1.10: the zones of the Zones table can be favorites.

### Changed
- [core] The time next to a button in the tools of a table says how long ago it was, in one unit, and then when:
  "Refreshed 90 minutes ago, at 2026-12-22 14:36:19 CST".
- [modular:namecheap] Expiring domains is now **Domain expiration**, a ring of all domains. Those not set to auto-renew are red if they expire
  within 30 days (or have expired), orange in 31 to 90 days, and yellow later. Those set to auto-renew are green.

## [0.1.70] - 2026-12-22

### Added
- [modular:namecheap] 0.1.1: the panel **Expiring domains** shows at a glance how many domains that are not set to
  auto-renew expire within 30 days (red) and within 90 days (orange), with the first few names. It can also go on the
  dashboard.
- [core] Plugin API 7.13: `Table.tools` puts buttons about the whole table, such as one that reads it again, next to
  its search box, with the time it was last done in the browser's time zone. `Button(primary=True)` is in the theme
  colour, for the one thing to do next.

### Changed
- [modular:namecheap] The refresh buttons of Domains and Records are next to the search box, and say when the
  domains or records were last read, in the browser's time zone.
- [modular:namecheap] The column Auto-renew of the Domains table is a green check or a red cross.
- [modular:namecheap] The Domains table counts the records of each domain by type, in the group of columns Records:
  A, CNAME, TXT, MX, CAA and Other.
- [modular:namecheap] The panel Namecheap account has a Setup button in place of the link, shows whether the API key
  is set with a green check or a red cross, and no longer shows Majakka's address (the setup does).
- [modular:namecheap] The icon of the plugin is the Namecheap logo of Simple Icons (`si-namecheap`).

## [0.1.69] - 2026-12-22

### Added
- [modular:namecheap] 0.1.0: a new core plugin, **Namecheap DNS**, that shows, adds, changes and removes the public DNS
  records of the domains in a Namecheap account over its API, of all types (A, AAAA, ALIAS, CAA, CNAME, MX, MXE, NS,
  TXT, and the redirects URL, URL301 and FRAME). It uses no hosts. A setup page walks you through turning API access
  on, entering and saving the credentials, whitelisting Majakka's address, and testing them, in the sandbox first.
  Because Namecheap's `setHosts` replaces all records of a domain, every change reads all records again, writes
  nothing if they changed meanwhile or if anything in them is unknown, writes the whole list, and reads it back to
  check. Each job's output has all records before and after. Adding and removing a record can be workflow steps.
- [core] Plugin API 7.12: plugins can have secret settings, such as an API key. They are not in the database: each
  plugin has a vault of its own (`/data/plugin-vault/<id>/`) with a key of its own, so only that plugin can read
  them, with `ctx.secret(name)`. `ctx.save_setting_secret()` saves one, and a `Form` in a panel may have a one-line
  `SECRET` field for that. `ctx.save_settings()` changes some of the other settings. The settings page shows whether a
  secret is set, keeps it when left empty, and can clear it. Settings still cannot be SSH keys.
- [core] Plugin API 7.12: `ctx.transports.open_web_api(name)` opens the HTTPS API of a public service by its DNS name,
  for plugins that use no host. Its certificate must be one that the system trusts; addresses and names of local
  networks are refused.

### Changed
- [core] Secret names that start with `plugin.` or `plugin-vault` are refused as credentials of hosts, and never
  looked up as Docker secrets or variables.

## [0.1.68] - 2026-12-22

### Added
- [modular:npm] 0.1.0: new core plugin **Nginx Proxy Manager**. Add a host with the OS type
  Nginx Proxy Manager (admin email, password, port) to view all proxy hosts and SSL certificates
  over the NPM REST API. The **Proxy hosts** panel lists every proxy host across all NPM
  instances with its status, forward target and SSL certificate, and lets you enable or disable
  selected rows. The **Nginx Proxy Manager** panel shows totals and flags certificates that have
  expired or will expire within 30 days. The actions `npm.check`, `npm.enable` and
  `npm.disable` can also be used in workflows.
- [core] `HttpsApi.request()` now accepts a `json=` parameter to send a JSON body, used by the
  Nginx Proxy Manager plugin for its token endpoint.

## [0.1.67] - 2026-12-22

### Added
- [modular:proxmox] 0.1.13: a button in each row of a running guest opens its console in a window of its own: noVNC for
  virtual machines, and xterm.js for containers. It is the console of the web interface of Proxmox VE, so it asks you to
  sign in there, with your own account.
- [modular:proxmox] A click on the disc in the ISO column ejects the ISO image, after asking, or goes to a page with the
  ISO images on the storages of the host, to put one in the CD drive. The new action `pve.iso` does that, also in
  workflows. It needs the privilege `VM.Config.CDROM`: create a new API token with the key in Proxmox hosts.
- [modular:proxmox] The guests table has the columns **IP address**, with the addresses that the QEMU guest agent or
  Proxmox VE says a running guest has, and **Agent**, whether the guest agent is turned on in a virtual machine. Asking
  the agent needs the privilege `VM.GuestAgent.Audit`, or `VM.Monitor` before Proxmox VE 9.
- [core] Plugin API 7.11: `Cell.window` opens a link in a window of its own; a cell with a `symbol` can be a link; the
  symbol `console`, and the button icon `disc`. `Table.groups` puts columns that belong together in a band of colour,
  with the title of the group above them. A panel with `PanelSpec(usual=False)` is not on its page at first, but users
  can add it there.
- [modular:msft_wu] A new layout at first: the rings Security and Updates by Type on the left, By Host beside them, and
  By Update below, down to the bottom of the window. The rings Updates by Host and Updates by OS can be added when you
  customize the page.
- [modular:msft_wu] [modular:apt] [modular:proxmox] Sizes are whole numbers with their unit in each row, such as
  22 MB, and the columns are called Size: in By Update and on the page of a host of Windows Update, in the packages
  of a host of apt, and in the ISO images of Proxmox VE. Something with a size is never shown as 0.
- [modular:apt] By Host shows Security, Crit and High as **Security updates**, and Major, Minor, Patch and Other as
  **Version change**, each in a band of its own colour.

### Changed
- [modular:proxmox] CPUs of virtual machines show as all of them, with sockets and cores, such as 12(2,6). The column
  **RAM** has whole GB, such as 8 GB. Network is hidden at first, and Name is as narrow as its content, where Network
  and IP address take the rest.
- [modular:proxmox] A click on a host in **Proxmox hosts** chooses it, as in Windows DNS and DHCP. The rings, the guests,
  storage and networking on the same page are about that host, the first one at first.
- [modular:proxmox] **Storage** has a bar of how full each one is, yellow from 75% and red from 95% (before: 80% and
  90%). Used and Size are in whole GB, such as 732 GB. Host, Type, Status and Shared are hidden at first.
- [modular:proxmox] The rings Virtual machines and Containers have Running in green and Stopped in red. A ring of
  something wanted and something not is green and red in every plugin.
- [modular:apt] 0.3.21: the column **Security** in By Host counts the updates that are labeled as security or resolve a
  CVE, as the Security ring and the columns Crit and High do. Before, it counted only those from a security suite, so
  fixes from Proxmox VE or a -updates suite that name CVEs were left out.
- [modular:msft_wu] 0.1.1: the column **Auto install** in By Host shows the schedule itself, such as "every Tuesday at
  2am" or "first Sunday of the month at 1am", and the time until the next install as its tooltip.
- [modular:msft_dns] [modular:msft_dhcp] New layouts at first: on the main pages and the page of a zone or scope, the
  largest table takes most of the width, with the other panels beside it.

## [0.1.66] - 2026-12-22

### Added
- [modular:apt] 0.3.20: two buttons in By Host upgrade all updates of a host, with apt upgrade or apt full-upgrade. Each
  goes to a page that simulates it first, and shows what would be upgraded, newly installed, removed and kept back, to
  run it or cancel.
- [modular:apt] The available version of an update links to its changelog, where apt knows one.
- [core] Plugin API 7.10: the button icon `upgrade_full`.

### Changed
- [core] Panels are resized in steps of a third of a column or row, where it was a half. The grid has sixths, so the
  halves of sizes that were chosen before still fit.
- [core] Links with scores, such as CVEs, are side by side on up to two lines. With more, the first line shows what
  fits, and the second a toggle with how many more there are.
- [modular:apt] Proxmox VE hosts always use full-upgrade: `apt.apply` with all updates and without removals runs it.
- [modular:apt] In By Package, Package, Installed and Available are as narrow as their content, and CVEs takes the rest.

## [0.1.65] - 2026-12-21

### Added
- [modular:msft_wu] 0.1.0: new core plugin **Windows Update**, the Windows counterpart of apt. It reads the pending and
  installed updates of Windows hosts over WinRM, with their MSRC severity, classification, CVEs and links to Microsoft,
  and installs all, only security, or chosen updates, with a restart if allowed. Windows does not let a remote session
  install, so a one-off scheduled task of SYSTEM does that, and reports its steps in HKLM. It reads the schedule of
  automatic installs from Group Policy or the host, and shows when the next one is. Rings by severity, type, host and
  OS, By Host, By Update, a page for each host, and the data points of core. The CVEs that Windows lists for an update
  get their CVSS scores from cve.org and the NVD, as in apt, with a copy of apt's lookup: plugins share no code.

- [core] The panel **Important CVEs** on the Hosts page: a ring of the hosts with Critical or High security updates, by
  how many they have of both, from the data that plugins report. It is on the dashboard too, until a user changes that.

- [core] Plugin API 7.9: `Cell(muted=True)` is grey, for a value that is not its own, and `Cell(tooltip=...)` has text on
  hover.
- [modular:msft_dhcp] 0.1.4: in Scopes, DNS servers and routers that a scope inherits from the server are grey, with
  "Inherited from <server>" on hover. The server's router option is read too.

### Changed
- [core] The columns CVE 7+ and CVE 9+ of the Hosts table are now Crit and High. High no longer counts the Critical
  ones: each column has one severity.
- [modular:apt] 0.3.19: the same in By Host: Crit and High, each with one severity, and clicking one filters By Package
  by that severity only.

## [0.1.64] - 2026-12-21

### Added
- [core] Plugin API 7.8: `Cell(dot=True, color=...)` gives a dot one of the colours of `Chart.colors` in place of that
  of its status. Within one status, dots sort by that colour.
- [modular:apt] The Status dot in By Host has the colour of the most severe pending update, as in the Security ring:
  red, orange, yellow, green or grey. It is blue if no update is about security, and green if there are none.

## [0.1.63] - 2026-12-21

### Added
- [core] Plugin API 7.7: `Chart(colors=[...])` gives the parts of a ring colours of the theme that mean something:
  red, orange, yellow, green, blue or grey.
- [modular:apt] The Security ring is coloured by severity: red for Critical, orange for High, yellow for Medium, green
  for Low and grey for Unknown.

### Changed
- [core] Columns of numbers and status circles in the tables of panels are as narrow as they can be, so that columns of
  text get the rest. The sort arrow takes no room of its own, so there is less space between columns.
- [core] A cell with a list of links shows two lines: both links, or one and the others folded under "more".

## [0.1.62] - 2026-12-21

### Added
- [modular:apt] The By Host table has the columns CVE 7+ and CVE 9+, after Security: the updates that fix a CVE with
  at least that CVSS score. Numbers above 0 are orange, and a click filters the By Package table by them. A second
  click shows all again.
- [core] Plugin API 7.6: a `Cell` with a `filter` can have a `status`, which colours its text. A click elsewhere in a
  row only chooses its filter if the row has no other.

### Changed
- [core] The Hosts table has CVE 7+ and CVE 9+ in place of CVEs.

## [0.1.61] - 2026-12-21

### Fixed
- [core] Panels that fit their content resize like the others: a drag starts from the size they have, without a jump,
  and every step can be chosen, their usual size too. A double-click on the corner fits them to their content again.

### Changed
- [core] Plugins table: Name and the other short columns are as narrow as their content allows, and Description gives
  up its width for them.

## [0.1.60] - 2026-12-21

### Changed
- [core] The Patches and CVEs columns of the Hosts table are right after Name. Each number links to the page of the
  plugin that reported it (the one with the most, if several did), and CVEs are orange when there are any.

## [0.1.59] - 2026-12-21

### Added
- [core] Data enrichment can be turned off for a plugin, or for single data points, in Data Enrichment of its settings.
- [core] The settings of a host have Data Enrichment: the data points that plugins provided for it, from which plugin,
  whether each is used, and the totals.
- [core] The Hosts table has the columns Patches (updates available) and CVEs (updates that fix a Critical or High CVE),
  each only while a plugin provides that data and it is used.

### Changed
- [core] The settings of a host are in categories, as those of plugins: General, Login, Plugins, Data Enrichment and SSH
  host key.
- [core] Settings pages of hosts and plugins have Save and Cancel in the bottom-left corner, below all categories,
  and Delete at the right.
- [modular:msft_dhcp] A DNS search list can be changed where the server defines option 119 as String: Majakka writes
  the domains as text, as the value has them now, and no longer refuses.
- [core] The button of a form panel is in its bottom-left corner, below the fields. The form panels of msft_dhcp and
  msft_dns grow to fit their form.
- [core] The Hosts table shows - instead of n/a where something does not apply, as the host key of Windows hosts.

## [0.1.58] - 2026-12-21

### Changed
- [core] The column titles of a table in a panel stay at its top while it scrolls.
- [modular:proxmox] 0.1.12: the ISO column shows a disc, green if an image is in the drive and grey if not.

### Added
- [core] Plugin API 7.5: `Cell(symbol=...)`, a symbol in place of the text, such as a disc.

## [0.1.57] - 2026-12-21

### Added
- [modular:msft_dhcp] 0.1.2: a pencil for each of the server options (DNS servers, DNS domain, DNS search list) opens a
  page to change it on that server.

## [0.1.56] - 2026-12-21

### Added
- [core] Data enrichment, Plugin API 7.4: a few data points that core defines, the same for every OS (updates, and
  security updates by CVSS severity). Plugins name those they report in `enriches` and report them with `ctx.enrich`.
  Core keeps them, adds up those of the plugins that use a host, and gives the sums as `host.facts["data"]`. The settings
  page of each plugin has a category Data Enrichment.
- [modular:apt] 0.3.15: reports the updates of each host, and the security updates by CVSS severity.

### Changed
- [core] "Actions Provided" on the settings page of a plugin is now "Actions Available".

## [0.1.55] - 2026-12-21

### Changed
- [modular:msft_dhcp] 0.1.1: scopes are shown as networks, such as 192.0.2.0/24. "In use" is a bar, orange from 80% and
  red from 90%. The table of scopes has columns for DNS servers and routers, shows the description and hides the failover
  partner until it is turned on. The pencil to edit a scope is now on the page of the scope, in DHCP servers.
- [modular:msft_dhcp] The DNS search list (option 119) of a scope: a column, which is hidden until turned on, and a
  field to add or change it. Majakka defines the option on the server if it is not.
- [modular:msft_dhcp] The panels Server options, and Options on the page of a scope, with the DNS servers, DNS domain and
  DNS search list.

### Added
- [core] Plugin API 7.3: `Cell(meter=...)`, a bar that shows how full something is.

## [0.1.54] - 2026-12-21

### Added
- [modular:apt] 0.3.14: a column with the CVEs that each update resolves, with links to OpenCVE and their CVSS scores. They
  come from the changelogs of the packages, and the scores from cve.org and the NVD. A setting turns this off.
- [modular:apt] The ring **Security** shows the updates that are labeled as security or resolve a CVE, by the CVSS score of
  the worst one: critical, high, medium, low or unknown.
- [core] Checking the box of a plugin on the page of a host adds its tag, and clearing it removes the tag.
- [core] Plugin API 7.2: `Links` and `Link` for table cells with several links, each with a pill before it.

## [0.1.53] - 2026-12-21

### Added
- [modular:msft_dhcp] 0.1.0: new core plugin **Windows DHCP**. It shows the scopes of Windows DHCP servers, how full they
  are, and their leases and reservations. It adds, changes, activates, deactivates and removes scopes, adds, changes and
  removes reservations, turns leases into reservations, and pings the addresses in use. For scopes in failover, it finds
  the partner by itself, makes changes on both servers, and shows and fixes differences between them. Only IPv4.

## [0.1.52] - 2026-12-21

### Added
- [core] Plugin API 7.1: `InputField(presets={"1m": 60})` for links that fill in a setting of a plugin.
- [modular:msft_dns] 0.1.9: the time between pings is a setting, in seconds, with links for 1m, 1h, 6h and 24h. New entries
  and changed settings no longer wait for the next round.
- [core] While you edit the sidebar, each entry that can move has an eye to hide it or show it again, and hidden ones are
  there too. For a plugin this is the same as the eye on the Plugins page, so for all users. The others are only for you.
- [core] How you sort a table is kept, also after you sign out. **Reset to default** in the menu of its columns undoes it.

### Changed
- [core] In the settings of every plugin, its actions have a category of their own, **Actions Provided**. A line separates
  the categories that all plugins have from those of the plugin.
- [core] Columns with a fixed width are never wider than their title and content, also if all others are hidden.
- [modular:msft_dns] Delete zone says that it deletes the zone on the chosen server, and that Active Directory syncs this
  to the others.

## [0.1.51] - 2026-12-21

### Added
- [core] The Plugins page has a search box, totals at the top, and a column with the size of each plugin: its files and what
  it keeps in the database.
- [core] Plugin API: `Table(picks=[Pick(...)])` for buttons that show and select certain rows, and the icon `stop_now`.
- [modular:apt] 0.3.13: **Select all security updates** in By Package shows only those and selects them, in place of the
  button that installed them all at once.
- [modular:proxmox] 0.1.11: a button in the row of each guest to force it to stop.

### Changed
- [core] **Breaking:** plugin API 7.0. The short name of a plugin only has lower case letters and hyphens. A plugin with
  another one does not load, and neither does one for API 6.
- [core] One page **Logs** in place of Activity log and Audit log, with a button to filter on each. They are still stored
  apart, and how long to keep them is now under Settings → General.
- [core] Windows Server versions are shorter and have the release, such as "Server 2025 24H2", once a host is refreshed.
- [core] The titles of pages about one thing say what it is, with its name in the theme colour: "Host web-01".
- [modular:proxmox] Proxmox is a core plugin, with the short name `pve`. New log entries start with that. **State** is
  between the ID and the name of a guest.
- [modular:apt] The short name is `apt`.

## [0.1.50] - 2026-12-21

### Changed
- [core] Tables show the arrow of their order from the start, not only after a click on a title. The arrow always has
  its room, so columns keep their width.
- [modular:msft_dns] 0.1.7: zones are sorted by type and then by name, and entries by name.

## [0.1.49] - 2026-12-21

### Added
- [core] The settings page of a plugin has categories, as the settings of Majakka do: Summary, Hosts and Refresh, and
  those of the plugin. Save and Cancel are at the top, and go back to where you came from.
- [core] You can choose another icon for a plugin, for all users, on its settings page or with
  `PUT /api/plugins/{id}/icon`.
- [core] Plugin API 6.18 (additive): `InputField(category=...)` for the settings of a plugin, and `Text(hint=True)`.

### Changed
- [modular:msft_dns] 0.1.6: a zone is deleted on its own page, in the new panel **Delete zone**, and no longer in the table
  of zones. The table of entries starts with the type, and the name and the value are as wide as they need.

### Fixed
- [core] The order of columns is kept for those that a table does not have at the moment, such as **Last reply** in a zone
  that cannot be pinged, when you move others.

## [0.1.48] - 2026-12-21

### Added
- [core] Plugin API 6.17 (additive): in forms of panels, fields can depend on a choice with `when`, change their example
  with `placeholders`, and be `narrow`. Buttons that are on can have a `status` and a `note`.

### Changed
- [modular:msft_dns] 0.1.5: a click anywhere in the row of a server chooses it. This works for all rows that are a filter.
- [modular:msft_dns] For entries, the columns Status and Ping are one. The power button is green if the entry answers, and
  orange with a "!" if not.
- [modular:msft_dns] In **Add an entry**, the box for the value shows an example for the chosen type, and the choice to ping
  is next to the button, only for A entries in zones that are pinged.
- [modular:msft_dns] The zones have their columns in another order, with Dynamic updates shown by default. That one now
  says "Nonsecure and Secure", with spaces.

## [0.1.47] - 2026-12-21

### Added
- [modular:msft_dns] 0.1.4: buttons above the zones to show only Forward, Reverse or Forwarder ones.
- [core] Plugin API 6.16 (additive): buttons can have the icon `power`, be on or off, and be disabled, and the title of a
  page can end with a value from its address, with `PageSpec(about=...)`.

### Changed
- [modular:msft_dns] A power button in the column Ping turns the pings of a zone or an entry on or off, in place of the
  buttons above the tables. It is disabled for what cannot be pinged, and for the entries of a zone that is not pinged.
- [modular:msft_dns] The page of a zone has the name of the zone in its title.
- [modular:msft_dns] "Kept in" is now "Replicated to". New zones are always in Active Directory. A workflow that adds a
  zone in a file on the server no longer works: choose where to replicate the zone to.
- [core] In the panels of plugins, the button of a form with three or more fields is below them.

## [0.1.46] - 2026-12-21

### Added
- [core] Plugin API 6.15 (additive): on the pages of a plugin, a panel can be as low as its content allows, or as high as
  the rest of the window, with `PanelSpec(fit="height")` and `fit="window"`. Users can still give it another size.

### Changed
- [modular:msft_dns] 0.1.3: by default, the panels at the top are only as high as they need to be, and the table of zones
  or entries takes the rest of the window.

## [0.1.45] - 2026-12-21

### Added
- [modular:msft_dns] 0.1.2: the page of a zone has the DNS servers that have this zone, to switch between them.
- [modular:msft_dns] On the dashboard, the panel **Zones** can be added more than once, each for a server of its own.
- [core] Plugin API 6.14 (additive): a panel can change its title with `PanelContent(title=...)`, and a table cell can be
  a filter with `Cell(filter=..., value=..., chosen=...)`.

### Changed
- [modular:msft_dns] **Zones** and **Add a zone** are about one server at a time, which is chosen in **DNS servers** and
  named in their titles. The servers and the forms to add something are now at the top of the pages.

## [0.1.44] - 2026-12-21

### Added
- [modular:msft_dns] 0.1.1: the setting **Hide system zones and entries**, which is on by default. It shows only A and
  PTR entries, and hides zones and names that start with `_`, DomainDnsZones and ForestDnsZones.

### Changed
- [modular:msft_dns] Only A entries are pinged.

## [0.1.43] - 2026-12-21

### Added
- [modular:msft_dns] 0.1.0: new core plugin Windows DNS. It shows the zones and entries of Windows DNS servers, and adds,
  changes and removes them. A bubble shows whether each entry answers to ping, and if not, when it last did. Pings can be
  turned off for the plugin, a zone or an entry.
- [core] Plugins can have settings of their own on their settings page. Changes are in the audit log.
- [core] Plugin API 6.13 (additive): `PluginManifest.settings` with `ctx.settings()`, `ctx.ping()`, `ctx.store` for the
  little that a plugin cannot read again, and the icon `pencil` for buttons.

### Fixed
- [core] Two writes at the same moment to a new key in the cache of a plugin no longer fail.

## [0.1.42] - 2026-12-20

### Changed
- [core] Links are put in order by dragging them, or with the arrow keys, like panels and columns.

## [0.1.41] - 2026-12-20

### Added
- [core] The panels to add to the dashboard or a page can be searched by title, plugin and description.
- [core] Links panel for the dashboard, for links to other websites and tools. The pencil in the panel opens a page to
  set its title and its links, each with a text, and optionally a subtitle and an icon from Material Design Icons
  (`mdi-XX`), Simple Icons (`si-XX`) or selfh.st/icons (`sh-XX`), which are suggested while you type. Links open in a
  new tab. Everyone has their own.

## [0.1.40] - 2026-12-20

### Added
- [modular:apt] 0.3.12: By Host shows the logo of the OS before the name of each host.
- [core] Plugin API 6.12 (additive): a table cell can show the logo of the OS of a host, with `Cell(os_logo=host.id)`.

### Changed
- [modular:proxmox] 0.1.10: in the table of virtual machines and containers, ISO is to the left of Network.

## [0.1.39] - 2026-12-20

### Added
- [core] The page to add a Windows host offers the domain accounts that other hosts use, and chooses the one that fits
  the address. Majakka then tries it at once, and says so if it cannot sign in.
- [core] The list of hosts shows the logo of each OS.
- [core] Plugin API 6.11 (additive): an OS type can have a logo, with `OSTypeSpec(logo=...)`.
- [modular:proxmox] Proxmox hosts have the Proxmox logo.

## [0.1.38] - 2026-12-20

### Added
- [core] Windows hosts can use a domain account that exists already. With the login of a temporary administrator,
  Majakka gives it access on the host: remote management, and the local Administrators group if you choose that. Without
  one, it only checks that the account works. A domain account that Majakka uses on one host is offered for the next ones
  in the same domain.
- [core] **Settings → Domain accounts** changes the password of a Windows domain account for all hosts that use it at
  once, after trying it on one of them.

### Changed
- [core] Rings are in the middle of their panel, with as much space above as below.

## [0.1.37] - 2026-12-20

### Changed
- [core] If Majakka cannot connect to WinRM, it says why in plain words: refused, no answer, unknown name or a
  certificate that is not trusted. The page to create a service account on Windows has the steps and commands to give
  Majakka access, for the connection that the host is set to.
- [modular:proxmox] 0.1.8: Networking shows only the names of the guests on a bridge, without their VLANs, as it does
  for the interfaces of VLANs.

## [0.1.36] - 2026-12-20

### Fixed
- [modular:proxmox] 0.1.7: Networking did not show bridges, and so no guests on them, because Proxmox VE hides them from
  a token without the privilege `SDN.Audit`. New tokens have it. For hosts with an older one, the panel asks you to
  create a new token with the key in the panel Proxmox hosts.

### Changed
- [modular:proxmox] 0.1.7: Networking also shows guests on the interface for their VLAN, such as vmbr0.10.

## [0.1.35] - 2026-12-20

### Changed
- [modular:proxmox] 0.1.6: The table of virtual machines and containers shows the column RAM (GB) by default.
  A guest that is starting or stopping has a clock as its status, with the details as its tooltip.
  ID has a fixed width too.
- [core] Columns with a fixed width are only as wide as their title and content need, in the tables of panels and on
  Hosts and Plugins. Plugins list them in `Table(fixed=[...])`, which replaces `Table(widths={...})` of 0.1.34.

## [0.1.34] - 2026-12-20

### Added
- [core] Plugin API 6.10 (additive): filters that are on or off can be buttons, with `Filters(buttons=True)`, and
  columns of tables can have a fixed width, with `Table(widths={...})`.
- [modular:proxmox] 0.1.5: Networking shows which virtual machines and containers use each interface, with their VLAN.
- [modular:proxmox] 0.1.5: The table of virtual machines and containers has the columns Network, with the bridges and
  VLANs of each guest, and ISO, which shows whether an ISO image or CD is in its drive.

### Changed
- [modular:proxmox] 0.1.5: Networking has the buttons Active (on at first), With IP and Assigned to VM in place of the
  checkbox. The columns Address, Gateway and Ports are hidden by default.
- [modular:proxmox] 0.1.5: Type, Status, Uptime, CPUs, RAM and ISO have a fixed width in the table of virtual machines
  and containers. "Memory size (GB)" is now called "RAM (GB)".

### Fixed
- [core] The test of service accounts on real machines (`scripts/deploy-dev.sh bootstrap`) could not fetch their host keys.

## [0.1.33] - 2026-12-20

### Changed
- [modular:proxmox] 0.1.4: Networking shows only the interfaces that are active, unless you select "Show inactive ones too".

## [0.1.32] - 2026-12-20

### Added
- [core] Plugin API 6.9 (additive): a table cell can show only the icon of its status, with `Cell(icon=True)`.
- [core] The columns of every table can be dragged into another order, in the menu that chooses them. The arrow keys work
  too. It has a button "Reset to default", for the order and for which columns are shown.

### Changed
- [modular:proxmox] 0.1.3: the status of a guest is a green check or a red X, with the text as its tooltip. The type of a
  container is LXC, CPUs are whole numbers, and the ID is the first column.

## [0.1.31] - 2026-12-20

### Added
- [core] Plugin API 6.8 (additive): an OS type can say how to read the name and version of the OS, with
  `OSTypeSpec.read_os`. Majakka reads it along with its own check, and gives all plugins the result in `host.facts["os"]`.
- [core] Ring graphs show as many items as fit in the panel, up to the eight colors that can be told apart, and one part for
  all others. A larger panel shows more, and a smaller one less, so that nothing is cut off and no scroll bar is needed.

### Changed
- [core] Plugin API 6.8: a ring takes any number of parts. If it is a filter, `chosen_keys()` says what was chosen, which can
  be all that did not fit.
- [core] After creating a service account, the uptime and OS of the host are read at once.
- [modular:apt] 0.3.11: the OS of a host, also to know if it can have Ubuntu Pro, is always the one that Majakka found.
- [modular:proxmox] 0.1.2: the version of a host is the one that Majakka found. Proxmox hosts shows how many virtual machines
  and containers run on each, such as 17 (of 27).

### Removed
- [modular:proxmox] 0.1.2: the use of CPU and memory by hosts and guests. Majakka does not monitor performance.

### Fixed
- [core] [modular:proxmox] Proxmox hosts were shown as Debian on the Hosts page and the dashboard. This is for hosts with the OS type
  Proxmox: one that was added as Linux is still Debian, until its OS type is changed.

## [0.1.30] - 2026-12-20

### Changed
- [modular:proxmox] 0.1.1: the numbers of running and stopped virtual machines and containers are ring graphs. A click on
  a part shows only those guests in the table, and a second click shows all again.
- [modular:proxmox] 0.1.1: with only one Proxmox host, the column Host is hidden by default in the tables of guests,
  storage and networking.
- [modular:apt] The long name of the plugin is Apt Packages. It was Debian APT.
- [core] [modular:apt] 0.3.10: ring graphs show the top five, and one part for all others.

## [0.1.29] - 2026-12-20

### Added
- [modular:proxmox] 0.1.0: Proxmox VE. A page with the number of running and stopped virtual machines and containers,
  the version and uptime of each host, all guests with buttons to start, stop and restart them, storage and networking.
  It adds the OS type Proxmox, and uses the Proxmox VE API. Majakka creates the API token for that itself, with its
  service account, and stores it encrypted. The apt plugin works on these hosts too, if you select it there.
- [core] Plugin API 6.7 (additive): the HTTPS API of a host with `ctx.transports.open_api()`, also with a self-signed
  certificate that is known; `ctx.save_secret()` for a secret that a plugin made on a host; service accounts for the OS types
  of plugins (`OSTypeSpec.service_account`, `LINUX`); and the button icons `key`, `restart` and `stop`.
- [core] Creating a service account can install sudo if it is missing, on systems with apt. Off unless you select it.

### Changed
- [core] A plugin with `uses_hosts` uses all hosts with an OS type that it adds, without a tag.
- [core] A host whose OS type changes to one with the same kind of login keeps its credentials.
- [core] Two numbers in a narrow panel are next to each other.
- [core] After creating a service account, the plugins of the host read it at once instead of with the next refresh.

## [0.1.28] - 2026-12-20

### Changed
- [core] Creating a service account on a Linux host: administrator access (sudo) is now selected by default on the page.
  If it is off, the message afterwards says that the account was created without sudo. The API default is still off.

## [0.1.27] - 2026-12-20

### Added
- [modular:apt] 0.3.9: install packages on several hosts at once. Select hosts in By Host and enter what to look for. A new
  page shows what was found, and what would be installed on each host, with all dependencies. Hosts that differ are
  split into as few groups as there are outcomes, to install, search again or cancel for each.
- [core] Plugin API 6.6 (additive): plugins can have more pages (`PluginManifest.pages`, `PanelSpec.page`), go to a page
  after a button (`ActionResult.href`), ask for values next to the buttons for selected rows (`Table.fields`), and load a
  panel again soon while something is going on (`PanelContent.reload_seconds`).

### Changed
- [modular:apt] 0.3.9: Updates by OS has a part for each version, such as Ubuntu 22.04 and Ubuntu 24.04. It is wider by
  default, and the tables below are as wide as the rings together.
- [core] Hosts at a glance has no green check when every host answers, only a red mark when one does not.

### Removed
- [modular:apt] 0.3.9: the panel Install apt packages. Use By Host, or the action `apt.install` in a workflow.
- [modular:apt] 0.3.9: the lines "Not read yet" below the rings, By Host and By Package. The status in By Host still says it.

### Fixed
- [core] The outline of a focused search box at the top of a panel was cut off.

## [0.1.26] - 2026-12-20

### Added
- [core] The table on the Hosts page grows with its hosts until the bottom of the window, and then scrolls below its
  column titles. Drag its corner for another height, which the browser remembers, and double-click to fit the window again.

## [0.1.25] - 2026-12-20

### Added
- [core] Plugin API 6.5 (additive): the width and height of a `PanelSpec` can be halves, such as 2.5.

### Changed
- [core] New default layout of the Hosts page: smaller panels, so that the table is higher up. Layouts that users
  changed stay as they are, here and on the apt page.
- [modular:apt] 0.3.8: new default layout: smaller rings, and lower tables that are as wide as the rings together.

## [0.1.24] - 2026-12-20

### Added
- [core] Plugin API 6.4 (additive): plugins get what Majakka knows about a host in `Host.facts`: the name and version of
  its OS, when it started, whether the login and sudo work, and whether it answers to a ping.
- [core] The Hosts page has panels above the table: the number of hosts and how many are unreachable, a ring of their
  operating systems, and a ring of how many hosts use each plugin. They can be moved, resized, customized and added to
  the dashboard, as on the pages of plugins.
- [core] The legend of a ring shows the number of each part.

### Fixed
- [modular:apt] 0.3.7: Updates by OS showed "Not known" until a host was read again. It now uses the OS that is on the
  Hosts page.

## [0.1.23] - 2026-12-20

### Added
- [core] A panel can start a new row, also if it would fit on the one before: drag it below a row, between two, or to the
  start of one. With the keyboard, press Enter on its handle.
- [core] Every table can be sorted: click the title of a column, and again for the other direction. An arrow shows which.
- [core] Plugin API 6.3 (additive): `Cell.note` is plain text after the link in a table cell, and buttons can have the
  icon `upgrade`.
- [core] The pages of plugins have Customize, as the dashboard does: remove panels and add them again, give them a
  title and settings, or go back to the default. Panels work the same on both, also when a plugin has new ones.
- [modular:apt] 0.3.6: two more rings, Updates by Host and Updates by OS (such as Debian, Ubuntu or Proxmox VE). All
  rings filter both By Host and By Package. The four fit on one row by default.

### Changed
- [core] The sizes of panels go in steps that are half as large. Sizes that were saved stay the same.
- [core] The button to add a panel to the dashboard has an icon that shows the dashboard, with a plus.
- [core] The legend of a ring is on its right again. Panels with graphs never scroll: they cannot be made smaller than
  the graphs need, and on a small screen the graphs shrink.
- [modular:apt] 0.3.6: in the table By Host, only the name of the host is a link, not the number of updates.
- [modular:apt] The button to upgrade a package shows a package with an arrow up, not a download.
- [modular:apt] By Package has a button in each row to upgrade that package on that host. The filter by host and the
  buttons Check for updates, Upgrade and Full upgrade are gone. To upgrade everything on a host, use the action
  `apt.apply` in a workflow.

## [0.1.22] - 2026-12-20

### Added
- [modular:apt] 0.3.5: a page for each host, with all of its packages and their updates. Each package with an update has
  a button to upgrade it. Packages are also removed here. The names of hosts on the apt page link to it.
- [core] Plugin API 6.2 (additive): with `PanelSpec.per_host`, a plugin has a page for each of its hosts, at
  `/plugins/<plugin>/hosts/<host>`. With `PluginManifest.customizable=False`, users cannot move or resize the panels
  on its pages.
- [core] Panels on the pages of plugins have a button to add them to the dashboard. Plugins can keep a panel off the
  dashboard with `PanelSpec.dashboard=False`, also in plugin API 6.2.
- [core] The sidebar has a link to the documentation for authors of plugins, below the API docs.
- [core] Panels on the pages of plugins can be moved. Each user has their own order.

### Changed
- [core] Panels always have a handle to drag them by, also on the dashboard, where a move is saved at once without
  clicking Customize.
- [modular:apt] The panel apt updates is now called By Package. It has a row for each host that can upgrade a package,
  and selected updates are only installed on the host in their row.
- [modular:apt] The table By Host shows the number of updates as "(2 to upgrade)".

### Removed
- [modular:apt] The panel Installed apt packages, also from dashboards. The page of each host replaces it.
- [modular:apt] The panel apt hosts, also from dashboards.
- [modular:apt] By Package and Install apt packages are only on the apt page, and no longer on dashboards.

## [0.1.21] - 2026-12-20

### Added
- [core] Every table has a button at the end of the column titles to choose which columns to show. Each user has their own
  choice, which is kept for the next visit.
- [core] Plugins can read their data about the hosts again regularly: along with the host refresh, or on their own schedule,
  which users set on the settings page of the plugin, as in crontab. Also in the API as `PUT /api/plugins/{id}/refresh`.
- [modular:apt] 0.3.4: the installed packages and pending updates are read along with the host refresh, without refreshing
  the package lists. The settings page has a field for another schedule.
- [core] Plugin API 6.1 (additive): `Table.hidden` names the columns of a table that are hidden until a user turns them on,
  and `PluginManifest.refresh` the action that reads the hosts again.

### Changed
- [core] The table on the Plugins page has the descriptions and the actions again, hidden until you turn them on.
- [core] The Hosts page has one column Login in place of Svc Acct and Sudo/Admin. It is yellow if the account can sign in
  but has no sudo or administrator rights, with the reason in the tooltip.
- [core] The activity log has a column Host, with the name of the host for jobs too. For more than one host it has their
  number, with a link to the job. The page of a job names its hosts and options.
- [core] The titles of pages below another one start with a link back to it, such as Activity log › Check for updates. From
  a job, that is the page you came from, with its search and filters.
- [core] Table columns that show a status circle or a number are centered, also in the panels of plugins.
- [core] On the settings page of a plugin, the link to the source is under the author, and the actions are collapsed.

## [0.1.20] - 2026-12-20

### Added
- [core] Plugin API 6.0 (breaking): every plugin has to name its `author` in the manifest. Plugins written for
  API 5 do not load until they have one, and `api_version="6.0"`.
- [core] Also new in API 6.0: buttons in the rows of a table, the time of the last run in the tooltip of a button
  (`Button.last`), and panels that shrink to their content (`PanelSpec.fit`).
- [core] Every plugin has a settings page, also one without settings or that is disabled. It starts with a summary: the
  description, author, source and actions. Read-only users can open it too.
- [core] The Plugins page has a button for each plugin to show it in the sidebar or not, for all users. Also in the API as
  `PUT /api/plugins/{id}/sidebar`.

### Changed
- [core] The Plugins page shows the author of each plugin in place of its tier, or "core". The descriptions and actions are
  on the settings pages.
- [core] The panels on the dashboard can be resized at any time, as on the pages of plugins.
- [core] The button to collapse the sidebar is at its top. A collapsed sidebar opens over the page while the mouse is in it.
- [core] The button to sign out is next to the name of the user. If the full name does not fit, only the given name is shown.
- [modular:apt] 0.3.3: the table of pending updates is called By Host and is only as large as its content. The number of
  updates is next to the name of the host. Each host has its own button to check for updates, with the time of the last
  check as its tooltip, in place of the button for all hosts.

### Removed
- [modular:apt] The filters above that table. The rings still filter it.

## [0.1.19] - 2026-12-20

### Added
- [core] The panels on the page of a plugin can be resized, by their corner or with the arrow keys. Each user has their own
  sizes, saved at once. A double click on the corner brings back the usual size.

### Changed
- [modular:apt] 0.3.2: the rings no longer have a subtitle.

## [0.1.18] - 2026-12-19

### Added
- [core] The Hosts page shows the uptime of each Linux and Windows host, as it was when last read. Also in the API, as
  `uptime`.
- [core] All hosts are refreshed regularly: whether Majakka can sign in and use sudo, the uptime and the OS version. By
  default that is daily at 1:00. The schedule under Settings, General is a crontab expression, with at least 15 minutes between two runs.
- [core] The Hosts page shows the name and version of the OS, such as Ubuntu 24.04 or Windows 11 26H2, in place of the OS
  type. Also in the API, as `os`.
- [core] For Windows hosts, the Hosts page shows whether the account is an administrator. The column is now Sudo/Admin.
- [core] Time zone for that schedule, under Settings, General. It is UTC until you change it.

### Changed
- [core] The button to test access to a host is now a refresh button, and also reads its uptime and OS version.
- [core] The legend of a ring chart is below it, without numbers. They are in the tooltip of each part.
- [modular:apt] 0.3.1: the panels with rings are called Security and Update Type, and the
  plugin is called Debian APT, or APT for short. Its actions are still named `apt.check` and so on in the logs.
- [core] On the dashboard, the name of the plugin is below the title of each of its panels.
- [core] The sidebar shows the long name of a plugin if it fits, and otherwise the short one. Short names are in lower
  case in the names of actions.

### Removed
- [core] The option to show a chart as a table.

## [0.1.17] - 2026-12-19

### Added
- [core] Panels can be on a dashboard more than once, each with its own title and settings, if the plugin allows it. For
  example one for all hosts, and one for those with the tag `critical`.
- [modular:apt] 0.3.0: an overview at the top of the page, also for the dashboard: rings of the pending updates, by
  security and by major, minor or patch, and the number of hosts with updates. A click on a ring filters the table of hosts
  below. That table now has a status, the size of the updates, and whether Ubuntu Pro is enabled on Ubuntu hosts.
- [core] Plugin API 5.2 (additive): ring charts that can be filters (`Chart`), filters that panels share
  (`PanelSpec.shares`), panel settings (`PanelSpec.settings`, `multiple`), dots in tables (`Cell.dot`), and buttons with
  an icon (`Button.icon`).
- [core] Access can be tested for one host, with a button in its row on the Hosts page, or in the API with
  `POST /api/hosts/{id}/test-access`.
- [core] The sidebar can be put in an order of one's own, with the pencil at its top: drag the entries, or use the arrow
  keys. Entries stay in their section, the dashboard stays first, and the System section does not change. Each user has
  their own order.
- [core] Each plugin that ships with Majakka has a README.

### Changed
- [core] The activity log is in the System section of the sidebar, above the audit log.
- [core] Many buttons are icons now, with their name as a tooltip, such as a pencil to customize the dashboard.
- [core] The lists of jobs show the name of the host if there is only one.
- [core] Names in tables are no longer bold. On the Plugins page, the short name is below the long one.
- [core] The Plugins page has one table for all plugins. The column Enabled shows the state with an icon, which also
  changes it. The column Source links to the source of the plugin (`PluginManifest.source_url`, new in API 5.2).
- [core] The button to refresh the inventory is only shown if a plugin provides hosts, such as Static inventory.

### Removed
- [core] The button to test access to all hosts at once. The API still has it.

## [0.1.16] - 2026-12-19

### Added
- [modular:apt] 0.2.0: now a core plugin. Its page lists the installed packages of one host or all, with search, and can
  install, update and remove packages, all or a selection. New actions, also for workflows: `apt.list`, `apt.install`,
  `apt.remove` and `apt.autoremove`. `apt.apply` can do a full upgrade, one without removals, or only security updates.
  Everything that changes a host can be simulated first. The package lists are kept after a restart.
- [core] Plugins can be enabled and disabled on the Plugins page, at once and without a restart. Also in the API as
  `PUT /api/plugins/{id}/enabled`. `plugins.enabled` and `plugins.disabled` in `majakka.yaml` are taken over once, and
  are not read after that.
- [core] Plugin API 5.1. Plugins can start their own actions as jobs (`ctx.start_job`), keep data that they can read
  again (`ctx.cache`), and use forms, filters, and tables with search, pages and a selection in their panels.

### Changed
- [core] Only plugins that ship with Majakka can be core. One from elsewhere that says so is shown as modular, and a
  plugin with the id of a core plugin does not load. Plugins with their own id can do the same work as a core plugin, also
  under the same short name if the core plugin is disabled.
- [modular:apt] Installing only some updates no longer removes other packages for it: it fails instead.

### Fixed
- [modular:apt] `security_only` in a job to apply updates was ignored, and installed all updates.
- [core] A plugin without a manifest could keep Majakka from starting.

## [0.1.15] - 2026-12-19

### Changed
- [core] All times in the web UI are in the browser's time zone: also those of jobs, SSH host keys, the last sign-in of
  users, the panels of plugins, and the tooltips on the Hosts page. The logs no longer show UTC when you hover over a
  time. The API still returns UTC.

## [0.1.14] - 2026-12-19

### Added
- [core] The title and subtitle in the sidebar can be changed under Settings, General. Empty fields bring back the
  defaults. The sign-in page shows the title too.

### Changed
- [core] The Hosts page shows the host key like the service account and sudo, next to them: a green circle if a key is
  trusted, a red one if the host presented another key, `?` if none is trusted yet, `off` if checking is off, and `n/a`
  where there is no SSH. The three columns have the same width.
- [core] The logo in the sidebar is as high as the title and subtitle together.

## [0.1.13] - 2026-12-19

Plugins from elsewhere must be updated: they need an icon now.

### Added
- [core] The Hosts page shows whether sudo works for Majakka's account on each Linux host. **Test access** tests it
  too. Windows hosts show `n/a`. In the API as `sudo_status`.

### Changed
- [core] The results for the service account and sudo are the last known state: they are kept after a restart. If a
  later attempt cannot tell, such as when the host is out of reach, the earlier result stays and the attempt is added to
  its tooltip. A changed login or address starts over.
- [core] The Hosts page shows the plugins of a host by their icons. The sidebar and the Plugins page have them too.
- [core] `POST /api/hosts/test-access` returns `login` and `sudo` for each host.
- [core] Plugin API 5.0: `icon` is required in the manifest. It takes SVG shapes on a 24x24 grid.
- [modular:apt] 0.1.5: has an icon.
- [modular:static_inventory] 0.1.4: has an icon.

## [0.1.12] - 2026-12-19

### Added
- [core] The Hosts page shows whether Majakka's service account works on each host: a green circle if it can sign in, a
  red one if the host refused the login, and `?` if that is not known, such as when the host is out of reach. Types of
  host without such an account show `n/a`. Every sign-in updates it, and **Test access** tests all hosts. Results are
  not kept after a restart. Also in the API as `access_status`, and `POST /api/hosts/test-access`.

### Changed
- [core] Adding a host in the web UI fetches its SSH host key and asks you to confirm it.
- [core] Deleting a host, or changing its address, also deletes its stored SSH host keys, so that they must be
  confirmed again. They stay if another host has the same address. The `known_hosts` file is not changed.
- [core] SSH host keys are on the page of each host, under **Advanced**, instead of in Settings. This is also where you
  import and delete them. Read-only users no longer see Settings, as nothing there is for them.
- [core] The Hosts page no longer has an update check or checkboxes to select hosts. What a plugin does is on the
  plugin's own page.
- [modular:apt] 0.1.4: its page has a button that checks all of its hosts for updates. Workflows can still check
  only some hosts.

## [0.1.11] - 2026-12-19

Back up `/data` before this upgrade. Existing data is converted at the first start, and
older versions cannot read it afterwards. Scripts that use the API and plugins from
elsewhere must be updated.

### Added
- [core] Workflows: plugin actions on one or more hosts, in an order you choose. Drag them from a searchable list.
  A value entered in one step is filled in where a later step needs the same, and can still be changed. If a step
  fails, the rest is skipped. Also as `/api/workflows`, with the available actions in `/api/actions`.
- [core] Activity log: what Majakka and its plugins did to hosts, with one entry per host. It has its own retention
  limit. Read-only users can see it, without client addresses. Also as `/api/activity`.
- [core] Plugins can add a page with their panels to the sidebar.
- [core] The form of a host shows which plugins are selected by a tag, while you type.

### Changed
- [core] "Targets" are now called hosts, and their "kind" is the OS type. In the API, `/api/targets` is now
  `/api/hosts`, `/api/target-kinds` is `/api/os-types`, `kind` of a host is `os_type`, and `targets` of a job is
  `hosts`. `inventory.yaml` uses `hosts:` and `os_type:`, and the old names still work.
- [core] The audit log only has changes to Majakka and sign-ins. Existing entries about actions on
  hosts move to the activity log.
- [core] Log entries have short names such as `host.add`, and those of plugins are named after the plugin and its
  action, such as `apt.check`. Existing entries are renamed. In the API, the filter `category` is now `area`.
- [core] A plugin has one tag that claims hosts instead of several. If you had set more, the first one stays, and the
  plugin is ticked on the hosts that had another. `PUT /api/plugins/<id>/target-tags` is now `/api/plugins/<id>/tag`.
- [core] Plugin API 4.0. The manifest has `short_name` and `long_name` instead of `name`, and lists all `actions`.
  `Target` is now `Host`, `ctx.targets()` is `ctx.hosts()`, `uses_targets` is `uses_hosts`, `suggested_tag` is
  `default_tag`, `target_kinds` is `os_types`, `TargetKindSpec` is `OSTypeSpec`, and `KindField` is `InputField`. New are `run_action()`,
  `ctx.record()` and `sidebar`. Plugins written for 3.x do not load until they are updated.
- [modular:apt] 0.1.3: checking and installing updates can be used in workflows. Has a page in the sidebar.
- [modular:static_inventory] 0.1.3: reads the new names in `inventory.yaml`.

## [0.1.10] - 2026-12-19

### Added
- [core] Majakka can create its own service account on Linux and Windows targets, when you add a target or later.
  You give it an administrator's login, which is used once and never stored. It creates the account, with
  administrator access if you choose so, generates a password (and an SSH key on Linux), checks that the new login
  works, and saves it encrypted. Also as `POST /api/targets/<id>/bootstrap`.
- [core] Plugins can run PowerShell on Windows targets with `ctx.transports`, over WinRM. Windows targets have a
  choice between HTTP with message encryption and HTTPS. Plugin API 3.1 (additive).
- [core] `sudo` on Linux targets gets the account's password if it asks for it. `NOPASSWD` is no longer needed.

### Changed
- [core] Connections with a saved key or password no longer also offer keys of the user that runs Majakka.

## [0.1.9] - 2026-12-19

### Added
- [core] "Used by" on a target chooses which plugins use it. The target list and API show the result.
- [core] Settings page per plugin, with the tags whose targets it uses automatically. Also as
  `PUT /api/plugins/<id>/target-tags`. A plugin can suggest a tag, which applies until you change the tags.
- [core] Plugins get their targets with `ctx.targets()`.

### Changed
- [core] The form to add or change a target is much more compact.
- [core] Plugin API 3.0. Plugins that work with targets declare `uses_targets` in their manifest, and optionally
  `suggested_tag`. Patch providers and health checkers do not load without it. Jobs only use a plugin for the
  targets it is chosen for.
- [modular:apt] 0.1.2: suggests the tag `apt`, and can be used for other targets too.

## [0.1.8] - 2026-12-19

### Added
- [core] Targets have a kind that decides which settings they need. Linux takes an SSH username with a private key
  or password, Windows takes a username and password for the WinRM API (no plugin uses it yet).
- [core] Plugins can add target kinds with their own settings (`target_kinds` in the manifest).
  `GET /api/target-kinds` lists the available ones.
- [core] SSH keys and passwords of targets are entered in the web UI or API and stored encrypted, apart from those
  of login methods. `secret:<name>` uses a Docker secret instead.
- [core] Ping: each target has a yes/no choice, and the target list and API show whether it answers.

### Changed
- [core] Plugin API 2.0. `TargetKind` is gone and `Target.kind` is the id of a kind. `Target` has the new fields
  `ping`, `settings` and `secret_refs`. Plugins written for 1.x must be updated, and do not load until then.
- [core] `/api/targets` takes `address`, `ping` and `settings` instead of `connection`. `ping` is required.
- [core] Existing targets become Linux or Windows targets, with ping off and their groups added to their tags.
- [modular:static_inventory] 0.1.2: the former kinds in `inventory.yaml` are read as Linux or Windows.

### Removed
- [core] Groups of targets defined in Majakka. Use tags.

### Security
- [core] API errors about invalid input no longer repeat the input, which can hold a password.

## [0.1.7] - 2026-12-19

### Changed
- [core] Authentication and Host keys are sections of the Settings page instead of entries in the sidebar. Their
  forms show the settings menu too. Each user sees the sections their role can open.

## [0.1.6] - 2026-12-19

### Added
- [core] Session length and log level on the Settings page. Changes apply at once and are in the audit log.
- [core] The Settings page has a menu of sections, and shows one compact section at a time.

### Removed
- [core] The settings `MAJAKKA_SESSION_HOURS` and `MAJAKKA_LOG_LEVEL`, also as `session_hours` and `log_level`
  in `majakka.yaml`. Their values are taken over at the first start of this version, and they can then be removed.

### Security
- [core] Debug logging no longer includes database parameters or HTTP headers from libraries.

## [0.1.5] - 2026-12-19

### Added
- [core] Settings page, for read-write users. It sets which reverse proxies are trusted to pass on the client
  address, and shows how Majakka sees your own connection. Changes apply at once and are in the audit log.

### Removed
- [core] The environment variable `FORWARDED_ALLOW_IPS`. Its value is taken over at the first start of this
  version, and it can then be removed from `.env`.

## [0.1.4] - 2026-12-18

### Added
- [core] SSH host keys in the web UI and API. A target's host key page fetches its key, shows the fingerprint
  and warns if it has changed; accept it there. The Host keys page imports `known_hosts` or `ssh-keyscan`
  output. Stored keys are used instead of the `known_hosts` file, which is now optional.
- [core] Host key checking can be turned off per target (`verify_host_key` in its connection).
  Plugin API 1.3 (additive).

### Changed
- [core] A connection refused because of its host key says so, and where to check it.
- [core] Changes to the `known_hosts` file apply without a restart, also when it did not exist at startup.

## [0.1.3] - 2026-12-18

### Added
- [core] Targets are added, changed and deleted on the Targets page, or with `POST`, `PUT` and `DELETE` on
  `/api/targets`. They are stored in the database, and changes to them are in the audit log.

### Changed
- [modular:static_inventory] The YAML inventory file is optional. Its targets still work, and are read-only.
- [core] The API docs link is at the bottom of the sidebar, above the GitHub link.
- [core] Behind a reverse proxy, the audit log and the sign-in lockout use the client address from
  `X-Forwarded-For` without any setup, as long as the proxy connects from a private or loopback address.
  `FORWARDED_ALLOW_IPS` is now only needed for other proxies or a chain of them.
- [core] The audit log page shows times in the browser's time zone. Hover over a time to see it in UTC.

## [0.1.2] - 2026-12-18

### Added
- [core] Toasts for plugins: `ctx.toast()` from anywhere, or the result of a panel button. The plugin
  chooses transient (fades) or persistent (stays on every page until the user dismisses it).
  Plugin API 1.2 (additive).

### Changed
- [core] Messages such as "Dashboard saved." are toasts in the corner of the page. Errors stay until dismissed.

### Fixed
- [core] Requests a page makes in the background no longer rewrite the session cookie, which could
  have undone a sign-out that happened at the same moment.

## [0.1.1] - 2026-12-18

### Added
- [core] Dashboard made of panels. Plugins declare panels in their manifest, with a minimum width, and
  return text, numbers, tables, charts, diagrams or action buttons for Majakka to draw. Each user picks
  their own panels and arranges and resizes them by drag and drop or keyboard. Plugin API 1.1 (additive).
- [core] Built-in dashboard panels: overview, recent jobs, and targets with a refresh button.
- [modular:apt] Dashboard panel with the updates found by the latest check of each target.

### Changed
- [core] The dashboard's fixed tiles and job list are now panels.
- Versions are tracked: every functional change raises the third number.

## [0.1.0] - 2026-12-18

### Added
- [core] Project skeleton: Python 3.12 / FastAPI app, Dockerfile, example Docker Compose deployment.
- [core] Plugin system: discovery through the `majakka.plugins` entry points and a drop-in
  `/plugins` directory. Includes manifests (core vs modular tier), plugin API versioning,
  dependency ordering, and isolation of plugins that fail to load.
- [core] Capability interfaces: `InventorySource`, `PatchProvider`, `HealthChecker`, `Notifier`.
- [core] `SecretStore`: resolves secrets by reference from Docker secrets or the environment,
  with redaction.
- [core] SSH transport (asyncssh) that requires host-key verification.
- [core] In-process job engine with bounded concurrency, job records, and an event bus.
- [core] REST API: `/api/health`, `/api/plugins`, `/api/targets`, `/api/jobs`.
- [core] Bundled `static_inventory` plugin (YAML inventory).
- [modular:apt] First `apt` patch provider (check and apply over SSH).
- Repository guardrails: `.gitignore`, `.dockerignore`, `.claudeignore`, Claude Code deny rules,
  pre-commit with gitleaks, a private-string blocklist hook, and CI.
- [core] Authentication: every page and API call now needs a signed-in user (`/api/health` excepted).
- [core] LDAP sign-in with **Active Directory** (sAMAccountName/UPN, nested groups, disabled
  accounts refused) and **Generic LDAP** presets, server failover, and a *Test connection* tool.
- [core] LDAP **Discover**: finds domain controllers from DNS SRV records, reads the base DN from
  the RootDSE, and picks LDAPS or StartTLS, pre-filling the form for review.
- [core] OpenID Connect sign-in (code flow + PKCE) with Generic, Authentik and Entra ID presets.
- [core] SAML 2.0 sign-in (signed assertions, IdP metadata import, SP metadata endpoint) with
  Generic, Authentik and Entra ID presets;
  the Docker image ships the native xmlsec library.
- [core] Authentik blueprints: OIDC and SAML login methods made with the Authentik preset
  ask for the Authentik host, build the discovery or metadata URL from it, and offer a
  downloadable blueprint that creates the Authentik provider and application. It holds no
  secrets and needs no API token. The page also shows the admin how to import it.
- [core] Guided sign-in setup in the wizard and under Authentication: choose LDAP, OIDC or SAML,
  then the provider. Authentik is set up with a blueprint and LDAP / Active Directory with
  discovery; both are checked before they are enabled. The full forms are under **Advanced**.
- [core] Majakka's public address can be set in the web UI. It takes precedence over
  `MAJAKKA_BASE_URL`, so sign-in URLs are right behind a reverse proxy.
- [core] RBAC: read-only and read-write roles mapped from groups; the higher role wins.
- [core] Local accounts as fallback, with break-glass accounts and a "break-glass only" mode.
  At least one read-write break-glass account always remains.
- [core] First-run setup wizard, gated by a one-time setup token from the container log.
- [core] Web UI for login methods, role mappings and local accounts.
- [core] Web UI shell: full-width layout with a sidebar that collapses to icons (the choice is
  remembered), and a default dark theme built on CSS variables.
- [core] Dashboard, Targets, Jobs and Plugins pages. Read-write users can refresh the inventory
  and start an update check from the Targets page.
- [core] Encrypted secret vault for secrets entered in the UI; `majakka_secret_key` master key.
- [core] Sign-in throttling, CSRF tokens on every form, signed sessions, security headers.
- [core] Database migrations (Alembic), applied at startup. Databases made before this keep their data.
- [core] Audit log of sign-ins, jobs, inventory refreshes and every change to accounts, login methods
  and settings, with the user and network address. The page (read-write users) has search, the log's
  size on disk and the retention limit, 90 days by default. Also at `GET /api/audit`.
- `scripts/factory-reset.sh`: wipe a Compose deployment's data and return to the first-run wizard.

### Fixed
- [core] The compose example's published-port variable (`MAJAKKA_PORT`) also moved the app's
  listen port inside the container, so the port mapping pointed at nothing. It is now
  `MAJAKKA_PUBLISH_PORT` (and `MAJAKKA_PUBLISH_ADDR`), and the internal port is pinned to 8080.
