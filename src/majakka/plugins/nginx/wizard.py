"""The page to get a certificate from Let's Encrypt for a site that is there, step by step."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Buttons,
    Cell,
    PanelContent,
    Table,
    Text,
    utc_text,
)

from . import letsencrypt, pages
from .letsencrypt import Needed, Run, Seen
from .pages import Place
from .state import Certificate

STEPS = ("DNS records", "Certificate")


def _steps(now: int) -> Text:
    """``now``: 3 or 4, or 5 if all is done."""
    said = [
        f"{'✓ ' if n < now else '➤ ' if n == now else ''}{n - 2}. {x}"
        for n, x in enumerate(STEPS, 3)
    ]
    return Text(text="   →   ".join(said), hint=True)


def certificate(
    host: Place,
    path: str,
    at: str,
    how: str,
    step: int,
    *,
    names: list[str],
    seen: tuple[datetime, Seen] | None,
    run: Run | None,
    have: Certificate | None,
    blocked: str,
    files: bool,
) -> PanelContent:
    """``have``: what its server for HTTPS has now."""
    here = {"host": host.id, "path": path, "at": at}
    now = here | {"how": how, "step": str(step)}
    busy = run is not None and run.ended is None and bool(run.waits)
    done = have is not None and have.expires is not None and not busy
    blocks: list[Any] = [_steps(5 if done else step)]
    if done and have and have.expires:
        blocks += _done(here, have, files)
    if blocked:
        return PanelContent(blocks=[*blocks, Text(text=blocked, status=HealthStatus.WARNING)])
    if done and not (have and have.manual) and how == "http":
        return PanelContent(blocks=blocks)
    other = "dns" if how == "http" else "http"
    switch = Button(
        action="certificate_page",
        label="Use a DNS record instead" if other == "dns" else "Use port 80 instead",
        params=now | {"how": other, "step": "3"},
    )
    if how == "http":
        blocks += _by_visit(now, names, seen, step, switch)
    else:
        blocks += _by_record(now, names, seen, run, switch)
    return PanelContent(blocks=blocks)


def _done(here: dict[str, str], have: Certificate, files: bool) -> list[Any]:
    assert have.expires is not None
    late = pages.expires_soon(have, datetime.now(UTC))
    text = f"HTTPS is on, for {', '.join(have.names)}. Valid until {utc_text(have.expires)}."
    if have.manual:
        text += " It is not renewed by itself: get it again with a new DNS record before that."
    items = [Button(action="files", label="Upload files", primary=True, params=here)]
    status = HealthStatus.WARNING if late else HealthStatus.OK
    return [Text(text=text, status=status), *([Buttons(items=items)] if files else [])]


def _by_visit(
    now: dict[str, str],
    names: list[str],
    seen: tuple[datetime, Seen] | None,
    step: int,
    switch: Button,
) -> list[Any]:
    check = Button(action="check_dns", label="Check", icon="refresh", with_label=True, params=now)
    if step == 3:
        text = (
            "Add these records where the DNS of the domain is managed, such as at your registrar. "
            "Then check them. New records can take some minutes to show, and changed ones as long "
            "as their old TTL."
        )
        blocks: list[Any] = [Text(heading="DNS records", text=text)]
        blocks += _records(names, "http", seen, [])
        blocks.append(_name_hint())
        blocks.append(
            Text(
                text="Port 80 has to be open from the internet too: if this host is behind a "
                "router, forward port 80 to it, and 443 for visitors.",
                hint=True,
            )
        )
        go = Button(
            action="certificate_page", label="Next", primary=True, params=now | {"step": "4"}
        )
        blocks.append(Buttons(items=[go, check, switch]))
        return blocks
    text = (
        "Test first: Let's Encrypt allows few failed tries in an hour, and a test does not count. "
        "Then get the certificate. Majakka turns on HTTPS with it, and sends HTTP on to that."
    )
    back = Button(action="certificate_page", label="Back", params=now | {"step": "3"})
    job = {k: now[k] for k in ("host", "path", "at")}
    test = Button(
        action="certificate", label="Test", outline=True, params=job | {"dry_run": "true"}
    )
    get = Button(action="certificate", label="Get the certificate", primary=True, params=job)
    return [Text(heading="Certificate", text=text), Buttons(items=[get, test, back])]


def _by_record(
    now: dict[str, str],
    names: list[str],
    seen: tuple[datetime, Seen] | None,
    run: Run | None,
    switch: Button,
) -> list[Any]:
    blocks: list[Any] = []
    if run and run.ended not in (None, 0):
        text = "The last try did not work. Its answer is below. Start again for new records."
        blocks.append(Text(text=text, status=HealthStatus.CRITICAL))
        blocks.append(Text(text=run.log[-3000:] or "(no output)", code=True))
    if run is None or not run.waits:
        text = (
            "Press Start, and certbot asks Let's Encrypt which TXT records it wants to see. They "
            f"are shown here. certbot then waits {letsencrypt.WAITS} minutes for you to add them."
        )
        start = Button(action="dns_start", label="Start", primary=True, params=now)
        blocks.append(Text(heading="DNS records", text=text))
        blocks += _records(names, "dns", seen, [])
        blocks.append(Buttons(items=[start, switch]))
        return blocks
    text = (
        "Add each of these TXT records where the DNS of the domain is managed, with a low TTL such "
        "as 60. A name can have more than one: keep them all. Once the check finds them, go on. "
        "You can delete them after that."
    )
    blocks.append(Text(heading="DNS records", text=text))
    blocks += _records(names, "dns", seen, run.wanted)
    blocks.append(_name_hint())
    go = Button(action="dns_finish", label="Get the certificate", primary=True, params=now)
    check = Button(action="check_dns", label="Check", icon="refresh", with_label=True, params=now)
    stop = Button(action="dns_stop", label="Cancel", params=now)
    blocks.append(Buttons(items=[go, check, stop]))
    return blocks


def _name_hint() -> Text:
    text = "Many DNS providers want only the part of the name before your domain."
    return Text(text=text, hint=True)


def _records(
    names: list[str],
    how: str,
    seen: tuple[datetime, Seen] | None,
    wanted: list[tuple[str, str]],
) -> list[Any]:
    rows: list[Needed] = letsencrypt.needed(names, how, seen[1] if seen else Seen(), wanted)
    if seen is None:
        rows = [r for r in rows if r.kind == "TXT" or (r.kind == "A" and how == "http")]
    if not rows:
        return []
    table = Table(
        columns=["Status", "Type", "Name", "Value", "Now"],
        fixed=["Status", "Type"],
        rows=[
            [
                Cell(
                    text=r.note if seen else "Not checked yet",
                    status=r.status if seen else HealthStatus.UNKNOWN,
                    icon=True,
                ),
                r.kind,
                r.name,
                r.value or ("-" if seen else "The public IPv4 address of this host"),
                Cell(text=", ".join(r.found) or "None", hint=r.note[:80]) if seen else None,
            ]
            for r in rows
        ],
    )
    when = f"Looked up at {letsencrypt.RESOLVER}: {utc_text(seen[0])}." if seen else ""
    return [table, *([Text(text=when, hint=True)] if when else [])]
