"""What the panels of the restic plugin show."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    Block,
    Button,
    Buttons,
    Cell,
    Chart,
    FieldType,
    Form,
    Group,
    InputField,
    Link,
    LinkItem,
    LinkList,
    Links,
    PanelContent,
    Series,
    Table,
    Text,
    utc_text,
)

from .live import SHELLS, Source, label
from .retention import MAX_REASON, Issue, issues
from .state import (
    FILE,
    MAX_COMMAND,
    HostSettings,
    HostState,
    Runs,
    Schedule,
    Snapshot,
    last_failed,
    last_ok,
)

HOW = {
    "": "Run its scheduled backups",
    "service": "Start the service that does it",
    "paths": "Run restic on some folders",
}


def status(state: HostState | None, runs: Runs) -> tuple[HealthStatus, str]:
    """How the backups of a host are doing, in the colour and words of its dot."""
    good, bad = last_ok(state, runs), last_failed(state, runs)
    if bad and (good is None or bad > good):
        return HealthStatus.CRITICAL, "The last backup failed"
    if state is None:
        return HealthStatus.UNKNOWN, "Not read yet"
    if state.problem:
        return HealthStatus.WARNING, state.problem
    if not state.active:
        return HealthStatus.WARNING, "No backup runs on a schedule"
    if good is None:
        return HealthStatus.WARNING, "No backup was found yet"
    lasts = [s.last(runs) for s in state.active]
    if failed := next((o for o in lasts if o and o.error), None):
        return HealthStatus.CRITICAL, failed.error.rstrip(".")
    if state.trouble(runs.accepted):
        return HealthStatus.WARNING, state.trouble(runs.accepted)
    return HealthStatus.OK, "The last backup worked"


def size(value: int | None) -> str:
    """A whole number with its unit, never 0 for something that has a size."""
    if value is None:
        return ""
    amount, unit = float(value), "B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if amount < 1000 or unit == "TB":
            break
        amount /= 1000
    return f"{max(1, round(amount)) if value else 0} {unit}"


def href(host: Host) -> str:
    return f"/plugins/restic/hosts/{quote(host.id, safe='')}"


def _schedule(state: HostState | None) -> str | Cell:
    if state is None:
        return ""
    if not state.active:
        return Cell(text="None", status=HealthStatus.WARNING)
    text = ", ".join(dict.fromkeys(s.when or s.source for s in state.active))
    return Cell(text=text, tooltip=", ".join(s.source for s in state.active))


def _run(host: Host, blocked: str) -> Button:
    return Button(
        action="backup",
        label=blocked or f"Back up {host.name} now",
        icon="run",
        disabled=bool(blocked),
        params={"host": host.id},
        confirm="" if blocked else f"Make a backup of {host.name} now?",
    )


def message(text: str) -> PanelContent:
    return PanelContent(blocks=[Text(text=text)])


def no_hosts() -> PanelContent:
    return message("No hosts to show. Choose this plugin on a Linux host, or give it the tag.")


def _total(state: HostState | None) -> str | Links:
    """In the repository, as in the ring."""
    if state is None or not state.used:
        return ""
    return Links(links=[Link(text=size(state.used))], sort=state.used)


def overview(
    rows: Sequence[tuple[Host, HostState | None, Runs, str]], working: dict[str, str]
) -> PanelContent:
    """``rows``: with why a backup cannot be started, or an empty text."""
    cells: list[list[Any]] = []
    for host, state, runs, blocked in rows:
        look, words = status(state, runs)
        doing = working.get(host.id)
        known = state is not None and state.snapshots is not None
        cells.append(
            [
                Cell(text=doing, symbol="spinner")
                if doing
                else Cell(text=words, status=look, dot=True),
                Cell(text=host.name, href=href(host)),
                state.version if state else "",
                last_ok(state, runs),
                last_failed(state, runs),
                _schedule(state),
                state.next_at if state else None,
                len(state.own()) if state and known else "",
                _total(state),
                _run(host, blocked),
            ]
        )
    read = [state.read_at for _, state, _, _ in rows if state]
    table = Table(
        columns=[
            "Status",
            "Host",
            "Version",
            "Last successful",
            "Last failed",
            "Schedule",
            "Next",
            "Snapshots",
            "Total size",
            "",
        ],
        fixed=[
            "Status",
            "Version",
            "Last successful",
            "Last failed",
            "Next",
            "Snapshots",
            "Total size",
        ],
        rows=cells,
        search=True,
        sort="+Host",
        tools=[
            Button(
                action="list",
                label="Read all hosts again",
                icon="refresh",
                last=min(read, default=None),
            )
        ],
    )
    return PanelContent(blocks=[table], reload_seconds=5 if working else None)


def _line_status(s: Schedule, runs: Runs) -> Cell:
    last = s.last(runs)
    if last and last.error:
        look, words = HealthStatus.CRITICAL, f"The last run failed: {last.error}"
    elif not s.active:
        look, words = HealthStatus.WARNING, "Not active: it does not run"
    elif last:
        look, words = HealthStatus.OK, "The last run worked"
    else:
        look, words = HealthStatus.UNKNOWN, "Active. How its last run went is not known"
    return Cell(text=words, status=look, dot=True)


def _run_line(host: Host, s: Schedule, doing: str) -> Button | str:
    if not s.run:
        return ""
    command = s.command or f"systemctl start {s.unit}"
    warning = "" if s.backs_up else "\n\nThis may remove snapshots."
    return Button(
        action="run",
        label=f"Wait: {doing}" if doing else "Run this now",
        icon="run",
        disabled=bool(doing),
        params={"host": host.id, "line": s.run},
        confirm=f"Run this on {host.name} now?\n\n{command[:500]}{warning}",
    )


def line_href(host: Host, s: Schedule) -> str:
    query = urlencode({"host": host.id, "line": s.run})
    return f"/plugins/restic/pages/line?{query}"


def _edit_line(host: Host, s: Schedule) -> Button | str:
    if not s.editable:
        return ""
    params = {"host": host.id, "line": s.run}
    return Button(action="open", label="Edit this line", icon="pencil", params=params)


def line(host: Host, state: HostState, s: Schedule) -> PanelContent:
    """The form to change one line of a crontab."""
    hidden = "***" in s.command
    where = f"{s.source} on {host.name}"
    fields = [
        InputField(
            name="when",
            label="Schedule",
            default=s.when,
            required=True,
            max_length=200,
            placeholder="0 2 * * *",
            help=f"As in crontab: minute hour day month weekday, or @daily. In {state.zone}.",
        )
    ]
    if not hidden:
        fields.append(
            InputField(
                name="command",
                label="Command",
                default=s.command,
                required=True,
                max_length=MAX_COMMAND,
                help="It runs as root. Join commands with && to run each after the one before "
                "worked. Write % as \\%.",
            )
        )
    params = {"host": host.id, "line": s.run, "was": s.command}
    form = Form(
        fields=fields,
        button=Button(action="edit_line", label="Save", params=params),
        more=[
            Button(
                action="remove_line",
                label="Remove the line",
                danger=True,
                confirm=f"Remove this line from {where}?\n\n{s.when} {s.command[:500]}",
                params=params,
            )
        ],
        stacked=True,
    )
    blocks: list[Block] = []
    if hidden:
        blocks.append(Text(text=s.command, code=True))
        text = (
            "The command has something secret in it, shown as ***. It never leaves the host, so "
            "only the schedule can be changed here."
        )
        blocks.append(Text(text=text, hint=True))
    text = (
        f"This changes {where}. A copy of it from before stays on the host. Only administrators "
        "can do this."
    )
    return PanelContent(blocks=[*blocks, form, Text(text=text, hint=True)])


def docs(version: str) -> PanelContent:
    """A link to the documentation of the version on the host, which is there for each release."""
    found = re.match(r"\d+\.\d+\.\d+", version)
    part, text = (
        (f"v{found[0]}", f"Restic docs for {found[0]}") if found else ("stable", "Restic docs")
    )
    href = f"https://restic.readthedocs.io/en/{part}/"
    return PanelContent(blocks=[LinkList(items=[LinkItem(text=text, href=href, icon="sh-restic")])])


def _run_all(host: Host, lines: list[Schedule], doing: str) -> Button:
    names = "\n".join(s.command[:200] or f"systemctl start {s.unit}" for s in lines)
    warning = "" if all(s.backs_up for s in lines) else "\n\nThis may remove snapshots."
    return Button(
        action="run",
        label="Run all",
        icon="run_all",
        with_label=True,
        note=f"Wait: {doing}" if doing else "" if lines else "Nothing here can be run from Majakka",
        disabled=bool(doing) or not lines,
        params={"host": host.id},
        confirm=f"Run these on {host.name} now, one after the other?\n\n{names}{warning}",
    )


def schedules(host: Host, state: HostState | None, runs: Runs, doing: str) -> PanelContent:
    good, bad = last_ok(state, runs), last_failed(state, runs)
    found = state.schedules if state else []
    blocks: list[Block] = []
    if doing:
        blocks.append(Text(text=f"{doing.capitalize()} now."))
    elif state is None or state.problem:
        look, words = status(state, runs)
        blocks.append(Text(text=f"{words.rstrip('.')}.", status=look))
    blocks.append(
        Buttons(
            items=[_run_all(host, state.runnable() if state else [], doing)],
            hint=f"Last successful: {utc_text(good) if good else 'none known'}. "
            f"Last failed: {utc_text(bad) if bad else 'none known'}.",
        )
    )
    if runs.error and bad == runs.failed_at:
        blocks.append(Text(text=f"The last run from Majakka: {runs.error}", hint=True))
    blocks.append(
        Table(
            columns=["Status", "Schedule", "Next", "Command", "Found in", "Service", "", ""],
            hidden=["Next", "Service"],
            fixed=["Status", "Next"],
            rows=[
                [
                    _line_status(s, runs),
                    s.when,
                    s.next_at,
                    Cell(text=s.command, tooltip=s.command),
                    s.source,
                    s.unit,
                    _run_line(host, s, doing),
                    _edit_line(host, s),
                ]
                for s in found
            ],
            empty="No timer or crontab line on this host uses restic.",
            tools=[
                Button(
                    action="list",
                    label="Read this host again",
                    icon="refresh",
                    last=state.read_at if state else None,
                    params={"host": host.id},
                )
            ],
        )
    )
    return PanelContent(blocks=blocks, reload_seconds=5 if doing else None)


_UNITS = [("TB", 10**12), ("GB", 10**9), ("MB", 10**6), ("KB", 10**3), ("B", 1)]


def sizes(state: HostState | None) -> PanelContent:
    """What the snapshots of each path take in the repository."""
    found = state.sizes() if state else {}
    note = "Data that paths share counts for each of them." if len(found) > 1 else ""
    return _ring(found, note)


def host_sizes(rows: Sequence[tuple[Host, HostState | None]]) -> PanelContent:
    return _ring({h.name: s.used for h, s in rows if s and s.used})


def _ring(found: dict[str, int], note: str = "") -> PanelContent:
    if not found:
        return message("The sizes are not known yet. They are read along with the snapshots.")
    unit, one = next(u for u in _UNITS if max(found.values()) >= u[1])
    parts = sorted(found.items(), key=lambda x: -x[1])
    return PanelContent(
        blocks=[
            Chart(
                kind="ring",
                title="",
                unit=unit,
                labels=[name for name, _ in parts],
                series=[Series(name="Size", values=[round(n / one, 1) for _, n in parts])],
            ),
            *([Text(text=note, hint=True)] if note else []),
        ],
        title_hint="In the repository",
    )


def _accept(host: Host, issue: Issue) -> Button:
    params = {"host": host.id, "selected": issue.id}
    if issue.accepted:
        return Button(action="withdraw", label="Stop accepting this", icon="undo", params=params)
    return Button(
        action="accept",
        label="Accept this",
        icon="check",
        params=params,
        confirm=f"Accept this on {host.name}? It will not count as a warning any more.\n\n"
        f"{', '.join(issue.paths)[:300]}: {issue.text}\n\n"
        "To give a reason, select it and use the button above the table.",
    )


def _issue(issue: Issue, zone: str) -> Cell:
    if not (how := issue.accepted):
        return Cell(text=issue.text, status=HealthStatus.WARNING)
    note = f"Accepted {how.at.astimezone(ZoneInfo(zone)).date()}" + (
        f": {how.reason}" if how.reason else ""
    )
    return Cell(text=issue.text, muted=True, below=note, below_wraps=True)


def retention(host: Host, state: HostState | None, runs: Runs) -> PanelContent:
    """What there should be, by the schedule and rules on the host, and what is wrong: a row for
    each issue, or one for the folders if there is none."""
    if state is None or state.snapshots is None:
        return message((state and state.problem) or "The snapshots were not read yet.")
    rows: list[list[Any]] = []
    keys: list[str] = []
    for number, (c, found) in enumerate(issues(state, runs.accepted)):
        folders = ", ".join(c.paths)
        shown: list[Issue | None] = [*found] or [None]
        for issue in shown:
            if issue and not issue.accepted:
                look, words = HealthStatus.WARNING, "Not as expected"
            elif issue:
                look, words = HealthStatus.UNKNOWN, "Accepted"
            elif not c.scheduled:
                look, words = HealthStatus.UNKNOWN, "No schedule backs this up"
            else:
                look, words = HealthStatus.OK, "As expected"
            rows.append(
                [
                    Cell(text=words, status=look, dot=True),
                    Cell(text=folders, tooltip=folders),
                    c.rule or Cell(text="Nothing is removed", muted=True),
                    c.count,
                    _issue(issue, state.zone) if issue else "",
                    _accept(host, issue) if issue else "",
                ]
            )
            keys.append(f"{number}-{issue.id}" if issue else f"{number}")
    blocks: list[Block] = [
        Text(text=n.text, status=HealthStatus.WARNING if n.warning else None, hint=not n.warning)
        for n in state.notes
    ]
    some = any(i for _, found in issues(state, runs.accepted) for i in found)
    params = {"host": host.id}
    blocks.append(
        Table(
            columns=["Status", "Folders", "Kept", "Snapshots", "Issue", ""],
            fixed=["Status", "Snapshots"],
            rows=rows,
            keys=keys,
            select=[
                Button(action="accept", label="Accept the selected", icon="check", params=params),
                Button(
                    action="withdraw",
                    label="Stop accepting the selected",
                    icon="undo",
                    params=params,
                ),
            ]
            if some
            else [],
            fields=[InputField(name="reason", label="Reason", max_length=MAX_REASON)]
            if some
            else [],
            empty="No snapshots of this host, and no schedule that names its folders.",
        )
    )
    return PanelContent(blocks=blocks)


def snapshots(host: Host, state: HostState | None, others: bool) -> PanelContent:
    if state is None:
        return message("This host was not read yet.")
    if state.snapshots is None:
        return message(state.problem or "The snapshots were not read yet.")
    blocks: list[Block] = []
    if state.problem:
        text = f"{state.problem} These are the snapshots from before."
        blocks.append(Text(text=text, status=HealthStatus.WARNING))
    own = state.own()
    old = {id_ for c in state.checks for id_ in c.overdue}
    foreign = len(state.snapshots) - len(own)
    shown = state.snapshots if others else own
    note = (
        f"Only the newest {len(state.snapshots)} of {state.total} in the repository."
        if state.total > len(state.snapshots)
        else ""
    )
    blocks.append(
        Table(
            columns=["Time", "Host", "Folders", "Tags", "Size", "Added", "User", "Snapshot"],
            hidden=["Tags", "User"] if others else ["Host", "Tags", "User"],
            fixed=["Time", "Size", "Added", "Snapshot"],
            rows=[_row(s, s.id in old) for s in shown],
            keys=[s.id for s in shown],
            search=True,
            page_size=50,
            sort="-Time",
            note=note,
            empty="The repository has no snapshots of this host.",
            filters=[
                InputField(
                    name="others",
                    label=f"Also {foreign} of other hosts",
                    type=FieldType.BOOL,
                    default=others,
                )
            ]
            if foreign
            else [],
            select=[
                Button(
                    action="forget",
                    label="Forget",
                    icon="delete",
                    danger=True,
                    params={"host": host.id},
                    confirm="Remove the selected snapshots from the repository? "
                    "This cannot be undone.",
                )
            ],
            fields=[
                InputField(
                    name="prune", label="Free the space too", type=FieldType.BOOL, default=False
                )
            ],
        )
    )
    return PanelContent(blocks=blocks)


def _row(s: Snapshot, old: bool) -> list[str | datetime | Cell]:
    folders = ", ".join(s.paths)
    return [
        s.time,
        s.hostname,
        Cell(text=folders, tooltip=folders),
        ", ".join(s.tags),
        size(s.size),
        size(s.added),
        s.username,
        Cell(
            text=s.id[:8],
            status=HealthStatus.WARNING,
            tooltip=f"The rules on the host should have removed it. {s.id}",
        )
        if old
        else Cell(text=s.id[:8], tooltip=s.id),
    ]


def no_variables(state: HostState) -> str:
    """Why restic cannot be run: nothing on the host says which repository to use."""
    for s in state.sources:
        if unknown := [x for x in s.unknown if x.startswith("RESTIC_REPOSITORY")]:
            return (
                f"{s.label}: a command works out {unknown[0]}, and restic does not work in the "
                "shell of root either. Name an environment file on the page of this host."
            )
    return (
        "No RESTIC_REPOSITORY was found on this host, and restic does not work in the shell of "
        "root either. Name an environment file on the page of the host."
    )


def _count(number: int, one: str) -> str:
    return f"{number} {one}{'' if number == 1 else 's'}"


def _schedulers(state: HostState) -> dict[str, list[str]]:
    """What runs restic on this host. restic itself has no scheduler. The kind -> where."""
    found: dict[str, list[str]] = {}
    for s in state.schedules:
        if not s.active:
            continue
        spool, _, user = s.source.rpartition("/")
        if s.unit:
            kind, where = "Systemd", s.source
        elif "/spool/cron" in spool:
            kind, where = "Crontab", f"the crontab of {user}"
        elif s.run.startswith("script") or ("/cron." in spool and not spool.endswith("/cron.d")):
            kind, where = "Crontab", f"scripts in {spool}"
        else:
            kind, where = "Crontab", f"the system crontab {s.source}"
        if where not in found.setdefault(kind, []):
            found[kind].append(where)
    return found


def _scheduling(state: HostState) -> Text:
    found = _schedulers(state)
    heading = "Scheduling"
    if not found:
        text = "No crontab line or systemd timer for restic was found."
        return Text(heading=heading, text=text, status=HealthStatus.WARNING)
    active = [s for s in state.schedules if s.active]
    backups = sum(s.backs_up for s in active)
    what = _count(backups, "backup")
    if others := len(active) - backups:
        what += f" and {_count(others, 'cleanup or check')}"
    if len(found) == 1:
        ((kind, places),) = found.items()
        text = f"{kind}-based job scheduling detected, using {' and '.join(places)}: {what}."
        if any(s.when for s in active if not s.unit):
            text += f" Its times are in {state.zone}."
        return Text(heading=heading, text=text)
    places = [p for these in found.values() for p in these]
    text = f"Both crontab and systemd scheduling detected, using {' and '.join(places)}: {what}."
    return Text(heading=heading, text=text, status=HealthStatus.WARNING)


_PLACES = {
    "b2": "Backblaze B2",
    "s3": "S3 storage",
    "azure": "Azure Blob Storage",
    "gs": "Google Cloud Storage",
    "swift": "OpenStack Swift",
    "sftp": "SFTP",
    "rest": "a restic REST server",
    "rclone": "rclone",
}


def _destination(state: HostState, used: HostSettings) -> list[Text]:
    """Where the backups go: the repository in use, and any others that something there uses."""
    by_id = {s.id: s.repository for s in state.sources if s.repository}
    first = by_id.get(used.source, "") if not used.env_file else ""
    found = list(dict.fromkeys(r for r in (first, *by_id.values()) if r))
    if not found:
        return []
    parts = []
    for address in found:
        place = _PLACES.get(address.partition(":")[0], "" if ":" in address[2:] else "A folder")
        parts.append(f"{place[:1].upper()}{place[1:]}: {address}" if place else address)
    heading = "Destination" if len(found) == 1 else "Destinations"
    return [Text(heading=heading, text="; ".join(parts))]


def _repository(state: HostState, used: HostSettings) -> Text:
    """Where restic gets its variables. Majakka does not know more than their names."""
    heading, stays = "Repository and password", "They are read there each time, and not kept here."
    if used.source in SHELLS:
        shell = SHELLS[used.source]
        text = f"restic finds them itself in {shell[0].lower()}{shell[1:]}."
        return Text(heading=heading, text=text)
    if used.env_file:
        return Text(heading=heading, text=f"Set in {used.env_file}. {stays}")
    now = next((s for s in state.sources if s.id == used.source), None)
    if now is None:
        text = "The variables of restic were not found."
        return Text(heading=heading, text=text, status=HealthStatus.WARNING)
    place = f"{now.label[0].lower()}{now.label[1:]}"
    text = f"Set in {place}: {', '.join(now.names) or 'none'}. {stays}"
    if now.unknown:
        text += f" Not used, as a command works them out: {', '.join(now.unknown)}."
    return Text(heading=heading, text=text)


def _from_majakka(state: HostState, used: HostSettings) -> Text:
    heading = "A backup from Majakka"
    if used.how == "schedule":
        text = f"Runs what is scheduled now: {_count(len(state.runnable(backups=True)), 'backup')}."
    elif used.how == "service":
        text = f"Starts {used.unit}."
    elif used.how == "paths":
        text = f"Runs restic on {', '.join(used.paths)}."
    else:
        text = "Not possible yet: choose below how to make one."
        return Text(heading=heading, text=text, status=HealthStatus.WARNING)
    return Text(heading=heading, text=text)


def _question(state: HostState, saved: bool, used: HostSettings) -> str:
    """What the user should decide, or an empty text if all is clear."""
    if state.problem:
        return "Majakka cannot read the repository. Where are the variables of restic?"
    if not used.how:
        return "Majakka found no backup that it can run. How should it make one?"
    if saved:
        return ""
    if len(_schedulers(state)) > 1:
        return (
            "There are two kinds of scheduling. Should a backup from Majakka run all of them, or "
            "only one service? Save to confirm."
        )
    places = {s.id.rpartition(" ")[0] if s.id.startswith("cron ") else s.id for s in usable(state)}
    if len(places) > 1 and used.source not in SHELLS:
        return (
            "The variables of restic are set in more than one place. If those are different "
            "repositories, which one should Majakka show? Save to confirm."
        )
    return ""


def usable(state: HostState) -> list[Source]:
    return [s for s in state.sources if s.usable]


def setup(
    host: Host, state: HostState | None, saved: HostSettings | None, used: HostSettings
) -> PanelContent:
    """``saved``: by the user, if anything. ``used``: the same, with what was found on the host."""
    if state is None:
        return message("This host was not read yet.")
    if not state.version:
        return message("restic is not installed on this host.")
    chosen = saved or HostSettings()
    places = {s.id: s.label for s in usable(state)}
    if chosen.source:
        places.setdefault(chosen.source, f"{label(chosen.source)} (not found)")
    auto = "Find them" + (f": {label(used.source)}" if used.source and not chosen.env else "")
    fields = [
        InputField(
            name="source",
            label="Variables of restic",
            type=FieldType.SELECT,
            choices={"": auto, **places, FILE: "An environment file"},
            default=FILE if chosen.env_file else chosen.source,
            help="Where on the host RESTIC_REPOSITORY, the password and the others are set.",
        ),
        InputField(
            name="env_file",
            label="Environment file on the host",
            default=used.env_file,
            placeholder="/etc/restic/env",
            max_length=500,
            when={"source": FILE},
            help="It sets RESTIC_REPOSITORY, RESTIC_PASSWORD_FILE and what else restic needs. "
            "Only root may be able to change it. Majakka never reads its contents.",
        ),
        InputField(
            name="how",
            label="To make a backup",
            type=FieldType.SELECT,
            choices=HOW,
            default=chosen.how,
        ),
        InputField(
            name="unit",
            label="Service",
            default=used.unit,
            placeholder="restic-backup.service",
            max_length=210,
            when={"how": "service"},
            help="Majakka starts it, and waits until it is done.",
        ),
        InputField(
            name="paths",
            label="Folders",
            default=", ".join(used.paths),
            placeholder="/etc, /home, /srv",
            max_length=4000,
            when={"how": "paths"},
            help="Separated by commas.",
        ),
        InputField(
            name="excludes",
            label="Leave out",
            default=", ".join(used.excludes),
            placeholder="*.tmp, /home/*/.cache",
            max_length=4000,
            when={"how": "paths"},
            help="Patterns for restic, separated by commas.",
        ),
    ]
    button = Button(action="setup", label="Save", params={"host": host.id})
    question = _question(state, saved is not None, used)
    blocks: list[Block] = [
        _scheduling(state),
        *_destination(state, used),
        _repository(state, used),
        _from_majakka(state, used),
        Group(
            title="Change this",
            hint=question or "Nothing is needed here. It is only to use something else.",
            blocks=[Form(fields=fields, button=button, stacked=True)],
            collapsible=True,
            open=bool(question),
        ),
    ]
    return PanelContent(title_hint=f"restic {state.version}", blocks=blocks)
