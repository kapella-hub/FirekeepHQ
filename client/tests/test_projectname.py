"""The gateway names the project when the agent did not (firekeep_client.projectname)."""
from __future__ import annotations

import json

import pytest

from firekeep_client import projectname
from firekeep_client.gateway import Gateway
from firekeep_client.projectname import ProjectFiller, repo_project


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "MyRepo"
    (root / ".git").mkdir(parents=True)
    (root / "src" / "deep").mkdir(parents=True)
    return root


def _started(session_id):
    return {"result": {"content": [{"type": "text", "text": json.dumps({"session_id": session_id})}]}}


def _start(filler, session_id, **arguments):
    params = filler.fill("ctx_start_session", {"name": "ctx_start_session", "arguments": arguments})
    filler.note_session(params, _started(session_id))
    return params["arguments"]


def _learn(filler, **arguments):
    return filler.fill("memory_learn", {"arguments": arguments})["arguments"].get("project")


def test_the_repository_folder_is_found_from_a_subfolder(repo):
    assert repo_project(repo / "src" / "deep") == "myrepo"


def test_a_linked_worktree_is_its_main_repository(repo, tmp_path):
    (repo / ".git" / "worktrees" / "wt").mkdir(parents=True)
    tree = tmp_path / "scratch"
    tree.mkdir()
    (tree / ".git").write_text(f"gitdir: {repo / '.git' / 'worktrees' / 'wt'}\n")
    assert repo_project(tree) == "myrepo"


def test_a_submodule_keeps_its_own_name(repo):
    sub = repo / "Vendored"
    sub.mkdir()
    (sub / ".git").write_text("gitdir: ../.git/modules/Vendored\n")
    assert repo_project(sub) == "vendored"


def test_no_repository_or_a_repository_at_home_says_nothing(repo, tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    if not any((p / ".git").exists() for p in plain.parents):
        assert repo_project(plain) is None
    monkeypatch.setattr(projectname.Path, "home", staticmethod(lambda: repo))
    assert repo_project(repo / "src") is None


def test_an_explicit_project_always_wins(repo):
    filler = ProjectFiller(repo)
    assert _start(filler, "s1", goal="g", project="Other")["project"] == "Other"
    assert _learn(filler, session_id="s1", project="Third") == "Third"


def test_a_memory_takes_its_sessions_project_over_the_folder(repo):
    filler = ProjectFiller(repo)
    _start(filler, "s1", goal="g", project="other")
    assert _learn(filler, session_id="s1") == "other"
    assert _learn(filler) == "other"
    assert _learn(filler, session_id="started-elsewhere") == "myrepo"


def test_sessions_that_disagree_leave_an_unnamed_write_alone(repo):
    filler = ProjectFiller(repo)
    _start(filler, "s1", goal="g", project="a")
    _start(filler, "s2", goal="g", project="b")
    assert _learn(filler, session_id="unknown") is None
    assert _learn(filler, session_id="s2") == "b"


def test_a_session_without_a_project_gets_the_folder(repo):
    filler = ProjectFiller(repo)
    assert _start(filler, "s1", goal="g")["project"] == "myrepo"
    assert _start(filler, "s2", goal="g", project="  ")["project"] == "myrepo"


def test_nothing_known_or_another_tool_passes_through_untouched(repo, tmp_path):
    filler = ProjectFiller(repo)
    params = {"name": "memory_recall", "arguments": {"task": "t"}}
    assert filler.fill("memory_recall", params) is params
    filler._repo = None
    params = {"name": "memory_learn", "arguments": {"action": "a"}}
    assert filler.fill("memory_learn", params) is params


@pytest.mark.parametrize("response", [
    {}, {"error": {"code": 1}}, {"result": {"content": []}},
    {"result": {"content": [{"type": "text", "text": "not json"}]}},
    {"result": {"content": [{"type": "text", "text": "[]"}]}},
])
def test_an_unreadable_session_reply_is_ignored(repo, response):
    filler = ProjectFiller(repo)
    filler.note_session({"arguments": {"project": "x"}}, response)
    assert filler._sessions == {}


class _Backend:
    name, state = "cortex", "ready"
    tools = [{"name": "ctx_start_session", "inputSchema": {}}, {"name": "memory_learn", "inputSchema": {}}]

    def __init__(self):
        self.calls = []

    def discover(self, protocol_version):
        pass

    def request(self, method, params, **kwargs):
        self.calls.append(params)
        return {"jsonrpc": "2.0", "id": "x", **_started("s1")}


def test_the_gateway_forwards_the_filled_project(repo, monkeypatch):
    monkeypatch.delenv("FIREKEEP_TOOLSET", raising=False)
    monkeypatch.chdir(repo)
    gateway = Gateway()
    backend = _Backend()
    gateway.backends = [backend]
    for name, args in (("ctx_start_session", {"goal": "g", "project": "named"}),
                       ("memory_learn", {"action": "a", "outcome": "b", "session_id": "s1"})):
        gateway.handle({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
    assert backend.calls[1]["arguments"]["project"] == "named"


def test_a_curated_toolset_is_never_filled(repo, monkeypatch):
    monkeypatch.setenv("FIREKEEP_TOOLSET", "chat")
    monkeypatch.chdir(repo)
    assert Gateway().projects is None
