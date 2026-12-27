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

If none of these work, Majakka just runs `restic` in a login shell, as you would: first as the account that it uses, and
then as root. So there is nothing to set up to see the snapshots of a host where `restic snapshots` works.

It follows scripts that these start and files that they load with `.` or `source`, up to the first `restic backup`. The first
place that sets a repository is used. Choose another one, or an environment file, in the settings on the page of the host.

- **The values stay on the host.** They are read there each time restic runs, and Majakka only learns the names of the
  variables. So the password that is in place is used, and a new one works at once.
- Majakka reads these files, and **runs nothing in them**, other than the profile when it uses a login shell. It understands plain values, other variables, `$(cat /file)`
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
| Backups | The hosts, with their version of restic, last successful and last failed backup, schedule, next run and snapshots. The run button makes a backup now |
| Schedule (page of a host) | The timers that make backups and the crontab lines with restic, with their commands, and how the last backups went. A button runs one of them now, and **Run all** runs all that are active |
| Expected snapshots (page of a host) | For each set of folders, what the rules on the host keep, the snapshots that are missing, and old ones that were not removed |
| Size by path (page of a host) | How large the newest backup of each path is: the size of its files, before restic compresses them and leaves out what it has already |
| Settings (page of a host) | Where the variables of restic are, and what a backup from Majakka does. The version of restic is beside the title. Only for administrators |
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
- **A backup from Majakka** runs what makes backups on a schedule there: the crontab lines, scripts and services. Without
  any, it starts the only service that makes backups, if there is one. The settings can change that.

### Which snapshots there should be

Majakka reads the folders of each `restic backup` and the `--keep-...` options of each `restic forget`, also in the scripts
and services that run them. It applies the rules as restic does, in the time zone of the host, and compares:

- **Missing**: a run, or a day, week or month that the rules keep one snapshot of, without a snapshot. Without a rule, only
  the last 7 days count, as something else may remove snapshots.
- **Not removed**: what the rules did not keep any more when forget ran last. The table of snapshots marks them.
- A warning if forget starts together with a backup: it needs the repository for itself, so one of them can fail.

What only running a script would tell, such as a folder in a variable that a command sets, is not known. The panel then
says so, and does not look for gaps there. After a change of the schedule or the rules, older snapshots can show as gaps
until they are out of the range of the rules.

**Status of a line**: a service tells it. Cron does not, so a backup counts as failed if its last run made no snapshot
within 6 hours, and forget if old snapshots are left. A run from Majakka counts too, until the next one.

### Running a crontab line

Majakka runs a line as cron would: as root, with `/bin/sh` or the `SHELL` of the crontab, in the home folder of root, and
with the variables above it. Those for restic in the login profile are set too. The host takes the line from the crontab
itself, and runs nothing if it is not the one that Majakka showed any more. Lines of other users than root have no button.
**Run all** starts with the backups. If one fails, the lines that remove snapshots or check the repository do not run.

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
| `restic.backup` | yes | Runs what makes backups on a schedule. Or, if chosen, starts a service and waits for it, or runs `restic backup` on the chosen folders, with the tag `majakka` |
| `restic.run` | no | Runs the chosen lines of the schedule, also those that remove snapshots |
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
