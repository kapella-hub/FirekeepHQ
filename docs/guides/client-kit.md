# The client kit — install, hooks, night shift, personal mode

> Moved out of the root `CLAUDE.md`, which is a prompt prefix loaded into every
> session. This content is reference and decision history: read it when you are
> working on this area, not on every task. The user-facing install walkthrough is
> deliberately NOT here — [firekeep.ai/docs.html](https://firekeep.ai/docs.html) is
> the single source for that; what stays here is the mechanism behind it.

## Local setup (portable client kit — `~/.firekeep` + runtime adapters)

**Teammates (bare machine, nothing installed):**
```bash
curl -fsSL https://firekeep.ai/latest/install | sh      # macOS / Linux
irm https://firekeep.ai/latest/install.ps1 | iex           # Windows
```
That is the only install command this repo publishes, and the walkthrough behind it —
requirements, the server, per-runtime setup, troubleshooting — is
[firekeep.ai/docs.html](https://firekeep.ai/docs.html), the single source. What follows is
the engineering detail that has no home on the site.

**Two hosts, one artifact, and only one of them is a dist base.** `firekeep.ai` rewrites
exactly two paths — `/latest/install.sh` and `/latest/install.ps1` — through its download
counter to `https://kapella-hub.github.io/firekeep-dist`. Nothing else under
`firekeep.ai/latest/` exists: `latest.json`, `<version>/SHA256SUMS`, the wheels and the
mirrored `uv` are fetched from the Pages base by the script the user just executed, because
that URL is baked into it. So `FIREKEEP_DIST_BASE` is the ARTIFACT ROOT and takes the Pages
URL; setting it to `https://firekeep.ai` breaks the very next fetch, since
`firekeep.ai/latest/latest.json` 404s.

Since client 0.1.15 the PUBLISHED bootstraps carry their own release URL — `make_release.py
--dist-base` bakes it (the GitHub release workflow bakes the Pages URL) BEFORE the bootstrap
hashes are computed, so `firekeep update`'s script-verification still holds.
`FIREKEEP_DIST_BASE` still overrides when set, and the REPO copies keep the
`__FIREKEEP_DIST_BASE_DEFAULT__` placeholder — a raw-checkout run still fails loudly with
nowhere to fetch from. New-teammate sugar: the wizard can prefill the server connection from
`<dist-base>/latest/org-defaults.json` when `[server]` is unconfigured — internal hostnames
never go to public GitHub Pages, so the public release path never publishes that file and
the wizard simply asks instead. No release path in this repository publishes that file,
so today this branch is dormant on every live path. Update awareness + auto-update: the `session_start` hook checks the dist host's
`latest.json` once per day (failures cached too, 3s timeout, silent on any failure) and, when
it's newer, background-auto-updates the client by default (client 0.1.20; opt out with
`FIREKEEP_NO_AUTO_UPDATE` / `firekeep update --auto off` — see Background auto-update below), falling
back to a one-line "client update available" nudge when opted out.

The dist base is **version-agnostic**. Client releases are cut via GitHub Actions
(`.github/workflows/release.yml`) and served from GitHub Pages —
`FIREKEEP_DIST_BASE=https://kapella-hub.github.io/firekeep-dist` (see `docs/RELEASE-GITHUB.md`),
the one live release path. `latest/` is the stable entry point
(`install.sh`, `install.ps1`, `latest.json`), while every version keeps its own directory
(`<version>/SHA256SUMS`, `<version>/uv-<target>`, `<version>/firekeep_client-<version>-py3-
none-any.whl`), which is what lets `firekeep update --to <older>` reach that version's own
wheel instead of 404ing. The bootstrap (`client/bootstrap/`) resolves the version, fetches
that version's `SHA256SUMS` once, and checksum-verifies **both** a mirrored `uv` **and the
wheel** against it before either is used — the wheel is fetched to a local file and handed
to `uv pip install` by local path, never by URL (`uv pip install <url>` does no hash
checking). The wheel is never resolved **by name** either (`firekeep-client` on PyPI is a third
party's package). Both bootstraps (`client/bootstrap/install.sh` ~lines 22-35, `install.ps1`
mirrored) also export `UV_NATIVE_TLS=1` and neutralize a set `SSL_CERT_FILE` (a warning is
printed; `FIREKEEP_KEEP_SSL_CERT_FILE=1` opts back in) before invoking `uv`/pip — rustls treats
`SSL_CERT_FILE` as the EXCLUSIVE trust store (the native OS store is ignored), so a
corporate-CA-only file left behind by a proxy workaround would otherwise break every
NON-intercepted host; routing through the OS store instead is what MDM-managed corporate
machines need, since the corporate interception CA lives there alongside the public roots.
It then runs `firekeep install`, which asks the two questions below — agent identity, then
where the server is — chains straight into `firekeep init` when the answer is "set one up
here", and renders every runtime adapter either way.

**The two questions, and the four ways this ends (`wizard.py`, `cli.py`).** A machine with
no `[server]` gets the routing question `Where is your Firekeep server?`, defaulted to `1`
when the `docker` binary is present and `2` when it is not:
1. **Set one up on this machine** → runs `firekeep init`: fetches the server bundle, runs
   `install.sh --pull`, then mints a LOOPBACK join code locally
   (`deploy/firekeep-admin invite --local`) and redeems it, so the box enrols itself with no
   dashboard, tunnel or pasted key. It closes by printing the second machine's paste-ready
   `curl -fsSL <base>/latest/install.sh | FIREKEEP_JOIN=fk_join_… sh`.
   `firekeep init --no-self-enroll` opts out (CI, golden images).
2. **I have a join code** → `firekeep join <code>` with the pasted code.
3. **It is already running** → the host/api_key (or base_url/ca_path) prompts described
   under "Install prompts" below.
4. **Not yet** → client only; `firekeep doctor`'s no-server row (`_check_server_connection`)
   then names the three ways to finish — `firekeep init`, `firekeep join <code>`,
   `firekeep connect <user@host>` — because with nothing listening every other row is just
   the same socket error four times.

A machine that ALREADY has a `[server]` never sees the routing question: it gets the
edit-in-place prompts, prefilled, so Enter-through is a no-op.

Two adjacent paths that are not the install: **`firekeep connect <user@host>`** — for an
operator who already has SSH to the box — issues an invite there and hands it to the same
join implementation, reusing a working tunnel rather than duplicating it; and **`firekeep
login <server-url>`**, reserved for hosted OAuth sign-in, which probes the server's
protected-resource metadata and, on the 404 a self-hosted server returns, says so and points
at `firekeep join <code>` instead. Adding a *person* rather than a device goes through
**Members → Invite member**: accepted once, it creates the membership and then hands the
client the same device-enrolment flow.

**Layout (side-by-side venvs, client 0.1.35):** the kit lives at
`~/.firekeep/venvs/<version>` — one full uv venv per installed version, provisioned AT that
final path and never moved, because a uv venv is not relocatable: `pyvenv.cfg` and every
console-script interpreter line bake the absolute path (the recorded 0.1.26
build-beside-and-rename failure). `~/.firekeep/current` selects the active one — an NTFS
junction on Windows (works without admin, unlike a directory symlink), a plain symlink on
POSIX. Every rendered surface — the PATH shim, all four adapters' MCP/hook commands, the
`/personal` command file, doctor — routes through `current` and never a versioned path,
which is what makes updates render-free (the embedded paths stay literally identical across
flips) and keeps runtime configs from pinning a venv that GC will remove. One hazard the
alias creates is closed at startup: a long-running kit process launched through `current`
would resolve imports it performs *after* a flip through the NEW venv — mixing modules from
two client versions in one process — so every stdio entry point (gateway, hooks, shim,
decision) realpaths `sys.path` first thing (`stdio.pin_import_paths()`), freezing module
resolution to the versioned dir it actually started under. The legacy pre-0.1.35
`~/.firekeep/venv` is left alone while sessions still run from it and GC'd by a later
update (see Updating below).

**`firekeep` on PATH (`firekeep_client/pathenv.py`, client 0.1.20):** every install path funnels
through `firekeep install` (fresh bootstrap, `firekeep update` re-exec, checkout `./install`), so
that is where a `firekeep` launcher gets put on PATH — best-effort (a PATH failure NEVER fails
the install). It does **not** PATH the venv's bin dir: that dir holds the kit's standalone
CPython (`python`/`python3`/`pip`) and every internal entry point (`firekeep-shim`,
`firekeep-sidecar`, `firekeep-decision`, `firekeep-symdex`, `firekeep-docdex`), so prepending it would shadow the user's
own `python3`. Instead it drops ONE launcher — `firekeep` — into a dedicated `~/.firekeep/shims`
dir (POSIX: a `#!/bin/sh` wrapper `exec`ing `~/.firekeep/current/bin/firekeep`; Windows:
`firekeep.cmd` → `%~dp0..\current\Scripts\firekeep.exe`, a relative hop to whatever root it
was rendered against — `current` under the side-by-side layout, the legacy `venv` on a
not-yet-migrated install, never a versioned `venvs\<X.Y.Z>` path that would pin the
launcher to a venv GC removes) and PATHs only that (the pipx/rustup pattern). Because the
launcher routes through `current`, it survives every update byte-identical —
`~/.firekeep/shims/firekeep` is the STABLE path for anything external (cron entries, CI,
night-shift schedulers); a scheduler still pointing at `~/.firekeep/venv/bin/firekeep`
breaks when a later update GCs the legacy dir. POSIX writes
a marker-delimited `export PATH=...` block into the shell rc for `$SHELL` (zsh→`.zshrc`;
bash→`.bashrc` + existing `.bash_profile`/`.profile`; fish→`conf.d/firekeep.fish`; else
`.profile`) — extras are updated only if they already exist, so a login-shell sourcing chain
is never disrupted; Windows prepends the shim dir to the `HKCU\Environment` `Path` via
`winreg` (REG_EXPAND_SZ type preserved, `WM_SETTINGCHANGE` broadcast). Idempotent (collapses
ALL prior firekeep blocks on re-render). Opt out with `firekeep install --no-modify-path` or
`FIREKEEP_NO_MODIFY_PATH=1` (sysadmins who manage PATH centrally). `pathenv.remove_from_path`
is the inverse, wired into `firekeep uninstall` (see **Removing Firekeep** below): it strips
the marker block / registry entry and deletes the shim dir with the same idempotent
discipline as the add.

**Developers (from a checkout):**
```bash
cd client && ./install              # POSIX; .\install.ps1 on Windows
firekeep install --runtime claude      # re-render one runtime: claude | codex | kiro | opencode | claude-desktop | all
firekeep install --runtime generic --agents-md ~/.cursor/rules   # any other MCP client: print gateway snippet + manage that rules file
# the dex wheels (firekeep-symdex, firekeep-docdex) install automatically — no flag needed;
# whether they MOUNT is the dex registry's call: `firekeep dex add symdex`
firekeep install --non-interactive --agent-id ci-bot --host 10.0.0.4   # scripted/fleet
```
`./install` (from a checkout, requires a system `python3 >= 3.10`) provisions the kit into
`~/.firekeep/venvs/<version>` (version parsed from `client/pyproject.toml`), points `current`
at it, and renders the adapters. `firekeep install` (from that venv) **re-renders adapters
only** — it skips pip, because the code it would install is the code already running; the
venv it stands in is derived from `sys.executable`, never guessed, so it works from a
versioned venv and a legacy `venv/` alike.

**Updating (render-free since client 0.1.35):** `firekeep update` (`--check` to report only,
`--to X.Y.Z` to pin or roll back). It re-execs the bootstrap rather than pip-installing over
itself, so install and update are one code path — and the bootstrap provisions `venvs/<V>`
beside whatever is running, checksum-verifies and installs the wheels into it, and only
then flips `current`. **Updates no longer require closing sessions.** Live sessions keep
executing their old venv untouched — their open handles pin the real files, not the link —
and everything launched afterwards gets the new version. That retires both defects of the
in-place rebuild this replaces: the Windows holder-PID guard (it enumerated ~93 raw PIDs on
the owner's machine and told an audience that lives inside agent sessions to close every
one) and the 30–120 s POSIX window where `~/.firekeep/venv` did not exist mid-rebuild and
every fresh hook exec on every live session failed with "No such file or directory". The
flip itself is atomic on POSIX (`os.replace` over the symlink) and a millisecond
`rmdir`+junction recreate on Windows — a spawn in that window fails file-not-found once and
its retry succeeds (hooks fail open by design). The ONE refusal left is Windows-only:
`FIREKEEP_FORCE_REINSTALL=1` of the version `current` points at while sessions still run
it — clearing a held venv there dies mid-delete and leaves it gutted, so the bootstrap
refuses, summarizing holders as `Nx name` counts, never raw PIDs (POSIX clears a held venv
inode-safely and just proceeds). A `venvs/<V>` whose own `python -I`
probe reports `V` takes the fast path (flip + re-render, zero downloads) — one rule that
covers idempotent re-runs, crash-healing (a crash between flip and wizard re-runs to the
same state), and INSTANT rollback: `firekeep update --to <prev>` while `venvs/<prev>`
survives GC is just a flip. On Windows the client now waits on the bootstrap as a
FOREGROUND child, streaming its output in order to the same console — safe precisely
because the side-by-side install never overwrites the running `firekeep.exe`; the detached
spawn whose output tore across the caller's returned prompt is gone (POSIX keeps `execve`).
The Windows bootstrap still pins `uv venv --python-preference only-managed` so interpreter
discovery never walks the PATH into a dangling Windows Store python alias (zero-byte
APPEXECLINK stub → "os error 3") nor binds the venv to a non-standalone system Python
(mirrored on POSIX for the standalone-CPython contract).

**GC — rename-probe, keep two.** After the wizard hand-off the bootstrap removes every
versioned venv except the one `current` points at and the newest other version (kept as the
instant-rollback target), plus leftovers of interrupted GCs, plus the legacy pre-0.1.35
`~/.firekeep/venv`. Liveness is proven by RENAME, not process enumeration: renaming a
directory with open files anywhere beneath it fails atomically with no partial state,
whereas a recursive delete guts a held venv before hitting the first locked exe ("delete
failed" would mean "venv now corrupt") — so GC renames to `<name>.gc`, deletes the renamed
dir on success, and on failure keeps it with one humane line ("kept <name> — still in use
by open agent sessions; a future update will remove it"). A crash mid-GC leaves only a
`.gc` dir a future run re-sweeps. POSIX gates the LEGACY venv on `lsof` instead — rename
succeeds there even while held, and pre-0.1.35 rendered configs exec hooks from that dir by
absolute path, so deleting it under a live legacy session would break that session's fresh
hook execs; sessions opened before the migration keep running from it, and the wizard's
re-render is what moves every rendered path onto `current`. `~/.firekeep/config`'s
`[dist] base_url` (written by the bootstrap, or via `firekeep install --dist-base URL`) is how
`firekeep update` knows where its releases live; a checkout install has no `[dist]` section
and `firekeep update` says so plainly. `firekeep doctor` reports a `client-version` check when a
newer release exists, plus a `current-link` row: a link that is missing while `venvs/`
exists, dangling, or pointing at a different version than the running client is named
outright — every rendered surface routes through it, so a bad link is a dead client that
looks installed. A pure legacy layout (no `venvs/`, no link) gets no row: not yet updated
is not a fault.

**Background auto-update (`firekeep_client/autoupdate.py`, client 0.1.20) — ON by default.** The
`session_start` daily version check (below) no longer only nudges: when a newer release
exists it fire-and-forgets a background `firekeep update` (`autoupdate.maybe_spawn` →
`subprocess.Popen([venv/firekeep, "update"], **background.popen_kwargs())`: POSIX
`start_new_session=True`; Windows `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` — a **hidden**
console, deliberately not `DETACHED_PROCESS`, see "Background workers on Windows" under the
symdex auto-index section). This automates the SAME operation a user runs by hand mid-session, and
since the side-by-side layout (0.1.35) it lands on every platform without closing anything:
the update provisions `venvs/<V>` beside the running install and flips `current`, touching
nothing the session holds. The old Windows caveat is **retired with the guard that caused
it** — the bootstrap's live-holder guard refused whenever a session's stdio MCP servers
(firekeep-decision, firekeep-symdex, shims) still held `~/.firekeep/venv`, which at session
start they always did, so Windows background updates silently no-opped during active use
and the manual path was the only reliable one. "Applies next session" stays true for
RUNNING sessions: they keep executing the venv they started under (the design, not a
limitation — that venv is pinned by their open handles and `pin_import_paths()`), and the
new version takes effect for everything launched after the flip. Guarded to **at most one spawn per calendar day per
target version** (the daily check caches a 'newer' verdict, so without this every session
start that day would relaunch — the guard is a `today|latest` stamp in scratch). The
detached update runs `--non-interactive` (no tty), so it never prompts and preserves config.
When auto-update is on the briefing line reads "updating client in background: X → Y (applies
next session)"; opted-out it's the old "run: firekeep update" nudge. Opt out with
`FIREKEEP_NO_AUTO_UPDATE=1` (env), `[dist] auto_update = false` (config), or `firekeep update
--auto off` (which writes that config key and does nothing else). Never blocks or fails a
session — `maybe_spawn` swallows every error and returns False. Release-host fetches on this
path (`firekeep update`'s manifest/wheel downloads, `firekeep doctor`'s `client-version` check) go
through a scoped `truststore` OS-trust SSL context (`client/firekeep_client/updater.py:
dist_ssl_context`) — `truststore` is a new `truststore>=0.9.1` dependency in
`client/pyproject.toml` — never `truststore.inject_into_ssl()`, which replaces the
process-wide default context and would widen the configured server's `ca_path` trust
instead of leaving it scoped; when `truststore` isn't installed the call returns `None`
and the caller falls back to the stdlib default context.

**Release signing (docs/RELEASE-SIGNING.md — read it before touching keys or the verify
path):** `make_release.py` signs `SHA256SUMS` (Ed25519, minisign format, `SHA256SUMS.minisig`)
when the `FIREKEEP_SIGNING_KEY` CI secret is set — absent secret = loud UNSIGNED release (which
every client now refuses, so treat it as a release blocker), set-but-garbage secret = failed release. SHA256SUMS now also lists `install.sh`/`install.ps1`, so the
signature covers the script `firekeep update` executes: `updater.fetch_signed_sums` verifies the
target release's sums against `signing.PINNED_PUBLIC_KEY` (`client/firekeep_client/signing.py`
— pure-stdlib RFC 8032 verifier, pinned since client 0.1.42 to key `7D6D83D1240D4A61` minted
2026-08-12 per the runbook; the import boundary is why it isn't `cryptography`), `updater.bootstrap_sha256` refuses a
`latest.json` that disagrees with the signed entry, and the trusted comment's `version:` token
kills cross-version replay. **Enforced by default since 2026-10-01:** `[dist] require_signed`
defaults to `true` (absent or blank = true), so no pinned key, no published `.minisig`, unfetchable
sums or an unverifiable signature → `updater.UnverifiedReleaseError`, refusing the update with the
exact opt-out line in the message (`require_signed = false` under `[dist]` in `~/.firekeep/config`;
no env-var override, deliberately). Under that opt-out the same cases warn/skip instead. An INVALID
signature is always fatal, under any setting. The bootstraps carry a best-effort mirror (baked `__FIREKEEP_SIGNING_PUB_DEFAULT__`
placeholder, `FIREKEEP_SIGNING_PUB` override — which `firekeep update` now exports from the CLIENT's
pinned key, so the update path isn't circular on the host-baked one; `minisign`-binary-if-present;
absence never breaks a bare machine). **Security-review plumbing fixes (2026-08-05):** the verified
sums are THREADED THROUGH, never re-fetched — `cmd_update` writes the signature-verified SHA256SUMS
to a 0600 file and hands its path as `FIREKEEP_SUMS_FILE`; both bootstraps use it (honoured only
alongside `FIREKEEP_VERSION`, the client hand-off's shape; set-but-unreadable is fatal, and under it
NO sums/`.minisig` fetch happens at all), closing the two-fetch split where a host served honest
bytes to the client's verification fetch and attacker bytes to the bootstrap's re-fetch (guard:
`test_install_sh_two_fetch_split_no_longer_works`, request-log-proven, + the executable ps1 twin).
`--to X.Y.Z` verifies the TARGET's sums (what gets installed; latest's too when they differ — those
anchor the executed `latest/` bootstrap), so rollbacks are signed and an unsigned old target fails
under `require_signed`. Because the detached auto-update's stderr is DEVNULL, both outcomes persist a
one-shot scratch marker (`state.note_unsigned_update`) that the next `session_start` briefing prints:
an `UnverifiedReleaseError` refusal under the default, an unsigned install under the opt-out. CI publishes `install.sh`/`install.ps1` under `<version>/` (the
sums list them, so the dir must serve them) and the verify step byte-compares the SERVED
`<version>/SHA256SUMS.minisig` against the built one on signed builds. `generate_signing_key.py`
creates the secret 0600 at open (`O_EXCL`), no chmod-after window. First install stays TOFU;
`latest.json` stays unsigned (downgrade residual); absence is attacker-choosable only on a machine
that opted out of `require_signed` — all stated in `docs/THREAT-MODEL.md` §5.6. Guards:
`client/tests/test_signing.py`, signing halves of `test_updater.py` / `test_cli_update.py` /
`test_make_release.py` / both bootstrap test files, and `tests/test_release_workflow.py`'s
signature-served class.

`~/.firekeep/config` (INI, `0600`) is the single source of truth: `[identity]` holds `agent_id`, `[server]` holds the one connection/auth/TLS policy, and optional `[dist]` holds update metadata. There is no active-profile selector or per-runtime pin; every adapter reads the same server, while `FIREKEEP_AGENT_ID` remains the supported per-process identity override. `firekeep doctor` (alias since 0.1.40: `firekeep status` — what operators type first on an unfamiliar CLI, observed live before it existed) runs health + versions (a verdict-free client/cortex report; the two ship on independent tag series so equality is meaningless) + client-version (staleness vs the release manifest — the only version row that renders a verdict) + key-ACL + CA-expiry preflight. Legacy profile configs migrate automatically when they identify one unambiguous server; conflicting connections are left untouched and reported with exit code 3.

**Install prompts (`firekeep_client/wizard.py`):** an interactive install asks for the agent identity, then routes on the four-way server question above. The connection prompts below are what answer 3 ("it is already running") and an edit-in-place re-run reach — `host` (+ optional `api_key`) for an existing/default `kind=ports` connection, or `base_url` + `ca_path` + `api_key` when the existing/migrated connection is `kind=paths`. It never asks the user to choose a profile; Firekeep is one product, so there is no edition to ask about. Every prompt is prefilled with the current value, so Enter-through is a no-op and re-running the installer after a kit upgrade is safe. `ca_path` accepts the literal **`os`** (`resolver.OS_TRUST`) to verify TLS against the operating-system trust store instead of a CA file — the MDM-managed-corporate-CA case, where the CA lives in the OS keychain and there is no PEM to point at; the wizard offers `os` as the default automatically when a read-only TLS probe (`wizard._probe_os_trust`, best-effort — any failure just keeps the file prompt) shows the server cert verifying against the OS store, but never overrides a deliberately configured ca_path. Under the hood `transport._build_ssl_context("os")` builds a scoped `truststore` context shared by the stdlib and shim/httpx paths — still verified TLS, never a bypass — and `firekeep doctor` reports `ok` for `os` (the OS owns rotation). A ports-style connection is deliberately not offered a TLS toggle: `resolver._verify_for()` refuses `scheme=https` without both `verify_tls=true` and a `ca_path`. No TTY (CI, piped) or `--non-interactive` means no prompts; `--agent-id` and `--host` seed the prompts interactively and are written directly otherwise.

**Legacy-hook migration (`adapters/base.py`, `LEGACY_HOOK_MARKERS` / `LEGACY_ENV_KEYS`):** the retired bash hook layer and the retired `FIREKEEP_*_URL` env keys are treated as **firekeep-owned**, not foreign, so `render()` removes them from `~/.claude/settings.json` and `unrender()` cleans them up. Without this, a machine upgraded from the pre-kit installer fires every lifecycle event twice — once into a now-deleted shell script (a "No such file or directory" hook error at every session start), once into the real hook core. `upsert_hook_group()` collapses *all* firekeep groups for an event into the one rendered group (not just the first match) — that is what makes a both-layers-present machine converge instead of duplicating. The legacy `PreCompact` echo hook and `FIREKEEP_AGENT_ID` are intentionally left in place: both still work.

**kiro legacy migration (`adapters/kiro.py`, `_migrate_legacy`):** kiro's `render()` gets the same firekeep-owned-artifact treatment as the claude adapter above: it drops every `~/.kiro/settings/mcp.json` `mcpServers` entry whose key is a kit name or `<key>_`-prefixed (covers parked `firekeep-cortex_DISABLED`-style variants), and archives `~/.kiro/agents/firekeep.json` + `~/.kiro/firekeep.env` (pre-kit manual-setup artifacts) to `.bak`. Best-effort like the claude precedent: a missing file is a silent no-op, a malformed/wrong-shaped `mcp.json` is left untouched, and no migration step may ever fail `render()` or the install; it is one-way — `unrender()` does not restore the archived artifacts.

**Render stability — `write_text_if_changed` (`adapters/base.py`):** every adapter previously rewrote byte-identical content on every render, and rewriting identical bytes still moves mtime, which is not free. `firekeep update` re-execs `firekeep install`, which re-renders `~/.claude/CLAUDE.md` and `~/.claude/settings.json` — and background auto-update is ON by default, so this happens **mid-session on a customer's machine**. Those files sit in the prompt prefix: a host that re-reads a rendered instruction file because its mtime moved rebuilds that prefix and invalidates the prompt cache, re-billing the whole conversation at full rate for a zero-byte change. Whether a given host does that cannot be determined from this repo, which is exactly why touching mtime for nothing is indefensible. All rendered-file writes (including `write_json`, which delegates) now go through it. It **fails toward writing**: if the existing file cannot be read or decoded, we cannot prove it matches, so we write — failing to read is not evidence of a match — and it never skips a real change. Guarded by `client/tests/adapters/test_write_stability.py`, whose load-bearing case is `test_second_identical_claude_render_touches_no_rendered_file` (the whole-adapter check, not just the helper's unit behaviour).

**Removing Firekeep (`firekeep uninstall`, `cli.cmd_uninstall`).** The exact inverse of the
render/PATH/home wiring `firekeep install` lays down, in the order that keeps it safe:

```bash
firekeep uninstall              # confirm, then remove the client kit
firekeep uninstall --yes        # no prompt (scripts/CI); removes the client only, NEVER data
firekeep uninstall --server     # also tear down the server stack and DELETE ALL DATA
```

It first prints exactly what it will remove and asks to proceed (`--yes`/`-y` skips the
prompt; a non-interactive session with no `--yes` declines rather than block on input). Then,
in order: (1) `unrender()` on every adapter it renders — claude, codex, kiro, opencode, plus
claude-desktop when the app's config dir exists —
which removes only the Firekeep-owned MCP/hook blocks and leaves foreign entries intact;
(2) `pathenv.remove_from_path` strips the shell-rc marker block / `HKCU\Environment` entry and
deletes `~/.firekeep/shims`; (3) delete `~/.firekeep` itself — venvs, config, bin, logs,
server bundle and worktree snapshots. The `current` alias is removed NODE-FIRST
(`os.rmdir` on the junction / `unlink` on the POSIX symlink) before the recursive delete, so
the tree walk never follows the reparse point into the target venv (the hazard
`_point_current` guards). Adapters and PATH go before the home delete because they edit files
OUTSIDE `~/.firekeep`. Nothing raises on a partial failure: each step reports what was and was
not removed, and a leftover exits non-zero with the item named rather than a traceback.

**Server teardown is opt-in and destructive.** `--server` (or, interactively, an explicit
second opt-in when `~/.firekeep/server` exists) runs `docker compose -f
~/.firekeep/server/docker-compose.yml down -v` BEFORE the home is deleted — the `-v` deletes
the Neo4j graph, Qdrant vectors and Redis volumes with no undo, so it is guarded behind its
own loud data-loss confirmation, distinct from the client-removal confirmation. A bare
`firekeep uninstall --yes` removes the client but never opts into that data loss. If Docker is
not installed the command prints the manual `docker compose down -v` line and continues with
client removal rather than failing.

**Communicating section (client 1.5.5, 2026-08-27).** The rendered block gains a fourth
section, `## Communicating` (`COMMUNICATION_INSTRUCTIONS` in `adapters/base.py`, composed
second — it governs ordinary turns like the Memory section): fleet-wide response-style
guidance, written as observable tests (first sentence holds the verdict; a sentence that
needs a second pass gets rewritten; length calibrated to the question), never exhortations.
It reaches every runtime surface including the generic tier. Cost decision recorded in
`client/tests/test_instruction_budget.py`: ~304 tok/turn always-on, ceilings raised in the
same commit. Guidance-only — deliberately no compliance row, since the server cannot
observe response length and an unmeasurable predicate would be theater. The instructions
hash moves with the release, as any rendered-text change does; exposure classification is
unaffected (sessions self-report rendered==expected).

## Instruction attribution (client 0.1.41 — Living Instructions round 2)

Two instruction artifacts reach a session, and the round-2 measurement contract
(`docs/superpowers/specs/2026-08-11-living-instructions-design.md`, "Round 2") names both:
the **rendered block** — the marker-delimited section upserted into each runtime's
instruction file (`~/.claude/CLAUDE.md`, codex/opencode `AGENTS.md`, kiro's equivalent),
which can be stale, hand-edited, or deleted, and **what is on disk is the truth** — and the
**gateway handshake text** (`GATEWAY_INSTRUCTIONS`), served fresh from the running wheel on
every MCP initialize. The distinction is load-bearing because of that spec's Correction 2:
the Cortex backend's own `_INSTRUCTIONS` never reaches an agent — the gateway discards
backend `instructions=` during discovery (`gateway.py`, the initialize result is never read)
and serves its own — so the armed action_before experiment's believed "second channel" did
not exist, and nothing measured could have said so. Attribution turns that class of confound
from latent into visible.

**Stamped BEGIN marker (`adapters/base.py`).** The begin marker now carries a content
hash — `<!-- firekeep:instructions:begin h=<hash> — … -->` — where `<hash>` is
`RENDERED_INSTRUCTIONS_HASH = sha256(FIREKEEP_INSTRUCTIONS)[:12]`, a module-level constant
beside its handshake twin `GATEWAY_INSTRUCTIONS_HASH = sha256(GATEWAY_INSTRUCTIONS)[:12]`.
Deliberately NO `v=` (external review 2026-08-12): a wheel-version field would rewrite the
rendered files on every release even with unchanged instruction text — moving mtime on
files in the customer's prompt prefix, the exact cost `write_text_if_changed`'s docstring
calls indefensible. The stamp is a pure function of the content: the hash covers only the
text BETWEEN the markers (never itself), re-rendering from the same text is a byte-identical
no-op, and version attribution rides `X-Firekeep-Client` instead of the file. Block matching
moved to LINE-ANCHORED PREFIX matching on `<!-- firekeep:instructions:begin` (the
`find_legacy_block_bounds` precedent — the begin line was always allowed a variable tail),
and that prefix match IS the whole migration story: a legacy unstamped block and a stamped
one upsert and strip identically, so the first render from a stamped wheel replaces an old
unstamped block in place with no special case, and `unrender` needs none either. Two damage
cases are handled defensively (both demonstrated destroying user content in review): prose
that merely *mentions* the marker prefix mid-line is never matched (line anchoring), and an
orphaned begin line whose END marker a user deleted is healed by replacing exactly that
line — never by appending a second block, whose next render swallowed everything between
orphan and appendix.

**`--runtime` where the process knows it.** Each adapter renders its MCP entry as
`firekeep gateway --runtime <claude|codex|kiro|opencode|claude-desktop>`, and the hook dispatcher takes the
same flag — the two places a kit process actually knows which runtime it serves, which is
the only honest place to attach the label (the server guessing from traffic shape would be
inference dressed as fact).

**Five wire headers.** The gateway attaches them to every proxied call and the hook cores to
their server calls: `X-Firekeep-Runtime` (claude|codex|kiro|opencode|claude-desktop), `X-Firekeep-Client`
(wheel version), `X-Firekeep-Instr-Rendered` (a re-hash of the on-disk block at process
start, or `absent` — the client re-hashes what is actually on disk rather than trusting its
own stamp, so a hand-edited block reports its true hash), `X-Firekeep-Instr-Expected` (the
wheel's rendered-block hash), `X-Firekeep-Instr-Gateway` (the wheel's handshake hash). Their
trust level is exactly `X-Agent-Id`'s: **untrusted observability labels, never gates**
(workspace-entitlements design record). Bridge persists them on the session at
`ctx_start_session` (see `bridge-context-and-briefing.md`) and the compliance table's
per-runtime and exposure slices are downstream of that; nothing anywhere authorizes on them.
Sessions from clients predating 0.1.41 send none and read as **unattributed** — honestly,
forever: nothing backfills.

**`firekeep doctor` per-runtime staleness rows.** Doctor gains one row per rendered runtime
comparing the on-disk block's re-hash against the wheel's `RENDERED_INSTRUCTIONS_HASH` —
generalizing the Codex-only containment check (`cli.py::_check_codex_adapter`, which
substring-matched the expected block) to every instruction surface. A stale row means
sessions on that runtime are exposed to whatever the old block carried, not what the wheel
would render; the repair is the usual `firekeep install --runtime <name>`.

## The generic runtime — any MCP client (`--runtime generic`)

The five adapters each know a native config file to write. The **generic** runtime
(`adapters/generic.py`) is the honest floor for every OTHER MCP client — Cursor,
Windsurf, Gemini CLI, anything that speaks MCP but ships no bespoke adapter. It is purely
**additive**: the five adapters render byte-identical whether or not generic is configured.

**Selecting it.** Explicitly —
```bash
firekeep install --runtime generic --agents-md ~/.cursor/rules
```
— or via one optional, skippable wizard question, asked LAST on every install path
(`wizard._ask_generic_agents_md`): *"Also use an MCP client we don't ship an adapter for
(Cursor, Windsurf, Gemini CLI, …)? Paste the path to its rules/AGENTS.md file, or press
Enter to skip."* Enter opts out; a path is persisted to `[generic] agents_md` in
`~/.firekeep/config`, and that persisted section is what makes generic rejoin later
`firekeep install`/`uninstall` runs (`cli._selected_runtimes` fans generic into "all" only
when it exists). `--agents-md` is valid ONLY with `--runtime generic` — argparse can't
express that, so cli.py rejects the combination explicitly.

**What it delivers.** `render()` PRINTS a paste-in MCP-server JSON snippet — the firekeep
gateway `command`+`args` (the same `shim_servers()` entry the native adapters wire) — for
the user to drop into their client's own MCP config. The cognitive protocol still reaches
the agent regardless, because the **gateway handshake** (`GATEWAY_INSTRUCTIONS`) is served
fresh on every MCP `initialize`. When `--agents-md` points at a rules file, generic ALSO
upserts a marker-delimited **hook-free** instruction block (`GENERIC_INSTRUCTIONS` =
`MEMORY_INSTRUCTIONS_NO_HOOKS` + decision + knowledge-ingest — the memory text with the
"already gated by hooks" clause dropped) into it, with the same marker discipline the
claude/opencode blocks use. A collision guard refuses BEFORE any write if `--agents-md`
names a file one of the four already owns (every block shares one BEGIN prefix, so two
adapters on one file would overwrite each other on alternate renders).

**The honest degraded tier — the whole point, never blurred.** A generic client exposes no
hooks Firekeep can wire, so generic gets the MCP tools + on-connect instructions and
**nothing that rides a hook**: no session-start auto-briefing, no blocking pre-edit policy
gate, no stop→learn, no pre-compaction checkpoint, no hook-driven presence (the sidecar is
the intended presence owner, but nothing auto-starts it — a generic user runs
`firekeep-sidecar` by hand, exactly as on Codex). Codex is the precedent for a hookless
runtime; the difference is that generic owns no native config file at all, which is why its
config half is print-only. Nothing here enforces anything, and the docs and site must never
imply it does.

## Claude Desktop (`--runtime claude-desktop`) — the first non-coding host

Claude Desktop (the consumer chat app, not Claude Code) runs local stdio MCP servers from
one documented config file, so it gets a bespoke adapter
(`adapters/claude_desktop.py`) that is exactly **the generic tier with the friction
removed**: the same gateway entry generic prints for pasting is *written* into
`claude_desktop_config.json` (`%APPDATA%\Claude\` on Windows, `~/Library/Application
Support/Claude/` on macOS, `$XDG_CONFIG_HOME/Claude/` elsewhere). The payoff is the
memory boundary crossing out of coding tools: a decision made chatting with Claude
Desktop is recallable in Claude Code the next morning, and vice versa — same Keep, same
tools, same member identity.

**Detection, not ceremony.** The plain install fan-out (`firekeep install`, no
`--runtime`) mounts it only when the app's config directory exists
(`app_present()`) — machines that never ran Claude Desktop get no orphan config
written for another vendor's app. Explicit `--runtime claude-desktop` bypasses the
gate for a user installing Firekeep ahead of the app. Uninstall removes only the
`firekeep` key from `mcpServers` and never deletes the file — it belongs to the app.

**JSON forces parse-and-set, and the corrupt case is the one that matters.** JSON has
no marker-block syntax, so the adapter parses the config, sets `mcpServers.firekeep`,
and re-serializes — every other key survives at the value level. A file that does not
parse is REFUSED loudly and left byte-identical (the install loop has no per-runtime
catch, so the refusal must not raise): clobbering a consumer app's config because we
could not read it would be the worst outcome an install can produce. The restart nag
("restart the app to load Firekeep") prints only when the file actually changed —
render re-runs on every `firekeep update`, and a nag for a byte-identical write would
train users to ignore it.

**Capabilities: the generic column, by construction.** No hooks (the app exposes no
hook surface), no instruction file (it reads no rules file the kit could own — the
protocol's only channel is the gateway handshake, which every runtime gets), presence
via the manually-started sidecar, and `firekeep doctor` gains a `claude-desktop-mcp`
row that is silent unless the config exists *and* mentions firekeep — doctor never
warns about a runtime the user never installed. The matrix column
(`contract/matrix.py`) pins every cell to the generic value; the day a cell claims
more, either Claude Desktop grew hooks or the cell is lying.

## Gateway toolsets (`FIREKEEP_TOOLSET`, client 1.4.0) — and the ChatGPT tunnel

The gateway can serve a **curated surface** instead of the full ~90 tools. Two env
vars, read once at gateway start:

- `FIREKEEP_TOOLSET=<preset>` — a named preset. Two ship:
  - **`chat`** (client 1.4.0) = `memory_recall`, `memory_learn`, `memory_feedback`,
    `skill_recall`, `skill_list`, and the seven `ctx_*` session tools (prior art rides
    `ctx_start_session`).
  - **`studio`** (client 1.8.0) is Firekeep Studio's Keep panel surface — `memory_recall`,
    `memory_feedback`, `skill_list`, `skill_recall`, `relay_who_is_online`, `relay_read`,
    `ctx_list_sessions`, `replay_timeline`, `corpus_sources`. It has no session-writing
    tool: Studio never owns a Keep session. It keeps the default handshake text. Client
    1.10.0 adds two writes for Studio's **Save to the Keep** dialog,
    `memory_learn` and `skill_create`; both are typed by the human, and Studio always sends
    `status="draft"` for a skill. On an older kit those two calls are refused at the gateway
    and Studio asks for `firekeep update`.
- `FIREKEEP_TOOLS_ALLOW=<comma,list>` — an explicit allowlist; wins over the preset.

The rules are load-bearing. Filtering happens at the **routing layer**
(`Gateway.discover()` skips excluded tools when building both the advertised list and
`routes`), so an excluded tool is invisible AND uncallable (-32601) — enforcement,
not decoration. An **unknown preset fails closed**: the gateway refuses to start
rather than fall back to the full surface, because this gateway can sit behind a
tunnel reachable from a consumer chat host and a typo must not open ninety tools.
Unset env is byte-identical to the unfiltered gateway (pinned by test). The always-on
`firekeep_gateway_status` tool reports `toolset` and `tools_filtered`, so narrowing
is disclosed, never silent. A preset also swaps the `initialize` handshake text: the
chat preset serves `CHAT_INSTRUCTIONS` (its own hash in `serverInfo.version`), which
may only name tools the preset carries — the default text instructs agents to call
`vault_retrieve` and `decision_board`, and an instruction to call a tool that errors
is worse than no instruction (`test_gateway_toolset` pins the subset mechanically).
An explicit allowlist keeps the default text: the operator overrode the preset and
owns the mismatch.

**The founding consumer: ChatGPT via OpenAI's Secure MCP Tunnel.** `tunnel-client`
runs on the Keep host as a systemd service, makes outbound-only HTTPS to OpenAI's
control plane, and spawns `run-gateway.sh` — which clears any inherited
`FIREKEEP_TOOLS_ALLOW`, exports `FIREKEEP_TOOLSET=chat`, and runs
`firekeep gateway --runtime chatgpt`. The Keep stays tailnet-private: no public
port, no OAuth server. Requests transit OpenAI's control plane (a disclosed trust
statement). The gateway uses the enrolled service account's member credential and
configured agent identity, shared by every user and conversation through that
connection. `--runtime chatgpt` adds request-observability headers and is retained
on sessions created through `ctx_start_session`; it does not tag every learned
memory or create a purge-by-runtime boundary. `memory_learn` stays in the preset
because a chat that cannot save a decision loses half its value. Recipe,
prerequisites and operations: `deploy/chatgpt-tunnel/README.md`; design record:
`docs/superpowers/specs/2026-08-19-chatgpt-tunnel-design.md`. The
standards-based public `/mcp` + OAuth endpoint (what Claude web/mobile connectors
would need) is deliberately NOT built — its own future decision.

**Contract matrix has a generic column.** `contract/matrix.py`'s `RUNTIMES` lists `generic`
last — it is what a runtime degrades TO, not a peer of the four — and every capability row
carries its cell (`briefing: none (MCP only)`, `pre_edit_block: none`, `precompact: none`,
`presence: sidecar (manual today)`, `bypass: firekeep personal CLI + FIREKEEP_BYPASS`). The
`failure_report_flush` row is the per-runtime coverage table for the field-failure channel —
see "Field failure reporting" below for what the row means and the full picture.
`firekeep doctor` adds a per-runtime staleness row for the generic block ONLY when
`[generic] agents_md` is configured, comparing the on-disk block against
`RENDERED_GENERIC_INSTRUCTIONS_HASH` (the hook-free text's OWN hash — checked against the
four's hash it would read "edited" forever).

## Gateway process lifetime — the Windows Job Object (`firekeep_client.jobobject`)

Every gateway backend is a `firekeep-*.exe` uv trampoline that spawns its own
`python.exe`, so one gateway is a two-level process tree per backend. A host that
**kills** the gateway rather than closing its stdin (TerminateProcess: no `finally`, no `Backend.close()`) leaves that tree to Windows, which
does not reap it. The 2026-09-16 orphaned-shim leak was a stdin-EOF hang in `shim.serve()`
(fixed in `shim.py`, regression test `test_shim_eof_exit.py`); the job object is the
defence-in-depth half, so the next hang in any backend — or its grandchild — cannot leak
the same way.

`gateway.run()` calls `jobobject.contain_process_tree()` before any backend starts: the
gateway's python process assigns **itself** to a new job with
`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK`. Assign-self is one
call, race-free (no window between a child's creation and its assignment) and covers
grandchildren by inheritance. The handle is non-inheritable and parked in a module global
that is never closed — closing it is what kills the tree, so process exit is the only
thing that does. Consequence worth knowing: **every** gateway exit, clean or not, now ends
every backend with it. Measured on Windows 11 against a parent job carrying libuv's flags
(the normal case — Node hosts spawn the gateway into libuv's job, which sets
`SILENT_BREAKAWAY_OK`): nesting succeeds and plain children land in the gateway's job. If the host's job refuses nesting,
`AssignProcessToJobObject` fails, the gateway logs at debug and serves without the
guarantee — it never refuses to start. A complete no-op off Windows.

**Launches that must outlive the session** opt out per launch with
`CREATE_BREAKAWAY_FROM_JOB` via `jobobject.popen_outside_job` — today two: the browser the
Decision Board opens (`decision/server.py`; `webbrowser.open` would cold-start the browser
*inside* the job and kill it, with every window the human then opened, at session end) and
apps opened by Hands' `open_app` (`hands/.../backends/win.py`, a duplicated helper because
the hands wheel does not depend on the client kit). Both start `os.startfile` from a
breakaway helper interpreter, so the URL or path rides as an argv element and never meets
`cmd.exe`. If the enclosing job forbids breakaway (WinError 5 — only possible when the
gateway's own job was not applied and the host's is strict) they launch inside it, the
pre-job behaviour. The hook-spawned background workers (`background.py`: auto-update,
symdex index, docdex/maildex sync, night shift) are children of the *host*, not the
gateway, and are unaffected.

**Opt out:** `FIREKEEP_NO_JOB_OBJECT=1` (any of `1/true/yes/on`) in the gateway's
environment. The test suite sets it in `conftest.py` so `gateway.run()` under test never
puts pytest in a kill-on-close job. Guards: `client/tests/test_jobobject.py` — the
decision logic against a fake kernel32 on every OS, plus two real Windows tests: a
contained parent spawns a child and grandchild and is hard-killed, and both must be gone
within 5 s (red without the job: the child outlived the parent); a breakaway child must
survive the same kill.

## What a gateway backend child sees — the allowlisted environment (`firekeep_client.childenv`)

The gateway runs wherever an agent runtime runs — a developer shell with a
deployment's `.env` sourced, a CI runner, the server-side ChatGPT tunnel — and any
of those can hold **server** credentials (`FIREKEEP_INTERNAL_KEY`,
`FIREKEEP_BRIDGE_KEY`, `RELAY_INTERNAL_API_KEY`, `DASHBOARD_API_KEY`, `VAULT_KEY`,
`NEO4J_PASSWORD`, …). Until 2026-10-04 every backend child inherited the gateway's
whole environment, and symdex's Cortex client read `FIREKEEP_INTERNAL_KEY` from it,
so symdex's Cortex writes could land as the deployment's service key instead of the
member. Now every child the gateway builds — the four shims, `decision`, and each
`mcp-stdio` registry entry (symdex, hands) — is started with
`childenv.backend_environment(<name>)`, computed when the child (re)starts:

- **Forwarded to every child:** what a process needs to run (Windows `SYSTEMROOT`,
  `TEMP`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `ProgramFiles*`…; POSIX `PATH`,
  `HOME`, `USER`, `SHELL`, `TMPDIR`, `LANG`, `TZ`, `TERM`), the desktop session
  (`DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`, `DBUS_SESSION_BUS_ADDRESS` — the
  decision board opens a browser and Hands drives the desktop), proxy and TLS
  (`HTTP(S)_PROXY`, `NO_PROXY`, `ALL_PROXY`, `SSL_CERT_FILE`, `SSL_CERT_DIR`,
  `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`), the `LC_*`, `XDG_*` and `PYTHON*`
  families, `VIRTUAL_ENV`, and the kit's own non-secret knobs (`FIREKEEP_CONFIG`,
  `FIREKEEP_RUNTIME`, `FIREKEEP_AGENT_ID`, `FIREKEEP_BYPASS`, `NEXUS_AGENT_ID`,
  `FIREKEEP_SESSION_ID`, `FIREKEEP_SESSION_REPORT_FILE`, the `FIREKEEP_SYMDEX_*` / `FIREKEEP_HANDS_*` /
  `FIREKEEP_DECISION_*` settings, …). Names match case-insensitively and keep
  their spelling.

- **Forwarded to one child only** (`CHILD_EXTRAS`): a credential that child is
  documented to read — symdex gets `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`,
  `OPENAI_API_*` and `GITHUB_TOKEN` (AI summaries, GitHub indexing); decision gets
  `FIREKEEP_DECISION_NOTIFY_TOKEN`.
- **Never forwarded:** everything else — server keys, `FIREKEEP_JOIN`, the gateway's
  own `FIREKEEP_TOOLSET` / `FIREKEEP_TOOLS_ALLOW`, and the install/update trust-path
  overrides (`FIREKEEP_DIST_BASE`, `FIREKEEP_SIGNING_PUB`, …). `GIT_*` is dropped on
  purpose: a runtime's `GIT_DIR` reaching symdex's local git reads would point them at
  the wrong repository.
- **Injected for symdex only:** the member's enrolled Cortex connection, resolved from
  `~/.firekeep/config` exactly as the shims resolve theirs — `FIREKEEP_CORTEX_URL`
  (the cortex REST base), `FIREKEEP_CLIENT_API_KEY` (the `[server] api_key`; absent on
  an auth-off Keep) and `FIREKEEP_CORTEX_CA` (the configured `ca_path`, or `os`).
  Nothing is injected on an unenrolled machine or while the kit is bypassed (personal
  mode / `FIREKEEP_BYPASS`) at spawn — symdex's Cortex tools then answer "not
  configured". A parent's own copies of those three names are dropped, never
  forwarded: the config, not ambient environment, decides who symdex is. The shims,
  decision and Hands need no injection — they read the key from the config through
  `firekeep_client.resolver`.

`FIREKEEP_SESSION_REPORT_FILE` (client 1.8.0) is set by Firekeep Studio on every agent it
launches. The bridge shim's session tap appends each Keep session id it captures (one per
line), so Studio can build per-turn receipts from the sessions the agent itself started.
Codex receives it through `env_vars` in the rendered `config.toml`. Unset, nothing is
written. Ids are never removed from the file: on `ctx_complete_session` or
`ctx_abandon_session` the shim appends `#ended <id>` for the session the call targeted
(the explicit `session_id` argument, else the one this shim captured). The kit's own
fallback (`state.current_session_id`) ignores an ended id, and ignores a report file
older than 12 hours (the session stash TTL).

Behaviour change that came with it: nothing in the kit used to set
`FIREKEEP_CORTEX_URL`, so `recall_with_code`, `learn_from_changes` and
`review_with_history` returned "not configured" for every kit user who had not
exported it by hand. They now reach Cortex as the enrolled member. Like the shims, a
symdex child started before `/personal` is toggled keeps its connection until it
restarts; the live marker is honoured by the hooks.

**Adding a variable a child reads:** classify it in `childenv.py` — `_KIT` if any
child may see it, `CHILD_EXTRAS[<child>]` if it is that child's own secret,
`NOT_FORWARDED` if no gateway child needs it. `client/tests/test_gateway_child_env.py`
scans `client/`, `symdex/`, `hands/`, `docdex/` and `maildex/` sources for literal
environment reads and fails on an unclassified name; it also starts real child
processes through the gateway's launch path and asserts no server credential arrives.

## Anonymous install reporting (`firekeep doctor --report`, client 1.5.0)

Closes a gap a 2026-08-20 audit named precisely: nothing about install success or
failure ever reached anywhere but the local terminal — not the bootstrap's `die()`
messages, not `firekeep doctor`'s own findings, not a background auto-update failure
(which runs fully detached with `stdout`/`stderr` to `DEVNULL` and leaves no trace at
all). `doctor --report` is the minimal, explicit fix the audit's own recommendation
called for: *"a minimal anonymous success ping, explicit and optional"* — never a
beacon fired by default from every install, which would contradict `SECURITY.md`'s
*"there is no Firekeep-operated service holding your data."*

**No persisted opt-in exists on purpose.** There is no `[telemetry]` config section;
plain `firekeep doctor` behaves exactly as before and makes no network call to
firekeep.ai. `--report` is per-invocation — typing it is the entire consent
mechanism, so there is no standing setting that could be flipped once and forgotten.

**The redaction is structural, not a scrub.** `run_doctor()` returns
`(name, status, detail)` tuples; `_redact_for_report` drops `detail` — the field that
carries paths, hostnames, and config values — by never reading it, rather than
attempting to strip secrets out of free text after the fact. The POST body is
`{"client_version": ..., "checks": [{"id": ..., "status": ...}, ...]}`, nothing else.
A failed send (`TransportError`/`OSError`) never changes doctor's exit code or hides
the rows already printed; the flag adds one extra line, always.

**Server side is a static-site PHP collector** (`doctor-report.php` in
firekeep-site, mirroring `dl-counter.php`'s exact privacy discipline: no IP, no
User-Agent, no identifier — two reports from the same machine are indistinguishable
from two different machines, on purpose). It validates the exact expected shape
(semver client_version, check ids matching `^[a-z0-9_-]{1,40}$`, status in
`{ok,warn,fail}`, capped array length) and silently rejects anything else rather than
logging arbitrary text. Aggregation is human-run, on demand
(`firekeep-site/scripts/doctor-report-stats.sh`) — nothing schedules it, no dashboard
reads it, matching the download counter's own precedent. Disclosed at
[firekeep.ai/privacy.html](https://firekeep.ai/privacy.html).

## Field failure reporting (client kit — `firekeep_client.report`)

A second, separate channel from the one above: `doctor --report` is a one-shot,
per-invocation opt-in the user types; **field failure reporting is ongoing**, sends
itself when an install step, a connectivity check against the user's own Keep, or a
background hook/gateway task fails, and needs a durable consent decision rather than
a flag typed each time. Full design record, including the Event schema, the
collector and the VPS ingest pipeline:
`docs/superpowers/specs/2026-08-22-field-failure-reporting-design.md`.

**Consent is tri-state, and the third state is the point.** `[report] failures` in
`~/.firekeep/config` is `true` (enrolled), `false` (declined), or **absent — NOT
enrolled**, which is the default and stays the default until a human answers a
prompt or an explicit opt-in fires. This deliberately does not mirror
`autoupdate.is_enabled`'s "missing section means on": a headless install, a
join-code install, `firekeep update`, and background auto-update all run
non-interactively, and mirroring autoupdate's default would have silently enrolled
every one of them plus the entire pre-existing installed base with no prompt ever
having been shown. `report.is_enabled(cfg)` returns `True` only for an explicit
recorded `true` or the env opt-in below; `FIREKEEP_NO_FAILURE_REPORT` wins as off
over everything, including personal mode's own gate (see below).

Three surfaces ask, and only these three ever write `[report]`:

1. **The bootstrap install** (`install.sh` / `install.ps1`) asks over `/dev/tty`
   before any failure-prone step runs — no TTY means no prompt and no reporting,
   ever, for that run. The answer rides through as `FIREKEEP_REPORT_CONSENT` so the
   Python-side hand-off (`cli._apply_flags`) writes the same decision rather than
   asking a second time.
2. **`firekeep install`** (interactive, from a checkout or a re-render) asks during
   `configure-config`, via the same prompt text.
3. **`firekeep doctor`** (alias `firekeep status`) asks once, after its diagnostic
   rows print — never before or interleaved with them — when `[report]` is still
   absent. This is the migration path for machines set up before this channel
   existed or set up headless. The answer applies to *future* failures only;
   connectivity failures the same doctor run just observed are not retroactively
   reported. **EOF or Ctrl-C at this prompt leaves `[report]` absent** and never
   touches doctor's own exit code — deliberately not `wizard.console_ask`, whose
   EOF-takes-the-default behavior would have silently enrolled here.

Non-interactive opt-in, for CI and fleet installs that will never see a TTY:
`FIREKEEP_FAILURE_REPORT=1` (env, session-scoped, never writes config) or
`firekeep install --report-failures` (writes `true` durably). `FIREKEEP_NO_FAILURE_REPORT`
(any non-empty, non-falsey value) forces the channel off regardless of config or the
other env var.

**Payload is closed enums only, never free text.** Every field — `kind`, `stage`,
`error`, `os`, `arch`, `client`, `py`, and the per-kind tagged-union fields
(`exit`/`runtime`/`dex`/`backend`) — is drawn from a fixed vocabulary in
`report.py`; an event with any value outside its vocabulary is dropped client-side
before it is ever written to disk. No path, message, hostname, address, or
persistent device/account/session identifier is ever a candidate field — there is
no scrubber, because there is no field to scrub from.

**Three flush points, one per place a runtime can be observed running.**
`emit()` always attempts an immediate send first; the flush points below are the
catch-up path for whatever that immediate attempt couldn't deliver (offline
machine, transient failure). The `failure_report_flush` row in
`contract/matrix.py` is the source of truth — mirror it exactly, don't restate it
from memory:

| Runtime | Flush coverage |
|---|---|
| claude | CLI + gateway + session_start hook |
| kiro | CLI + gateway + agentSpawn hook (delivery unverified) |
| codex | CLI + gateway (no hooks) |
| opencode | CLI + gateway + plugin (first event) |
| claude-desktop | gateway only (no CLI habit, no hooks) |
| generic | CLI + gateway (no hooks) |

CLI start and gateway start are universal (every runtime has a CLI and every
runtime mounts the gateway), which is what makes coverage honest even on the two
runtimes with no lifecycle hooks at all — including a machine whose *install*
failed, where no hook has ever run.

**Spool: `~/.firekeep/report-spool.jsonl`** (override via `FIREKEEP_REPORT_DIR` for
tests/tooling), one JSON object per line, `O_APPEND`-written. Capped at 64 events /
32KB with oldest events dropped, so a machine offline for a month cannot grow the
file unbounded. A flush claims the spool by atomic rename to
`report-spool.sending.<pid>.<random>`, sends from the claim, deletes it on full
acknowledgement, and merges unacknowledged events back with the same per-line
append — a claim orphaned by a killed process is adopted by the next flush once it
is older than 10 minutes. On POSIX the append is a single atomic kernel syscall; on
Windows, where the CRT's O_APPEND is not atomic across processes, the write is
additionally serialized with a short non-blocking `msvcrt` lock (event dropped, not
blocked, past a ~500ms contention ceiling). A local dedup marker
(`~/.firekeep/report-recent.json`) drops an event identical in every field to one
already sent in the last 24h, so a hot failing hook cannot fill the spool with
copies.

**Personal mode silences this channel completely, even with consent recorded.**
Both `emit()` and every flush point additionally gate on `resolver.is_bypassed()`
being false — personal mode's promise is "nothing logged, recalled, or sent to the
server," and a `true` in `[report]` from before personal mode was enabled does not
survive that stronger, later guarantee. Same gate every other sender in the kit
consults, and it fails toward not-bypassed, so a bug in the gate itself cannot
silently disable reporting.

### Install milestones (`report.milestone`)

Failures alone cannot say whether a download became a working install, so the
same channel carries two **milestones**: `installed` (`firekeep install`
completed) and `connected` (that machine later reached its Keep — `doctor`
all-green, or a session briefing served). Each is sent **at most once per
machine** (marker: `~/.firekeep/report-milestones.json`, written before the
event is spooled, so a milestone can be lost but never repeated).

- **Own consent key, never widened after the fact.** `[report] installs`. The
  prompt wording (bootstrap, wizard and doctor alike) now names milestones, and
  one answer records both keys. Machines enrolled under the earlier
  failures-only wording keep `installs` absent and never send a milestone.
- **Fresh installs only.** `installed` fires only when a human answered the
  prompt *in this run* — the bootstrap relays that answer as
  `FIREKEEP_INSTALL_REPORT_CONSENT` (never set by `FIREKEEP_FAILURE_REPORT` or an
  update re-exec; `childenv` does not forward it to gateway children).
  `connected` fires only after `installed`, so the funnel is nested and an
  existing machine opting in later counts as neither.
- **No env opt-in.** `FIREKEEP_FAILURE_REPORT=1` does not enable milestones, so CI
  never counts as an install. `FIREKEEP_NO_FAILURE_REPORT` and personal mode
  silence them.
- **Each spooled event travels only under its own consent**: a flush drops a
  spooled failure when `failures` is off, and a milestone when `installs` is off.
- **Wire shape:** the failure fields minus `error` and every tagged-union extra
  (`{id, kind: "milestone", stage, os, arch, client, py}`). The collector logs
  milestones to `failure-stats/milestones.log` only — no signature, no mail, no
  digest, never in the segments the VPS pulls. Tally with
  `firekeep-site/scripts/milestone-stats.sh`. Treat the counts as a floor: only
  consenting interactive installs are counted.

## Server update visibility (`firekeep_client.serverupdate`)

A companion gap to the `client-version` nudge above: nothing ever told an operator
that the **server** — not the client — had drifted behind the latest published
release. Detect-and-tell only; this module never applies an update, on purpose
(see the invariant below). Full design record:
`docs/superpowers/specs/2026-08-25-server-update-visibility-design.md`.

**Only a clean `vX.Y.Z` running version is ever judged.** `serverupdate.check(cfg)`
reads cortex `/version` live on every call (never cached — see the caching
paragraph below) and, for a clean release tag, compares it against
`server/latest/server.json` via `updater.parse_version`/`updater.is_newer` — the
same comparator the client's own update check uses, wrapped in
`try/except UpdateError` rather than a truthiness check, so a malformed version
string is never silently treated as "not newer." A git-describe string
(`v1.2.1-67-g040d0ed`) means the box was built from source, so it is **never
judged against the manifest at all** — those operators update by `git pull`, and
a bundle-manifest comparison would be meaningless for them. It gets its own
`"(source checkout — update via git)"` OK row unconditionally, even when the
dist host is unreachable, because it never needed the manifest to begin with.

**A third case: the server that cannot say what it is.** `serverupdate.check`
also refuses to judge a running version that is a *build-time placeholder*
rather than a version — `is_unprovenanced()` matches the current
`0.0.0-unprovenanced` sentinel and the legacy `0.6.0` it replaced. This is not
a hypothetical: a bare `docker compose build` (anything outside
`install.sh`/`update.sh`) leaves `GIT_SHA`/`BUILD_TIME`/`APP_VERSION` unset, so
compose stamps its own default into the image. The old default parsed as a
clean release, so the client compared it to the published series and printed
`server update available: 0.6.0 -> v1.3.1` — a twenty-tag jump naming a version
that never shipped, on a Keep whose checkout was in fact *current* (seen live
2026-08-29). The guard that was supposed to catch this, `is_clean_release`,
tests parseability — and the one input meaning "I do not know what I am" was
the one input that parsed perfectly.

The verdict is decided **before** the manifest is consulted, because provenance
is a property of the server, not of dist-host reachability. It gets a doctor
WARN naming the real defect ("server reports no build provenance (…) — it was
built without APP_VERSION/GIT_SHA; rebuild with `bash update.sh`") and
carries **no `--to`**: there is no version to update *to*, only a rebuild in
place. The **briefing stays silent** — the nudge's whole contract is "an update
IS available", and here that is precisely what cannot be known. Claiming it
anyway is what made the original report actively misleading rather than merely
noisy. The server half of the fix (a sentinel that no longer parses) is pinned
by `tests/test_provenance.py`; the client half must keep matching `0.6.0`
forever, because images built before the fix are already in the field and the
client is the only half that reaches them.

**The full state matrix**, running version × whether `latest` could be fetched:
a clean release *behind* the published `latest` is a WARN (or an OK, once
acknowledged — below); *current* and *ahead* are both OK, worded differently
(`"is current"` vs. `"(ahead of published latest vY)"` — real during the
release pipeline's Pages-propagation window and under a `publish_latest=0`
hotfix, so "current" would assert an equality that never happened); a
git-describe running version is always the source-checkout OK row regardless of
manifest state; an unprovenanced placeholder is always the build-provenance WARN
regardless of manifest state, and never a briefing line; and when the manifest
can't be fetched or parsed for a clean release, there is **no row and no line at
all** — that failure belongs to the
existing `client-version` row's "cannot check for updates" warn, not to this
one. When cortex `/version` itself doesn't answer, `check()` returns `None` and
neither surface says anything — with no running version there is nothing to
compare.

**`[dist] server_update_ack = vX.Y.Z`** in `~/.firekeep/config` acknowledges that
specific published version: doctor drops the WARN to an OK that still states the
fact (`server v1.2.0 (v1.3.0 available, acknowledged — clear
[dist] server_update_ack to re-enable the warning)`), and the briefing line
stops. It names a version rather than being a boolean, so **it re-arms itself
automatically** the moment a newer `latest` is published — a team that pins
deliberately (the release workflow explicitly supports maintaining an old line
via `publish_latest=0` hotfixes) re-acknowledges once per new version rather
than the ack rotting into permanent silence, the exact failure that got the old
`version-skew` doctor row removed. It is per-machine, like the rest of `[dist]`.

**Never auto-applied — a hard invariant, not a default.** The client happily
auto-updates itself (see above), because swapping a client venv is reversible
and confined to one machine. A server update can carry an **irreversible Neo4j
store-format migration** — the same lesson the image-pinning discipline in root
`CLAUDE.md` exists for. So the tell always names `bash update.sh --to vY` and
stops there; no flag, config key, or future convenience is permitted to make
this module run an update itself. `update.sh --to` already takes a volume
backup before touching anything, which is the safety net the tell points at,
not one this module builds itself.

**Caching: the manifest fetch, never the verdict.** Only
`server/latest/server.json` is day-cached (scratch key `server_update_check`,
negatives included — an unreachable dist host costs one 3s timeout per day,
the same discipline as the client-update nudge). Cortex `/version` is read live
on every render. This matters right after an operator runs
`update.sh --to vY`: a cached *verdict* would keep repeating the stale warn
until midnight at the exact moment the operator is checking whether the update
worked; reading the running version live means doctor reflects the new version
immediately, even against a manifest fetched that same morning.

**Two surfaces, matching coverage to what already exists.** `firekeep doctor`'s
`server-version` row runs the live check on every invocation, on every
runtime — it is the verdict row, distinct from the existing `versions` row
(client+cortex report, judges neither; doctor may show both, deliberately). The
`session_start` briefing appends one line beside the existing client-update
nudge, only when `relation == "behind"` and unacknowledged:
```
[firekeep] server update available: v1.2.0 -> v1.3.0 — run `bash update.sh --to v1.3.0` on the server host
```
**Hookless runtimes get the doctor row only** — codex, Claude Desktop and the
generic tier have no `session_start` hook to append a line to, so a Keep behind
the latest release is invisible between doctor runs on those runtimes, the same
asymmetry the client-update nudge already lives with.

**Privacy.** The check adds one daily `GET` of `server/latest/server.json` to
the same dist host, under the same `[dist]` gate, at the same cadence as the
existing client-update check — no previously invisible machine becomes visible
because of it. The one new signal the dist host gains is being able to
distinguish, by request path, "machines whose team runs a bundle-deployed Keep"
from client-only installs. It never learns the running version or anything
else: the comparison happens client-side, the manifest fetch is a plain `GET`,
and the Keep's own version never leaves the tailnet. No consent gate applies,
for the same reason none applies to the client-update check this one rides
beside — absence of `[dist]` disables both.

## The install skill (`skills/install-firekeep/`, 2026-08-20)

A portable Agent Skill that lets someone's existing coding agent install Firekeep
for them. It wraps the real commands — it does not reimplement the installer.

**Why the repo itself is the plugin.** `.claude-plugin/` holds BOTH manifests
(`marketplace.json` and `plugin.json`) and `skills/` sits at the repo root. That
placement is doing three jobs at once: `/plugin marketplace add
kapella-hub/FirekeepHQ` resolves because marketplace.json is at the repository
root (the retired symdex plugin buried its own in a subdirectory, so its
published install line required a checkout); `skills/<name>/SKILL.md` at a public
repo root is the convention **skills.sh auto-indexes**, which has no submission
process at all; and the file is directly `curl`-able for agents with no plugin
system, served at `firekeep.ai/install-firekeep/SKILL.md`.

**It is not Claude-only, and that was verified rather than assumed.** The file
is the portable spec format; only the destination directory differs per agent —
`~/.claude/skills/<name>/SKILL.md` for Claude Code, `~/.codex/skills/<name>/SKILL.md`
for Codex (whose own built-in skills use the same `name`/`description`/`license`/
`metadata` fields, and which the ChatGPT desktop app shares host configuration
with). Proven end-to-end on 2026-08-20: copied into `~/.codex/skills/`, Codex
listed `install-firekeep` among its skills, and when told *"I want my agent to
remember things across sessions"* — Firekeep never named — it selected the
skill, answered `firekeep doctor` as the first command, and reproduced the
provisioning gate unprompted ("only if you choose a local server, Docker is
running, and you explicitly approve after being told it provisions a
multi-container stack"). That is the description's retrieval quality and the
safety design both confirmed in a different vendor's agent. Cursor, Gemini CLI
and ordinary ChatGPT conversations have no skills mechanism at all — they get
MCP (`--runtime generic`) and, for ChatGPT, the tunnel recipe.

**Frontmatter is restricted to the agentskills.io spec's six fields**
(`name`, `description`, `license`, `compatibility`, `metadata`, `allowed-tools`)
even though Claude Code accepts ~20 more. This is not stylistic: claude.ai
uploads, the Skills API and `package_skill.py` reject any other key with a HARD
error (`Unexpected key(s) in SKILL.md frontmatter`), so one Claude-Code-only
convenience field would silently cost every other destination. Pinned by
`test_skill_frontmatter_uses_only_portable_spec_fields`.

**The safety design is structural, not prose.** The skill directs agents to
`firekeep install --non-interactive`, which **cannot provision a server**:
`_configure` returns `plan=None` off the interactive path, and the provisioning
call is guarded by `plan is not None and plan.action == PROVISION_HERE`. This
matters because the interactive wizard's default answer is `1` (provision here)
on any machine with Docker — an agent answering that question by accident would
stand up Neo4j/Qdrant/Redis/Ollama unasked. Provisioning is therefore reachable
only through an explicit, separately-gated `firekeep init`, which the skill
requires human confirmation for — and says plainly that this is a request, not
an enforcement, because no instruction file can compel a model.

**Guards** (`client/tests/test_install_skill_contract.py`, 18 tests): every
`firekeep <subcommand>` and flag named in the prose is parsed out and checked
against the real argparse parser; doctor output the skill teaches agents to
recognize is checked against `cli.py`'s actual string; the non-interactive
safety property is asserted at source level (deliberately not by running a real
install — a test that fails by provisioning a server is not worth running); the
retired symdex plugin is asserted gone with no live doc still advertising it;
and the firekeep.ai copy is diffed against the repo copy whenever the site
checkout is present, since a second copy in a separate repo with a manual deploy
is exactly the shape that drifts.

## Session Hooks (client kit — `firekeep_client.hooks`)
The five bash hooks are retired; the adapter wires stdlib Python hook cores at install (Claude `settings.json`, kiro inline hooks, OpenCode via a rendered JS plugin bridge, Pi via the `firekeep-pi` npm extension; Codex and the generic runtime have no hook surface):
- `session_start` (SessionStart / kiro agentSpawn) — thin fetch-and-print of Cortex `GET /briefing` (server-side aggregator; auth via the resolver) plus local presence registration. Replaces the 610-line briefing assembly and structurally kills its `$SESSION_ID`-unbound + shell-injection bugs. Also stashes the server-minted `briefing_id` into the session stash (`state.write_session_stash`, `session_current_{agent}`) for the bridge shim's identity tap. Runs the once-a-day client-update check (`_update_nudge`): when a newer release exists it spawns the detached background auto-update (on by default — see Background auto-update above) and appends a one-line "updating in background" notice (or the manual "run: firekeep update" nudge when opted out). Finally calls `symdexindex.index_nudge` to background-index the workspace for symdex when the staleness policy says so (see Symdex auto-index below), then `docdexsync.sync_nudge` to background-sync the folders a human registered with docdex when those are stale (only when the dex is registered AND at least one source exists — see [`dexes.md`](dexes.md)) — both detached, and both silent in every declining case, since a line on every start is the nag it replaces.

**Identity auto-injection (client 0.1.17):** the shim attaches `X-Session-Id` on every proxied request WITHOUT the agent passing `session_id` — killing the untagged-calls discipline problem structurally rather than nagging about it, and closing the briefing_id→session A/B join mechanically. Mechanism (all client-side; cortex/bridge unchanged — `_resolve_identity` already special-cases `session_id="unknown"` to fall through to the header): (1) the **bridge** shim runs a `_BridgeSessionTap` on both pump directions — it injects the stashed `briefing_id` into a `ctx_start_session`/`ctx_resume_session` the agent sends without one, and captures the returned `session_id` into the session stash (clearing it on `ctx_complete_session`/`ctx_abandon_session`); (2) **every** shim's httpx client carries `_StashSessionAuth`, which reads the stash per-request and sets `X-Session-Id` when a fresh id exists and `/personal` bypass is off. The stash is keyed by `{agent}` with a self-enforced TTL (`FIREKEEP_SESSION_STASH_TTL_HOURS`, default 12 — `reap_stale` does not sweep `scratch/`). Lifecycle: `session_start` clears the stash UNCONDITIONALLY at the top (a new session never inherits a crashed one's id, even if the briefing fetch fails) then writes `briefing_id` if present; the bridge tap clears it on `ctx_complete_session`/`ctx_abandon_session` (server-authoritative session end); the TTL backstops a crash. `stop` deliberately does NOT clear the stash — the `Stop` event fires every assistant turn, not at session end, so clearing there would drop attribution for turns 2..N. briefing_id is injected ONLY into `ctx_start_session` (not `ctx_resume_session`, whose bridge signature has no such param — FastMCP would reject the kwarg and break resume); both start and resume are tracked for session_id capture. Injection is a DEFAULT, not an override: an explicit agent-supplied `session_id`/`briefing_id` still wins server-side. First-turn pre-`ctx_start_session` calls stay `"unknown"` (correct — the discipline metric won't hit zero). The pump transform never raises, forwards byte-identical on error, and is GIL-safe (synchronous, no await between the pending-map check and set). **Concurrency limitation (known):** the stash is one machine-global slot per agent identity, so two concurrent sessions under the SAME identity (two Claude windows as the same person) are last-writer-wins — window B's `ctx_start_session` overwrites the slot and window A's still-running shims then attach B's `session_id` to A's calls (active mis-attribution of replay/eval joins, not merely missing headers). Consistent with Bridge's own one-active-session-per-`agent_id` model; the supported partition for genuinely concurrent work remains a distinct `FIREKEEP_AGENT_ID` per terminal (it flows into the stash key, the shim headers, and Bridge sessions coherently). A true fix (per-runtime-session stash keying) needs the shim to know its runtime session id — a follow-up. NOT changed here: `state.resolve_session_id`'s precedence (what `/agent/action/before` + evals key by) — a distinct attribution concern deferred to its own task.
- `stop` (Stop) — guided completion: final workspace snapshot, distill/tasks/lease reminders, the skill-ladder feedback reminder — verbatim, "If a recalled skill guided this work, call memory_feedback with its id (useful=true/false) — that is the evidence that promotes or demotes it." ([`knowledge-autopilot.md`](knowledge-autopilot.md) §9) — and presence deregistration (race-guarded against a newer session's registration).
- `prompt` (UserPromptSubmit) — polls Relay for tasks/messages; periodic workspace snapshot to the platform cache dir.
- `pre_tool` (PreToolUse on Edit/Write/Bash) — the only blocking hook: lease check + `POST /agent/action/before`; preserves the exact block→stderr+nonzero / allow→proceed exit-code contract; falls through to allow (logged) if Cortex is unreachable. The Bash path also runs the Enforced Runbooks gate (in the client since 2026-08-15, first release after 0.1.43) (`hooks/runbooks.py`): commands are matched locally against the workspace's versioned runbook bundle (zero network when nothing matches), matches escalate to the gateway, and a `block`-mode runbook FAILS CLOSED — including on transport errors and on an `allow` that lacks the server's `runbook_evaluated` receipt — through an exception-tight branch the wrapper's never-raise default cannot fail open ([docs/guides/living-procedures.md](living-procedures.md), Round 2). The Edit/Write path keeps its round-1 fail-open posture unchanged. On kiro (validated on kiro-cli 2.12.1, `docs/KIRO-VALIDATION.md`) the pre-edit matcher is the exact tool name `fs_write` (Claude's `Edit`/`Write` names don't exist there) remapped via `--block-exit 2`, and the block is **advisory** — kiro 2.12.1 fires the hook but does not enforce the exit-2 block (the agent-gateway before-call still runs).
- `post_tool` (PostToolUse **and PostToolUseFailure**, since 2026-11-09) — Claude Code fires PostToolUse only when a tool succeeds; a command that exits non-zero arrives on PostToolUseFailure, whose `error` text opens `Exit code N`. Both route to this core. A shell command that was not runbook-matched has no queued action, so its outcome goes to `POST /agent/action/observed` (program name + exit status only; sent only while the agent has a Keep session; 2s timeout; pauses itself for a day against a server without the endpoint and five minutes against one it cannot reach; the pause is lifted at the next session start or `firekeep doctor` run that sees the server report a different version). `PowerShell` is treated as a shell tool alongside `Bash` in both tool hooks. Tool events are filed under the **Keep session id** from the session stash, not the runtime's own session id, which remains the local pre/post pairing key. Otherwise: `POST /agent/action/after` reconcile, keyed to `pre_tool`'s shared temp-state. For Bash the reconcile carries the command's real exit status (runbook evidence commits only on exit 0), and the pre→post action stack pairs entries by command hash so parallel Bash calls cannot cross-attribute their outcomes.
- `precompact` (PreCompact) — **Claude only**. No other runtime exposes a compaction event, and `contract/matrix.py` says `none` for kiro/codex/opencode rather than implying a save that never happens. It fires BEFORE compaction and does four cheap, certain things: checkpoints the workspace snapshot to Bridge scratch, bumps `shadow_epoch` so Bridge's `filter_since` refuses any cursor minted before this compaction (see Shadow Residency Contract below), stamps `compacted_at`, and returns one `systemMessage` pointing the agent at `ctx_get_shadow()`. All three writes ride on ordinary `ctx_update(category="scratch")` calls — **deliberately no new MCP tool** for the epoch bump; scratch is already the server-authoritative channel, and `SessionManager.get_shadow_epoch` reads the same key, so there is no dedicated writer to keep in sync. Bypass gate is checked FIRST, before any config resolution or network call. Budgeted like `session_start` (~15s) and best-effort throughout — each write is individually caught to `hooklog` and the core is `@never_raise({})` — because a hook that stalls the customer mid-compaction is worse than a missed checkpoint. **Honest about its ceiling:** it fires before compaction but cannot read the agent's unstated reasoning, so it CANNOT recover decisions the agent never wrote via `ctx_update`. It preserves what was already stated; it does not rescue what was not. `transcript_path` is present in the payload and is deliberately never read (guarded by `test_does_not_read_the_transcript_path`) — shipping a customer's raw conversation to the server is a privacy decision, not an engineering one. Guards: `client/tests/hooks/test_precompact.py`.

Presence registration/heartbeat/periodic snapshots/deregistration for Claude Code — and for kiro, OpenCode and Pi, which wire the same cross-runtime hook cores to their own lifecycle events (kiro and OpenCode expose no compaction event to wire; Pi exposes `session_before_compact`, which the bridge wires but which is not yet validated, so only Claude Code's `precompact` is a proven path) — are owned directly by the hook cores above: `session_start` registers, `prompt` heartbeats, `stop` deregisters. The **sidecar** (`firekeep-sidecar`, one daemon per agent identity) is the *intended* presence owner for MCP-only runtimes with no hook lifecycle at all (Codex today), but nothing currently spawns it automatically — a Codex user has no presence path unless they run `firekeep-sidecar` by hand. The retired launcher is replaced by the `FIREKEEP_AGENT_ID` env override: set it in the process environment to run differently-identified agents from one machine (it overrides `[identity] agent_id`).

**UTF-8 stdio (`client/firekeep_client/stdio.py`, `force_utf8_stdio()`).** Every kit process that speaks JSON on stdio read `sys.stdin` and wrote `sys.stdout` at the PLATFORM default encoding, which on Windows is the ANSI code page (cp1252), not UTF-8. Every non-ASCII character an agent wrote through the client was silently corrupted into mojibake in the live store: `relay_register(goal="probe — unicode ✓ test")` from the Windows client stored `"probe â€" unicode âœ" test"`, with Redis holding `c3a2 e282ac e2809d` where the em dash's `e2 80 94` belonged, while the identical call from the Linux VPS round-tripped byte-perfect — the server was never involved. This is not hypothetical: the owner's REAL presence entry already reads `"... Firekeep â€" due-diligence ..."`, and the same corruption is in the live replay stream's `session.started` payload and in every task/DM/bulletin written from that machine. It reaches every write surface, memories and skills and corpus text included. The gateway is the sharpest case — it pinned its BACKEND subprocess pipes correctly (`Popen(..., text=True, encoding="utf-8")`) and left its own stdio on the locale default, the one hop nobody configured. `force_utf8_stdio()` reconfigures stdin/stdout/stderr to UTF-8 (plus a literal-LF `newline` on stdout — Windows text mode translates LF to CRLF, which corrupts JSON-RPC FRAMING independently of the characters) and is called at the top of `gateway.run()`, `hooks/__main__.main()`, `shim.run()` and `decision/server.main()`. It is a no-op on a UTF-8 platform and swallows any failure — a stream that cannot be reconfigured is not a reason to refuse to start. **Existing corrupted records cannot be recovered automatically**; cleaning the history needs a one-off latin-1-encode → utf-8-decode repair pass, which is the owner's call. Guards: `client/tests/test_stdio_encoding.py` (including a real cp1252 → utf-8 round trip, so the file is not a no-op on Linux CI).

**OpenCode adapter (`client/firekeep_client/adapters/opencode.py`):** renders three surfaces — the one `firekeep gateway` MCP entry into `$XDG_CONFIG_HOME/opencode/opencode.json` (`mcp` key, opencode's native `{type: "local", command: [...], environment}` shape), a firekeep-owned marker-guarded JS plugin at `.../opencode/plugins/firekeep-hooks.js`, and the firekeep instruction block upserted into the user's global `.../opencode/AGENTS.md` (marker-delimited, claude-CLAUDE.md precedent). The plugin bridges opencode's hooks to the same five hook cores via the dispatcher: session_start fires from the FIRST hook seen (`ensureStarted` latch — empirical 1.14.22: in `opencode run` mode `session.created` publishes before plugins subscribe), `session.idle` (turn end)→`prompt`, `session.deleted`→`stop`, `tool.execute.before/after` (`edit`/`write` mapped to the Claude-shaped `Edit`/`Write` names the cores expect; `bash`→`Bash` on the after side)→`pre_tool`/`post_tool`. Pre-edit blocking THROWS on the dispatcher's `--block-exit 2` exit — **VALIDATED live on opencode 1.14.22 as a HARD gate** (`docs/OPENCODE-VALIDATION.md`; write to `.env` aborted with the policy reason, file untouched). Caveats: briefing/inbox text goes to opencode's console log, not model context (no systemMessage channel); `stop` fires only on session deletion (not every turn end like Claude), so hard quits rely on briefing crash detection; headless `opencode run` auto-rejects opencode's own `permission: ask` before the firekeep gate is reached. Foreign files at the plugin path (no marker) are never overwritten or deleted.

**Pi adapter (`client/firekeep_client/adapters/pi.py`):** renders three surfaces — the `firekeep-pi` npm package added to the `packages` array of `~/.pi/agent/settings.json` as `npm:firekeep-pi` (without the scheme Pi looks for a local folder and loads nothing, which is what clients up to 1.11.0 wrote; `PI_CODING_AGENT_DIR` moves the folder, as it does for Pi), a `~/.firekeep/pi-extension.json` sidecar naming the kit's venv interpreter, and the firekeep instruction block upserted into the user's global `~/.pi/agent/AGENTS.md` (marker-delimited, claude-CLAUDE.md precedent). Unlike every other adapter here there is **no `mcp` key to write**: Pi ships no MCP client (its docs list MCP with sub-agents and permission popups as "extension or package; not built-in"), so this adapter delivers the HOOK surface only — an agent on Pi cannot call `memory_recall` or `ctx_update` unless the user separately installs a community MCP extension, which Firekeep neither ships nor controls. `tests/adapters/test_pi.py::test_renders_no_mcp_key` pins that boundary so it fails loudly if Pi ever gains built-in MCP.

The bridge is TypeScript published to npm (`firekeep-pi`, sources at `client/pi/`), loaded by Pi through jiti with no build step, and it maps SEVEN cores: `session_start`→`session_start` (skipping `reason === "reload"`, which is an extension reload and would double-register presence), `before_agent_start`→`prompt`, `tool_call`→`pre_tool`, `tool_result`→`post_tool`, `agent_settled`→`stop` (Claude's per-turn Stop equivalent), `session_before_compact`→`precompact`, `session_shutdown`→`session_end`. Tool names are translated to the Claude shapes the cores expect (`edit`/`write`→`Edit`/`Write`, `bash`/`powershell`→`Bash`) and Pi's `path` argument becomes `tool_input.file_path`; ungated tools are never forwarded, so they cost no subprocess.

Two capabilities put Pi above every other non-Claude runtime, both **VALIDATED live on Pi 0.84.4** (`docs/PI-VALIDATION.md`, 16/16 assertions):
- **The briefing and per-prompt recall reach MODEL CONTEXT, not the console.** Pi's `before_agent_start` may return a replacement `systemPrompt`; the harness captures `context.systemPrompt` inside the provider and finds the injected text there. This is the exact thing the OpenCode bridge above cannot do. Deliberately NOT using the dispatcher's `hookSpecificOutput.additionalContext` decoration — that shape is Claude Code's and `_MODEL_CONTEXT_RUNTIMES` stays `{"claude"}` on purpose; Pi's channel is its own.
- **The pre-edit gate is a HARD gate.** Pi's `tool_call` takes `{block: true, reason, terminate}` as a first-class return, so the bridge blocks on the dispatcher's `--block-exit 2` without throwing. Proven as a matched pair: the target file is absent at exit 2 and present at exit 0.

Caveats: `precompact` is wired but unexercised, so the matrix cell reads "wired, unverified" rather than borrowing Claude's value; every hook degrades to a no-op when no interpreter can import `firekeep_client` (availability over enforcement, same contract as the other bridges); and the auto-render gate is `~/.pi/agent` existing (`app_present()`, the claude-desktop precedent), so `firekeep install` with no `--runtime` writes nothing on a machine that has never run Pi.

**Three hook-core repairs from one workstation's `hooks.log` (2026-12-20).**
- **A crash names its line.** `never_raise` logged only the exception's repr, so `session_end | run() crashed: PermissionError(13, 'Access is denied')` (2026-12-02, 2026-12-11) could not be traced to any of the three calls in that core that can raise it. The entry now ends ` at <file>:<line> in <function>` — basename only, because `hooks.log` is what a user pastes into a bug report (`hooks/__init__.py::_crash_site`).
- **`session_end` survives a registration mark it cannot touch.** On Windows, unlinking a scratch file another session's hook holds open is refused rather than succeeding. Both mark operations ran unguarded, so the denial abandoned the core and no deregister was attempted. Because the log did not record which one raised, **both are guarded rather than one proven site**: a mark that cannot be READ skips the deregister (it cannot be told whether a newer session owns the presence entry, and a stale record is bounded where a clobbered live one is a session shown offline); a mark that cannot be CLEARED does not change the decision already made from it. Each is logged as what it is, not as `run() crashed`. Guard: `client/tests/hooks/test_session_end.py::TestRegistrationMarkHeldByAnotherProcess`.
- **The git workspace snapshot is decoded as UTF-8.** `hooks/_git.py` ran git with `text=True` and no encoding, so on Windows the locale code page (cp1252) decoded git's UTF-8 and an em dash in a commit subject was stored as three characters — the same class as the stdio defect above, on the one subprocess that section's fix did not reach. Seen in a queued `distill_session` task's context on 2026-12-18; the snapshot is what session resumption and Night Shift read back. Guard: `client/tests/hooks/test_stop.py::TestGitHelper::test_a_non_ascii_commit_subject_survives_the_snapshot` (a real repository, so it fails without the fix on any non-UTF-8 locale).

See `docs/MULTI-AGENT.md` for the full workflow guide.
Existing `relay_claim`/`relay_release` remain as backward-compatible aliases.

## Dexes (client kit — `firekeep_client.dexes`)
The kit's domain indexes — symdex (code), docdex (documents) and maildex (email) — are no longer a hardcoded `LOCAL_SERVERS = ("symdex", "decision")` tuple in `gateway.py`. All three wheels still arrive with every release, checksum-verified by the bootstrap and always installed; what changed is that **registration in `~/.firekeep/dexes.json` gates ACTIVITY, not installation**. The gateway now mounts `CORE_LOCAL_SERVERS = ("decision",)` — the Decision Board is core infrastructure, not a dex, because it indexes nothing — plus every registered dex whose manifest `kind` is `mcp-stdio`; an `ingest-client` dex (docdex, maildex) mounts nothing and uses its registry entry to drive the session-start sync trigger and the doctor row instead. `firekeep dex list|add|remove` is the surface, and the seeding rule keeps updates safe: since client 1.2.0 a machine with no registry file is seeded with `{"symdex", "docdex"}` unconditionally — default-on, with `firekeep dex remove` as the off-switch; an existing `dexes.json` is never touched, so removals stick — no new install questions. The file is really the client's **capability registry**, and the dexes were its first residents: `DexManifest.role` is `index` for all three, `capability` for `hands` (the desktop operator, [`hands.md`](hands.md)), and the difference shows up in `dex list`'s verb (`indexes code` vs `operates desktop`), in doctor, and in the seed — **a capability is never seeded**, so the seed stays exactly `{"symdex", "docdex"}` and Hands is registered only by a human running `firekeep hands enable`. The gateway still reads only `kind`. The full model, the manifest schema, docdex's CLI, caps, threat boundary and per-runtime sync coverage: [`dexes.md`](dexes.md).

## Symdex auto-index (client kit — `firekeep_client.symdexindex`)
Background workspace indexing from the `session_start` hook core. **ON by default**; opt out with `FIREKEEP_NO_AUTO_INDEX=1` or `[symdex] auto_index = false` in `~/.firekeep/config`. (The trigger itself is not registry-gated — with symdex unregistered the gateway mounts no backend, so an index it builds is one no tool reads; register with `firekeep dex add symdex`.)

**What it replaces.** `symdex/claude-plugin/symdex/scripts/ensure-indexed.sh` (a SessionStart hook) only ever PRINTED `ACTION REQUIRED: call index_folder`. A bash hook has no MCP client, and symdex's only entry point was the stdio server `firekeep-symdex = firekeep_symdex.server:main`, so the script could not index even in principle — it could only ask the agent to. Sessions that ignored the ask left the repo unindexed while the hook kept reporting the problem as though reporting were a fix (the same hope-vs-guarantee failure as the pre-0.1.17 untagged-calls nagging and the decision-board instruction that lived only in one repo's CLAUDE.md). **The plugin directory was DELETED 2026-08-20** (`symdex/claude-plugin/`), along with the live `/plugin marketplace add` instruction in `symdex/README.md` — which mattered more than it looks: that README is the PyPI long description for the published `firekeep-symdex` wheel, and `symdex/pyproject.toml` excludes `claude-plugin/` from both wheel and sdist, so the published package page told every PyPI user to add a marketplace directory their install did not contain. A dev who registered it from a checkout can drop it with `/plugin marketplace remove firekeep-symdex`. (An earlier version of this paragraph blamed the hook's dead HTTP branch on a `.mcp.json` key that "differs from `firekeep-symdex`" — that was wrong: the script read exactly that key. It fell through because it required a `url` field, which a stdio entry never has. Right conclusion, wrong cause.) The repo's plugin surface is now the install skill below.

**The missing seam: `python -m firekeep_symdex.reindex <path> [--incremental]`** (`symdex/src/firekeep_symdex/reindex.py`, symdex 0.2.14) — a headless one-shot index a hook can actually spawn, and a human can run verbatim to reproduce what the hook did. Deliberately `-m` rather than a console script (resolvable from `sys.executable` alone, no PATH dependency, no shim to keep in sync). Exit codes are an interface: `0` success, `1` indexing reported failure, `2` unexpected exception — always with a JSON line on stdout, because a detached caller can see nothing else. `use_ai_summaries` defaults **False** here (the MCP tool defaults True, which bills an Anthropic/Gemini key per index — a background index the user did not ask for must not spend money).

**Client side (`client/firekeep_client/symdexindex.py`).** Shape lifted wholesale from `autoupdate`: background spawn via `background.popen_kwargs()` (a cold index is 10-30s against a 15s SessionStart hook timeout — inline would trade a missing index for a hung session start), ATOMIC `O_EXCL` claim per `(folder, stamp)` (two windows opening one repo must not both write the same `local-<name>.json`; the loser's partial write is what the next session loads), and never raises. Unlike auto-update there is **no "applies next session" caveat** — the index is plain data read at tool-call time, so a mid-session index becomes visible as soon as it lands. `index_root()` honours symdex's own `CODE_INDEX_PATH` override and `index_file()` mirrors `IndexStore._index_path` for `owner="local"` (slug `local-<basename>`) — disagreeing would report "not indexed" forever against a populated index. Eligibility is `is_indexable()`: a directory containing `.git` (`.exists()`, not `.is_dir()` — a linked worktree/submodule has `.git` as a FILE), which is the guard against indexing `$HOME` just because a session started there. **Import boundary:** this module must NOT import `firekeep_symdex` — the hook cores are stdlib-only and symdex carries tree-sitter, which would otherwise load in every PreToolUse gate on every Edit; the subprocess IS the seam, which is also why the freshness check parses `indexed_at` off disk rather than via `IndexStore`.

**Cadence is owned by one function: `should_index(folder, idx) -> str | None`.** Return `None` to skip; return a **stamp** to index, where the stamp doubles as the once-only claim key — so its granularity IS the cadence. It runs inside the hook ahead of the spawn, so it must be stat()-cheap; anything costlier belongs in the child. The shipped policy: **build unconditionally when the index is absent** (the only case where the user is strictly worse off than before this feature — every symdex tool answers "Repository not found"), otherwise stamp `date.gitref` so a refresh fires **on a new commit or once a day, whichever comes first**. `_git_tip_stamp` derives the git half from two small reads and no subprocess (`.git/HEAD` → raw sha when detached, else the loose branch-tip file's mtime), returning `None` — degrading to the daily floor — for a linked worktree/submodule (`.git` is a file), a `packed-refs` layout, or a branch with no commits. Deliberately NOT every session: starts are frequent and bursty (reopened window, crashed session, three terminals on one repo) and an unconditional reindex on each is the eager failure this avoids. **Known limitations:** symdex keys indexes by folder BASENAME, so two checkouts of one repo in different parents share a single index slot; and because this only runs at SessionStart, an index still goes stale *during* a long editing session regardless of policy — that is `watch_folder`'s job — which **could not see added files** until 2026-08-06. `tools/watch_folder.py::_get_indexed_mtimes` built its mtime map by iterating symbols ALREADY in the index, so a newly created file — which by definition contributes no symbols to an index built before it existed — could never enter the map, making the loop's own `if rel not in last_mtimes` addition test unreachable by construction (modifies and deletes of indexed files were caught). Since `session_start` already covers "changed since last session", noticing work done DURING a session is the only thing this tool adds, and creating files is most of that work. **Fixed** by snapshotting the FILESYSTEM instead of the index (`_scan_source_mtimes`). Deliberately NOT via `discover_local_files`, which is the obvious reuse and the wrong one: it opens every candidate to sniff for binary content and stat it for size, measured at **~4.0s on the Firekeep root against a 5s poll** — a watcher spending 80% of its life walking the disk. The walk was never the cost (a full `rglob` of 24,936 entries is 142ms; a pruned walk is 38ms) — the per-file opens were. `_scan_source_mtimes` applies only the PATH-based half of the same filter chain (directory pruning via `_PRUNE_DIRS`, `should_skip_file`, `.gitignore`, `is_secret_file`, the extension whitelist) and takes mtime from the `scandir` entry: **321ms on the Firekeep root, 74ms on symdex**. It is a deliberate SUPERSET of what gets indexed — a new file that passes the path filters but is rejected by indexing (binary, oversized) costs one reindex that then declines to index it, and cannot retrigger, since the snapshot records its mtime either way; a missed addition is silent forever. No `max_files` cap is applied, unlike indexing: the cap bounds index SIZE, not which changes matter. Post-reindex the loop advances to the snapshot it just COMPARED rather than re-scanning — a file edited while the reindex ran would otherwise have its new mtime recorded as already-seen and the edit lost permanently. Guards: `symdex/tests/test_watch_folder_sees_new_files.py` (21 tests, including a discriminator that runs the old index-derived logic and asserts it misses the addition).

**Fixed in passing (symdex 0.2.14):** `tools/index_folder.py` hardcoded `500` as both the truncation-note threshold and its message while `discover_local_files` actually caps at `DEFAULT_MAX_FILES` (1500, `FIREKEEP_SYMDEX_MAX_FILES`), so every repo over 500 files was told `"indexed first 500"` on a **complete** index — Firekeep's own 611-file index reported it. Both now read the real cap, matching `index_repo.py`'s already-correct version. This matters more than a cosmetic string because that JSON line is the only diagnostic a detached background index leaves behind. Guarded by `test_no_false_truncation_note_below_the_cap`.

**Deploy dependency:** the client's spawn target only exists in symdex **≥ 0.2.14**. Against an older installed wheel the detached child dies with `No module named firekeep_symdex.reindex` and — being detached with output to DEVNULL — fails invisibly. Bump the bundled symdex wheel (and its bootstrap checksum) alongside any client release carrying this.

**Background workers on Windows: a hidden console, never no console (`client/firekeep_client/background.py`, 2026-08-25).** All four fire-and-forget workers the `session_start` core launches — this auto-index, the docdex and maildex syncs, and the auto-update — take their `Popen` kwargs from one helper, `background.popen_kwargs()`, and the Windows half of it is `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`, **not** `DETACHED_PROCESS`. They used `DETACHED_PROCESS` ("no console") until a Windows Terminal window started opening on every session start for as long as the index or sync ran. The mechanism: `sys.executable` inside a venv (and the `firekeep.exe` console script) is a *launcher* that re-spawns the real interpreter as a child, and process-creation flags are not inherited — the launcher ran console-less, so its child, a console application whose parent has no console, was handed a brand-new console by Win32, which Windows 11 delegates to Windows Terminal. It was reproduced in isolation with `python -c "time.sleep(4)"` under each flag set (DETACHED pops the window; CREATE_NO_WINDOW does not) — `git`, the first suspect, was innocent: it inherited the console the interpreter had already been given. A hidden console is inherited by every descendant (base python, git, the updater's `powershell`), and it is the worker's own, so the hook exiting still closes nothing it holds. Guards: `client/tests/test_background.py` asserts the contract for BOTH platforms on every CI runner (the flags are literals, so Linux can check the Windows half) and that each of the four `maybe_spawn`s routes through the helper rather than re-spelling the flag; the four modules' own spawn tests assert `CREATE_NO_WINDOW` present and `DETACHED_PROCESS` absent.

**Guards:** `client/tests/test_symdexindex.py` (31 tests: opt-out precedence, `CODE_INDEX_PATH` agreement, IndexStore slug parity, git-tree eligibility incl. worktree-as-file, claim-path sanitisation of a hostile stamp, once-per-`(folder, stamp)`, claim release on failed launch, never-raises, honest nudge wording when the spawn fails, and the policy's build-if-absent / new-commit / daily-floor / degraded-git-layout branches), `symdex/tests/test_reindex.py` (8 tests: `-m` resolvability, exit-code contract, JSON-on-failure, AI-summaries-off default, no-false-truncation-note).

## Proactive Recall (client kit — `firekeep_client.promptrecall`)
The prompt hook consults the Keep on every user prompt and injects up to 3 genuinely relevant, not-yet-seen memories as a `[firekeep recall]` system message — usually nothing. Floors on `metadata.raw_score` (never the normalized score, whose top entry is 1.0 by construction), requests `format: "raw"` (synthesized recall's LLM pass cannot fit the 2.5s hook budget), dedupes per session, fails open, and marks itself `trigger: "prompt-hook"` so the compliance measurement can slice pushed from deliberate recall. Coverage: Claude Code + Kiro (the runtimes that deliver prompt text); details in [`memory-and-recall.md`](memory-and-recall.md).

Since 1.8.0 the pushed recall carries the agent's current Keep session (`X-Session-Id`:
the fresh stash, else Studio's report file), so it appears in that session's replay
timeline instead of session `unknown`. The recall is attributed to the agent's current Keep
session (the fresh stash, else Studio's report file); with no current session it carries no
session header. As with the existing cortex shim, terminals sharing one agent id share the
stash, so a pushed recall can be filed under the other terminal's session.

## Maildex bridge (client kit — `firekeep maildex`, `firekeep_client.maildexsync`)
`firekeep maildex add/list/sync/remove` lazy-imports the wheel (bridge works whether or not the dex is registered; registration gates the background trigger and the doctor row). `maildexsync.py` is the docdexsync twin — same interval-bucket claim, same detached spawn (`-m firekeep_maildex.sync --all --quiet`), gated on registration + ≥1 account + staleness; `FIREKEEP_NO_AUTO_SYNC` suspends both document and mail background syncs with one switch. Doctor shows accounts · last sync · failures from local files only. Full behavior + invariants: [`docs/guides/dexes.md`](dexes.md).

## Hands (client kit — `firekeep hands`, `firekeep_client.cli.cmd_hands`)

The desktop operator, and the registry's first `role: "capability"` entry. Everything about what it does to the machine, the six protected classes, the approval broker and the honest limits is [`hands.md`](hands.md); what belongs here is the kit's own half.

**`enable`/`disable` are the kit's; everything else is a translator.** `cmd_hands` handles the two actions that touch the venv and the registry, and passes `status|allow|chord|config|evidence` straight through to `firekeep_hands.cli.main` with the words that followed them — imported lazily, so a kit without the wheel keeps every other command working and says `run \`firekeep hands enable\`` instead of raising. Deliberately absent from every one of those actions: any way to approve or deny a pending permit. A CLI a script could drive is exactly the hole the broker's input listener exists to close.

| Command | What it does |
|---|---|
| `firekeep hands enable [--from <checkout-or-wheel>]` | pip-install the wheel (from PyPI, or from `--from` when given) into the kit venv, prove `firekeep_hands` imports, register `hands`, install the broker autostart (`--no-autostart` skips the last) |
| `firekeep hands disable [--purge]` | unregister, remove the autostart; `--purge` also deletes `~/.firekeep/hands` (config, allowlist, Chrome profile, every evidence ledger) |
| `firekeep hands status` | platform, backend + OS permissions, broker/chord/phone, pending permits (from `pending.json`, only while the broker answers), policy counts, last task |
| `firekeep hands allow app\|domain\|list\|forget` | the app and domain allowlists that suppress the `boundary` class |
| `firekeep hands chord [set\|set-deny] <chord>` | print or change the approve/deny chords (defaults `ctrl+alt+y` / `ctrl+alt+n`); needs a broker restart |
| `firekeep hands config [set <key> <value>]` | print or edit `config.json`, type-checked against the dataclass field — and by the same rules on every load, so a hand-edited value that is not the right type is dropped with a log line and the default stands rather than raising deep inside the broker or the step guard |
| `firekeep hands evidence [<task_id>]` | list tasks, or print one task's hash-chained steps |

**Not bundled; installed on demand from PyPI.** Unlike the three dex wheels, `firekeep-hands` does not arrive with a release: the pyobjc set alone is tens of megabytes, and a capability with real OS permissions is opt-in on principle. `firekeep-hands` 0.1.0 has been on PyPI since 2026-10-06, published through the `pypi-hands` trusted publisher, and since client 1.7.2 `HANDS_PYPI_PUBLISHED` is `True`. A bare `firekeep hands enable` installs `firekeep-hands>=0.1,<0.2` from PyPI. `--from` still installs from a checkout, a wheel path, or a sha256-pinned wheel URL on the dist host. A kit older than 1.7.2 keeps the squat guard and needs `--from`.

**Doctor gains one `hands` row**, appended by `_check_dexes` only when `hands` is in the registry, alongside the existing per-dex rows: `fail` when the wheel is missing, `warn` when the broker is not answering `/health`, `warn` when the broker is up but nothing can approve (chord listener `unavailable` and phone not `active` — a machine in that state refuses every protected step, correctly and silently), `ok` otherwise, showing the chord and the phone state. `read_broker_health()` is stdlib-only and reads `~/.firekeep/hands/broker.json` for the loopback port and bearer token the running broker wrote; no file or a refused connection both mean "not running", so doctor never hangs on it.

**Import boundary:** the kit spine never imports `firekeep_hands` at module level. `cmd_hands`, `_run_hands_broker` and the wheel delegation all import inside the function, and the doctor row reaches the broker over loopback HTTP rather than through the wheel — the same rule that keeps tree-sitter out of every PreToolUse gate (`client/tests/test_import_boundary.py`).

## Stand-in keys on this machine (client kit — `firekeep out`, `firekeep_client.out`)
`firekeep out status|serve|stop`. A small HTTP helper on `127.0.0.1:8799` that agents send requests to when they use a stand-in key (`docs/guides/memory-and-recall.md`, "Stand-in keys"). A request to `http://127.0.0.1:8799/api.example.com/v1/things` carrying a stand-in where the key would go is passed to `/out/api.example.com/v1/things` on the Keep, which swaps in the real key. The real key never reaches this machine.

**Nobody has to start it.** The gateway starts it the first time `vault_retrieve` returns a stand-in, and again when a gateway starts on a machine that has used one before (the `out-used` file beside the config). It outlives the agent, so scripts the agent leaves running keep working. For a job that must survive a reboot with no agent open, run `firekeep out serve` from your own scheduler. `firekeep uninstall` stops it.

**What it refuses:** a request with no stand-in in it, so this device's key cannot be used for anything else; a request from a web page (any `Origin` header, a `Sec-Fetch-Site` other than `none`, or a `Host` that is not its own address); any path to the Keep other than `/out/`; and everything in personal mode.

**Why the gateway checks who is listening.** Any user of the machine can open a port first. Before an agent is given the address, the listener must prove with an HMAC over its port and a fresh random value that it holds this device's key.

**Updates.** A gateway from a newer version replaces an older helper. One from an older version, in an agent that was open before the update, leaves the newer helper alone.

**Port taken?** Set `[out] port = <number>` in `~/.firekeep/config`.

**Only the gateway fills in the address.** The server's text carries the marker `{{FIREKEEP_OUT}}`, and `gateway.py` replaces it for `vault_retrieve` alone. A runtime wired straight to `cortex-mcp` without the gateway sees the marker and cannot use a stand-in yet.

## Keep Backup (client kit — `firekeep_client.backups`)
`firekeep backup status|list|link|pull|restore` — the workstation half of the Keep's backup story (server half + disaster runbook: [`docs/guides/backup-and-restore.md`](backup-and-restore.md)). `status`/`list` read the member-visible `GET /ops/backups`; `link` stores a deployment ADMIN key (`[backup] admin_key`, 0600) after verifying it against the live admin download gate — a key discovered broken at disaster-time is the failure mode; `pull` streams the newest backup via `transport.get_file` (same TLS/error contract as every other kit request), verifies EVERY sha256 against the manifest, keeps 3 local pulls; `restore` prints the guided host-side steps, never remote-executes. Download is admin-only permanently — archives hold every member's private corpus plus `.env`/`VAULT_KEY`, and the enrolled-member ceiling means any new scope reaches every member, so no `backup:*` scope may enter `SCOPES` (guarded by `test_no_backup_scope_exists`). Doctor gains a `backup` row (warn > 36 h, fail on never) that also discloses when the machine stores an admin key.

## Night Shift and the fleet job catalog (client kit — `firekeep_client.nightshift`, `nightshiftdrain`)

**Night Shift is the Fleet-as-GPU drain, and since the fleet job catalog (2026-09-02) it drains a CATALOG, not one queue** (spec `docs/superpowers/specs/2026-09-02-fleet-as-gpu-mvp-design.md`). Three relay task titles, listed FIFO in this order under one `--max` budget: `distill_session` (enqueued by the `stop` hook — unchanged), `reauthor_stale_skill` and `propose_contested_verdict` (enqueued nightly by cortex's `fleet_enqueue_pass` for every stale active skill and every contested pair; see `docs/guides/knowledge-autopilot.md` §8). Every job runs against the same LOCAL model and writes only through review surfaces: a re-author produces a **new draft skill** carrying `origin_job="reauthor_stale_skill"` and `reauthor_of=<the stale skill's id>` (the original is untouched — a human activates the draft and deprecates the old one in the Skills tab); a verdict job writes a **proposal** (`POST /memory/contested/propose`: supersede-and-keep-X or coexist, with a rationale) onto the pair, which stays contested until a human calls `/memory/contested/resolve`. When the model judges a stale skill `still_valid` or `retire`, nothing is written — the verdict rides the relay task's result and the run summary (`noop`), and the stale flag stays in the inbox; writing that verdict onto the skill's inbox row is a named follow-up. New jobs lease `fleet.<task_id>`; distill keeps `distill.<task_id>`. An unconfirmed `skill_create` (an older cortex rejecting `origin_job`, a cross-workspace `reauthor_of` → 404, any in-band error) **fails the task loudly** — never a silent completion; a cortex 404/409 on a proposal fails that task, not the shift. The summary gains `reauthored`, `proposed`, `noop`, `draft_skills`, and `cmd_night_shift` records `night_shift_last` (`{at, counts, error, reported}`, 7-day TTL) in scratch for the next session start to read back.

The Fleet-as-GPU drain for the `distill_session` Relay tasks the `stop` hook has enqueued since SP1b. `firekeep night-shift [--max N] [--dry-run]` runs where the free compute lives — the developer's machine, against a LOCAL model served by **LM Studio (`:1234`) or Ollama (`:11434`)**. Both speak the OpenAI-compatible API, so choosing between them is DETECTION: with `FIREKEEP_NIGHTSHIFT_LLM_BASE` unset they are probed in that order and the first to answer wins, while an EXPLICIT base is probed alone so a typo fails loudly instead of silently landing on a different engine. The request path then differs in exactly one place, and it is load-bearing: **Ollama's `/v1` honours no thinking control** — not `/no_think`, not a top-level `think`, not `chat_template_kwargs` — so a reasoning model (the shipped default is a qwen3) asked for JSON there thinks until it exhausts the token budget and returns empty content (measured: >4min, then nothing — the same silent whitespace-burn the cortex dream path hit). Night Shift therefore routes Ollama through its NATIVE `/api/chat` with `think:false` + `format:"json"` (Ollama detected by a `version` string in the body of its own `/api/version` — never by the status, because LM Studio answers endpoints it lacks with HTTP 200 and an `error` body, which until 2026-12-22 misrouted LM Studio shifts to `/api/chat`; a non-thinking model that rejects the `think` field is retried without it rather than deferring the shift), turning the same distillation into ~30s of clean JSON. LM Studio keeps the `/v1` path, where its own reasoning handling applies. `_content_of` reads either response shape so the switch is invisible downstream. Config: `FIREKEEP_NIGHTSHIFT_LLM_MODEL` default `qwen/qwen3.6-35b-a3b` (an LM Studio identifier — Ollama users must set this), identity `FIREKEEP_NIGHTSHIFT_AGENT_ID` default `night-shift`, `FIREKEEP_NIGHTSHIFT_ALLOW_REMOTE` to override the cloud-model refusal. Two pre-flight aborts happen BEFORE anything is leased: a `<name>:cloud` model is refused (Ollama routes those to a third party, silently inverting the local-only premise the feature rests on — the `SSL_CERT_FILE`/`FIREKEEP_KEEP_SSL_CERT_FILE` opt-out shape), and the configured model is checked against the backend's own `/models` list, since finding the BACKEND is not the same as having the MODEL and a mismatch otherwise failed deep in the run with a bare 404. That check is deliberately lenient — an empty or unreadable list means "cannot tell", never "absent", so a backend reporting an unexpected shape cannot veto a runnable shift. Per task: lease `distill.<task_id>` (fencing token), reconstruct evidence (Cortex replay summary + auto-evals, best-effort, plus the task's workspace snapshot), one STRICT-JSON local-LLM distillation (single retry, then the task is marked `failed` — visible, never retried forever), then write through the EXISTING review surfaces: `memory_learn` + optional `skill_create(status="draft")`, both attributed to the ORIGINAL session's agent/session (never the worker). The `stop` hook stamps `session_id=<sid>` (from the bridge tap's session stash) into the task description (0.1.23); older tasks without a stamp are completed as `legacy` with an honest note. Counting is honest: distilled/legacy/duplicates increment only after the relay CONFIRMS the update in-band (relay tools return `{"error": ...}` with HTTP 200 — never raise); a confirmed-stored memory whose completion update fails counts as `failed`, loudly. A TRANSIENT LLM failure defers the task (stays pending) and stops the shift; only malformed model output (one retry) marks a task `failed`. One session can enqueue N per-turn tasks (Stop fires every turn) — the stop hook dedupes via a scratch marker per session AND the worker closes same-session duplicates within a run. **That marker was keyed ONLY on the stash `session_id`**, which exists only once the agent has called `ctx_start_session`; a session that never did got `marker=""` and the guard short-circuited into re-enqueuing every turn. Measured 2026-08-02 on the live queue: **193 of 200 pending tasks were per-turn duplicates** from unstamped sessions, while all 7 stamped sessions held exactly one each. Dedup now falls back to the runtime `session_id` in the hook payload (no Bridge session, no network call), then to a parenthesised `(none)` sentinel that cannot collide with a real id. The `description` stamp stays stash-only on purpose — Night Shift keys evidence by the BRIDGE session, so stamping a runtime id would forge a task that looks distillable and is not. Only the authoritative stash key gets a permanent marker: `state.reap_stale` sweeps scratch by each marker's declared expiry and **never by file age**, so a permanent marker per runtime session would leave one file per session forever. Personal/bypass mode is a hard no-op checked before any call; no reachable backend aborts before any task is touched; dry-run touches nothing but the task listing. Stdlib-only (`hooks._mcp` + `transport`) — the import boundary holds. POST /skills persists `X-Agent-Id`/`X-Session-Id` provenance (previously resolved-then-discarded in the MCP proxy and hardcoded null in the route).

**The drain is scheduled by session start, opportunistically** (`firekeep_client.nightshiftdrain`, the fifth entry in the `session_start` nudge chain after auto-update, symdex, docdex and maildex — same DETACHED `background.popen_kwargs()` spawn, same ATOMIC O_EXCL claim, same never-raises rule). One precondition its siblings do not need: a **local model must be listening** — a ≤250 ms TCP connect to `FIREKEEP_NIGHTSHIFT_LLM_BASE`'s host:port if set, else `127.0.0.1:1234` (LM Studio) then `:11434` (Ollama). Nothing answers → no spawn, no line: a machine without a local model never hears about the fleet. Otherwise one `firekeep night-shift --max 5` per interval bucket (`floor(now / interval)`; `FIREKEEP_NIGHTSHIFT_DRAIN_INTERVAL_HOURS` or `[nightshift] auto_drain_hours`, default `6`) across every window that opens, announced as `[firekeep] night shift draining the fleet queue in background (local model; disable with \`FIREKEEP_NO_AUTO_NIGHTSHIFT=1\`)`. Off-switches: `FIREKEEP_NO_AUTO_NIGHTSHIFT` (env, any value not in `"", 0, false, no, off`) or `[nightshift] auto_drain = false` (explicit false only). When the last shift left drafts or proposals behind, session start says so once — `[firekeep] night shift: N draft skill(s) and M verdict proposal(s) await review — dashboard → Skills / Autopilot` — then marks the record reported. Personal mode needs no new check: the dispatcher short-circuits `session_start` while bypassed and `nightshift.run()` refuses on its own. Guards: `client/tests/test_nightshift.py`, `client/tests/test_nightshiftdrain.py`, `client/tests/hooks/test_session_start.py::TestNightShiftDrainNudge`.

## Personal / Bypass Mode (client kit)
An in-session escape hatch: make Firekeep go **dormant** for personal work — nothing logged, recalled, or sent to the server. A single gate, `resolver.is_bypassed()`, is consulted everywhere; it returns true when a **transient marker file** (`~/.firekeep/personal`, deliberately NOT the config — toggling it never rewrites config) is present-and-fresh, OR the `FIREKEEP_BYPASS` env var is truthy. Fails toward NOT-bypassed on any error, so a bug here can never silently stop team logging.

**Two tiers, split by process lifecycle:**
- **`/personal` (live, mid-session)** — a rendered Claude slash command (`~/.claude/commands/personal.md`, firekeep-owned + marker-guarded so `unrender` removes only our copy) that runs `firekeep personal toggle`. The **hooks** re-read the marker every event, so the toggle takes effect at once: `session_start`/`prompt` no-op and instead emit a loud "⚠ PERSONAL MODE" systemMessage; `pre_tool`/`post_tool` allow (exit 0) with no agent-gateway call; the **decision** server checks per-call and returns a "suppressed — personal mode" notice (no Cortex synth, no socket); the **sidecar** (`firekeep-sidecar`, the presence owner for hookless runtimes) gates its register/heartbeat/snapshot/deregister on the same live gate, so no presence or workspace data reaches Relay/Bridge while bypassed. `stop` and `session_end` are the two hooks NOT short-circuited — both self-handle bypass. **`session_end` clears the marker** (**auto-clears personal mode at session end** — can't leak into the next session); `stop` only skips its own Relay/Bridge comms, because Stop fires at EVERY assistant turn end and clearing there ended personal mode after turn 1 (`/personal` protected exactly one turn). kiro has no session-end event, so there the marker persists to the TTL backstop instead — announced loudly by session_start's banner and `firekeep doctor`'s personal-mode row. A `FIREKEEP_PERSONAL_TTL_HOURS` (default 12) backstop reaps a marker a crashed session never cleared (also bounds an active single-session personal mode to that horizon; `FIREKEEP_BYPASS` is the un-TTL'd hard tier for longer).
- **`FIREKEEP_BYPASS=1` (hard, whole-session)** — set before launch. The running **shim** can't un-list tools mid-stream, so it honors this only at startup: `shim.run()` serves an inert **zero-tool** MCP server (no config resolved, nothing proxied to the HTTP service). Use when the whole session is personal from the start.

**CLI:** `firekeep personal [on|off|status|toggle]` (default `toggle`) — flips the marker; usable in any runtime via `! firekeep personal`. **`/personal` as plain chat text works in ANY runtime** (client 0.1.16): kiro has no slash-command surface, so typing `/personal` there used to do nothing — now the hook DISPATCHER (`hooks/__main__.py::_personal_text_command`) intercepts a prompt whose text is exactly `/personal [on|off|status|toggle]` and performs the toggle itself, returning the state as a systemMessage. The intercept deliberately sits BEFORE the dispatcher's bypass gate — while personal mode is ON the prompt core is short-circuited, so an in-core intercept could never toggle OFF. Both kiro's `userPromptSubmit` and Claude's `UserPromptSubmit` deliver the message as `payload["prompt"]` (kiro shape validated empirically on kiro-cli 2.12.1; opencode's bridge maps `session.idle` to the prompt core without a prompt text, so `/personal` there still goes through `! firekeep personal` or the CLI). `firekeep doctor` shows a `personal-mode` row that WARNs when bypass is active, so it's never silently left on.

**Config (client, all optional):** `FIREKEEP_BYPASS` (truthy → hard startup bypass), `FIREKEEP_PERSONAL_TTL_HOURS` (default 12; marker staleness backstop). Concurrency caveat: the marker is machine-global, so concurrent sessions share personal mode — fine for focused personal work, coarse if several run at once.

## Identity (`firekeep whoami`)

**`firekeep whoami [--json]`** (client 1.8.0) — prints `agent_id`, `kit_version`, `personal_mode`, `server_configured` — never the API key. `personal_mode` is true when personal mode is on or `FIREKEEP_BYPASS` is set (the same gate the shims and doctor use). An unconfigured agent id (missing, or the installer's `CHANGEME` placeholder) is reported as `null`. Exits 0 when `agent_id` is known, 1 otherwise. With `--json` the output is a single line of JSON suitable for script use; without it, the output is plain text.

## Project attribution (client kit — `firekeep_client.projectname`)

A memory saved without a project is invisible to project-scoped recall, and agents often leave the argument out. On the live Keep, 77% of the active memories from December 2026 had none. The gateway now fills in `project` on `ctx_start_session` and `memory_learn` when the agent did not pass one, using in order:

1. the project of the session being written to, if it was started through this gateway;
2. the folder name of the git repository the gateway was started in, lowercased. A linked worktree counts as the repository it belongs to.

A name the agent passes always wins. Nothing is filled in outside a git repository, when the repository is the home folder itself, when sessions in the same gateway disagree and the call names none, or under a named toolset (`FIREKEEP_TOOLSET`). The folder is found by reading files; git is never run. If the folder name differs from the name your team uses, map it on the server with `PROJECT_ALIASES` ([`cortex-configuration.md`](cortex-configuration.md)).

## Session Resumption
Automatic discovery and resumption of paused or crashed sessions on conversation start. No new tools or endpoints — purely hook-layer.

**How it works:**
1. During a session, the `prompt` hook core snapshots workspace state (git branch, recent commits, diff stats) to the platform cache dir every 5th prompt
2. On clean exit, the `stop` hook core captures a final snapshot
3. On next conversation start, the `session_start` hook core (via `GET /briefing`) surfaces Bridge paused sessions and Relay-presence crash detection
4. If resumable sessions found, the briefing nudges the agent to call `ctx_resume_session` which returns the full shadow context including the workspace snapshot

**Crash detection:** An "active" session with no Relay presence entry means the previous instance crashed. The briefing treats it as resumable.

**Session ownership (Bridge, `app/session.py`).** `resume_session` performed NO ownership check: it read the status, refused only `completed`/`abandoned`, then unconditionally rewrote the session's `agent_id` and pointed the CALLER's active key at it. Proven between two probe identities on the live deployment — a session owned by AND ACTIVE for one agent was taken over by another with no error, and `ctx_list_sessions()` with no filter returns every agent's session id, so the ids are trivially discoverable. Three compounding effects: the victim's `nb:active:<agent>` pointer was never cleared (both agents' `ctx_get_shadow` resolved to the same session), an ACTIVE session was stolen even though the tool documents itself as resuming a PAUSED one, and the memory distilled at completion was attributed to the thief. Fixed: `resume_session` refuses a session owned by another agent unless the caller passes the new `takeover: bool = False`, refuses an ACTIVE session outright even with `takeover` (resume picks up work that STOPPED; it never evicts a live agent), and `RESUME_SESSION_LUA` clears the previous owner's active pointer atomically with the swap, so a deliberate hand-off TRANSFERS the session rather than sharing it. The ownership check was not a new idea — `complete_session` already had one.

**`ctx_update` refuses a finished session.** `SessionManager.update` resolved the target from the agent's active pointer and dispatched on category with no status check, so after the takeover above the original owner — whose pointer still dangled — wrote a progress entry into a COMPLETED session and got `{"status": "ok", "component_count": 3}` back. The entry really landed and `ctx_get_shadow` kept serving it as live working context, but distillation had already run at completion and never runs again, so the distilled memory contained none of it: **a success response for a write that can never reach long-term memory.** It now raises `Cannot update {status} session` before any write (mirroring `resume_session`'s own `Cannot resume completed session`), and `complete_session`/`abandon_session` clear the active pointer of EVERY agent naming that session (owner AND caller) rather than only `meta["agent_id"]` — the dangling pointer was the precondition for the lost write. Guards: `bridge/tests/test_session_ownership.py`.

**Age thresholds:** Strong nudge for sessions < 72h old ("You have unfinished work"), neutral mention for older sessions.

**One conversation is one session (2026-12-20).** 35 of 40 Keep sessions on one workstation over 2026-12-18..19 were a single chat turn each — goals like "i bought it" and "looks like it sold already", 20–40 seconds long, every one completed and distilled into memory. Every instruction channel said to complete the session "when the work is done" / "when done", and to a model answering a question the work *is* done at the end of every reply; nothing said the next message belongs to the same session. The cost is more than clutter: evals grade per session, so a 50-session window of one-turn sessions has no commands and no failures in it, and `eval_summary` read `failure_rate 0.0 (min=0.0, max=0.0)`, `command_count 0.0` — a blank signal that looks like a clean one. The rule is now stated on every channel a model can receive it from: the rendered instruction file (`MEMORY_INSTRUCTIONS`, both variants), the handshake (`MCP_SERVER_INSTRUCTIONS` → `GATEWAY_INSTRUCTIONS`, and `CHAT_INSTRUCTIONS`), the Stop reminder (`hooks/stop.py`'s `_MSG`, which fires every turn and used to open with an unqualified "If work is DONE"), bridge's own `ctx_start_session` / `ctx_complete_session` tool descriptions, and the four services' server-side `_INSTRUCTIONS` copies. **This is wording, not enforcement** — nothing on the server refuses a second session in the same conversation, because the server cannot tell a follow-up from a new task. Whether it worked is measurable: the share of sessions under a minute with a single `session.updated` event should fall after the client carrying the new text is installed (the instruction hashes change, so Living Instructions attributes sessions to the new text). The handshake grew one line for it (`test_it_stays_short`, 20 → 21). Guard: `client/tests/test_memory_instructions.py::TestOneConversationIsOneSession`.
