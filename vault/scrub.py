"""Hide a secret in a reply before the model can read it.

A service can echo the key it was sent: a debug endpoint, an error message, a request logger. The
exchange passes every reply through here first. A secret split across two chunks must still be caught,
so the last stretch of each chunk is held back until more arrives.

HOW MUCH is held back must never depend on whether it looks like the secret. The caller sees the size
of every piece. If the scrubber paused only where the secret might begin, an agent able to store text
at the website and read it back would learn from the pauses which guess was right, one character at a
time. So the hold is a fixed length, cut short only at the end of a line, which no secret spans. That
is also what keeps a token stream (one event per line) on time. For the same reason a reply that ends
in the middle of the key is passed on as it is: hiding a beginning would confirm guesses of a beginning.

WHAT IT RECOGNISES is not a list of encoders. Those differ in which characters they escape, and a list
always misses one. Letters and digits are written as themselves by all of them, so each other character
is matched in every way it can be escaped, in any mixture. The same goes for base64, also inside a
longer piece of it, and hex; and all of it in UTF-16 and UTF-32.

A whole match does show, as the mark, so someone who can guess the entire value can confirm it here:
values people make up are guessable, and vault/api.py warns about short ones. It cannot catch a value a
service has transformed some other way (hashed, reversed, split into fields); the protection against
that is the fixed destination, not this file.
"""
from __future__ import annotations

import base64
import re
from collections.abc import Iterable, Iterator
from html.entities import html5

MARK = b"[hidden by Firekeep]"
# The hold is rounded up to this, so that it does not tell the secret's length either.
_STEP = 1024
_NAMES: dict[str, list[str]] = {}
for _name, _char in html5.items():
    if _name.endswith(";"):
        _NAMES.setdefault(_char, []).append(_name)


def _spellings(ch: str) -> tuple[bytes, int]:
    """A pattern for one character in every way it may be written, and its longest match."""
    raw = ch.encode("utf-8")
    if raw.isalnum():
        return raw, 1
    units = ch.encode("utf-16-be").hex(" ", 2).split()
    ways = [
        # JSON and JavaScript; more than one backslash when text was escaped again.
        (b"".join(rb"\\{1,4}u(?i:%b)" % u.encode() for u in units), 9 * len(units)),
        (b"".join(rb"\\{1,4}x(?i:%02x)" % b for b in raw), 7 * len(raw)),
        # An address, also escaped again.
        (b"".join(rb"%%(?:25){0,2}(?i:%02x)" % b for b in raw), 7 * len(raw)),
        # A web page.
        (rb"&(?:amp;)?#0{0,5}%d;" % ord(ch), 20),
        (rb"&(?:amp;)?#[xX]0{0,5}(?i:%x);" % ord(ch), 20),
        *((rb"&(?:amp;)?" + name.encode(), 5 + len(name)) for name in _NAMES.get(ch, ())),
        # Itself, last: "&" also begins "&amp;", and the longer reading is the one to hide.
        (rb"\\{1,4}" if ch == "\\" else rb"\\{0,3}" + re.escape(raw), 4 + len(raw)),
    ]
    if ch == " ":
        ways.append((rb"\+", 1))
    return b"(?:" + b"|".join(way for way, _ in ways) + b")", max(longest for _, longest in ways)


def _joined(parts: Iterable[tuple[bytes, int]]) -> tuple[bytes, int]:
    parts = list(parts)
    return b"".join(p for p, _ in parts), sum(n for _, n in parts)


def _base64(raw: bytes) -> Iterator[tuple[bytes, int]]:
    """Encoded by itself, or as part of something longer, where it can start at any of three places."""
    either = {c: _joined([(b"(?:", 0), _spellings(c), (b"|", 0), _spellings(d), (b")", 0)])
              for c, d in (("+", "-"), ("/", "_"))}
    equals, longest = _spellings("=")
    for before, shared in ((0, 0), (1, 2), (2, 3)):
        text = base64.b64encode(bytes(before) + raw).decode().rstrip("=")
        whole = (before + len(raw)) * 8 // 6  # the character after these also holds bits of what follows
        core, size = _joined(either.get(c) or _spellings(c) for c in text[shared:whole])
        if before == 0:
            rest, more = _joined(either.get(c) or _spellings(c) for c in text[whole:])
            core += b"(?:" + rest + b"(?:" + equals + b"){0,2})?"
            size += more + 2 * longest
        yield core, size


def _patterns(value: str) -> Iterator[tuple[bytes, int]]:
    raw = value.encode("utf-8")
    yield _joined(_spellings(ch) for ch in value)
    yield from _base64(raw)
    yield raw.hex().encode(), 2 * len(raw)
    yield raw.hex().upper().encode(), 2 * len(raw)


class Scrubber:
    """Feed it chunks; it returns what is safe to pass on."""

    def __init__(self, values: Iterable[str], pairs: Iterable[str] = ()) -> None:
        found = {p for value in (*values, *pairs) if value for p in _patterns(value)}
        self._patterns = [re.compile(pattern) for pattern, _ in sorted(found)]
        # Four bytes to a character is the widest text there is.
        self._hold = -(-4 * max((longest for _, longest in found), default=0) // _STEP) * _STEP
        self._held = b""
        self.found = False

    def feed(self, chunk: bytes) -> bytes:
        data = self._held + chunk
        done, self._held = self._run(data, max(len(data) - self._hold, data.rfind(b"\n") + 1))
        return done

    def finish(self) -> bytes:
        done, self._held = self.whole(self._held), b""
        return done

    def whole(self, data: bytes) -> bytes:
        """Something that is complete by itself, such as a header."""
        return self._run(data, len(data))[0]

    def _run(self, data: bytes, until: int) -> tuple[bytes, bytes]:
        """What may go, and what has to wait. A match that starts at or after `until` might still grow into
        a longer one, so it is decided when more bytes have arrived."""
        out, pos = [], 0
        for start, end in self._spans(data):
            if start >= until:
                break
            out += [data[pos:start], MARK]
            pos = end
            self.found = True
        until = max(pos, until)
        out.append(data[pos:until])
        return b"".join(out), data[until:]

    def _spans(self, data: bytes) -> Iterator[tuple[int, int]]:
        if b"\0" not in data:
            yield from self._find(data)
            return
        # UTF-16 and UTF-32 put zero bytes between the letters. Look without them, and translate back.
        where = None
        for start, end in self._find(data.translate(None, b"\0")):
            where = where or [i for i, byte in enumerate(data) if byte]
            yield where[start], where[end - 1] + 1

    def _find(self, data: bytes) -> Iterator[tuple[int, int]]:
        """Every place the secret is, in order; the longest where several start together."""
        ahead = [(p, m) for p in self._patterns if (m := p.search(data))]
        while ahead:
            start, end = min((m.span() for _, m in ahead), key=lambda span: (span[0], -span[1]))
            yield start, end
            # Only what was passed is searched again, or a reply full of echoes would take forever.
            ahead = [(p, m) for p, old in ahead
                     if (m := old if old.start() >= end else p.search(data, end))]


def scrub_bytes(data: bytes, values: Iterable[str], pairs: Iterable[str] = ()) -> bytes:
    return Scrubber(values, pairs).whole(data)
