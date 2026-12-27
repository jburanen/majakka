"""What the panels of the restic plugin show."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from urllib.parse import quote

from majakka.core.models import HealthStatus, Host
from majakka.core.plugins import (
    Block,
    Button,
    Cell,
    FieldType,
    Form,
    Group,
    InputField,
    PanelContent,
    Table,
    Text,
    utc_text,
)

from .live import label
from .state import FILE, HostSettings, HostState, Runs, Snapshot, last_failed, last_ok

HOW = {
    "": "Not chosen",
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
            "Last successful",
            "Last failed",
            "Schedule",
            "Next",
            "Snapshots",
            "",
        ],
        fixed=["Status", "Last successful", "Last failed", "Next", "Snapshots"],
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


def schedules(
    host: Host, state: HostState | None, runs: Runs, blocked: str, doing: str
) -> PanelContent:
    look, words = status(state, runs)
    good, bad = last_ok(state, runs), last_failed(state, runs)
    blocks: list[Block] = [
        Text(
            text=f"{doing.capitalize()} now." if doing else f"{words.rstrip('.')}.",
            status=None if doing else look,
        ),
        Text(
            text=f"Last successful: {utc_text(good) if good else 'none known'}. "
            f"Last failed: {utc_text(bad) if bad else 'none known'}.",
            hint=True,
        ),
    ]
    if runs.error and bad == runs.failed_at:
        blocks.append(Text(text=f"The last backup from Majakka: {runs.error}", hint=True))
    found = state.schedules if state else []
    blocks.append(
        Table(
            columns=["Active", "Schedule", "Next", "Command", "Found in", "Service"],
            fixed=["Active", "Next"],
            rows=[
                [
                    Cell(
                        text="Not active: it starts no backups"
                        if not s.active
                        else "Active"
                        if s.backs_up
                        else "Active, but it makes no backups",
                        status=HealthStatus.OK if s.active else HealthStatus.WARNING,
                        dot=True,
                    ),
                    s.when,
                    s.next_at,
                    Cell(text=s.command, tooltip=s.command),
                    s.source,
                    s.unit,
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
                ),
                _run(host, blocked),
            ],
        )
    )
    return PanelContent(blocks=blocks, reload_seconds=5 if doing else None)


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
            hidden=["User"] if others else ["Host", "User"],
            fixed=["Time", "Size", "Added", "Snapshot"],
            rows=[_row(s) for s in shown],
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


def _row(s: Snapshot) -> list[str | datetime | Cell]:
    folders = ", ".join(s.paths)
    return [
        s.time,
        s.hostname,
        Cell(text=folders, tooltip=folders),
        ", ".join(s.tags),
        size(s.size),
        size(s.added),
        s.username,
        Cell(text=s.id[:8], tooltip=s.id),
    ]


def no_variables(state: HostState) -> str:
    """Why restic cannot be run: nothing on the host says which repository to use."""
    for s in state.sources:
        if unknown := [x for x in s.unknown if x.startswith("RESTIC_REPOSITORY")]:
            return (
                f"{s.label}: a command works out {unknown[0]}, and Majakka does not run it. Name "
                "an environment file on the page of this host."
            )
    return (
        "No RESTIC_REPOSITORY was found where backups run on this host. Name an environment file "
        "on its page."
    )


def _found(state: HostState | None, used: HostSettings) -> str:
    """The names of the variables that restic gets. Majakka does not know more than these."""
    if used.env_file:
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
            default=used.how,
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
    hint = "How Majakka reads the snapshots of this host, and makes a backup."
    if used != chosen:
        hint += " Some of this was found on the host, and is used until you save something else."
    return PanelContent(
        blocks=[Group(title="Repository", hint=hint, blocks=[Form(fields=fields, button=button)])]
    )
