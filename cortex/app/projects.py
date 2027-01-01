"""One name per project, whichever name a client used.

A project name is chosen by whoever writes: an agent says ``firekeep``, the client
kit falls back to the repository's folder and says ``firekeephq``. Recall matches
the name exactly, so the two would hide each other's memories.
``PROJECT_ALIASES`` maps the extra names to the one that is kept. It is applied to
memory writes and to every project-scoped memory read, so both spellings find the
same memories. Project is not part of a memory's identity, so this re-keys nothing.

Request models do not read Settings (see models.py), so the routes call this.
"""
from __future__ import annotations


def canonical_project(project: str | None, aliases: dict[str, str]) -> str | None:
    """Lowercased, trimmed, and mapped once: an alias of an alias is not followed."""
    if not project:
        return None
    name = project.strip().lower()
    return aliases.get(name, name) or None
