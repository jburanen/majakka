# Restic

Shows the [restic](https://restic.net) backups of Linux hosts: their snapshots, when they run, and which last worked or
failed. Makes a backup now, and removes snapshots.

This is a first version. It does not restore, browse the files in a snapshot, apply a policy to keep snapshots, check a
repository, or set up schedules.

## What you need

- A Linux host in Majakka that uses SSH, with an account that may use sudo.
- This plugin on that host: select it there, or give the host the tag `restic`.
- restic on the host, and a repository that exists.
- `RESTIC_REPOSITORY`, a password and what else restic needs, set where the backups of the host already get them: see
  [The variables of restic](#the-variables-of-restic). There is nothing to enter in Majakka then.

### The variables of restic

Majakka uses what is live on the host. It looks, in this order, at:

1. **Services** that make backups: `Environment`, `EnvironmentFile`, and the command.
2. **Crontab lines** with "restic": the variables above them, those in the line, and options such as `-r` and
   `--password-file`.
3. **Scripts** in `/etc/cron.daily` and the like.
4. **The login profile of root**: `/etc/environment`, `/etc/profile`, `/root/.profile`, `/root/.bashrc` and so on.

It follows scripts that these start and files that they load with `.` or `source`, up to the first `restic backup`. The first
place that sets a repository is used. Choose another one, or an environment file, in the settings on the page of the host.

- **The values stay on the host.** They are read there each time restic runs, and Majakka only learns the names of the
  variables. So the password that is in place is used, and a new one works at once.
- Majakka reads these files, and **runs nothing in them**. It understands plain values, other variables, `$(cat /file)`
  and `$(hostname)`. A value from another command, such as `$(vault read …)`, is not used, and the settings say so.
- Files that do not belong to root, or that others may change, are skipped, as they would decide what root runs. So are
  those over 128 KB.
- Options that have no variable, such as `-o sftp.command=…`, are not used.

An environment file of your own, such as `/etc/restic/env`, looks like this:

```sh
RESTIC_REPOSITORY=sftp:backup@nas.example.lan:/backups
RESTIC_PASSWORD_FILE=/etc/restic/password
```

The file must belong to root, and only root may be able to change it: Majakka's commands read it as a **shell script**, as
root. So put quotes around values with spaces or characters such as `$`. systemd reads such a file slightly differently.

**Majakka never stores the password of a repository**, or the values of the other variables. It only keeps where they are.

## The pages

| Panel | What it does |
|---|---|
| Backups | The hosts, with their last successful and last failed backup, schedule, next run and snapshots. The run button makes a backup now |
| Schedule (page of a host) | The timers that make backups and the crontab lines with restic, with their commands, and how the last backups went |
| Settings (page of a host) | Where the variables of restic are, and what a backup from Majakka does. Only for administrators |
| Snapshots (page of a host) | The snapshots of the host. A button shows those of other hosts in the same repository too. Select rows to forget them |

The page of the plugin also has the widget **Failed backups**.

### What it finds by itself

- **Services:** systemd services with both "restic" and "backup" in their name or command. That includes a script such as
  `/usr/local/bin/restic-backup.sh`, but not `/usr/local/bin/nightly.sh`: enter such a service in the settings.
  Its timer does not show up under Schedule.
- **Schedules:** the timers of those services, lines with "restic" in the crontabs, and scripts in `/etc/cron.daily` and
  the like. Lines that only remove snapshots or check the repository are shown, but do not count as backups.
- **Commands** of crontab lines, without their secrets: the host puts `***` in place of the values of variables, passwords
  in addresses and options, and what `echo` passes on, before the line gets to Majakka. This goes by how such things
  usually look, so a password in an unusual place can still show: better keep passwords in files.
- If there is only one such service, it is what a backup from Majakka starts, until you save something else.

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

The last state of each host in the cache of the plugin, with its schedules, the names of its variables, and up to 3000
snapshots: their times, folders, tags and sizes. In
its store: the settings of each host, and when a backup from Majakka last worked or failed, with the reason. It contacts no
outside services. The host itself connects to its repository.
