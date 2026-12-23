"""`firekeep hands enable|disable|status|allow|chord|config|evidence` and the
doctor row.

Hands is a capability, not an index (Task 1, `dexes.KNOWN_DEXES["hands"]`,
`role="capability"`) — never seeded, opt-in only via `enable`. `enable` and
`disable` are the kit's own (they touch the venv and the registry); every
other action is a translator onto `firekeep_hands.cli.main`, imported lazily
so a kit without the wheel keeps every other command working.

PyPI squat guard (ruling, 2026-09-05): `firekeep-hands` is not yet published,
so `enable` refuses a bare install (no `--from` and no `--pypi`) rather than
`pip install`-ing a name a third party could still claim.
"""
import types

import pytest

from firekeep_client import cli, dexes


@pytest.fixture
def registry_home(tmp_path, monkeypatch):
    """Like test_cli_dex.py's fixture of the same name: leaves `is_installed`
    at its real probe, since these tests care whether hands' wheel is
    ACTUALLY present (it is not, until `enable` installs it)."""
    monkeypatch.setenv("FIREKEEP_CONFIG", str(tmp_path / "config"))
    monkeypatch.setenv("FIREKEEP_LOG_DIR", str(tmp_path / "logs"))
    return tmp_path


def _args(**kw):
    base = {"action": None, "source": None, "pypi": False, "no_autostart": False,
            "purge": False, "rest": []}
    base.update(kw)
    return types.SimpleNamespace(**base)


def test_firekeep_hands_is_published_on_pypi():
    # Flipped in client 1.7.2: firekeep-hands 0.1.0 was published through the
    # `pypi-hands` trusted publisher on 2026-10-06, byte-identical to the wheel
    # on the dist host (sha256 7358bdda...). The squat guard below still
    # protects any kit built with the flag off.
    assert cli.HANDS_PYPI_PUBLISHED is True


def test_bare_enable_installs_from_pypi_once_published(registry_home, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "_pip_install", lambda python, spec: calls.append(("pip", spec)))
    monkeypatch.setattr(dexes, "is_installed", lambda m: True)
    monkeypatch.setattr(cli, "_run_hands_broker", lambda argv: calls.append(("broker", tuple(argv))) or 0)
    monkeypatch.setattr(cli, "HANDS_PYPI_PUBLISHED", True)
    assert cli.cmd_hands(_args(action="enable")) == 0
    assert calls == [("pip", cli.HANDS_WHEEL_SPEC), ("broker", ("install-autostart",))]
    assert dexes.read_registry()["hands"]["source"] == "pypi"


def test_enable_with_no_source_and_pypi_not_published_refuses(registry_home, monkeypatch, capsys):
    monkeypatch.setattr(cli, "HANDS_PYPI_PUBLISHED", False)
    assert cli.cmd_hands(_args(action="enable")) == 2
    err = capsys.readouterr().err
    assert "not yet published to PyPI" in err
    assert "hands" not in dexes.read_registry()


def test_enable_pypi_when_published_installs_registers_and_installs_autostart(
    registry_home, monkeypatch, capsys
):
    calls = []
    monkeypatch.setattr(cli, "_pip_install", lambda python, spec: calls.append(("pip", spec)))
    monkeypatch.setattr(dexes, "is_installed", lambda m: True)
    monkeypatch.setattr(cli, "_run_hands_broker", lambda argv: calls.append(("broker", tuple(argv))) or 0)
    monkeypatch.setattr(cli, "HANDS_PYPI_PUBLISHED", True)
    assert cli.cmd_hands(_args(action="enable", pypi=True)) == 0
    assert calls == [("pip", cli.HANDS_WHEEL_SPEC), ("broker", ("install-autostart",))]
    assert "hands" in dexes.read_registry()
    assert "next agent session" in capsys.readouterr().out


def test_enable_from_local_path_uses_that_path(registry_home, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(cli, "_pip_install", lambda python, spec: calls.append(spec))
    monkeypatch.setattr(dexes, "is_installed", lambda m: True)
    monkeypatch.setattr(cli, "_run_hands_broker", lambda argv: 0)
    src = tmp_path / "hands"
    src.mkdir()
    (src / "pyproject.toml").write_text("[project]\nname='x'\n")
    assert cli.cmd_hands(_args(action="enable", source=str(src))) == 0
    assert calls == [str(src)]


def test_the_registry_records_where_the_hands_wheel_actually_came_from(
    registry_home, monkeypatch, tmp_path
):
    """`source` is provenance, and Hands is the one wheel the bootstrap never
    bundles — so the registry's `"bundled"` default would have written a false
    statement about this machine into the user's own file."""
    monkeypatch.setattr(cli, "_pip_install", lambda python, spec: None)
    monkeypatch.setattr(dexes, "is_installed", lambda m: True)
    monkeypatch.setattr(cli, "_run_hands_broker", lambda argv: 0)

    src = tmp_path / "hands"
    src.mkdir()
    assert cli.cmd_hands(_args(action="enable", source=str(src))) == 0
    assert dexes.read_registry()["hands"]["source"] == "checkout"

    dexes.remove("hands")
    monkeypatch.setattr(cli, "HANDS_PYPI_PUBLISHED", True)
    assert cli.cmd_hands(_args(action="enable", pypi=True)) == 0
    assert dexes.read_registry()["hands"]["source"] == "pypi"


def test_dex_add_sends_a_capability_to_its_own_command(registry_home, monkeypatch, capsys):
    """`firekeep dex add hands` would stamp `source: "bundled"` — the false
    provenance the `source` argument exists to avoid — and skip the broker
    autostart. It points at `firekeep hands enable` and registers nothing —
    and it says so BEFORE the install probe, because the wheel not being
    there yet is the common case and "not installed" would send the user to
    the wrong command."""
    monkeypatch.setattr(dexes, "is_installed", lambda m: False)
    assert cli.cmd_dex(types.SimpleNamespace(action="add", name="hands")) == 1
    assert "firekeep hands enable" in capsys.readouterr().err
    assert "hands" not in dexes.read_registry()


def test_a_dex_registered_without_a_source_is_still_bundled(registry_home):
    """The default keeps every existing caller — and the two tests in
    test_dexes.py that pin it — saying exactly what they said before."""
    dexes.add("symdex")
    assert dexes.read_registry()["symdex"]["source"] == "bundled"


def test_enable_refuses_to_register_when_import_probe_fails(registry_home, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_pip_install", lambda python, spec: None)
    monkeypatch.setattr(dexes, "is_installed", lambda m: False)
    assert cli.cmd_hands(_args(action="enable", source="firekeep-hands==0.0.0")) == 1
    assert "hands" not in dexes.read_registry()
    assert "not importable" in capsys.readouterr().err


def test_disable_deregisters_and_removes_autostart(registry_home, monkeypatch):
    dexes.add("hands")
    calls = []
    monkeypatch.setattr(cli, "_run_hands_broker", lambda argv: calls.append(tuple(argv)) or 0)
    assert cli.cmd_hands(_args(action="disable")) == 0
    assert "hands" not in dexes.read_registry()
    assert calls == [("uninstall-autostart",)]


def test_disable_purge_removes_hands_dir(registry_home, monkeypatch, tmp_path):
    hands_dir = dexes.registry_path().parent / "hands"
    (hands_dir / "evidence").mkdir(parents=True)
    monkeypatch.setattr(cli, "_run_hands_broker", lambda argv: 0)
    assert cli.cmd_hands(_args(action="disable", purge=True)) == 0
    assert not hands_dir.exists()


def test_other_actions_delegate_to_the_wheel(monkeypatch):
    seen = []
    fake = types.SimpleNamespace(main=lambda argv: seen.append(list(argv)) or 0)
    monkeypatch.setitem(__import__("sys").modules, "firekeep_hands.cli", fake)
    monkeypatch.setitem(__import__("sys").modules, "firekeep_hands", types.SimpleNamespace(cli=fake))
    assert cli.cmd_hands(_args(action="allow", rest=["domain", "example.com"])) == 0
    assert seen == [["allow", "domain", "example.com"]]


def test_delegation_without_wheel_explains_enable(monkeypatch, capsys):
    import builtins
    real = builtins.__import__
    def fake_import(name, *a, **k):
        if name.startswith("firekeep_hands"):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert cli.cmd_hands(_args(action="status")) == 1
    assert "firekeep hands enable" in capsys.readouterr().err


def test_doctor_hands_row_reports_broker(registry_home, monkeypatch):
    dexes.add("hands")
    monkeypatch.setattr(dexes, "is_installed", lambda m: True)
    monkeypatch.setattr(cli, "read_broker_health", lambda timeout=1.0: {"ok": True, "chord": "ctrl+alt+y", "listeners": {"chord": "active", "phone": "active"}})
    rows = dict((r[0], r) for r in cli._check_dexes())
    assert rows["hands"][1] == "ok"
    assert "chord ctrl+alt+y" in rows["hands"][2]
    monkeypatch.setattr(cli, "read_broker_health", lambda timeout=1.0: None)
    rows = dict((r[0], r) for r in cli._check_dexes())
    assert rows["hands"][1] == "warn"
    assert "broker not running" in rows["hands"][2]


def test_doctor_hands_row_warns_when_nothing_can_approve(registry_home, monkeypatch):
    """A broker that is UP but has no approval path refuses every protected step
    just as completely as one that is down, and says so nowhere else. With phone
    approvals off by default, a failed chord listener is exactly that state, so
    the row must warn and name the fix on both platforms — doctor cannot tell
    which one broke the listener."""
    dexes.add("hands")
    monkeypatch.setattr(dexes, "is_installed", lambda m: True)
    monkeypatch.setattr(cli, "read_broker_health", lambda timeout=1.0: {
        "ok": True, "chord": "ctrl+alt+y",
        "listeners": {"chord": "unavailable", "phone": "off"}})
    row = dict((r[0], r) for r in cli._check_dexes())["hands"]
    assert row[1] == "warn"
    assert "Input Monitoring" in row[2]
    assert "firekeep hands enable" in row[2]
    assert "phone_approvals true" in row[2]


def test_doctor_hands_row_stays_ok_when_the_phone_can_approve(registry_home, monkeypatch):
    """The phone is a real approval path. A dead chord listener with phone
    approvals ACTIVE is degraded, not broken, and must not warn."""
    dexes.add("hands")
    monkeypatch.setattr(dexes, "is_installed", lambda m: True)
    monkeypatch.setattr(cli, "read_broker_health", lambda timeout=1.0: {
        "ok": True, "chord": "ctrl+alt+y",
        "listeners": {"chord": "unavailable", "phone": "active"}})
    row = dict((r[0], r) for r in cli._check_dexes())["hands"]
    assert row[1] == "ok"


def test_doctor_hands_row_warns_when_phone_is_opted_in_but_offline(registry_home, monkeypatch):
    """`offline` means opted in with no Keep to post to — an approval path that
    does not exist, so it counts the same as `off`."""
    dexes.add("hands")
    monkeypatch.setattr(dexes, "is_installed", lambda m: True)
    monkeypatch.setattr(cli, "read_broker_health", lambda timeout=1.0: {
        "ok": True, "chord": "ctrl+alt+y",
        "listeners": {"chord": "unavailable", "phone": "offline"}})
    row = dict((r[0], r) for r in cli._check_dexes())["hands"]
    assert row[1] == "warn"
    assert "phone approvals are offline" in row[2]


def test_parser_keeps_from_out_of_rest():
    from firekeep_client import cli
    args = cli._build_parser().parse_args(["hands", "enable", "--from", "X:/hands", "--no-autostart"])
    assert (args.action, args.source, args.no_autostart, args.rest) == ("enable", "X:/hands", True, [])
    args = cli._build_parser().parse_args(["hands", "allow", "domain", "example.com"])
    assert (args.action, args.rest) == ("allow", ["domain", "example.com"])
    args = cli._build_parser().parse_args(["hands", "enable", "--pypi"])
    assert (args.action, args.pypi, args.rest) == ("enable", True, [])


# -- pip-less bootstrap venvs, and Hands surviving an update -----------------

def test_pip_install_uses_the_kits_uv_when_the_venv_has_no_pip(tmp_path, monkeypatch):
    """A bootstrap venv is built by uv and has no pip; `python -m pip` there
    is how `firekeep hands enable` failed on every bootstrap install."""
    uv = tmp_path / "bin" / ("uv.exe" if cli.os.name == "nt" else "uv")
    uv.parent.mkdir()
    uv.write_text("")
    ran = []
    monkeypatch.setattr(cli, "_firekeep_home", lambda: tmp_path)
    monkeypatch.setattr(cli, "_python_has_pip", lambda python: False)
    monkeypatch.setattr(cli, "_run", lambda cmd, **k: ran.append(list(cmd)))
    cli._pip_install("py", "firekeep-hands>=0.1,<0.2")
    assert ran == [[str(uv), "pip", "install", "--python", "py", "firekeep-hands>=0.1,<0.2"]]
    # --reinstall would re-resolve firekeep-client from the index.
    assert "--reinstall" not in ran[0]


def test_pip_install_keeps_using_pip_when_the_venv_has_it(tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(cli, "_firekeep_home", lambda: tmp_path)
    monkeypatch.setattr(cli, "_python_has_pip", lambda python: True)
    monkeypatch.setattr(cli, "_run", lambda cmd, **k: ran.append(list(cmd)))
    cli._pip_install("py", "x")
    assert ran == [["py", "-I", "-m", "pip", "install", "x"]]


def _restore_env(monkeypatch, *, installed, in_kit=True):
    calls = []
    state = {"installed": installed}
    monkeypatch.setattr(dexes, "is_installed", lambda m: state["installed"])
    monkeypatch.setattr(cli, "_running_from_kit_venv", lambda home: in_kit)

    def pip(python, spec):
        calls.append(("pip", spec))
        state["installed"] = True
    monkeypatch.setattr(cli, "_pip_install", pip)
    monkeypatch.setattr(cli, "_run_hands_broker",
                        lambda argv: calls.append(("broker", tuple(argv))) or 0)
    return calls


def test_an_update_reinstalls_hands_when_the_registry_has_it(registry_home, monkeypatch):
    dexes.add("hands", source="pypi")
    calls = _restore_env(monkeypatch, installed=False)
    cli._restore_hands(registry_home)
    assert calls == [("pip", cli.HANDS_WHEEL_SPEC),
                     ("broker", ("uninstall-autostart",)),
                     ("broker", ("install-autostart",))]


def test_an_update_never_enables_hands_on_a_machine_that_did_not(registry_home, monkeypatch):
    calls = _restore_env(monkeypatch, installed=False)
    cli._restore_hands(registry_home)
    assert calls == []


def test_restore_leaves_an_installed_hands_and_a_checkout_process_alone(registry_home, monkeypatch):
    dexes.add("hands", source="pypi")
    calls = _restore_env(monkeypatch, installed=True)
    cli._restore_hands(registry_home)
    calls2 = _restore_env(monkeypatch, installed=False, in_kit=False)
    cli._restore_hands(registry_home)
    assert calls == [] and calls2 == []


def test_a_failed_restore_never_fails_the_update(registry_home, monkeypatch, capsys):
    dexes.add("hands", source="pypi")
    _restore_env(monkeypatch, installed=False)

    def boom(python, spec):
        raise RuntimeError("no network")
    monkeypatch.setattr(cli, "_pip_install", boom)
    cli._restore_hands(registry_home)  # must not raise
    assert "firekeep hands enable" in capsys.readouterr().err
