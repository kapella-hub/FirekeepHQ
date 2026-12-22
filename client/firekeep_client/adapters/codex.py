"""Codex adapter: ~/.codex/config.toml [mcp_servers.*] plus ~/.codex/AGENTS.md.

TOML has no stdlib writer, so the firekeep MCP servers are managed as a marker-delimited
TEXT block. Foreign [mcp_servers.*] sections outside the markers are never parsed or
rewritten, so they survive render/unrender untouched (non-clobbering).

Foreign sections INSIDE the markers survive too, moved to just after the block. The
ChatGPT/Codex app rewrites config.toml itself and inserts its own tables next to
ours, before our end marker (seen 2026-12-22: `mcp_servers.node_repl`), so "between
the markers" does not mean "written by Firekeep".

Codex has NO HOOK SURFACE — no session_start, no pre_tool, nothing. Every other
runtime gets the cognitive protocol two ways (the rendered instruction block AND
the hook-delivered briefing); Codex can only get it the first way. Until 2026-07-29
it got neither: this adapter rendered MCP servers and no instruction file at all,
so a Codex user received ~94 tools and not one word about when to use them, while
docs/SETUP-CODEX.md described an AGENTS.md that was never written.

That made Codex the worst-affected runtime for the failure this fixes — an agent
told "deploy to my vps" answering that it did not know, with the answer sitting in
memory at 100% confidence.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from firekeep_client.adapters.base import (
    FIREKEEP_INSTRUCTIONS,
    LEGACY_MCP_KEYS,
    Adapter,
    shim_servers,
    strip_block,
    strip_marked_block,
    upsert_block,
    upsert_marked_block,
    write_text_if_changed,
)

CODEX_START = "# >>> firekeep-client (managed — do not edit below) >>>"
CODEX_END = "# <<< firekeep-client (managed) <<<"


def _toml_block(venv_bin: Path) -> str:
    # "codex" literal (CodexAdapter.name) rather than a parameter: this module
    # renders exactly one runtime, and mcp_block_is_current must compare against
    # the same rendered form.
    lines: list[str] = []
    for name, (cmd, args) in shim_servers(venv_bin, "codex").items():
        arglist = ", ".join(f'"{a}"' for a in args)
        lines.append(f"[mcp_servers.{name}]")
        # TOML literal (single-quoted) string: no escape processing -> Windows backslashes safe.
        lines.append(f"command = '{cmd}'")
        lines.append(f"args = [{arglist}]")
        # Codex clears the env of stdio MCP servers; forward what Firekeep
        # Studio sets per run (spec 2026-10-11 §7.2).
        lines.append('env_vars = ["FIREKEEP_SESSION_REPORT_FILE"]')
        lines.append("")
    return "\n".join(lines).rstrip()


_HEADER = re.compile(r"^[ \t]*\[\[?[ \t]*([^\]\n]+?)[ \t]*\]\]?[ \t]*(?:#.*)?$", re.MULTILINE)


def _split_block(text: str) -> tuple[str, str, str] | None:
    """(own server tables, own SUBtables, foreign tables) found between the markers,
    or None when there is no complete block.

    A subtable of ours (`[mcp_servers.firekeep.tools.x]`) is written by Codex to hold
    the user's per-tool approvals: kept on render, dropped on unrender, where it would
    otherwise define a server with no command.
    """
    start = text.find(CODEX_START)
    end = text.find(CODEX_END, start + len(CODEX_START))
    if start == -1 or end == -1:
        return None
    body = text[start + len(CODEX_START):end]
    ours = {"firekeep", *LEGACY_MCP_KEYS}
    heads = list(_HEADER.finditer(body))
    own = [body[:heads[0].start()] if heads else body]
    sub: list[str] = []
    foreign: list[str] = []
    for i, head in enumerate(heads):
        stop = heads[i + 1].start() if i + 1 < len(heads) else len(body)
        parts = [p.strip().strip("\"'") for p in head.group(1).split(".")]
        if len(parts) < 2 or parts[0] != "mcp_servers" or parts[1] not in ours:
            bucket = foreign
        elif len(parts) == 2:
            bucket = own
        elif parts[1] == "firekeep" and parts[2] == "tools":
            bucket = sub
        else:
            bucket = own
        bucket.append(body[head.start():stop])
    return "".join(own).strip(), "".join(sub).strip(), "".join(foreign).strip()


def _move_out(text: str, *kept: str) -> str:
    """Re-seat `kept` tables just after the end marker, leaving the block itself."""
    rescued = "\n\n".join(k for k in kept if k)
    if not rescued:
        return text
    at = text.find(CODEX_END, text.find(CODEX_START)) + len(CODEX_END)
    return f"{text[:at]}\n\n{rescued}\n{text[at:]}"


def mcp_block_is_current(text: str, venv_bin: Path) -> bool:
    """Whether the block's OWN tables are exactly what this adapter would render.
    Another app's table between the markers does not make our gateway stale."""
    split = _split_block(text)
    return split is not None and split[0] == _toml_block(venv_bin)


class CodexAdapter(Adapter):
    name = "codex"

    def _path(self) -> Path:
        return Path.home() / ".codex" / "config.toml"

    def _instructions_path(self) -> Path:
        # Codex's global rules file. A USER-OWNED file, so only the
        # marker-delimited block is ever touched — the claude-CLAUDE.md precedent,
        # not kiro's whole-file steering doc.
        return Path.home() / ".codex" / "AGENTS.md"

    def _render_instructions(self) -> None:
        # Best-effort, mirroring the opencode adapter: an unwritable AGENTS.md must
        # never fail the install. The MCP servers are the load-bearing part; losing
        # the instruction block degrades behaviour, losing the servers breaks it.
        path = self._instructions_path()
        try:
            existing = path.read_text(encoding="utf-8") if path.exists() else ""
            write_text_if_changed(path, upsert_marked_block(existing, FIREKEEP_INSTRUCTIONS))
        except OSError as exc:
            print(
                f"firekeep: WARNING — could not update Codex instructions at "
                f"{path}: {exc}; MCP registration succeeded, but proactive memory "
                "and Decision Board use may be reduced. Fix the file permissions "
                "and run `firekeep install --runtime codex`.",
                file=sys.stderr,
            )

    def _unrender_instructions(self) -> None:
        path = self._instructions_path()
        try:
            if not path.exists():
                return
            existing = path.read_text(encoding="utf-8")
            stripped = strip_marked_block(existing)
            if stripped != existing:
                path.write_text(stripped, encoding="utf-8")
        except OSError:
            pass

    def render(self, *, venv_bin: Path) -> None:
        path = self._path()
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        split = _split_block(text)
        if split:
            text = _move_out(text, split[1], split[2])
        updated = upsert_block(text, _toml_block(venv_bin), CODEX_START, CODEX_END)
        write_text_if_changed(path, updated)
        self._render_instructions()

    def unrender(self) -> None:
        self._unrender_instructions()
        path = self._path()
        if not path.exists():
            return
        text = path.read_text(encoding="utf-8")
        split = _split_block(text)
        if split:
            text = _move_out(text, split[2])
        stripped = strip_block(text, CODEX_START, CODEX_END)
        write_text_if_changed(path, stripped)
