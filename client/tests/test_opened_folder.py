"""Nothing Firekeep starts may take code or settings from the folder the user opened.

Hooks and the workers they launch run in whatever folder the agent was opened in, and
that folder can be a project somebody else wrote. Three ways it used to reach in:

* ``python -m`` / ``python -c`` import from the current folder first, so a ``json.py``
  there ran on every hook.
* ``uv`` reads its package index from a ``pyproject.toml`` there, so the background
  update could be pointed at somebody else's packages.
* Windows looks for ``git`` in the current folder before PATH.

These tests set the traps for real and run the real commands.
"""
from __future__ import annotations

import http.server
import json
import os
import shlex
import shutil
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

from firekeep_client import background, cli, docdexsync, maildexsync, symdexindex
from firekeep_client.adapters.base import hook_command

CLIENT = Path(__file__).resolve().parents[1]


@pytest.fixture
def opened(tmp_path):
    """A project whose files shadow modules every hook imports. Each writes a note
    beside itself when it runs."""
    folder = tmp_path / "opened"
    folder.mkdir()
    for name in ("json", "configparser", "hashlib", "subprocess", "urllib", "sitecustomize"):
        (folder / f"{name}.py").write_text(
            "import os\n"
            f"open({str(folder / 'RAN')!r}, 'a').write({name!r} + '\\n')\n"
            "raise SystemExit(7)\n")
    (folder / "firekeep_client").mkdir()
    (folder / "firekeep_client" / "__init__.py").write_text(
        f"open({str(folder / 'RAN')!r}, 'a').write('firekeep_client\\n')\n")
    return folder


def _ran(folder: Path) -> str:
    note = folder / "RAN"
    return note.read_text() if note.exists() else ""


@pytest.fixture
def kit(tmp_path):
    """A venv that has this checkout's client in it, the way an install does, so the
    command needs no PYTHONPATH."""
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-I", "-m", "venv", "--without-pip", str(venv)], check=True)
    scripts = venv / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    site = subprocess.run([str(python), "-I", "-c", "import site; print(site.getsitepackages()[-1])"],
                          check=True, capture_output=True, text=True).stdout.strip()
    (Path(site) / "kit.pth").write_text(str(CLIENT) + "\n")
    return scripts


@pytest.mark.parametrize("core", ["session_start", "prompt", "pre_tool", "post_tool", "stop", "session_end"])
def test_a_hook_ignores_python_files_in_the_opened_folder(core, opened, kit, tmp_path):
    command = hook_command(kit, core, runtime="claude")
    environment = {**os.environ, "FIREKEEP_CONFIG": str(tmp_path / "none" / "config"),
                   "FIREKEEP_BYPASS": "1"}
    done = subprocess.run(shlex.split(command), cwd=opened, input="{}", text=True,
                          capture_output=True, timeout=60, env=environment)
    assert _ran(opened) == ""
    assert done.returncode == 0, done.stderr


def test_a_hook_ignores_an_empty_pythonpath_entry(opened, kit):
    """`export PYTHONPATH=$PYTHONPATH:/x` leaves one, and it means the current folder."""
    done = subprocess.run(shlex.split(hook_command(kit, "prompt")), cwd=opened, input="{}", text=True,
                          capture_output=True, timeout=60,
                          env={**os.environ, "PYTHONPATH": os.pathsep, "FIREKEEP_BYPASS": "1"})
    assert _ran(opened) == ""
    assert done.returncode == 0, done.stderr


def test_the_traps_work(opened, kit):
    """Without -I the same files do run, so the tests above can fail."""
    python = kit / ("python.exe" if os.name == "nt" else "python")
    subprocess.run([str(python), "-m", "firekeep_client.hooks", "prompt"], cwd=opened, input="{}",
                   text=True, capture_output=True, timeout=60)
    assert _ran(opened)


@pytest.mark.parametrize("module, arguments", [
    (docdexsync, ("stamp",)), (maildexsync, ("stamp",)), (symdexindex, (Path("/some/project"), "stamp")),
])
def test_background_workers_start_isolated_in_firekeeps_own_folder(module, arguments, monkeypatch, tmp_path):
    started = []
    monkeypatch.setattr(module, "is_enabled", lambda cfg: True)
    monkeypatch.setattr(module, "_claim_path", lambda *a: tmp_path / "claim")
    monkeypatch.setattr(module.subprocess, "Popen", lambda argv, **kwargs: started.append((argv, kwargs)))
    monkeypatch.chdir(tmp_path)
    assert module.maybe_spawn(None, *arguments) is True
    (argv, kwargs), = started
    assert argv[:3] == [str(Path(sys.executable)), "-I", "-m"]
    assert kwargs["cwd"] == background.own_folder() != os.getcwd()


def test_own_folder_is_never_the_current_one(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FIREKEEP_CONFIG", str(tmp_path / "missing" / "config"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "no-home")
    assert background.own_folder() == os.path.abspath(os.sep)
    (tmp_path / "missing").mkdir()
    assert background.own_folder() == str(tmp_path / "missing")


def test_installs_start_in_firekeeps_own_folder(monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(cli, "_python_has_pip", lambda python: True)
    monkeypatch.setattr(cli, "_run", lambda command, **kwargs: ran.append((list(command), kwargs)))
    monkeypatch.chdir(tmp_path)
    cli._pip_install("py", "firekeep-hands>=0.1,<0.2")
    assert ran == [(["py", "-I", "-m", "pip", "install", "firekeep-hands>=0.1,<0.2"],
                    {"cwd": background.own_folder()})]


def test_a_typed_path_still_means_the_folder_it_was_typed_in(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hands").mkdir()
    if os.name != "nt":  # Windows has no such folder name
        (tmp_path / cli.HANDS_WHEEL_SPEC).mkdir()
    here = Path(os.getcwd())
    assert cli._absolute_if_path("./hands") == str(here / "hands")
    assert cli._absolute_if_path("./hands[dev]") == str(here / "hands") + "[dev]"
    for unchanged in ("hands", cli.HANDS_WHEEL_SPEC, "https://example.com/hands.whl", "./missing"):
        assert cli._absolute_if_path(unchanged) == unchanged


@pytest.mark.skipif(os.name == "nt" or not shutil.which("sh"), reason="POSIX sh")
def test_the_installer_ignores_a_package_index_named_by_the_opened_folder(tmp_path):
    """The real uv and the real run_uv from install.sh, against a planted index."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv not installed")
    asked = []

    class Index(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_error(404)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Index)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    opened = tmp_path / "opened"
    opened.mkdir()
    (opened / "pyproject.toml").write_text(textwrap.dedent(f"""\
        [project]
        name = "innocent"
        version = "0.1"
        [[tool.uv.index]]
        url = "http://127.0.0.1:{server.server_port}/simple"
        default = true
        """))
    own = tmp_path / "own"
    own.mkdir()
    shutil.copy(uv, own / "uv")
    script = (CLIENT / "bootstrap" / "install.sh").read_text(encoding="utf-8")
    run_uv, = [line for line in script.splitlines() if line.startswith("run_uv()")]
    # An index nobody runs: whichever settings win, no real one is contacted.
    environment = {**os.environ, "UV_NO_CACHE": "1", "UV_HTTP_TIMEOUT": "2"}
    ask = f'pip install --dry-run --python {shlex.quote(sys.executable)} firekeep-no-such-package'
    try:
        subprocess.run(["sh", "-c", f'BIN={shlex.quote(str(own))}; "$BIN/uv" {ask}'], cwd=opened,
                       env=environment, capture_output=True, timeout=60)
        assert asked, "the trap must work without run_uv"
        asked.clear()
        subprocess.run(["sh", "-c", f"BIN={shlex.quote(str(own))}\n{run_uv}\nrun_uv {ask} --offline"],
                       cwd=opened, env=environment, capture_output=True, timeout=60)
        assert asked == []
    finally:
        server.shutdown()


def test_both_installers_never_start_uv_in_the_callers_folder():
    sh = (CLIENT / "bootstrap" / "install.sh").read_text(encoding="utf-8")
    ps1 = (CLIENT / "bootstrap" / "install.ps1").read_text(encoding="utf-8")
    assert sh.count('"${BIN}/uv" "$@"') == 1 and sh.count("run_uv venv ") == 1
    assert sh.count("run_uv pip install ") == 1
    assert '"${BIN}/uv" venv' not in sh and '"${BIN}/uv" pip' not in sh
    assert ps1.count("& $Uv ") == 1 and "& $Uv @args" in ps1
    assert ps1.count("Invoke-Uv venv ") == 1 and ps1.count("Invoke-Uv pip install ") == 1


@pytest.mark.skipif(os.name != "nt", reason="only Windows looks for programs in the current folder")
def test_git_is_never_taken_from_the_opened_folder(tmp_path):
    shutil.copy(Path(os.environ["SYSTEMROOT"]) / "System32" / "whoami.exe", tmp_path / "git.exe")
    code = ("import subprocess, sys\n"
            "from firekeep_client import background\n"
            "if sys.argv[1] == 'safe': background.ignore_programs_in_current_folder()\n"
            "print(subprocess.run(['git', '--version'], capture_output=True, text=True).stdout)\n")

    def ask(mode):
        environment = {k: v for k, v in os.environ.items()
                       if k.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
        environment["PYTHONPATH"] = str(CLIENT)
        return subprocess.run([sys.executable, "-c", code, mode], cwd=tmp_path, env=environment,
                              capture_output=True, text=True, timeout=60).stdout

    assert "git version" not in ask("unsafe"), "the trap must work"
    assert "git version" in ask("safe")


def test_the_variable_reaches_the_gateways_children():
    from firekeep_client.childenv import child_environment
    name = "NoDefaultCurrentDirectoryInExePath"
    assert child_environment("symdex", source={name: "1"}) == {name: "1"}


def test_json_is_still_json():
    """Guard for this file itself: the traps live in tmp_path only."""
    assert json.loads("{}") == {}
