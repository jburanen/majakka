"""Hide what looks like a secret in the configuration of a device, before it is shown.

Oxidized only does that itself with its setting remove_secret, and not for every model. No list of
patterns can know every device, so this is a precaution and not a guarantee.
"""

from __future__ import annotations

import re
from collections import defaultdict

HIDDEN = "<hidden>"
CHANGED = "<hidden, changed>"

# What Oxidized hid already stays as it is.
_VALUE = (
    r"(?P<value>(?!<(?:hidden|secret|configuration|value|removed)\b)"
    r"(?:\"(?:[^\"\\]|\\.)*\"|'[^']*'|\S+?(?=[;,]?(?:\s|$))))"
)
_NAME = (
    r"(?:[\w-]*(?:password|passwd|passphrase|passcode|secret)(?:[-_]?(?:hash|key|string))?"
    r"|(?:[\w-]*[-_])?(?:psk|pre[-_]?shared[-_]?key|shared[-_]?key|key-string|set-key|server-key"
    r"|auth(?:entication)?-key|private-key|priv[-_]?key|api[-_]?key|encryption-key|token))"
)
# How the value is written, such as the 7 in "password 7 0822".
_KIND = (
    r"(?>(?:(?:\d{1,2}|level\s+\d+|ENC|encrypted|hash|sha\d*|md5|ascii|hex|text|plain-?text|clear"
    r"|cipher|irreversible-cipher|simple)\s+)*)"
)
_PATTERNS = [
    re.compile(pattern, re.I)
    for pattern in (
        rf"(?<![\w<-]){_NAME}[\"']?\s*[=:]\s*{_VALUE}",
        rf"(?<![\w<-]){_NAME}\s+{_KIND}{_VALUE}",
        # "key" alone is also the number of a key, or the start of a command about keys.
        rf"(?<![\w-])key\s+{_KIND}"
        rf"(?!(?:chain|generate|zeroize|exchange|config-key|id|type)\b|\d{{1,3}}(?:\s|$)){_VALUE}",
        rf"\b(?:message-digest-key\s+\d+|auth(?:entication)?(?:\s+mode)?)\s+(?:md5|sha\S*)\s+"
        rf"{_KIND}(?!key-){_VALUE}",
        rf"^\s*(?:standby|vrrp|glbp)\s+\d+\s+authentication\s+(?!md5\b){_KIND}{_VALUE}",
        rf"\bpriv(?:acy)?\s+(?:aes|des|3des)\S*\s+(?:\d{{3}}\s+)?{_KIND}{_VALUE}",
        # The word community is also in the settings of BGP, where it is no secret.
        rf"^\s*(?:\S+\s+){{0,2}}snmp\S*\s(?:.*?\s)?community\s+(?>(?:(?:read|write|ro|rw|name|cipher|simple|\d)\s+)*)"
        rf"{_VALUE}",
        rf"^\s*community\s+{_VALUE}(?=\s*\{{)",
        r"^\s*snmp-server\s+host\s+\S+(?>(?:\s+(?:(?:use-)?vrf\s+\S+|informs?|traps?"
        rf"|version\s+(?:1|2c|3\s+(?:no)?auth|3\s+priv)))*)\s+(?!community\b){_VALUE}",
        r"<[\w:-]*(?:password|passwd|secret|community|psk|pre-?shared-?key|token|key|prv)[\w-]*"
        r"(?:\s[^>]*)?>(?P<value>[^<]+)(?=</)",
    )
]
_KEY_START = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY")
_KEY_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY")

# By the section of the configuration and the text before the value: the values there.
Found = dict[tuple[str, str], set[str]]


def mask(text: str, before: Found | None = None) -> tuple[str, Found]:
    """The text without its secrets, and which there were. With ``before``, those of the version
    that it is compared with, a value that is another one now says so: a diff would not show it."""
    found: Found = defaultdict(set)
    section = ""
    key: list[str] | None = None  # the lines of the private key that it is in
    out = []

    def hide(where: tuple[str, str], value: str) -> str:
        found[where].add(value)
        known = before.get(where) if before else None
        return CHANGED if known and value not in known else HIDDEN

    for line in text.splitlines():
        if key is not None:  # in a private key
            if _KEY_END.search(line):
                out.append(hide((section, "private key"), "\n".join(key)))
                out.append(line)
                key = None
            else:
                key.append(line)
            continue
        # Only what is indented is in a section.
        inside = section if line[:1].isspace() else ""
        for pattern in _PATTERNS:
            at = 0
            while match := pattern.search(line, at):
                start, end = match.span("value")
                where = inside, line[:start].replace(CHANGED, HIDDEN)
                new = hide(where, match["value"])
                line = line[:start] + new + line[end:]
                at = start + len(new)
        out.append(line)
        if _KEY_START.search(line) and not _KEY_END.search(line):
            key = []
        elif line and not line[0].isspace():
            section = line.replace(CHANGED, HIDDEN)
    if key is not None:  # it has no end
        out.append(hide((section, "private key"), "\n".join(key)))
    return "\n".join(out), found
