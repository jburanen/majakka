"""What the panels of the restic plugin show."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import quote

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
    PanelContent,
    Series,
    Table,
    Text,
    utc_text,
)

from .live import SHELLS, label
from .state import FILE, HostSettings, HostState, Runs, Schedule, Snapshot, last_failed, last_ok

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
    if state.trouble:
        return HealthStatus.WARNING, state.trouble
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
            "",
        ],
        fixed=["Status", "Version", "Last successful", "Last failed", "Next", "Snapshots"],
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
            columns=["Status", "Schedule", "Next", "Command", "Found in", "Service", ""],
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
    """The newest snapshot of each path that has a known size."""
    found: dict[str, int] = {}
    for paths, those in (state.newest() if state else {}).items():
        if size_ := next((s.size for s in those if s.size), None):
            found[", ".join(paths)] = size_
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
                labels=[path for path, _ in parts],
                series=[Series(name="Size", values=[round(n / one, 1) for _, n in parts])],
            )
        ]
    )


def _days(found: list[str], most: int = 5) -> str:
    """``found``: newest first. Days that follow each other become one range."""
    ranges: list[list[str]] = []
    for text in found:
        try:
            after = str(date.fromisoformat(text) + timedelta(days=1))
        except ValueError:  # a month, or a day with a time
            after = ""
        if ranges and after and ranges[-1][0] == after:
            ranges[-1][0] = text
        else:
            ranges.append([text, text])
    parts = [first if first == last else f"{first} to {last}" for first, last in ranges]
    more = f" and {len(parts) - most} more" if len(parts) > most else ""
    return ", ".join(parts[:most]) + more


def retention(state: HostState | None) -> PanelContent:
    """What there should be, by the schedule and rules on the host, and what is wrong."""
    if state is None or state.snapshots is None:
        return message((state and state.problem) or "The snapshots were not read yet.")
    rows: list[list[Any]] = []
    for c in state.checks:
        if c.wrong:
            look, words = HealthStatus.WARNING, "Not as expected"
        elif not c.scheduled:
            look, words = HealthStatus.UNKNOWN, "No schedule backs this up"
        else:
            look, words = HealthStatus.OK, "As expected"
        folders = ", ".join(c.paths)
        old = f"{len(c.overdue)}, from {' to '.join(dict.fromkeys(c.overdue_days))}"
        gaps = _days(c.missing)
        if c.scheduled and not c.count:
            gaps = "All: there is none"
        rows.append(
            [
                Cell(text=words, status=look, dot=True),
                Cell(text=folders, tooltip=folders),
                c.rule or Cell(text="Nothing is removed", muted=True),
                c.count,
                Cell(text=gaps, status=HealthStatus.WARNING, tooltip=", ".join(c.missing[:60]))
                if gaps
                else "",
                Cell(text=old, status=HealthStatus.WARNING) if c.overdue else "",
            ]
        )
    blocks: list[Block] = [
        Text(text=n.text, status=HealthStatus.WARNING if n.warning else None, hint=not n.warning)
        for n in state.notes
    ]
    blocks.append(
        Table(
            columns=["Status", "Folders", "Kept", "Snapshots", "Missing", "Not removed"],
            fixed=["Status", "Snapshots"],
            rows=rows,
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


def _found(state: HostState | None, used: HostSettings) -> str:
    """The names of the variables that restic gets. Majakka does not know more than these."""
    if used.env_file or used.source in SHELLS:
        return ""
    now = next((s for s in state.sources if s.id == used.source), None) if state else None
    if now is None:
        return " None were found yet."
    text = f" Found now: {', '.join(now.names) or 'none'}."
    if now.unknown:
        text += f" Not used, as a command works them out: {', '.join(now.unknown)}."
    return text


def setup(
    host: Host, state: HostState | None, chosen: HostSettings, used: HostSettings
) -> PanelContent:
    """``chosen``: what was saved. ``used``: the same, with what was found on the host."""
    places = {s.id: s.label for s in state.sources if s.usable} if state else {}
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
            help="Where on the host RESTIC_REPOSITORY, the password and the others are set. They "
            f"are read there each time: Majakka only knows their names.{_found(state, used)}",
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
    hint = "Only to change what Majakka does by itself. "
    hint += (
        "It found out how to list the snapshots, so nothing is needed for that."
        if state and state.snapshots is not None and not state.problem
        else "It looks for the variables on the host to list the snapshots."
    )
    if not used.how:
        hint += " No scheduled backup was found that Majakka can run: choose how to make one."
    form = Form(fields=fields, button=button, stacked=True)
    return PanelContent(
        title_hint=f"restic {state.version}" if state and state.version else "",
        blocks=[Group(title="Repository", hint=hint, blocks=[form])],
    )
