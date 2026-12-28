"""What Let's Encrypt needs before it gives a certificate: which DNS records there must be, whether
they are there, and certbot on the host.

It can check a domain in two ways. "http": it visits the site on port 80, so the domain has to lead
there. "dns": it looks for a TXT record that only certbot knows, once it runs. certbot then waits on
the host until the user has added that.

The DNS records are looked up from the host, at a public resolver over HTTPS: the resolver of the
host itself often gives the addresses of the local network.
"""

from __future__ import annotations

import base64
import json
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, field

from majakka.core.models import HealthStatus

from .state import PATHS

CA = "letsencrypt.org"
RESOLVER = "Cloudflare (1.1.1.1)"
WAITS = 60  # minutes that certbot waits for the records: it renews nothing else meanwhile
FOLDER = "/var/lib/majakka/dns"
MAX_NAMES = 50  # looked up at once

# Python is there, as certbot is written in it. It reads what to ask on its input.
_LOOKUP = r"""
import json, sys, urllib.request
from concurrent.futures import ThreadPoolExecutor
def get(url):
    ask = urllib.request.Request(url, headers={"accept": "application/dns-json"})
    with urllib.request.urlopen(ask, timeout=6) as r:
        return r.read(200000).decode()
def dns(q):
    try:
        a = json.loads(get("https://cloudflare-dns.com/dns-query?name=%s&type=%s" % tuple(q)))
        found = [[x["type"], x["data"]] for x in a.get("Answer", [])]
        return [*q, found if a["Status"] in (0, 3) else None]
    except Exception:
        return [*q, None]
def own(host):
    try:
        said = get("https://%s/cdn-cgi/trace" % host).splitlines()
        return next(x[3:] for x in said if x.startswith("ip="))
    except Exception:
        return ""
with ThreadPoolExecutor(12) as pool:
    ips = [pool.submit(own, x) for x in ("1.1.1.1", "[2606:4700:4700::1111]")]
    answers = list(pool.map(dns, json.load(sys.stdin)))
    said = {"ip4": ips[0].result(), "ip6": ips[1].result(), "answers": answers}
    print("@@dns " + json.dumps(said))
"""
LOOKUP_COMMAND = f"python3 -c {shlex.quote(_LOOKUP)}"
_NUMBERS = {"A": 1, "CNAME": 5, "TXT": 16, "AAAA": 28, "CAA": 257}


def parents(domain: str) -> list[str]:
    """The name and those above it, up to the one below the top: where a CAA record can be."""
    parts = domain.removeprefix("*.").split(".")
    return [".".join(parts[n:]) for n in range(max(1, len(parts) - 1))]


def challenge(domain: str) -> str:
    return f"_acme-challenge.{domain.removeprefix('*.')}"


def questions(domains: Sequence[str]) -> bytes:
    asked: dict[tuple[str, str], None] = {}
    for d in domains[:MAX_NAMES]:
        for kind in ("A", "AAAA"):
            asked[(d, kind)] = None
        asked[(challenge(d), "TXT")] = None
        for p in parents(d):
            asked[(p, "CAA")] = None
    return json.dumps([list(x) for x in asked]).encode()


@dataclass(slots=True)
class Seen:
    """What the internet sees now."""

    ip4: str = ""  # of the host, when it goes out to the internet
    ip6: str = ""
    # By name and type. None: it could not be looked up.
    answers: dict[tuple[str, str], list[str] | None] = field(default_factory=dict)

    def get(self, name: str, kind: str) -> list[str] | None:
        return self.answers.get((name, kind))


def parse_lookup(output: str) -> Seen:
    """Raises ValueError."""
    line = next((x for x in output.splitlines() if x.startswith("@@dns ")), "")
    if not line:
        raise ValueError("The DNS records could not be looked up: this needs python3 on the host.")
    said = json.loads(line.removeprefix("@@dns "))
    seen = Seen(ip4=str(said["ip4"]), ip6=str(said["ip6"]))
    if ":" in seen.ip4:
        seen.ip4 = ""
    for name, kind, found in said["answers"]:
        values = None
        if found is not None:
            # With a CNAME, the answer has that and then the addresses it leads to.
            values = [_data(kind, str(v)) for n, v in found if n == _NUMBERS[kind]]
        seen.answers[(name, kind)] = values
    if seen.answers and all(v is None for v in seen.answers.values()):
        raise ValueError(f"The host could not ask {RESOLVER} for the DNS records.")
    return seen


def _data(kind: str, value: str) -> str:
    if kind == "TXT":  # in quotes, and a long one in parts
        return "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', value)) or value
    if kind != "CAA" or not value.startswith("\\#"):
        return value
    raw = bytes.fromhex("".join(value.split()[2:]))  # RFC 3597, for a type that it does not know
    size = raw[1]
    tag, rest = raw[2 : 2 + size].decode("ascii", "replace"), raw[2 + size :]
    return f'{raw[0]} {tag} "{rest.decode("ascii", "replace")}"'


# ---------------------------------------------------------------- what there must be
@dataclass(frozen=True, slots=True)
class Needed:
    """One DNS record, and how it is now."""

    name: str
    kind: str
    value: str  # what it has to be; empty: nothing to add
    found: tuple[str, ...]
    status: HealthStatus
    note: str


def _caa(domain: str, seen: Seen) -> Needed:
    """Without one, any authority may give certificates. The closest name that has any counts."""
    name = domain.removeprefix("*.")
    want = f'0 issue "{CA}"'
    for p in parents(domain):
        found = seen.get(p, "CAA")
        if found is None:
            return Needed(p, "CAA", "", (), HealthStatus.UNKNOWN, "Could not be looked up.")
        if not found:
            continue
        parts = [x.split(None, 2) for x in found if len(x.split(None, 2)) == 3]
        tags: dict[str, list[str]] = {"issue": [], "issuewild": []}
        for _, tag, value in parts:
            if tag.lower() in tags:
                tags[tag.lower()].append(value.strip('"').split(";")[0].strip().lower())
        which = "issuewild" if domain.startswith("*.") and tags["issuewild"] else "issue"
        if not tags[which] or CA in tags[which]:
            return Needed(p, "CAA", "", tuple(found), HealthStatus.OK, "Lets Let's Encrypt.")
        want = f'0 {which} "{CA}"'
        note = "Only lets other authorities give certificates. Add this one."
        return Needed(p, "CAA", want, tuple(found), HealthStatus.CRITICAL, note)
    return Needed(name, "CAA", "", (), HealthStatus.OK, "None is needed.")


def _address(domain: str, kind: str, own: str, seen: Seen, other: bool) -> Needed | None:
    """``other``: the domain has an address of the other kind that is right."""
    found = seen.get(domain, kind)
    if found is None:
        return Needed(domain, kind, own, (), HealthStatus.UNKNOWN, "Could not be looked up.")
    has = tuple(found)
    if own and set(found) == {own}:
        return Needed(domain, kind, own, has, HealthStatus.OK, "Leads to this host.")
    if not found:
        if kind == "AAAA" or other:
            return None  # one of the two is enough
        note = "Not there yet." if own else "Not there yet: the public IPv4 address of this host."
        return Needed(domain, kind, own, (), HealthStatus.CRITICAL, note)
    if kind == "A" and not own:
        note = "Majakka could not find the public address of this host to compare it with."
        return Needed(domain, kind, "", has, HealthStatus.UNKNOWN, note)
    if kind == "AAAA":
        note = "Leads elsewhere, and Let's Encrypt tries IPv6 first. Correct or remove it."
        return Needed(domain, kind, own, has, HealthStatus.CRITICAL, note)
    note = "Leads elsewhere. That only works if port 80 there is sent on to this host."
    return Needed(domain, kind, own, has, HealthStatus.WARNING, note)


def needed(
    domains: Sequence[str], how: str, seen: Seen, wanted: Sequence[tuple[str, str]] = ()
) -> list[Needed]:
    """``wanted``: for "dns", the names and values of the TXT records that certbot asked for."""
    rows: list[Needed | None] = []
    if how == "http":
        for d in domains:
            six = seen.get(d, "AAAA")
            rows.append(_address(d, "A", seen.ip4, seen, bool(seen.ip6) and six == [seen.ip6]))
            rows.append(_address(d, "AAAA", seen.ip6, seen, False))
    for name, value in wanted if how == "dns" else ():
        found = seen.get(name, "TXT")
        ok = found is not None and value in found
        status = HealthStatus.OK if ok else HealthStatus.CRITICAL
        note = "It is there." if ok else "Not there yet."
        rows.append(Needed(name, "TXT", value, tuple(found or ()), status, note))
    return list(dict.fromkeys([*filter(None, rows), *(_caa(d, seen) for d in domains)]))


def problems(rows: Sequence[Needed]) -> list[str]:
    """What is not as it should be, in words, for a workflow."""
    return [
        f"{r.name} {r.kind}: {r.note}"
        + (f" It is {', '.join(r.found)}." if r.found else "")
        + (f" It should be {r.value}." if r.value else "")
        for r in rows
        if r.status is not HealthStatus.OK
    ]


# ---------------------------------------------------------------- certbot, with a DNS record
_HOOK = r"""#!/bin/sh
# From Majakka. certbot runs this for each domain: it says which record to add, and waits for it.
cd "$(dirname "$0")" || exit 1
if [ "$MAJAKKA_DNS" != yes ]; then
  echo "Majakka has to renew this certificate: it needs a new DNS record each time." >&2
  exit 1
fi
printf '_acme-challenge.%s\t%s\n' "$CERTBOT_DOMAIN" "$CERTBOT_VALIDATION" >> wanted
[ "${CERTBOT_REMAINING_CHALLENGES:-0}" = 0 ] || exit 0
touch ready
n=0
while [ $n -lt @TIMES@ ]; do
  [ -e go ] && exit 0
  sleep 3
  n=$((n + 1))
done
exit 1
"""


@dataclass(slots=True)
class Run:
    """How far certbot is."""

    wanted: list[tuple[str, str]] = field(default_factory=list)
    waits: bool = False  # until the records are there
    ended: int | None = None
    log: str = ""


def _folder(name: str) -> str:
    return f"{FOLDER}/{name}"


_SAY = (
    'p=$(cat pid 2>/dev/null); if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then echo @@runs; fi; '
    "[ -e ready ] && [ ! -e go ] && echo @@waits; "
    "[ -e exit ] && echo @@exit $(cat exit); "
    "echo @@wanted; cat wanted 2>/dev/null; echo @@log; tail -n 60 log 2>/dev/null; echo @@end"
)


def look_command(name: str) -> str:
    return f"cd {shlex.quote(_folder(name))} 2>/dev/null && {{ {_SAY}; }}; true"


def start_command(name: str, domains: list[str], email: str, hook: str) -> str:
    """Runs certbot in the background, and says which records it wants."""
    q, d = shlex.quote, _folder(name)
    script = base64.b64encode(_HOOK.replace("@TIMES@", str(WAITS * 20)).encode()).decode()
    certbot = (
        f"certbot certonly --non-interactive --agree-tos --manual --preferred-challenges dns "
        f"--manual-auth-hook {q(f'{d}/hook')} --cert-name {q(name)} -m {q(email)} "
        f"--no-eff-email --keep-until-expiring --renew-with-new-domains --deploy-hook {q(hook)} "
        + " ".join(f"-d {q(x)}" for x in domains)
    )
    # Its timer cannot renew this one, so it does not try, if this version can be told so.
    run = (
        "more=; certbot --help all 2>/dev/null | grep -q -- --no-autorenew && "
        f"more=--no-autorenew; MAJAKKA_DNS=yes {certbot} $more >log 2>&1; echo $? >exit"
    )
    return (
        f"{PATHS}mkdir -p {q(d)} && chmod 755 /var/lib/majakka && chmod 700 {FOLDER} && "
        f"cd {q(d)} || exit 1; "
        'p=$(cat pid 2>/dev/null); if [ -z "$p" ] || ! kill -0 "$p" 2>/dev/null; then '
        "rm -f wanted ready go exit log pid; "
        f"printf %s {script} | base64 -d >hook && chmod 700 hook; "
        f"setsid nohup sh -c {q(f'echo $$ >pid; {run}')} </dev/null >/dev/null 2>&1 & "
        "fi; n=0; while [ $n -lt 90 ] && [ ! -e ready ] && [ ! -e exit ]; do "
        f"sleep 1; n=$((n+1)); done; {_SAY}"
    )


def go_command(name: str) -> str:
    """The records are there: certbot goes on."""
    return (
        f"cd {shlex.quote(_folder(name))} || exit 1; touch go; "
        "n=0; while [ $n -lt 300 ] && [ ! -e exit ]; do sleep 1; n=$((n+1)); done; " + _SAY
    )


def stop_command(name: str) -> str:
    d = shlex.quote(_folder(name))
    return (
        f"cd {d} 2>/dev/null || exit 0; p=$(cat pid 2>/dev/null); "
        # Its own session, so all that it started ends too.
        '[ -n "$p" ] && kill -0 "$p" 2>/dev/null && kill -- -"$p" 2>/dev/null; '
        f"cd / && rm -rf {d}; echo @@done"
    )


def parse_run(output: str) -> Run:
    head, _, rest = output.partition("@@wanted\n")
    wanted, _, log = rest.partition("@@log\n")
    run = Run(log=log.rpartition("@@end")[0].strip())
    marks = head.split("\n")
    for line in wanted.splitlines():
        name, tab, value = line.partition("\t")
        if tab and (name, value) not in run.wanted:
            run.wanted.append((name, value))
    run.waits = "@@waits" in marks and "@@runs" in marks
    ended = next((x.split()[1:] for x in marks if x.startswith("@@exit")), None)
    if ended:
        run.ended = int(ended[0]) if ended[0].isdecimal() else 1
    return run
