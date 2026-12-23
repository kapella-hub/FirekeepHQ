"""The reply scrubber: the last thing between a service that echoes a key and the model."""
import base64
import json
import time
from urllib.parse import quote

import pytest

from vault.scrub import MARK, Scrubber, scrub_bytes

SECRET = 'sk-Real/Key+with "odd" chars=42'


def _forms(value: str) -> dict[str, bytes]:
    raw = value.encode()
    return {
        "plain": raw,
        "url": quote(value, safe="").encode(),
        "json": json.dumps(value)[1:-1].encode(),
        "base64": base64.b64encode(raw),
        "base64url": base64.urlsafe_b64encode(raw).rstrip(b"="),
        "hex": raw.hex().encode(),
    }


@pytest.mark.parametrize("form", list(_forms(SECRET)))
def test_every_form_is_hidden_when_split_at_every_byte(form):
    leaked = _forms(SECRET)[form]
    body = b"before " + leaked + b" after"
    for cut in range(len(body) + 1):
        s = Scrubber([SECRET])
        out = s.feed(body[:cut]) + s.feed(body[cut:]) + s.finish()
        assert leaked not in out, f"{form} survived a split at byte {cut}"
        assert out == b"before " + MARK + b" after"


def test_one_byte_at_a_time():
    s = Scrubber([SECRET])
    body = b"x" + SECRET.encode() + b"y"
    out = b"".join(s.feed(bytes([b])) for b in body) + s.finish()
    assert out == b"x" + MARK + b"y"


def test_streaming_is_not_delayed_when_nothing_could_match():
    """A token stream must reach the caller as it arrives, not a secret's length late."""
    s = Scrubber([SECRET])
    assert s.feed(b"data: hello\n\n") == b"data: hello\n\n"


def test_what_is_held_back_says_nothing_about_the_key():
    """If the scrubber paused only where the key might start, an agent that can store text at the website
    and read it back would see which guess made it pause, and learn the key one character at a time."""
    value = "abcdefgh-0123456789"

    def sizes(tail):
        s = Scrubber([value])
        text = b"x" * 5000 + tail
        return [len(s.feed(text)), len(s.feed(b"!" * 40)), len(s.finish())]
    assert sizes(b"abcdefgh") == sizes(b"abcdefgZ") == sizes(b"ZZZZZZZZ")


def test_how_much_is_held_back_does_not_tell_the_keys_length():
    def first(value):
        return len(Scrubber([value]).feed(b"x" * 9000))
    assert first("k" * 20) == first("k" * 40)


def test_a_finished_line_is_passed_on_at_once():
    s = Scrubber(["abcdefgh"])
    assert s.feed(b"data: abcd\n\n") == b"data: abcd\n\n"
    assert s.feed(b"abcd") == b"" and s.feed(b"zz\n") == b"abcdzz\n"


@pytest.mark.parametrize("echo", [
    "a\\u002Bb/c\\u003Cd\\u0026e\\u0027f=g",   # .NET
    "a+b/c\\u003cd\\u0026e'f=g",                 # Go
    "a+b/c&lt;d&amp;e&#x27;f=g", "a+b/c&lt;d&amp;e&#39;f=g", "a&#x2B;b/c&lt;d&amp;e&#x27;f=g",
    "a%2bb%2fc%3cd%26e%27f%3dg", "a%2Bb%2Fc%3Cd%26e'f%3Dg", "a+b/c%3Cd&e'f=g",
])
def test_the_ways_common_frameworks_write_special_characters(echo):
    out = scrub_bytes(b"<" + echo.encode() + b">", ["a+b/c<d&e'f=g"])
    assert out == b"<" + MARK + b">"


AWKWARD = "a+b/c<d&e'f=g"


@pytest.mark.parametrize("echo", [
    "a+b/c\\u003cd\\u0026e\\u0027f\\u003dg",       # Gson
    "a+b\\/c<d&e'f=g", "a+b\\\\/c<d&e\\'f=g",        # PHP, and escaped twice
    "a\\\\u002bb/c\\\\u003cd\\\\u0026e'f=g",        # JSON inside JSON
    "a%252Bb%252Fc%253Cd%2526e%2527f%253Dg",         # an address inside an address
    "a&plus;b&sol;c&lt;d&amp;e&apos;f&equals;g", "a&#43;b&#0047;c&#60;d&#38;e&#39;f&#061;g",
    "a\\x2bb/c\\x3Cd\\x26e\\x27f\\x3dg",
])
def test_ways_nobody_listed(echo):
    assert scrub_bytes(b"<" + echo.encode() + b">", [AWKWARD]) == b"<" + MARK + b">"


@pytest.mark.parametrize("wide", ["utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
@pytest.mark.parametrize("form", ["plain", "json", "base64", "hex"])
def test_wider_letters_split_anywhere(wide, form):
    leaked = _forms(SECRET)[form].decode().encode(wide)
    body = "before ".encode(wide) + leaked + " after\n".encode(wide)
    for cut in range(0, len(body) + 1, 7):
        s = Scrubber([SECRET])
        out = s.feed(body[:cut]) + s.feed(body[cut:]) + s.finish()
        assert MARK in out and s.found
        assert SECRET[3:9] not in out.replace(b"\0", b"").decode("latin-1")


@pytest.mark.parametrize("before", range(5))
def test_base64_of_something_that_contains_it(before):
    leaked = base64.b64encode(b"x" * before + SECRET.encode() + b", and more")
    out = scrub_bytes(leaked, [SECRET])
    assert MARK in out and len(out) - len(MARK) < len(leaked) - len(SECRET)


def test_ordinary_replies_are_not_touched():
    body = bytes(range(256)) * 40 + json.dumps({"a": "sk-Real/Key", "b": ["+", "="]}).encode()
    s = Scrubber([SECRET], pairs=["user:" + SECRET])
    assert s.feed(body) + s.finish() == body and not s.found


def test_a_reply_full_of_echoes_does_not_take_forever():
    s = Scrubber([SECRET])
    before = time.monotonic()
    out = s.feed((SECRET.encode() + b" ") * 20000) + s.finish()
    assert out.count(MARK) == 20000 and time.monotonic() - before < 5


def test_a_basic_login_is_hidden_in_its_encoded_form():
    s = Scrubber(["hunter2hunter2"], pairs=["admin:hunter2hunter2"])
    leaked = base64.b64encode(b"admin:hunter2hunter2")
    assert leaked not in s.feed(b"Basic " + leaked) + s.finish()


def test_a_key_longer_than_the_one_it_contains_is_hidden_whole():
    s = Scrubber(["abcdefgh", "abcdefghijkl"])
    assert s.feed(b"abcdefghijkl") + s.finish() == MARK


def test_scrub_bytes_is_the_one_shot_form():
    assert scrub_bytes(b"k=" + SECRET.encode(), [SECRET]) == b"k=" + MARK
