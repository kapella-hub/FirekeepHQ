"""Best-effort git workspace snapshot (stdlib subprocess) for stop/prompt/
sidecar. SP1b Task 19 Part C: sidecar's _collect_snapshot duplicated this
logic with drift (cwd support, timeout 10 vs 5) -- this is now the ONE
implementation; sidecar delegates to workspace_snapshot(cwd=...)."""
from __future__ import annotations

import subprocess

_TIMEOUT = 10  # unified (was 5 here, 10 in sidecar's duplicate)


def _git(args: list[str], *, cwd: str | None = None) -> str:
    # encoding is EXPLICIT. `text=True` alone decodes with the locale's preferred
    # encoding, which on Windows is the ANSI code page (cp1252), while git writes
    # commit subjects and paths as UTF-8 — so every non-ASCII character arrived
    # as mojibake. Seen live in a queued distill task's context, 2026-12-18: the
    # em dash in "release(studio): 0.6.2 — first published 0.6" stored as the
    # three characters cp1252 makes of its UTF-8 bytes (E2 80 94). The
    # snapshot is what session resumption and Night Shift read back, so the
    # garbling was stored, not just displayed. errors="replace" because a
    # legacy-encoded commit must degrade to one odd character, not to an empty
    # snapshot via the except below.
    try:
        r = subprocess.run(
            ["git", *args], capture_output=True, text=True, timeout=_TIMEOUT, cwd=cwd,
            encoding="utf-8", errors="replace",
        )
        return (r.stdout or "").strip()
    except Exception:  # noqa: BLE001 — not a git repo / git absent
        return ""


def workspace_snapshot(*, cwd: str | None = None) -> str:
    """cwd defaults to None (subprocess's own default: current process cwd),
    unchanged for the stop.py/prompt.py callers. The sidecar passes its own
    workdir explicitly since it may not share the hook process's cwd."""
    branch = _git(["branch", "--show-current"], cwd=cwd) or "unknown"
    log = _git(["log", "--oneline", "-3"], cwd=cwd) or "no commits"
    diff = _git(["diff", "--stat"], cwd=cwd) or "no changes"
    staged = _git(["diff", "--cached", "--stat"], cwd=cwd) or "nothing staged"
    return (
        f"branch: {branch}\n"
        f"recent_commits:\n{log}\n"
        f"changed_files:\n{diff}\n"
        f"staged_files:\n{staged}"
    )
