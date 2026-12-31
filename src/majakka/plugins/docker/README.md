# Docker

Controls the containers on Linux hosts, and manages compose projects: starts, stops and updates
them, shows their services, compares what runs with the compose file, and changes the compose file
and its env files for you, one setting at a time. It is a core plugin: it ships with Majakka, and
can be disabled.

There is no file editor. Every change goes through a form or a button, and the plugin writes the
file: it reads the file again, makes that one change, lets compose check the result, and only then
writes it. Comments, the order of keys, quotes and indentation stay as they were.

## What you need

- A Linux host with SSH access and a login in Majakka, with Docker and the compose plugin
  (`docker compose`, version 2). The old `docker-compose` (version 1) is not used.
- A user in the `docker` group, or sudo: the plugin uses sudo by itself when Docker refuses the user,
  and to write a file that the user cannot write. See
  [host prerequisites](../../../../docs/plugins.md#host-prerequisites-ssh-based-providers).
- To find CVEs: internet access from the host, to pull the Trivy image (`aquasec/trivy`, about 100 MB,
  once) and its database of vulnerabilities, which Trivy keeps in the Docker volume `majakka-trivy`.
  Turn it off in the host's Docker settings to never run it there.
- The plugin selected on the host, or its tag on the host. The tag is `docker`, until you change it
  under **Plugins → Settings**.

## Where projects come from

A compose project is one compose file. The plugin finds them in two places:

- the projects that Docker knows, running or stopped (`docker compose ls --all`);
- the files named `compose.yaml`, `compose.yml`, `docker-compose.yaml` or `docker-compose.yml` in the
  **Folders with compose files** of the host, and one level of folders in them, such as
  `/opt/web/compose.yaml`. That is `/opt, /srv` at first. Folders whose names start with a dot are
  left out, unless **Ignore hidden folders** is off.

These are settings of each host, in its details: click the name of a host in a table.

## The details of a host

Click the name of a host to open its **Host details** drawer. Above the group of Docker, there are two others:

- **Orphaned volumes and images** (folded at first): the volumes and images that no container uses, running or stopped, and
  that belong to no compose project. What a project that is down still needs is not there: volumes that Docker labelled
  with its name, or that its compose file names, and the images in that file or built for it. If an image in the file has
  a variable, only what is before the variable counts. While scans for CVEs are on, what Trivy needs is not there either.
  The plugin only finds the projects described above, so check that nothing else needs a volume before you remove it.
- **Cron jobs for Docker**: the cron jobs that run the command `docker` or `docker-compose`, also after something such as
  `sudo` or `&&`, or that run a shell script by its full path that does. A path or name with "docker" in it, such as in
  `restic backup /opt/docker`, does not count. They come from `/etc/crontab`, `/etc/cron.d`, `/etc/cron.hourly` and the like, and the crontabs of
  all users. Without sudo, only that of Majakka's login is read. Other jobs never leave the host. What looks like a
  secret in a command is hidden.

The group of Docker has:

| Panel | What it does |
|---|---|
| Status | When its images were last scanned for CVEs and will be next, and where Docker sends the logs of containers. **Scan for CVEs now** starts a scan |

Below that are the settings of the host:

- **Project storage**: **Folders with compose files**, separated by commas; **Ignore hidden folders**; and **Preferred project folder**, where the projects of the host should be. Majakka looks for projects there too, and can move those that are elsewhere into it, see [Moving a project](#moving-a-project). Saving other folders reads the host again.
- **CVE scanning**: **Scan images for CVEs** (on at first) lets Majakka run Trivy in a container on the host, and **When to scan** says when, as in crontab, in Majakka's time zone: at first `0 1 * * 0`, Sundays at 01:00.
- **Syslog**: whether Docker sends the logs of containers to a syslog server, see below. If you choose to restart Docker now, it asks first.

### Moving a project

The page of a project that is not in the **Preferred project folder** says so. To move it, edit the project
and choose the new folder under **Location**. You can give the folder another name: `/opt/web` becomes `/srv/stacks/web`. Everything in its folder moves along. It needs root or sudo. A project that runs is stopped
(`docker compose down`), and started again in the new folder under the same name, so it keeps its named volumes. One that
does not run stays stopped.

- Before anything stops, the plugin checks that the folder can be moved: that it holds only this project, that no other
  container uses it, that it is not the home folder of a user, that nothing is mounted in it, that nothing is at the new
  place yet, and that there is enough space.
- After the move, compose has to read the same configuration as before, with the new folder in place of the old one. A
  path such as `../shared`, or `/opt/web/data` written in full, does not move along: change it in the file first.
- Compose names a project after its folder if its file has no `name:`. If the new folder has another name, the plugin writes
  the old name of the project to the file, so that it keeps its volumes.
- If that or anything else fails, the plugin puts the folder back and starts the project again.
- To another file system, the folder is copied, and the old one is only removed once the project started.
- A project that Majakka itself runs in is not moved.
- Steps of workflows, and scripts and timers on the host, that name the old folder need the new one.

### Container logs to syslog

**Syslog** sets the log driver of Docker itself, in `/etc/docker/daemon.json` on the host: the server, protocol, port,
facility, format and tag. It needs root or sudo. Only `log-driver` and `log-opts` change, and the rest of the file stays.

- Docker checks the new file before it is written (version 23 and newer). The old one is kept as
  `/etc/docker/daemon.json.majakka-backup`.
- It applies once **Docker restarts**, and only to containers created after that. **Restart Docker now** does the first:
  it stops every container, unless Docker has live restore, and only those with a restart policy start again. If Docker
  does not start with the new file, the plugin puts the old one back. Restart a project to create its containers again.
- Where Majakka itself runs in Docker on the host, it does not restart Docker, as it would stop halfway: do that on the
  host.
- With TCP and TLS, Docker cannot start a container while the server cannot be reached. UDP does not have that problem.
- Options that syslog does not know, such as `max-size`, are taken out, as containers could not be created with them.
  When you turn syslog off again, those of the drivers `json-file` and `local` come back.
- It is not possible where Docker runs without root, reads another file, or is started with `--log-driver` or
  `--log-opt`: the panel then says so.

**The name of a project** is the `name:` in its compose file. If the file has none, the plugin
calls it after its first service, and an info icon after the name says that it should get one.
Renaming a project writes the new `name:` to the file, and can stop the project and start it again
under the new name. Docker may run a project under another name (that of its folder, when the file
had no name): commands use that name while it runs.

The plugin starts a project that is not running under the name `docker compose` gives it at the
host: the `name:` in the file, the `COMPOSE_PROJECT_NAME` of its `.env`, or else its folder. So
`docker compose up` and `down` in its folder still reach the containers that the plugin started.
Restart creates the containers again under that name, also those of a project that ran as another.

## The page

| Panel | What it does |
|---|---|
| Hosts | Every Docker host: a dot for its state (red if it cannot be read or a container fails, orange without the compose plugin), its name (a link to [its details](#the-details-of-a-host)) with its Docker and compose versions below it, how many compose projects and containers run of how many, how many CVEs the images of its containers have, each once, under CVEs (Sev, w/Fix and No fix, as in Compose projects; Sev hidden at first in Hosts), and when it was read. A button with a bug scans its images for CVEs now, and one with an arrow pulls new images for everything that runs and recreates the containers of its projects whose image changed (`docker.update`), after asking, and then scans the host for CVEs. A click on a row, but not on its link, shows only that host in Containers and Compose projects, as the rings do, and a second click all again. A menu next to the search shows all hosts or only those needing attention |
| Running Projects, Running Containers, Containers Outside Projects | Three rings, by host: how many compose projects run (with at least one running container), how many containers run, and how many running containers are in no project. Click a host to see only it in Containers and Compose projects, and again to see all. Only Running Projects is on the page at first. |
| Fixable CVEs per Project, CVEs per Project, CVEs per Container | Rings of the CVEs found in images, each CVE once: those of each compose project that you can fix (as in w/Fix), all those of each project, and those of each container. Click a project to see only its containers, or a container to see only it, and again to see all. Only Fixable CVEs per Project is on the page at first |
| Containers | A host that could not be read says why. Every container of every host, on two lines: its state as a dot, name (with an info icon if the container runs an older image than its name now has, after a pull or a build: create it again to use the new one), and below it the image, with its tag in the theme colour and, for a tag that is a version, the newest version in the registry if it is newer ("2026.11 and 2026.12.1 is the latest version available"), and whether the registry has a newer image under the same tag ("latest has a newer image in its registry", see **Newer images** below), Exposed ports (the ports of the host that it publishes, each once, such as "9301/tcp 1812/udp": all of them while the table fits in its panel, and if it would not, as many as fit in the column and "N more" on the same line, for the longest lists first; all of them on hover), the CVEs of its image under CVEs (Sev, w/Fix and No fix, as in Compose projects; Sev hidden at first in Hosts; how severe they are in the tooltips, and "?" if it could not be scanned), its project (a link to its page), and host. Buttons in each row start or stop it, restart it, or show its log in a job. Select rows to start, stop, restart or remove them together. A menu next to the search chooses all containers, only those that run, only those whose health check fails, or only those that are in no project; at first all. Each choice says how many there are. A click on the row of a compose project, but not on its links or buttons, shows only the containers of that project, and a second click all again |
| Compose projects | Every project of every host: its name (a link to its page, with an info icon if the file has no name), its State (how many of its containers run), how many services (Svcs), networks that its services use (Nets) and volumes defined in the file (Vols) it has, how many CVEs the images of its containers have, each once, under CVEs: a dot in the colour of the worst (Sev; red critical, orange high, yellow medium, blue low, green none), those that you can fix (w/Fix) and those that you cannot yet (No fix), see **Fixable CVEs** below, empty until they are scanned, and the host, with the folder of the project below it and the buttons. An info icon after the name also says if that is not the preferred project folder of the host. It is sorted by name at first. Below the name, the services that run, and those whose containers have all stopped or exited, if there are any: "Running services: web | Stopped or exited services: db". **Running** and **Not running**, after the time it was refreshed, choose which projects it shows: at first only those that run, with at least one running container. Click the star of a row to keep it at the top. A power button starts it (`docker compose up -d`) or stops and removes its containers (`down`); one restarts it (`down`, then `up -d`, after asking); another pulls its images and recreates what changed, and then scans them for CVEs, and one with a bug scans the images of its containers for CVEs now |

Every panel follows every choice: a host, project or container chosen in any table or ring narrows all the others, and the one that chose still shows all to choose from. Tables say so when another panel chose.

The rings, Hosts, Containers and Compose projects can be added to the dashboard.

## Fixable CVEs

A CVE is fixable when you can get rid of it yourself. After it scans the images that run, Majakka looks at the image
you could move to, as it is in its registry now, and counts a CVE as fixable (w/Fix) only if that image no longer
has it:

- **The newest tag in the same line of versions**, if there is one: as many numbers, the same major version, and the
  same suffix, such as `1.27.4-alpine3.20` for `1.27.1-alpine3.19`. Not a new major version, nor a release candidate.
  Change the tag in the compose file, and update the project.
- **Or else the same tag**, as it is now: for tags such as `latest`, `stable` or `16`, which their maintainers move
  on. Pull it again: the update button does that.
- **An image built on the host**, from a Dockerfile of a compose project: what has a fixed package. Rebuild it.

Everything else is No fix, also a CVE that a newer version of a package fixes, but that no published image has yet:
there is nothing to do about it but wait for its maintainers. The tooltips of w/Fix and the page of a project say
what to do for each image. Images from registries without a list of tags (only Docker Hub, GitHub and Quay have
one) are only compared with the same tag. One pinned to a digest, or that Majakka cannot read from its registry,
counts as No fix, and says why. Trivy reads the newer image from its registry without pulling it into Docker.
When the image to move to is the same tag, and its registry still has the very image that runs (see **Newer
images**), Trivy does not read it again, which would download all of it: its CVEs are those that the scan found.

## Newer images

A tag such as `latest`, `stable` or `16` moves on to another image when its maintainers publish one, and a version tag
can be built again. Majakka sees that without pulling anything: it asks the registry for the digest that the tag has
now, by a HEAD request, and compares it with the digest that the registry gave the image on the host when it was
pulled (its `RepoDigests`). If they differ, the line of the image in Containers and Services says so, and the update
button gets the new one. This works with any public registry that has the API that Docker uses, not only those with
a list of tags, and Docker Hub does not count it as a pull. Not for images pinned to a digest, built on the host, in
private registries or registries on the local network, nor for a container that already has a newer image on the
host, after a pull: that one says so itself. Each tag is asked about at most every six hours.

## The page of a project

In the title bar at first, three widgets: **Running** (how many of its containers run, of how many), **CVEs** (in the
images of its containers, each once) and **Fixable CVEs** (of those, the ones that a newer image fixes, as w/Fix).
They are only offered on the pages of projects.

| Panel | What it does |
|---|---|
| Project Controls | Its buttons in one row below the title: start (`up -d`), restart (`down`, then `up -d`, so that it runs as the file now says), pull and recreate, down, and read it again. A project that builds its images also has **Pull**, with the GitHub logo: see [Projects that build their images](#projects-that-build-their-images). Below a line, its folder, its type (see [Projects that build their images](#projects-that-build-their-images)), and the volumes that its compose file defines |
| Services | Values from the compose file are shown with their variables filled in, with what is written in small grey text next to them. A diagram of the order in which compose starts the services: each box has its step and its name, the services on the left start first, and arrows come from what a service depends on. Boxes are coloured by whether they run. Without dependencies, when all services start together, there is no diagram. Below it, a table of the services as Containers shows containers, without Project: the state of its container as a dot ("Not created" if it has none; for more containers, how many run), its name with its image below it, as in Containers, Exposed ports, its CVEs under CVEs (Sev, w/Fix, No fix), Mounts, Variables and Restart (hidden at first), the host, and buttons to edit it, start or stop, restart, or show the log of its containers. Select rows to start, stop, restart or remove them together. A click on a row, but not on its links or buttons, shows only that service in CVEs and Best practice, and a second click all again. Below the table, the networks and secrets of the file, each as a count with their names |
| Compose file | Its path after the title. The compose file in a fixed-width font, as it is, or with **Resolved variables**: with the values of its variables filled in as compose fills them in, from the environment where compose runs and then `.env`, and with its comments and layout. Variables that are not set and have no default stay as they are written, and are named above it. Values of settings whose names look like secrets, and the values of such variables in `.env` and env files, are hidden either way, unless they only name a variable |
| Running vs compose file | The row with its search and **Show what is the same** is hidden at first: the button with a magnifier in the title bar shows it. What Docker runs next to what the file says, setting by setting: whether the container is there and runs, whether its configuration is that of the file (by compose's own hash), the image, ports, mounts, restart policy and the variables of the file. Only the differences at first: **Show what is the same** shows all. The file side is what `docker compose config` makes of it, with the variables of `.env` filled in |
| CVEs | With a service chosen in Services, only those of its images. **Fixable**, **No fix** and **All** next to the search choose which CVEs it shows: at first Fixable, those that a newer image fixes (as w/Fix). Each package has its version below it, and the versions that fix its CVEs fold with "N more". A fixable CVE without a fixed version has the newer image that no longer has it there, such as `nginx:1.27.4` or `wordpress:latest`. When it was scanned, and the next scan, are rounded: "3 hours ago", "in 4 days". The CVEs in the images of the project's containers, with their dependencies, as Trivy found them, when they were scanned and when the next scan is: each package with CVEs, the worst first, with the services that have it and what kind of package it is below its name, its version, the versions that fix them, and its CVEs as links, each with its CVSS score or severity. The button with a bug, next to the search, scans the images of the project's containers now |
| Best practice | Each row has an icon for how much it matters (a warning, advice, or a grey list for a matter of layout, which is not urgent), the service, or the whole file, and below it the whole finding, wrapped to the width of the panel. With a service chosen in Services, only its findings. What could be better, as a warning, advice or a matter of layout: an image without a fixed version, no restart policy, a password written in the file, privileged containers, two services that publish the same port, `links`, the obsolete `version`, unquoted ports, the environment as a list, keys in an unusual order. **Suggest a standard layout** goes to the page below |
| Variables in .env file | Its search is hidden at first, as in Running vs compose file. The `.env` next to the compose file, and every `env_file` that its services name. Edit the project to change them |

## Projects that build their images

Some projects use released images from a registry, and others build theirs on the host from a Dockerfile.
**Project type**, when you edit the project, says which it is. At first it is **Detect**: a project builds its images
if a service in its compose file has `build`. Choose **Builds its images** or **Released images** if that is wrong,
such as when `build` is only in an override file. The choice is kept for the path of the project, and moves with it.

For a project that builds its images:

- every start has `--build`: start, restart, pull and recreate, the update of a whole host, and a rename that
  creates the containers again;
- start, restart, and pull and recreate ask each time whether to **force recreate** (`--force-recreate`), which also
  creates the containers again whose configuration and image did not change;
- pulling leaves out the images that it builds (`--ignore-buildable`);
- **Pull** in Project Controls gets the newest commit of its Git repository, from GitHub or elsewhere: `git pull --ff-only`
  with sudo, in the folder of the compose file. What runs does not change until you start the project, which builds it.
  For a private repository, root on the host needs access to it, as nothing asks for a login. New and changed files
  belong to root. If you changed a file on the host that the pull would change too, git refuses, and nothing changes.

In workflows and through the API, `docker.up`, `docker.restart` and `docker.pull` have **Force recreate** as an input,
for every project.

## Before versions change

Start, restart, pull and recreate, the update of a whole host, and moving a project create containers again as
the compose file now says. The plugin first reads the host and the file, and asks you to confirm, with a table of
the services whose version changes, from the old one to the new one:

- another tag or image in the compose file than the one that runs, such as `1.25` to `1.27`;
- the same tag, but another image: a newer one that is already on the host or, when pulling, in the registry. The
  version tells them apart, such as `latest (1.31.10)` to `latest (1.31.11)`, or the start of the digest if the
  version is not known or did not change, such as `latest (3f2a91c0b7de)`;
- a service that builds its image: `new build`;
- a service of the file that is not deployed yet.

The version is what the publisher put in the image (`org.opencontainers.image.version`). Many do, but not all. For
the image that runs, it comes from its container, and for a new one from the host or the registry. Reading it from
the registry can count as a pull at Docker Hub, so the plugin only does so for images that are about to change, and
remembers it until Majakka restarts. Images that are built on the host show no version.

Below the table is what could not be checked, such as a private registry. Start asks only if a version changes, or
if the project builds its images. Workflows and the API do not ask.

## Editing a project

The pencil of a project, in Compose projects and beside its name on its page, opens a drawer with all of its settings. The
pencil of a service opens the same drawer with that service chosen. Everything of the chosen service is in the
**Service** frame, below the buttons that choose it: its image, ports, mounts, environment and build arguments. The project and `.env`
are outside it, as they are for all services.

| Group | What it does |
|---|---|
| Project | Its name, its [type](#projects-that-build-their-images), and its **Location**, if it is not in the preferred project folder: see [Moving a project](#moving-a-project) |
| Variables in .env | The `.env` next to the compose file, and a group for every `env_file` that its services name. A file that is not there yet is made with its first variable, and only its owner can read it |
| Service | Choose one, and then its image and tag, restart policy and container name. For images on Docker Hub, GitHub (`ghcr.io`, `lscr.io`) and Quay, the tag is a list of those in the registry, newest first, with **Another…** for one that is not in it. For other registries, type the tag |
| Ports | Such as `8080:80` or `127.0.0.1:53:53/udp`. New ports are quoted in the file |
| Mounts | Folders of the host and volumes, as `source:/path/in/container`, with `:ro` for read-only |
| Environment | The variables in the compose file for this service. Values written as `${NAME}` come from `.env` |
| Build arguments | Only for a service that builds its image: the `args` of its `build`, for `ARG` in the Dockerfile, such as the version or commit to build. They count from the next build: **Save and recreate** builds the image again, unless the project type is **Released images**. Arguments that services share with a YAML anchor are changed in their shared section, or in the file if they have none |
| x-… | A group for each shared section of the file, such as `x-build: &build`, and for each mapping or list in it, such as `x-build / args`. It says which services use it, and a change is one for all of them. Majakka changes values of one line, and adds and removes them. Numbers and `true` keep their type, and anchors stay |

- **Save** writes everything at once, for all services. If versions change, it shows them first. What runs does not change
  yet: **up** recreates the containers whose configuration changed. Running vs compose file shows which those are.
- **Save and recreate** also does that, and shows first which versions change. With a new name, the containers are removed
  under the old name and created under the new one. They then get new, empty volumes, as compose names volumes after the
  project, unless the file gives them a name. The old volumes stay on the host.
- Values of variables named like a password, a token or a key are not sent to your browser. They stay as they are unless
  you type a new one.
- If the files changed on the host since you opened the drawer, nothing is written: open it again.

## Adding a project

**Add Project** makes a folder with a `compose.yaml` on a host, with one service, and a `.env` if you give it variables.
Without a **Folder**, it goes in the preferred project folder of the host, or else in the first of its folders with
compose files, in a folder with the name of the project. A folder may exist already, but not with a compose file or a
`.env`. Named volumes are defined at the top of the file. If compose does not accept the file, nothing is made. **Save and
start** also starts it.

## The standard layout

Best practice offers a standard layout when it finds matters of layout. The page lists what would
change, and shows the file as it is and in the standard layout side by side, with the lines that
change marked as in a diff. Nothing is written until you press **Apply**. The standard layout
changes how the file looks, but not what it does:

- the obsolete top-level `version` goes;
- `name:` is set to the name that the project runs as, if the file has none;
- top-level keys go in the order name, services, networks, volumes, configs, secrets, after
  extensions (`x-...`), which may hold anchors that others use;
- the keys of a service go in a common order: image, build, container_name, restart, depends_on,
  command, env_file, environment, ports, volumes, networks, labels, healthcheck, deploy, and then
  the others as they were. Services that merge keys (`<<:`) keep their order;
- an environment written as a list becomes a mapping;
- ports are quoted;
- lists are indented two spaces under their key.

Comments stay. If the file changed after you looked at it, applying is refused: look again.

## Changing files

A Save writes the new files next to the old ones first. `docker compose config` checks them together, with the other files
of the project if it has more than one, and only then do they replace the old ones. If it refuses them, none is written.
The old ones are kept next to them as `<name>.majakka-backup`, for the last change only. Changes go to
the first file of a project that has more than one, such as an override file. The plugin writes
files of up to 96 KiB together.

## Actions

Most run as jobs, and can be steps in workflows. Their fields suggest the projects and containers of the chosen hosts.

| Action | What it does |
|---|---|
| `docker.read` | Read the containers and projects of the hosts. This is also the regular refresh |
| `docker.up` | `docker compose up -d` for a compose file, with `--build` if the project [builds its images](#projects-that-build-their-images), and optionally `--force-recreate` |
| `docker.down` | `docker compose down`. Volumes stay |
| `docker.restart` | `docker compose down`, then `docker compose up -d`, with the same options |
| `docker.pull` | `docker compose pull`, and then `up -d`, which recreates the containers whose image changed, with the same options |
| `docker.git_pull` | `git pull --ff-only` as root, in the folder of a compose file. What runs does not change until the project is started |
| `docker.update` | On one host: `docker compose pull` and `up -d` for every running compose project, one after the other, and `docker pull` for the images of running containers outside projects. Those keep the older image until they are created again, as Docker cannot recreate them without the options they were started with. One that fails does not stop the others |
| `docker.rename` | Write a new name to a compose file, and optionally recreate its containers under it |
| `docker.relocate` | Move the folder of a project to the preferred project folder of the host, see [Moving a project](#moving-a-project) |
| `docker.start`, `docker.stop`, `docker.restart_container`, `docker.remove` | `docker rm -f` for containers by name. Start, stop and restart use `docker compose start`, `stop` and `restart` with the service for a container of a compose project, so that compose knows, and `docker start`, `stop` and `restart` for the others |
| `docker.logs` | The last lines of the log of a container, in the output of the job |
| `docker.prune` | `docker image prune`: remove unused images, optionally also tagged ones |
| `docker.logging` | Send the logs of containers to a syslog server, or no longer, in Docker's settings on the host, and optionally restart Docker |
| `docker.scan` | Run Trivy (`aquasec/trivy`) in a container on the host, with the Docker socket, to find CVEs in the image of each container, the packages of its system and the libraries of its programs. Only where the host's Docker settings allow it. With **Compose file**, only the images of that project's containers. It also runs, for all images, on the host's schedule, and in a job of its own after `docker.pull` (that project's images) or `docker.update` (the whole host) worked |

Changes to files are not jobs: `docker.edit`, `docker.edit_up` and
`docker.create`, `docker.create_up` and `docker.apply_layout` happen right away. The activity log names the fields
that were sent, but never their values, which can be secrets.

## When a host restarts

The plugin tells Majakka which projects and containers run on a host. So Majakka can say what else stops when that host
restarts, such as after updates: before a workflow runs, in the job, and under **Linked Items** in the settings of the
host. It is as current as the last time the host was read.

## What it keeps

The cache has what the lists show: the containers of each host, and the path, name and services of
each project, the tags of images from registries and the digest that each tag has there, and the CVEs found in each image. Of Docker's own settings it has only where logs go. It also has the names of the volumes and images that no container uses. Cron jobs are
kept in memory only. It holds no file contents and no variables:
those are kept in memory while the pages of a project are open, and read again after ten minutes or
a change. Nothing is sent to a
registry but the name of an image.
