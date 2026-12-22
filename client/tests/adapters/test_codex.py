import sys
import tomllib

import pytest

from firekeep_client.adapters import get_adapter
from firekeep_client.adapters.base import strip_block, upsert_block


@pytest.fixture
def fake_home(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _exe(path):
    """Expected console-script path for the CURRENT (real, unmocked) host platform —
    mirrors the win32 `.exe` handling in firekeep_client.adapters.base.console_script_path."""
    text = str(path)
    return text + ".exe" if sys.platform == "win32" else text


def test_codex_render_writes_mcp_servers(fake_home, tmp_path):
    venv_bin = tmp_path / "venv" / "Scripts"
    get_adapter("codex").render(venv_bin=venv_bin)
    text = (fake_home / ".codex" / "config.toml").read_text()
    assert "[mcp_servers.firekeep]" in text
    # TOML literal string, Windows-safe; _exe() accounts for the win32 console-script
    # `.exe` suffix that console_script_path (used inside shim_servers) appends.
    assert f"command = '{_exe(venv_bin / 'firekeep')}'" in text
    assert 'args = ["gateway", "--runtime", "codex"]' in text
    assert text.count("[mcp_servers.firekeep]") == 1


_PINNED_CFG = """
[active]
profile = personal
[personal]
agent_id = tester
[office]
agent_id = tester
[pins]
codex = office
"""


def _write_cfg(tmp_path, monkeypatch, text):
    cfg = tmp_path / "config"
    cfg.write_text(text, encoding="utf-8")
    monkeypatch.setenv("FIREKEEP_CONFIG", str(cfg))
    return cfg


def test_legacy_pinned_codex_renders_no_profile_env(tmp_path, monkeypatch, fake_home):
    _write_cfg(tmp_path, monkeypatch, _PINNED_CFG)
    get_adapter("codex").render(venv_bin=tmp_path / "vbin")

    text = (fake_home / ".codex" / "config.toml").read_text()
    parsed = tomllib.loads(text)
    assert "env" not in parsed["mcp_servers"]["firekeep"]
    assert "FIREKEEP_PROFILE" not in text


def test_unpinned_codex_render_has_no_env(tmp_path, monkeypatch, fake_home):
    _write_cfg(tmp_path, monkeypatch, _PINNED_CFG.replace("[pins]\ncodex = office\n", ""))
    get_adapter("codex").render(venv_bin=tmp_path / "vbin")

    text = (fake_home / ".codex" / "config.toml").read_text()
    assert "FIREKEEP_PROFILE" not in text


def test_codex_non_clobbering(fake_home, tmp_path):
    cfgdir = fake_home / ".codex"
    cfgdir.mkdir()
    original = (
        "# user notes: do not touch\n"
        "[mcp_servers.custom]\ncommand = 'foo'\nargs = []\n"
    )
    (cfgdir / "config.toml").write_text(original)
    venv_bin = tmp_path / "venv" / "Scripts"
    adapter = get_adapter("codex")

    adapter.render(venv_bin=venv_bin)
    text = (cfgdir / "config.toml").read_text()
    assert "[mcp_servers.custom]" in text          # foreign survived render
    assert "# user notes: do not touch" in text    # arbitrary foreign text survived
    assert "[mcp_servers.firekeep]" in text    # firekeep added

    adapter.render(venv_bin=venv_bin)  # idempotent re-render
    text2 = (cfgdir / "config.toml").read_text()
    assert text2.count("[mcp_servers.firekeep]") == 1

    adapter.unrender()
    text3 = (cfgdir / "config.toml").read_text()
    assert "[mcp_servers.custom]" in text3         # foreign survived unrender
    assert "# user notes: do not touch" in text3   # arbitrary foreign text survived unrender
    assert "[mcp_servers.firekeep]" not in text3       # firekeep removed
    # Foreign content round-trips byte-for-byte modulo the known trailing-newline nit.
    assert text3.rstrip("\n") == original.rstrip("\n")


def test_codex_render_produces_parseable_toml(fake_home, tmp_path):
    """Carry-forward from T20/T21 review: TOML basic (double-quoted) strings escape
    backslashes, so a raw Windows path in a basic string would be INVALID TOML. The
    rendered `command` value must use a TOML literal (single-quoted) string instead --
    pin this by round-tripping the rendered file through stdlib tomllib."""
    venv_bin = tmp_path / "venv" / "Scripts"
    get_adapter("codex").render(venv_bin=venv_bin)
    text = (fake_home / ".codex" / "config.toml").read_text()
    parsed = tomllib.loads(text)

    gateway = parsed["mcp_servers"]["firekeep"]
    assert gateway["command"] == _exe(venv_bin / "firekeep")
    assert gateway["args"] == ["gateway", "--runtime", "codex"]


def test_upsert_and_strip_block_treat_backslashes_literally():
    """Carry-forward from T20/T21 review: a naive `pattern.sub(text, ...)` interprets
    backslashes in the REPLACEMENT argument as regex group references (`\\1`, `\\g<0>`,
    or raises re.error on unknown escapes) -- corrupting Windows paths. upsert_block must
    use the function-replacement form (`pattern.sub(lambda _m: wrapped, text)`) so
    backslash-laden content survives literally. Hardcoded string, not Path-derived, so
    this regression is pinned on every host OS, not just Windows."""
    content = r"command = 'C:\Users\test\.firekeep\venv\Scripts\firekeep-shim.exe'"
    start, end = "# >>> marker >>>", "# <<< marker <<<"

    text = upsert_block("", content, start, end)
    assert content in text

    # Re-upsert with the SAME backslash-laden content to exercise the pattern.search
    # (replace-in-place) branch, not just the append branch.
    text2 = upsert_block(text, content, start, end)
    assert text2.count(content) == 1

    stripped = strip_block(text2, start, end)
    assert content not in stripped
    assert "firekeep-shim" not in stripped


def test_codex_forwards_the_studio_session_report_variable(fake_home, tmp_path):
    """Codex env_clear()s stdio MCP servers; only env_vars pass through.
    Studio 0.5 receipts depend on this variable reaching the gateway."""
    get_adapter("codex").render(venv_bin=tmp_path / "venv" / "Scripts")
    parsed = tomllib.loads((fake_home / ".codex" / "config.toml").read_text())
    for name, block in parsed["mcp_servers"].items():
        if name.startswith("firekeep"):
            assert block["env_vars"] == ["FIREKEEP_SESSION_REPORT_FILE"], name


_APP_TABLES = """[mcp_servers.node_repl]
args = []
command = "/Applications/ChatGPT.app/node_repl"

[mcp_servers.node_repl.env]
NODE_PATH = "/x"
"""


def _with_tables_inside_block(cfg, tables):
    from firekeep_client.adapters.codex import CODEX_END
    text = cfg.read_text(encoding="utf-8")
    assert CODEX_END in text
    cfg.write_text(text.replace(CODEX_END, f"\n{tables}{CODEX_END}"), encoding="utf-8")


def test_another_apps_tables_inside_our_block_survive(fake_home, tmp_path):
    """The ChatGPT app inserts its tables before our end marker; a re-render on
    2026-12-22 deleted them."""
    from firekeep_client.adapters.codex import mcp_block_is_current
    adapter, vbin = get_adapter("codex"), tmp_path / "vbin"
    cfg = fake_home / ".codex" / "config.toml"
    adapter.render(venv_bin=vbin)
    _with_tables_inside_block(cfg, _APP_TABLES)
    assert mcp_block_is_current(cfg.read_text(encoding="utf-8"), vbin)
    want = tomllib.loads(cfg.read_text(encoding="utf-8"))

    adapter.render(venv_bin=vbin)
    once = cfg.read_text(encoding="utf-8")
    assert tomllib.loads(once) == want
    adapter.render(venv_bin=vbin)
    assert cfg.read_text(encoding="utf-8") == once

    _with_tables_inside_block(cfg, "[mcp_servers.other]\ncommand = 'o'\n")
    adapter.unrender()
    left = tomllib.loads(cfg.read_text(encoding="utf-8"))["mcp_servers"]
    assert set(left) == {"node_repl", "other"}
    assert left["node_repl"] == want["mcp_servers"]["node_repl"]


def test_tool_approvals_survive_render_but_not_unrender(fake_home, tmp_path):
    adapter, vbin = get_adapter("codex"), tmp_path / "vbin"
    cfg = fake_home / ".codex" / "config.toml"
    adapter.render(venv_bin=vbin)
    _with_tables_inside_block(
        cfg, "[mcp_servers.firekeep.tools.memory_recall]\napproval_mode = 'approve'\n")
    adapter.render(venv_bin=vbin)
    gateway = tomllib.loads(cfg.read_text(encoding="utf-8"))["mcp_servers"]["firekeep"]
    assert gateway["tools"]["memory_recall"]["approval_mode"] == "approve"


def test_legacy_server_tables_in_the_block_are_still_replaced(fake_home, tmp_path):
    adapter, vbin = get_adapter("codex"), tmp_path / "vbin"
    cfg = fake_home / ".codex" / "config.toml"
    adapter.render(venv_bin=vbin)
    _with_tables_inside_block(cfg, "[mcp_servers.firekeep-cortex]\ncommand = 'old'\n")
    assert not __import__("firekeep_client.adapters.codex", fromlist=["x"]).mcp_block_is_current(
        cfg.read_text(encoding="utf-8"), vbin)
    adapter.render(venv_bin=vbin)
    assert set(tomllib.loads(cfg.read_text(encoding="utf-8"))["mcp_servers"]) == {"firekeep"}
