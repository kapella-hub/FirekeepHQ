"""The dashboard's memory search spans every namespace.

A namespace is a category, and naming one in a recall, ``default`` included,
searches only that one. The search used to send ``namespace: 'default'``, which
hid 677 of the live Keep's 3,035 active memories (2026-12-31).
"""
from __future__ import annotations

import re
from pathlib import Path

DASHBOARD = Path(__file__).resolve().parents[1] / "dashboard" / "index.html"


def test_no_dashboard_recall_names_a_namespace():
    src = DASHBOARD.read_text(encoding="utf-8")
    calls = [src[m.start():m.start() + 900].split("}) }", 1)[0]
             for m in re.finditer(r"'/memory/recall(?:/stream)?'", src)]
    assert calls, "the dashboard no longer calls /memory/recall"
    for call in calls:
        assert not re.search(r"\bnamespace\s*:", call), call[:400]
