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
- The plugin selected on the host, or its tag on the host. The tag is `docker`, until you change it
  under **Plugins → Settings**.

## Where projects come from

A compose project is one compose file. The plugin finds them in three places:

- the projects that Docker knows, running or stopped (`docker compose ls --all`);
- the files named `compose.yaml`, `compose.yml`, `docker-compose.yaml` or `docker-compose.yml` up to
  three folders deep in the folders of the setting **Folders with compose files**, which is
  `/opt, /srv` at first;
- the files you add by hand under **Compose projects**.

**The name of a project** is the `name:` in its compose file. If the file has none, the plugin
calls it after its first service. Renaming a project writes the new `name:` to the file, and can
stop the project and start it again under the new name. A project that Docker runs under another
name (that of its folder, when the file had no name) says so: "runs as". Commands use the name that
it runs as until it is recreated.

## The page

| Panel | What it does |
|---|---|
| Docker | How many containers run, how many are stopped, on how many hosts, and in how many projects. A host that could not be read says why |
| Containers | Every container of every host: its state as a dot, name, image, ports, its project (a link to its page), and host. Buttons in each row start or stop it, restart it, or show its log in a job. Select rows to start, stop, restart or remove them together. **Show** chooses all containers, only those that run, or only those that are in no project |
| Compose projects | Every project of every host: how many of its containers run, its name (a link to its page), its services, the path of its file (a hidden column) and the host. Buttons start it (`up -d`) or stop and remove its containers (`down`), and pull its images and recreate what changed. A form adds a compose file by its path |

Containers and Compose projects can be added to the dashboard.

## The page of a project

| Panel | What it does |
|---|---|
| Project | How many services there are and how many run, what Docker calls it, and the path of its file. Buttons: up, restart, pull and recreate, down, and read it again. A form renames it |
| Services | A diagram of the services and what each depends on, coloured by whether they run, and a table with the image, ports, how many mounts and variables, and the restart policy of each. Each name links to the page of the service |
| Running vs compose file | What Docker runs next to what the file says, setting by setting: whether the container is there and runs, whether its configuration is that of the file (by compose's own hash), the image, ports, mounts, restart policy and the variables of the file. Only the differences at first: **Show what is the same** shows all. The file side is what `docker compose config` makes of it, with the variables of `.env` filled in |
| Best practice | What could be better, as a warning, advice or a matter of layout: an image without a fixed version, no restart policy, a password written in the file, privileged containers, two services that publish the same port, `links`, the obsolete `version`, unquoted ports, the environment as a list, keys in an unusual order. **Suggest a standard layout** goes to the page below |
| Variables | The `.env` next to the compose file, and every `env_file` that its services name. Set a variable, which replaces one with that name, or remove one. A file that is not there yet is made when you set the first variable, and only its owner can read it |

## The page of a service

| Panel | What it does |
|---|---|
| Service | The image and its tag, the restart policy and the container name. For images on Docker Hub, GitHub (`ghcr.io`, `lscr.io`) and Quay, the tag is a list of those in the registry, newest first, with **Another…** for one that is not in it. For other registries, type the tag |
| Ports | The ports that the service publishes. Remove one, or add one such as `8080:80` or `127.0.0.1:53:53/udp`. New ports are quoted |
| Mounts | Folders of the host and volumes, as `source:/path/in/container`, with `:ro` for read-only |
| Environment | The variables in the compose file for this service. Values written as `${NAME}` come from `.env` |

A change is in the file, but not yet in what runs: **up** on the page of the project recreates the
containers whose configuration changed. Running vs compose file shows which those are.

## The standard layout

Best practice offers a standard layout when it finds matters of layout. The page shows what would
change, as a list and line by line, and nothing is written until you press **Apply**. The standard
layout changes how the file looks, but not what it does:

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

Each change reads the file as it is on the host now, so a change made there in the meantime stays.
The new file is written next to the old one first, `docker compose config` checks it (with the
other files of the project, if it has more than one), and only then does it replace the old one.
The old one is kept next to it as `<name>.majakka-backup`, for the last change only. Changes go to
the first file of a project that has more than one, such as an override file. The plugin writes
files of up to 96 KiB.

## Actions

Most run as jobs, and can be steps in workflows.

| Action | What it does |
|---|---|
| `docker.read` | Read the containers and projects of the hosts. This is also the regular refresh |
| `docker.up` | `docker compose up -d` for a compose file |
| `docker.down` | `docker compose down`. Volumes stay |
| `docker.restart` | `docker compose restart` |
| `docker.pull` | `docker compose pull`, and then `up -d`, which recreates the containers whose image changed |
| `docker.rename` | Write a new name to a compose file, and optionally recreate its containers under it |
| `docker.start`, `docker.stop`, `docker.restart_container`, `docker.remove` | `docker start`, `stop`, `restart` and `rm -f` for containers by name |
| `docker.logs` | The last lines of the log of a container, in the output of the job |
| `docker.prune` | `docker image prune`: remove unused images, optionally also tagged ones |

Changes to files are not jobs: `docker.edit`, `docker.env_set`, `docker.env_remove`,
`docker.apply_layout` and `docker.add_path` happen right away. The activity log names the fields
that were sent, but never their values, which can be secrets.

## What it keeps

The cache has what the lists show: the containers of each host, and the path, name and services of
each project, and the tags of images from registries. It holds no file contents and no variables:
those are kept in memory while the pages of a project are open, and read again after ten minutes or
a change. The compose files that you add by hand are in the plugin's store. Nothing is sent to a
registry but the name of an image.
