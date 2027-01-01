"""Which project a memory write is about, when the agent did not say.

Recall can be limited to one project, and a memory saved without a project is
invisible to it. Agents often leave the argument out, so the gateway fills it in
for the two calls that record work: ``ctx_start_session`` and ``memory_learn``.

In order: what the agent passed; the project of the session being written to; the
name of the git repository the gateway was started in. When none of those is known
the call goes through untouched: no project is better than a wrong one.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FILLED_TOOLS = frozenset({"ctx_start_session", "memory_learn"})
_MAX = 200  # Cortex's own limit on the field


def repo_project(cwd: Path | None = None) -> str | None:
    """The main checkout's folder name for the git repository containing `cwd`.

    Reads files only and never runs git: this happens in whatever folder the user
    opened, and that folder's git config is not ours to trust. A linked worktree
    resolves to the repository it belongs to, so a scratch checkout does not become
    a project of its own. A repository at the home folder or the filesystem root
    (dotfiles) says nothing about the work, and yields None.
    """
    try:
        here = (cwd or Path.cwd()).resolve()
        root = next((p for p in (here, *here.parents) if (p / ".git").exists()), None)
        if root is None:
            return None
        marker = root / ".git"
        if marker.is_file():
            text = marker.read_text(encoding="utf-8", errors="replace").strip()
            if text.startswith("gitdir:"):
                gitdir = (root / text[len("gitdir:"):].strip()).resolve()
                # <main>/.git/worktrees/<name>. A submodule (.git/modules/<name>)
                # is a repository in its own right and keeps its folder name.
                if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git":
                    root = gitdir.parent.parent.parent
        if root == Path.home().resolve() or root == root.parent:
            return None
        return root.name.strip().lower()[:_MAX] or None
    except (OSError, RuntimeError, ValueError):
        return None


def _given(arguments: dict[str, Any]) -> str | None:
    value = arguments.get("project")
    return value.strip() if isinstance(value, str) and value.strip() else None


class ProjectFiller:
    """Per-gateway memory of which session belongs to which project."""

    def __init__(self, cwd: Path | None = None) -> None:
        self._repo = repo_project(cwd)
        self._sessions: dict[str, str | None] = {}

    def fill(self, tool: str, params: dict[str, Any]) -> dict[str, Any]:
        """`params` with a project added when one is missing and known."""
        if tool not in FILLED_TOOLS:
            return params
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict) or _given(arguments):
            return params
        project = self._repo if tool == "ctx_start_session" else self._for_memory(arguments)
        if not project:
            return params
        return {**params, "arguments": {**arguments, "project": project}}

    def _for_memory(self, arguments: dict[str, Any]) -> str | None:
        session = arguments.get("session_id")
        if isinstance(session, str) and session in self._sessions:
            return self._sessions[session]
        if session in (None, "", "unknown", "default") and self._sessions:
            # Unnamed session: subagents share this gateway, so only answer when
            # every session started here agrees.
            projects = set(self._sessions.values())
            return projects.pop() if len(projects) == 1 else None
        return self._repo

    def note_session(self, params: dict[str, Any], response: dict[str, Any]) -> None:
        """Remember the project a successful ``ctx_start_session`` was given."""
        try:
            session = json.loads(response["result"]["content"][0]["text"])["session_id"]
        except (KeyError, IndexError, TypeError, ValueError):
            return
        if isinstance(session, str) and session:
            self._sessions[session] = _given(params.get("arguments") or {})
