"""Password files (htpasswd): users and the hashes of their passwords. Lines that are not changed
stay as they are, also remarks and what follows the hash."""

from __future__ import annotations

import hashlib
import re
import secrets

_SIGNS = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
_USER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,63}", re.ASCII)
_ROUNDS = 5000  # the usual number, which is then not in the hash
_ORDER = [(i * 22 % 63, (i * 22 + 21) % 63, (i * 22 + 42) % 63) for i in range(21)]


def check_user(name: str) -> str:
    if not _USER.fullmatch(name):
        raise ValueError(
            "A user has up to 64 letters, digits and . _ @ + -, and starts with a letter or digit."
        )
    return name


def check_password(password: str) -> str:
    if not password or len(password.encode()) > 128 or not password.isprintable():
        raise ValueError("Enter a password of up to 128 characters.")
    return password


def _digest(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _repeat(data: bytes, size: int) -> bytes:
    return (data * (size // len(data) + 1))[:size]


def sha512_crypt(password: str, salt: str = "") -> str:
    """As crypt(3) does with $6$, which nginx uses to check it: Python has none any more."""
    salt = salt or "".join(secrets.choice(_SIGNS) for _ in range(16))
    key, salt_ = password.encode(), salt.encode()
    size = len(key)
    other = _digest(key + salt_ + key)
    mixed = key + salt_ + _repeat(other, size)
    bits = size
    while bits:
        mixed += other if bits & 1 else key
        bits >>= 1
    now = _digest(mixed)
    p = _repeat(_digest(key * size), size)
    s = _repeat(_digest(salt_ * (16 + now[0])), len(salt_))
    for i in range(_ROUNDS):
        step = p if i & 1 else now
        if i % 3:
            step += s
        if i % 7:
            step += p
        now = _digest(step + (now if i & 1 else p))
    out = ""
    for a, b, c in _ORDER:
        number = now[a] << 16 | now[b] << 8 | now[c]
        out += "".join(_SIGNS[number >> 6 * n & 63] for n in range(4))
    out += _SIGNS[now[63] & 63] + _SIGNS[now[63] >> 6]
    return f"$6${salt}${out}"


def users(text: str) -> dict[str, str]:
    """Each user and the hash. nginx uses the first line of a name."""
    found: dict[str, str] = {}
    for line in text.splitlines():
        name, colon, rest = line.partition(":")
        if colon and name and not name.startswith("#"):
            found.setdefault(name, rest.partition(":")[0])
    return found


def kind(hash_: str) -> tuple[str, bool]:
    """What made this hash, and whether that is a good one."""
    if hash_.startswith("$6$"):
        return "SHA-512", True
    if hash_.startswith("$5$"):
        return "SHA-256", True
    if re.match(r"\$2[abxy]\$|\$y\$", hash_):
        return "bcrypt or yescrypt", True
    if hash_.startswith(("$apr1$", "$1$")):
        return "MD5", False
    if hash_.startswith(("{SHA}", "{SSHA}")):
        return "SHA-1", False
    if hash_.startswith("{PLAIN}"):
        return "not hashed", False
    return "DES", False


def put(text: str, name: str, hash_: str) -> str:
    """The file with this hash for the user, who may be new."""
    out, done = [], False
    for line in text.splitlines():
        user, colon, rest = line.partition(":")
        if colon and user == name:
            if done:
                continue
            _, more, remark = rest.partition(":")
            line, done = f"{name}:{hash_}{more}{remark}", True
        out.append(line)
    if not done:
        out.append(f"{name}:{hash_}")
    return "\n".join(out) + "\n"


def drop(text: str, names: set[str]) -> str:
    kept = [x for x in text.splitlines() if ":" not in x or x.partition(":")[0] not in names]
    return "\n".join(kept) + "\n" if kept else ""
