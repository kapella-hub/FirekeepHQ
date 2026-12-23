"""What one secret may be used for, and whether a given request is inside that.

The checks refuse anything with two readings. A path the Keep reads one way and the service another
is how a blocked path gets reached, so such a path is refused and never repaired.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from urllib.parse import unquote_to_bytes

from corpus.store import KNOWN_DEX_IDS

METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
MIN_VALUE_CHARS = 8
# web: agents get a stand-in. raw: the owner's exception, agents read the real value (an SSH key, a
# database password). locked: nothing may use it.
USES = ("web", "raw", "locked")

_LABEL = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
_HOST_RE = re.compile(rf"({_LABEL}(?:\.{_LABEL})*)(?::([0-9]{{1,5}}))?\Z")
_TOKEN_RE = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]{1,100}\Z")
_PATH_RULE_RE = re.compile(r"(\*|[A-Z]+) (/[^\s?#%\\;]*)\Z")
# Headers the exchange writes or that change where a request begins and ends.
_RESERVED_HEADERS = frozenset({
    "host", "content-length", "transfer-encoding", "connection", "cookie", "te", "trailer",
    "upgrade", "expect", "keep-alive", "proxy-authorization", "proxy-connection", "accept-encoding",
})


class RulesError(ValueError):
    """The rules as written do not say something safe. The message is for a person."""


@dataclass(frozen=True)
class Rules:
    use: str
    hosts: tuple[str, ...] = ()
    slot: dict = field(default_factory=lambda: {
        "kind": "header", "header": "Authorization", "prefix": "Bearer "})
    allow: tuple[str, ...] = ()
    block: tuple[str, ...] = ()
    per_hour: int = 600
    internal: bool = False
    plain_http: bool = False

    def to_dict(self) -> dict:
        data = asdict(self)
        for name in ("hosts", "allow", "block"):
            data[name] = list(data[name])
        return data


def dex_of(key: str) -> str | None:
    """The connector a `maildex.<id>`-style key belongs to, else None."""
    head, sep, rest = key.partition(".")
    return head if sep and rest and head in KNOWN_DEX_IDS else None


def normal_host(host: str) -> str:
    """One spelling per destination: lower case, no trailing dot, no default port."""
    text = host.strip().lower() if isinstance(host, str) else ""
    name, sep, port = text.partition(":")
    text = name.rstrip(".") + sep + port
    m = _HOST_RE.match(text)
    if not m or len(m.group(1)) > 253:
        raise RulesError(f"{host!r} is not a plain website name such as api.example.com")
    if m.group(2) is None:
        return m.group(1)
    number = int(m.group(2))
    if not 1 <= number <= 65535:
        raise RulesError(f"{host!r} has a port that does not exist")
    return m.group(1) if number == 443 else f"{m.group(1)}:{number}"


def _slot(slot: object) -> dict:
    if not isinstance(slot, dict):
        raise RulesError("slot must say where the key goes")
    if slot.get("kind") == "basic" and set(slot) == {"kind", "username"}:
        username = slot["username"]
        if not isinstance(username, str) or ":" in username or not username.isprintable() or len(username) > 200:
            raise RulesError("a login name cannot contain a colon or control characters")
        return {"kind": "basic", "username": username}
    if slot.get("kind") == "header" and set(slot) <= {"kind", "header", "prefix"}:
        header, prefix = slot.get("header"), slot.get("prefix", "")
        if not isinstance(header, str) or not _TOKEN_RE.match(header):
            raise RulesError(f"{header!r} is not a header name")
        if header.lower() in _RESERVED_HEADERS or header.lower().startswith("x-firekeep-"):
            raise RulesError(f"the key cannot go in the {header} header")
        if not isinstance(prefix, str) or len(prefix) > 50 or (prefix and not prefix.isprintable()):
            raise RulesError("the text before the key is not usable")
        return {"kind": "header", "header": header, "prefix": prefix}
    raise RulesError("slot must be a header or a basic login")


def _path_rules(name: str, value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or len(value) > 100:
        raise RulesError(f"{name} must be a list of at most 100 entries")
    for entry in value:
        m = _PATH_RULE_RE.match(entry) if isinstance(entry, str) else None
        if not m or (m.group(1) != "*" and m.group(1) not in METHODS):
            raise RulesError(f'{name}: {entry!r} must look like "POST /v1/keys" or "* /v1/keys"')
    return tuple(value)


def parse_rules(data: object, *, key: str, value: str) -> Rules:
    """Validate rules for `key`. `value` is only measured, never kept."""
    if dex_of(key):
        raise RulesError(f"{key} belongs to {dex_of(key)}, which manages it itself")
    if not isinstance(data, dict):
        raise RulesError("rules must be an object")
    unknown = set(data) - set(Rules.__dataclass_fields__)
    if unknown:
        raise RulesError(f"unknown rule: {', '.join(sorted(map(str, unknown)))}")
    use = data.get("use")
    if use not in USES:
        raise RulesError('use must be "web", "raw" or "locked"')
    flags = {}
    for name in ("internal", "plain_http"):
        flags[name] = data.get(name, False)
        if not isinstance(flags[name], bool):
            raise RulesError(f"{name} must be true or false")
    if flags["plain_http"] and not flags["internal"]:
        raise RulesError("an unencrypted connection is only possible to an internal host")
    per_hour = data.get("per_hour", 600)
    if isinstance(per_hour, bool) or not isinstance(per_hour, int) or not 1 <= per_hour <= 1_000_000:
        raise RulesError("per_hour must be a whole number from 1 to 1000000")
    hosts = data.get("hosts", [])
    if not isinstance(hosts, (list, tuple)) or len(hosts) > 20:
        raise RulesError("hosts must be a list of at most 20 website names")
    if flags["plain_http"] and any(isinstance(h, str) and h.strip().endswith(":443") for h in hosts):
        raise RulesError("port 443 is for encrypted connections")
    hosts = tuple(dict.fromkeys(normal_host(h) for h in hosts))
    if use == "web":
        if not hosts:
            raise RulesError("name at least one website this key is for")
        if len(value) < MIN_VALUE_CHARS:
            raise RulesError(
                f"a value under {MIN_VALUE_CHARS} characters cannot be hidden in replies, so agents cannot use it")
        if any(ch in value for ch in "\r\n\0"):
            raise RulesError("a value with line breaks cannot be sent as a web key")
    return Rules(
        use=use, hosts=hosts,
        slot=_slot(data["slot"]) if "slot" in data else Rules(use=use).slot,
        allow=_path_rules("allow", data.get("allow", [])),
        block=_path_rules("block", data.get("block", [])),
        per_hour=per_hour, **flags,
    )


def _is_sendable(path: str) -> bool:
    return path.startswith("/") and path.isascii() and not re.search(r"[\x00-\x20\x7f?#]", path)


def _clear_path(path: str) -> str | None:
    """The path as every server would read it, or None when servers could disagree."""
    if re.search(r"%(?![0-9A-Fa-f]{2})", path):
        return None
    try:
        decoded = unquote_to_bytes(path).decode("utf-8")
    except UnicodeDecodeError:
        return None
    # An encoded slash, a backslash, a second layer of encoding, a ";" parameter: all are read
    # differently by different servers.
    if re.search(r"%2f|%5c|%25", path, re.IGNORECASE) or any(ch in decoded for ch in "\\;"):
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
        return None
    if any(part in (".", "..") for part in decoded.split("/")) or "//" in decoded:
        return None
    return decoded


def _matches(rule: str, method: str, path: str, *, block: bool) -> bool:
    want, _, prefix = rule.partition(" ")
    if want not in ("*", method):
        return False
    prefix = prefix.rstrip("/")
    if not block:
        return path == prefix or path.startswith(prefix + "/")
    # Frameworks also serve /v1/keys as /V1/Keys, /v1/keys.json or "/v1/keys ".
    prefix, path = prefix.lower(), path.lower()
    return path.startswith(prefix) and not re.match(r"[a-z0-9_-]", path[len(prefix):])


def check_request(rules: Rules, host: str, method: str, path: str) -> str | None:
    """None when the request is inside the rules, else a short reason. `path` is as sent, no query."""
    if rules.use != "web":
        return "locked"
    try:
        host = normal_host(host)
    except RulesError:
        return "wrong_host"
    if host not in rules.hosts:
        return "wrong_host"
    if method not in METHODS:
        return "method"
    if not _is_sendable(path):
        return "unclear_path"
    if not rules.allow and not rules.block:
        # Nothing to walk around, and services do use encoded slashes (GitLab project names). But a path
        # that steps back goes somewhere else than the owner reads in the activity.
        steps = re.split(rb"[/\\]", unquote_to_bytes(path))
        return "unclear_path" if any(s.partition(b";")[0] in (b".", b"..") for s in steps) else None
    clear = _clear_path(path)
    if clear is None or not clear.isascii():  # letters that look or are read the same
        return "unclear_path"
    # Each list errs towards refusing: a block matches loosely, an allow only exactly.
    if any(_matches(r, method, clear, block=True) for r in rules.block):
        return "blocked_path"
    if rules.allow and not any(_matches(r, method, clear, block=False) for r in rules.allow):
        return "blocked_path"
    return None
