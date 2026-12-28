"""Adding a site, step by step. The first steps only collect: what was entered goes along in the
buttons, and nothing is on the host until the site is made after the third. The last two get the
certificate, and are also there for a site that exists."""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from majakka.core.models import HealthStatus
from majakka.core.plugins import (
    Button,
    Buttons,
    Cell,
    FieldType,
    Form,
    InputField,
    PanelContent,
    Table,
    Text,
    utc_text,
)

from . import letsencrypt, model, pages
from .letsencrypt import Needed, Run, Seen
from .pages import Found, Place
from .state import Certificate, State

STEPS = ("Site", "Options", "HTTPS", "DNS records", "Certificate")
HOW = {
    "http": "Let's Encrypt, which visits the site on port 80",
    "dns": "Let's Encrypt, with a DNS record",
    "": "None: only HTTP",
}
HAVE = "have:"  # before the name of a certificate that is there
# What each of the first steps asks for.
ASKS = (
    ("name", "domains", "kind", "root", "upstream"),
    ("access", "max_body", "port", "https_port", "listing", "fallback", "websockets", "pass_login"),
    ("https", "redirect"),
)
LOCAL = (".lan", ".local", ".internal", ".home", ".localhost", ".test", ".home.arpa", ".arpa")


def why_not_public(domain: str, how: str) -> str:
    """Why Let's Encrypt cannot check this name, or an empty text."""
    name = domain.removeprefix("*.")
    try:
        ipaddress.ip_address(name)
    except ValueError:
        if "." in name and "_" not in name and model.DOMAIN.fullmatch(domain):
            if not name.endswith(LOCAL):
                if domain != name and how == "http":
                    return f"{domain} has a *, which only works with a DNS record."
                return ""
    return f"{domain} is not a public name, so Let's Encrypt cannot check it."


def _steps(now: int, first: int = 0) -> Text:
    said = [
        f"{'✓ ' if n < now else '➤ ' if n == now else ''}{n + 1 - first}. {x}"
        for n, x in enumerate(STEPS)
        if n >= first
    ]
    return Text(text="   →   ".join(said), hint=True)


def _typed(fields: Sequence[InputField], view: dict[str, str]) -> list[InputField]:
    """With what was entered before."""
    found = []
    for f in fields:
        if f.name in view:
            value: Any = view[f.name]
            if f.type is FieldType.BOOL:
                value = value == "true"
            elif f.type is FieldType.NUMBER:
                value = int(value) if value.isdecimal() else f.default
            elif f.choices and value not in f.choices:
                value = f.default
            f = f.model_copy(update={"default": value})
        found.append(f)
    return found


def new_site(
    found: Found, host: Place | None, state: State | None, view: dict[str, str], blocked: str
) -> PanelContent:
    """``blocked``: why there can be no certificate from Let's Encrypt on this host yet."""
    if not found:
        return pages.message("Nothing to add a site to: no host with nginx was read yet.")
    text = view.get("step", "0")
    step = int(text) if text in ("0", "1", "2") else 0
    if host is None or state is None:
        return PanelContent(blocks=[_steps(0), pages.choose_host(found, host)])
    blocks: list[Any] = [_steps(step)]
    if step == 0:
        blocks.append(pages.choose_host(found, host))
    fields = {f.name: f for f in pages.site_fields(state)}
    fields["https"] = _https_field(state, view.get("domains", ""))
    kind = view.get("kind", "static")
    asked = [fields[n] for n in ASKS[step] if n in fields]
    if step == 1:  # those that are for the other kind stay out
        asked = [
            f.model_copy(update={"when": {}}) for f in asked if f.when.get("kind", kind) == kind
        ]
    if step == 2:
        blocks += _https_help(blocked, view.get("domains", ""))
        # Let's Encrypt gets this too, but only an existing certificate has it from the start.
    # What the other steps have, so that nothing is lost on the way back either.
    names = [n for asks in ASKS for n in asks]
    kept = {k: v for k, v in view.items() if k in names and k not in {f.name for f in asked}}
    params = kept | {"host": host.id, "step": str(step)}
    more = []
    if step:
        more.append(Button(action="back", label="Back", params=params))
    last = step == 2
    button = Button(
        action="save" if last else "next",
        label="Add the site" if last else "Next",
        primary=True,
        params=params,
    )
    blocks.append(Form(fields=_typed(asked, view), button=button, more=more))
    return PanelContent(blocks=blocks)


def _https_field(state: State, domains: str) -> InputField:
    names = [d for d in domains.replace(",", " ").split() if d]
    choices = dict(HOW)
    for c in state.certificates:
        if c.lineage:
            choices[HAVE + c.lineage] = f"One that is there: {c.lineage}"
    usual = next((h for h in ("http", "dns") if not any(why_not_public(d, h) for d in names)), "")
    return InputField(
        name="https",
        label="Certificate",
        type=FieldType.SELECT,
        choices=choices,
        default=usual,
    )


def _https_help(blocked: str, domains: str) -> list[Any]:
    rows = [
        [
            "Visits the site on port 80",
            "An A record (IPv4), or AAAA (IPv6), that leads to this host. Port 80 open from the "
            "internet.",
            "By itself",
        ],
        [
            "With a DNS record",
            "A TXT record that you add when Majakka shows it. The site can stay closed to the "
            "internet. Also for *.example.com.",
            "By you, before it ends after 90 days: with a new record each time",
        ],
    ]
    blocks: list[Any] = [Table(columns=["Let's Encrypt", "What it needs", "Renewed"], rows=rows)]
    if blocked:
        text = f"Not possible on this host yet. {blocked} You can add the site, and get it later."
        blocks.append(Text(text=text, status=HealthStatus.WARNING))
    return blocks


# ---------------------------------------------------------------- the certificate
def certificate(
    host: Place,
    path: str,
    at: str,
    how: str,
    step: int,
    *,
    fresh: bool,
    names: list[str],
    seen: tuple[datetime, Seen] | None,
    run: Run | None,
    have: Certificate | None,
    blocked: str,
    files: bool,
) -> PanelContent:
    """``fresh``: the site was just added. ``have``: what its server for HTTPS has now."""
    here = {"host": host.id, "path": path, "at": at}
    now = here | {"how": how, "step": str(step)} | ({"new": "1"} if fresh else {})
    busy = run is not None and run.ended is None and bool(run.waits)
    done = have is not None and have.expires is not None and not busy
    first = 0 if fresh else 3
    blocks: list[Any] = [_steps(5 if done else step, first)]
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
