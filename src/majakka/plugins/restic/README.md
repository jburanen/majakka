# Restic

Shows the [restic](https://restic.net) backups of Linux hosts: their snapshots, when they run, and which last worked or
failed. Makes a backup now, and removes snapshots.

This is a first version. It does not restore, browse the files in a snapshot, apply a policy to keep snapshots, check a
repository, or set up schedules.

## What you need

- A Linux host in Majakka that uses SSH, with an account that may use sudo.
- This plugin on that host: select it there, or give the host the tag `restic`.
- restic on the host, and a repository that exists.
- An environment file on the host, such as `/etc/restic/env`:

  ```sh
  RESTIC_REPOSITORY=sftp:backup@nas.example.lan:/backups
  RESTIC_PASSWORD_FILE=/etc/restic/password
  ```

  The file must belong to root, and only root may be able to change it: Majakka's commands read it as a **shell script**, as
  root. So put quotes around values with spaces or characters such as `$`. systemd reads such a file slightly differently.

**Majakka never stores the password of a repository**, or what is in this file. It only keeps the path of the file.

## The pages

| Panel | What it does |
|---|---|
| Backups | The hosts, with their last successful and last failed backup, schedule, next run and snapshots. The run button makes a backup now |
| Schedule (page of a host) | The timers and crontab lines that make backups, and how the last ones went |
| Settings (page of a host) | The environment file, and what a backup from Majakka does. Only for administrators |
| Snapshots (page of a host) | The snapshots of the host. A button shows those of other hosts in the same repository too. Select rows to forget them |

The page of the plugin also has the widget **Failed backups**.

### What it finds by itself

- **Services:** systemd services with both "restic" and "backup" in their name or command. That includes a script such as
  `/usr/local/bin/restic-backup.sh`, but not `/usr/local/bin/nightly.sh`: enter such a service in the settings.
  Its timer does not show up under Schedule.
- **Schedules:** the timers of those services, lines with "restic" in the crontabs, and scripts in `/etc/cron.daily` and
  the like. Majakka never shows such a line itself, as it can have a password in it.
- If there is only one such service, it is what a backup from Majakka starts, and its `EnvironmentFile` is the
  environment file, until you save something else.

### The last backup

- **Last successful** is the newest of: a snapshot with the name of the host, a service that ended well, and a backup
  that Majakka made. A backup made with `restic backup --host` under another name is not recognized as a snapshot of the host.
- **Last failed** comes from the services and from Majakka. restic itself does not record failures, so one from
  a crontab line is not known.
- The status is red if the last backup failed, and yellow if none runs on a schedule, none was found, or the repository
  cannot be read. It does not say yet if a backup is overdue.

## Actions

| Action | In workflows | What it does on the host |
|---|---|---|
| `restic.list` | yes | Reads the services, schedules and snapshots. Changes nothing, and does not lock the repository |
| `restic.backup` | yes | Starts the chosen service and waits for it, or runs `restic backup` on the chosen folders, with the tag `majakka` |
| `restic.forget` | no | Runs `restic forget` for the selected snapshots, with `--prune` if you choose to free the space too |

- A backup fails, also for a workflow, if some files could not be read, although restic then keeps an incomplete snapshot.
- A backup from Majakka may take up to 12 hours. After that Majakka stops waiting; a service goes on.
- `restic.backup` waits for the maintenance window of the host, if that applies to all jobs.
- Majakka reads the hosts every hour. Change that under **Plugins → Settings**.

It reports the data point `backups`: how many active schedules a host has.

## What it stores

The last state of each host in the cache of the plugin, with up to 3000 snapshots: their times, folders, tags and sizes. In
its store: the settings of each host, and when a backup from Majakka last worked or failed, with the reason. It contacts no
outside services. The host itself connects to its repository.
