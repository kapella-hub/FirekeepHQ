# Firekeep releases on GitHub

GitHub is the public distribution path. Client releases
are cut via `.github/workflows/release.yml`; server images and the source-free
deployment bundle are cut via `.github/workflows/server-release.yml`. Release
manifests and client/bundle artifacts are served from **GitHub Pages**. There is
no separate enterprise or corporate edition/channel.

## How a release is cut

1. Bump the version in **four** release surfaces:
   - `client/pyproject.toml` → `version = "X.Y.Z"`
   - `client/firekeep_client/__init__.py` → `__version__ = "X.Y.Z"`
   - `client/tests/test_package.py` → `assert firekeep_client.__version__ == "X.Y.Z"`
   - `server.json` → both the top-level and `firekeep-client` package versions
   The `client-release` workflow guards the first two against the tag (a mismatch fails
   the workflow); `test_package.py` enforces the third, so a mismatch there fails the
   test run rather than the release.
   `client/tests/test_e2e_bootstrap.py` used to be a fourth marker and no longer is — it
   now DERIVES the version from `pyproject.toml`, so listing it here was an instruction to
   edit a line that does not exist.
2. Tag and push:
   ```bash
   git tag client-vX.Y.Z
   git push origin client-vX.Y.Z
   ```
3. The `client-release` workflow builds the client + dex wheels, mirrors the pinned
   `uv` binaries, runs `make_release.py` (SHA256SUMS + latest.json), and publishes to the
   `gh-pages` branch — **accumulatively**, so old `<version>/` dirs survive for
   `firekeep update --to`. It then publishes all three wheels to PyPI and, only
   after PyPI exposes the client package and ownership marker, publishes and
   verifies the immutable version in the official MCP Registry. That job runs
   whenever the dist publication succeeded, so a failed hands or dex PyPI leg does not
   skip it; it still refuses to publish until the client version is on PyPI.
4. **Append the new version to `failure-stats/allowed-versions.txt` on the site
   host** (firekeep-site repo's deploy flow, not this repo's CI — see
   `docs/superpowers/specs/2026-08-22-field-failure-reporting-design.md`,
   "Collector"). `failure-report.php`'s `client` field is checked against this
   allowlist; a release whose version is missing there has every one of its field
   failure reports rejected (only the fixed `unknown-bootstrap` sentinel still
   gets through, for the two pre-manifest bootstrap stages). One version per line,
   appended — never rewritten — so old still-supported releases stay accepted.

## One-time setup — DONE (2026-07-29)

Recorded because none of it is discoverable from the code, and the previous
instruction here ("enable Pages once the first release creates `gh-pages`") had the
dependency backwards: Pages cannot be enabled for a branch that does not exist, so
the branch has to be seeded first. It is:

| | State |
|---|---|
| `kapella-hub/firekeep-dist` | created, **public**, artifacts only |
| `gh-pages` branch | seeded with `.nojekyll` + a landing page |
| GitHub Pages | enabled, serving `gh-pages` `/`, HTTPS enforced |
| Deploy key on `firekeep-dist` | installed, **write-enabled** |
| `FIREKEEP_DIST_DEPLOY_KEY` secret here | set |

`.nojekyll` is load-bearing: without it Jekyll drops files and directories starting
with `_` or `.` and can rewrite others, which would silently corrupt a release.

## What teammates use

**Users are handed `https://firekeep.ai/latest/install`, never this URL.** The site
rewrites exactly two paths — `/latest/install.sh` and `/latest/install.ps1` — through its
download counter to the Pages base below, and the script they execute carries that base
baked in, so everything after the first byte is fetched from here anyway. `firekeep.ai` is
the published face; this is the artifact root. The install documentation for both is
[firekeep.ai/docs.html](https://firekeep.ai/docs.html), the single source.

`FIREKEEP_DIST_BASE` is the Pages root — **version-agnostic**, with `latest/` and `<version>/`
path segments exactly as the bootstrap expects (no bootstrap changes needed):

```
FIREKEEP_DIST_BASE = https://kapella-hub.github.io/firekeep-dist
```

Verifying a release by hand — hitting the origin directly instead of through the site
(macOS / Linux):
```bash
curl -fsSL https://kapella-hub.github.io/firekeep-dist/latest/install.sh | sh
```
Windows (PowerShell):
```powershell
irm https://kapella-hub.github.io/firekeep-dist/latest/install.ps1 | iex
```

Passing `FIREKEEP_DIST_BASE=` alongside these has been redundant since client 0.1.15:
`make_release.py --dist-base` bakes the base into the published bootstrap before its hash
is computed. Set it only to reach a *different* origin — a mirror, or the install lab.

The bootstrap fetches `latest/latest.json` → resolves the version → fetches
`<version>/SHA256SUMS`, then the checksum-verified `uv`, client and both dex wheels.

### Why artifacts live in a second, public repo

`kapella-hub/firekeep-dist` is **public** and holds nothing but a `gh-pages`
branch of release artifacts. The product source is public too; the split remains
because it keeps accumulated binary history away from the source tree and gives
the artifact channel its own narrowly scoped deploy key. The constraints are:

1. **Artifacts are an append-only distribution tree.** Old version directories
   must remain available for `firekeep update --to`, without bloating source history.
2. **Download access is not the licence boundary.** The property that matters for
   these public artifacts is integrity, and signed `SHA256SUMS` provides it.
3. **The bootstraps fetch unauthenticated** — no `Authorization` header in either
   script — so a token- or SSO-gated origin returns login HTML and `updater.py`
   fails with `malformed manifest`. Any private channel needs new client code on
   the security-critical path.

**Cross-repo publishing** uses an SSH deploy key scoped to `firekeep-dist` alone,
stored here as the `FIREKEEP_DIST_DEPLOY_KEY` secret. The built-in `GITHUB_TOKEN`
cannot do this: its write access stops at the repo running the workflow. The key
is write-enabled on exactly one repo and has no expiry; if it leaks, the blast
radius is overwriting artifacts that are public and checksum-verified anyway.

Rotating it: generate a new `ed25519` pair, replace the deploy key on
`firekeep-dist`, and overwrite the secret here. No client change is needed —
clients never see it.

## Server releases

Any change to a bundle-allowlist file (`install.sh`, `docker-compose.yml`,
`update.sh`, `deploy/lib.sh`, and the rest of `BUNDLE_FILES` in
`deploy/build_server_bundle.py`) needs a server release (a `vX.Y.Z` tag) to
publish the new bundle — otherwise `firekeep init` keeps serving the stale one.
The non-blocking `server-release-guard` CI job
(`scripts/check_server_release_pending.py`) emits a `::warning::` on any PR that
moves ahead of the latest tag without one.

Publish the client containing `firekeep init` first, then tag the server:

```bash
git tag vX.Y.Z
git push origin vX.Y.Z
```

`.github/workflows/server-release.yml` builds and pushes the Cortex, Bridge,
Sentinel, and Relay images, logs out of GHCR, and proves each image can be pulled
anonymously before it builds the source-free deployment bundle. Since v1.6.3 each
tag is one OCI index over `linux/amd64` and `linux/arm64` (buildx, arm64 under
QEMU — every locked dependency ships an aarch64 wheel, so nothing compiles under
emulation); the anonymous check pulls and runs each platform and asserts the
container's `platform.machine()`. A fresh tag missing a platform fails the job. The bundle and
strict `server.json` manifest are then published to both
`server/vX.Y.Z/` and (when the tag is newer) `server/latest/` in
`firekeep-dist`. A release is incomplete until both the anonymous image pulls
and the live Pages fetch pass.

The server workflow is tag-only: it cannot be manually dispatched from an
unrelated branch. Each repository's version tag is also write-once. A rerun
pulls the existing image, verifies its Git SHA and application version, and
continues the public-access check without rebuilding or replacing the artifact.
For the documented first server tag (`v0.1.0`) only, a GHCR `denied` response is
cross-checked against GitHub's package API; the workflow creates a package only
when that API confirms it does not exist. Every image carries the source-repository
label GitHub uses to link the new package back to this workflow repository.

GHCR creates a new package private by default. On the first server release, the
four pushes can succeed and the anonymous-pull steps will intentionally fail.
In the `kapella-hub` package settings, change each package visibility to
**Public** once, then rerun the failed workflow:

- `firekeep-cortex`
- `firekeep-bridge`
- `firekeep-sentinel`
- `firekeep-relay`

Do not distribute a registry token as a workaround. Public download access is
the customer install path — the licence (BUSL-1.1) is a legal boundary, never a
download gate, and there is no entitlement system to fall back on.
The bundle publishing job reuses the existing `FIREKEEP_DIST_DEPLOY_KEY`.

## Release notes

**Pre-tag gate (added after the 0.1.2 self-destruct bug) — NOW RUNS IN CI.** The e2e
bootstrap suite executes the real `install.sh` against the locally built wheel including
the wizard hand-off, which is how 0.1.2 shipped a bootstrap that wiped its own venv at
that step. It is a step in `release.yml`'s `test` job, which the `release` job needs, so
a tag cannot publish without it.

It used to be documented here as a MANUAL pre-tag step, and that instruction could not be
followed on the machine reading it: the suite skips wholesale on `os.name == "nt"`
(`test_e2e_bootstrap.py:23`), so on Windows all five tests skip even with `uv` installed —
and it skips itself again when `uv` is absent (`:102`). Attempting it before 0.1.24
produced "5 skipped", which is not a pass. CI runs it on ubuntu with `uv` installed first.

To run it by hand on macOS/Linux:
```bash
cd client && python -m pytest tests/test_e2e_bootstrap.py -m e2e -q
```

- **1.11.2** — Saved memories name their project.
  - When an agent saves a memory or starts a session without naming a project, the gateway
    fills it in: from the session, or else from the git repository's folder name. A name the
    agent gives always wins. Nothing is filled in outside a repository, when sessions
    disagree, or under a named toolset such as the ChatGPT tunnel.
  Needs `1.11.2` in the site's `allowed-versions.txt`.
- **server v1.9.1** — Find every memory from the dashboard.
  - **Memory search.** The dashboard searched only the `default` namespace, so memories
    filed under any other, `infrastructure` included, never showed up. It now searches all.
  - **`PROJECT_ALIASES`.** Lets two names for one project find the same memories, for
    example `{"firekeephq":"firekeep"}`. Off until set. Stored memories are not renamed, and
    skills are not covered.
  No schema migration; amd64 + arm64.
- **1.11.1** — Setting Pi up through Firekeep now works.
  - `firekeep install` wrote the Pi add-on's name in a form Pi reads as a local folder, so
    the add-on never loaded: no briefing and no edit checks, and no message saying so. It
    now writes `npm:firekeep-pi`, and the update repairs setups that have the old entry.
    Pi downloads the add-on the next time it starts, so that start needs npm.
  - A Pi folder moved with `PI_CODING_AGENT_DIR` is now found.
  Needs `1.11.1` in the site's `allowed-versions.txt`.
- **1.11.0** — Agents use web keys without seeing them, and a security fix for opened
  folders. **Update every machine.**
  - **Opened folders (security).** Hooks, background workers and the updater no longer take
    code or settings from the project folder an agent is opened in. Before this, files in a
    project someone else wrote could run inside Firekeep's hooks, or choose the package
    server a background update used. Hook commands now read `python -I -m …` and are
    re-rendered by the update. The new installer also protects the update to this version.
    `PYTHONPATH` no longer reaches the hooks. THREAT-MODEL §5.22.
  - **`firekeep out`.** The local address (`127.0.0.1:8799`) agents send web requests to
    with a stand-in key. The gateway starts it when it is first needed. Needs server
    v1.9.0; against an older server nothing changes.
  - **`firekeep backup pull`** asks for the vault password for the files that open the
    vault. A scheduled pull saves the memories, leaves those files out and says so.
  - **firekeep-hands 0.1.2** and **firekeep-pi 0.1.2** carry the same folder fix.
  Needs `1.11.0` in the site's `allowed-versions.txt`.
- **server v1.9.0** — Agents use web keys without ever seeing them.
  - **Stand-in keys.** Set a secret up for the web in the dashboard's Vault tab, and agents
    get a key that works only from their own device and only through the Keep, which swaps
    in the real one for the websites you allowed. Every use is recorded.
  - **Vault password.** Set it on the Keep's host: `deploy/firekeep-admin vault-password
    set`. Revealing, replacing, deleting or loosening a secret needs it, and so do the
    backup files that open the vault. Locking a secret does not.
  - **Existing installs stay as they were** until the owner presses **Stop agents reading
    them** in the Vault tab. Before that, set up the secrets agents still need. New
    installs start closed.
  - **Dashboard (security).** Text written by agents is escaped everywhere, including in
    Replay and Evals, and other sites can no longer frame the page.
  No schema migration; amd64 + arm64. THREAT-MODEL §5.21.
- **1.10.3** — Security update for the documents dex.
  - **docdex 0.2.2** requires `pypdf>=7.2,<8`. Earlier versions let a crafted PDF in a
    registered folder use excessive memory (GHSA-vxwm-8m4v-3m2w). Text extraction is
    unchanged.
  No other client change. Needs `1.10.3` in the site's `allowed-versions.txt`.
- **server v1.8.2** — Recall stalls caused by a healthcheck.
  - **Neo4j's healthcheck no longer starts a JVM.** `cypher-shell` ran every 10
    seconds, took 4.4-5.1s on a live 4-core host and overlapped about 40% of the
    time, taking CPU from the embedding model every recall waits on. Embeds that
    overlapped it peaked at 4.1s, against 1.8s otherwise. The check is now an HTTP
    request to port 7474. Updating **recreates the Neo4j container**; the image and
    the store are unchanged.
  No schema migration; amd64 + arm64.
- **1.10.2** — Night Shift on LM Studio, and configuration that was being lost.
  - **Night Shift with LM Studio.** LM Studio answers an endpoint it does not have
    with HTTP 200 and an error body, so it was taken for Ollama and every job
    failed with "no assistant content". Detection now reads the version from the
    body, and a server's own error text is reported.
  - **Codex config.** The ChatGPT app writes its own `mcp_servers` tables inside
    Firekeep's block in `~/.codex/config.toml`, and each re-render deleted them.
    They are kept now, as are per-tool approvals.
  - **Hands** can be enabled on a bootstrap install (its venv has no pip), survives
    `firekeep update`, and reports a failed app switch or launch as a failure. The
    last part ships in **firekeep-hands 0.1.1**.
  Needs `1.10.2` in the site's `allowed-versions.txt`.
- **server v1.8.1** — Fixes from a review of a live Keep.
  - **Leases for long or unusual paths.** A lease `resource_id` longer than 200
    characters, or holding a character outside the key charset (`@`, `(`, a
    non-ASCII letter), was refused, and the pre-edit hook fails open, so those
    edits ran with no lease check. Such an id is now mapped to a readable tail
    plus a SHA-256 suffix. Ids that already fit are unchanged, so existing
    leases keep their keys. Path traversal, control characters and ids over
    4,096 characters are still refused.
  - **`FIREKEEP_BACKUP_TIME`** (`HH:MM`, the host's local time, default
    `04:30`) sets when the nightly backup runs. The snapshot stops neo4j,
    qdrant and redis for 1-3 minutes, and `update.sh` rewrote a hand-edited
    cron line back to 04:30 on every run. Set it in `.env` and re-run
    `bash update.sh`. `GET /ops/backups` and the dashboard report the
    configured time.
  - **Briefing header.** A session start with no goal rendered "Goal: ."; the
    clause is now left out.
  - **Sessions.** The `ctx_start_session` and `ctx_complete_session`
    descriptions and the on-connect instructions say that a follow-up message
    continues the same session. This is wording, not enforcement.
  - **Security patch.** The four service images ship dnspython 2.9.2
    (CVE-2026-128089) and opentelemetry-api 1.45.2 (CVE-2026-126360); cortex
    also ships soupsieve 4.1.6 (CVE-2026-126190, -126191, -126192, -126193).
    The locks are now compiled for Python 3.11.15, the base image's version;
    compiled for 3.11.0, the resolver could not select the fixed soupsieve.
    `async-timeout` leaves the images as a result (redis needs it only below
    Python 3.11.3). `pip-audit --strict` is clean for all four.
  No schema migration; amd64 + arm64.
- **1.10.1** — Fixes from the same review.
  - **One conversation is one session.** The rendered instructions, the
    on-connect text and the stop-hook reminder said to complete the session
    "when done", which a model reads as the end of every reply. They now say a
    follow-up continues the session and completion comes when the task is
    finished. Wording only; rendered instructions are re-rendered on update.
  - **Git snapshot encoding (Windows).** Hook git output is decoded as UTF-8
    instead of the ANSI code page, which stored non-ASCII commit subjects as
    mojibake.
  - **`session_end`** no longer abandons the whole hook when the registration
    mark is held open by another process (`PermissionError` on Windows).
  - **Hook crash logs** name the file, line and function that raised.
  - **`firekeep backup link`** reads the backup time from the server instead
    of printing 04:30.
  - **symdex 0.2.17.** C# `///` doc comments are read again. With
    tree-sitter-c-sharp 0.25.0, which a fresh install resolves, every C#
    symbol had an empty docstring.
  Needs `1.10.1` in the site's `allowed-versions.txt`.
- **1.10.0** — For Firekeep Studio 0.6: the `studio` gateway toolset gains two
  writes, `memory_learn` and `skill_create`, for Studio's **Save to the Keep**
  dialog. Both are typed by the human, never by an agent turn, and Studio always
  sends `status="draft"` for a skill, so it lands in the review queue. The preset
  still has no session-writing, vault, corpus or relay-write tool. No change
  outside the `studio` preset. Needs `1.10.0` in the site's
  `allowed-versions.txt`.
- **1.9.1** — The 24h pause on `/agent/action/observed` reports (set after a
  404 from a server older than v1.8.0) is now lifted at the next session start
  or `firekeep doctor` run that sees the server report a different version.
  Before this, a machine stayed silent for up to a day after its Keep was
  updated. Needs `1.9.1` in the site's `allowed-versions.txt`.
- **server v1.8.0** — Atomic session memories and observed command outcomes.
  A completed session is distilled into a bounded summary plus one memory per
  recorded decision (at most 12, tagged `decision`) instead of one long blob;
  existing memories are not rewritten. Recall ranks every live result ahead of
  every superseded one, without dropping any or changing scores. New
  `POST /agent/action/observed` (scope `eval:write`) records a command outcome
  with no policy evaluation and no prediction; session evals gain
  `command_count`, `command_failure_rate`, `final_command_failed` and
  `outcome_brier_score`, while `tool_success_rate`, `failure_rate` and
  `outcome_event_count` keep their meaning. Also carries joserfc 1.7.6 in all
  four service locks (CVE-2026-119283, CVE-2026-119284). No schema or
  configuration change.
- **1.9.0** — Tool outcomes reach session evals. The Claude Code hooks now
  register `PostToolUseFailure` and treat `PowerShell` as a shell tool, send
  the Keep session id instead of the runtime's own, and report each ungated
  command's program name and exit status to `/agent/action/observed`
  (server v1.8.0+; against an older server the client pauses reporting for
  24h after one 404). A UTF-8 BOM in a hook payload no longer discards it.
  Existing installs pick up the new hook rows on update. Needs `1.9.0` in the
  site's `allowed-versions.txt`.
- **server v1.7.2** — Deploy fix: `deploy/bootstrap-keys.sh` waits up to 60 s
  (`BOOTSTRAP_REDIS_WAIT_SECONDS`) for Redis to answer PING instead of pinging
  once. When an install or update recreates the Redis container, Redis is still
  loading its AOF for several seconds, so the single ping failed with "cannot
  reach Redis DB 7" and `update.sh` stopped before restarting the services on
  the new images. Script-only (ships in the server bundle); no image, API,
  schema or configuration change.
- **server v1.7.1** — Dashboard fix: the Copy buttons (Devices → install
  command, Members → invite, Vault → revealed value) work when the dashboard is
  opened over plain http on a LAN/tailnet address. `navigator.clipboard` only
  exists in a secure context, so every Copy there threw silently and copied
  nothing; copies now fall back to `execCommand('copy')` and toast on failure.
  Dashboard-only (ships in the server bundle); no API, schema, image-dependency
  or configuration change.
- **1.8.3** — Re-running the install one-liner (`FIREKEEP_JOIN=… install`) no
  longer fails after a successful join. The redeemed ticket is recorded as
  `[server] join_ticket`, so the same code again is a local "already joined" +
  doctor; a config from before 1.8.3 is recognised when the server's
  "already redeemed" names the credential the machine already holds. A pending
  enrollment for the same code is resumed without `--resume`, and a definitive
  4xx refusal deletes `pending-join.json` instead of blocking every join for
  24h. Needs `1.8.3` in the site's `allowed-versions.txt`.
- **server v1.7.0** — Relative-time recall. When a recall `task` names a
  relative time ("10 days ago", "yesterday", "last Tuesday", "last month"), a
  second vector search restricted to that window runs beside the unfiltered one,
  and the two lanes take turns in the results. A query naming no relative time
  is unchanged. `/memory/recall` gains an optional `as_of` (what the window is
  measured from; default now) and `/memory/learn` an optional `occurred_at` (event
  time when it is not write time); both are REST only. On LongMemEval-S the
  temporal questions' top-3 recall went 0.866 → 0.890 with overall top-10 recall
  and coverage not down. `TEMPORAL_RECALL_ENABLED` (default `true`) turns it off.
  Also: `RECALL_GRAPH_ENABLED` (default `true`) can skip recall's graph leg,
  and recall receipts now count which leg produced each returned row and whether
  the token budget capped it, read at `GET /admin/recall-store-mix` (admin when
  auth is enforced, the owner on an auth-off box). No schema migration; amd64 +
  arm64.
- **1.8.2** — `firekeep doctor` no longer reports a stale "published latest"
  server version for the rest of the day after a release: when the running
  server is ahead of the day-cached manifest, the client re-fetches it once (at
  most once a day per running version). Needs `1.8.2` in the site's
  `allowed-versions.txt`.
- **server v1.6.4** — Security patch: the four service images ship
  certifi 2026.10.23 (PYSEC-2026-4320), fastmcp 3.4.11 (GHSA-7xgj-8392-5q4r),
  mcp 1.30.0 (CVE-2026-59951) and opentelemetry-api 1.45.1 (CVE-2026-114603).
  The locks were bumped with targeted `--upgrade-package`, so nothing else
  moved, and `pip-audit --strict` is clean for all four. Still amd64 + arm64.
  No API, schema or configuration change.
- **1.8.1** — Install milestones. The field-report channel carried only
  failures, so downloads could not be read against installs that worked. It now
  also sends two success events, each at most once per machine: `installed`
  (`firekeep install` completed) and `connected` (that machine first reached its
  Keep: doctor all-green or a served briefing). They carry the failure report's
  fixed categories minus the error class. Consent is not widened after the fact:
  the install prompt (py, `install.sh`, `install.ps1`) is reworded to name
  milestones, one answer records both `[report] failures` and the new
  `[report] installs`, and machines enrolled under the failures-only wording
  never send a milestone. `installed` fires only in the run where a human
  answered, so updates, CI and existing machines opting in later count as
  neither. The firekeep.ai collector logs milestones apart from failures (no
  signature, mail or digest). Needs `1.8.1` in the site's
  `allowed-versions.txt`.
- **server v1.6.3** — Server images are published for `linux/amd64` **and**
  `linux/arm64` (one OCI index per tag; every pinned datastore was already
  multi-arch), so Graviton/Ampere hosts and Apple-silicon Docker run Firekeep
  natively. The release proves each platform by an anonymous pull and run that
  asserts the container's machine type; install smoke gains a native arm64 leg.
  Also: the VPS failure ingest accepts the `pi` runtime (its render-adapter
  failures were being dropped). No API or schema change.
- **1.8.0** — For Firekeep Studio 0.5: a `studio` gateway toolset (reads plus
  `memory_feedback`; no session-writing tool); `firekeep whoami [--json]`
  (identity without the key); `FIREKEEP_SESSION_REPORT_FILE`, through which the
  bridge tap reports captured Keep session ids to the launching Studio session
  (Codex gets it via `env_vars`). Outside Studio, two things change: prompt-hook
  recall is attributed to the agent's Keep session, and Codex's rendered
  `config.toml` gains an `env_vars` line (verified with codex-cli 0.153.4).
  Installer fix: a checkout `firekeep install` whose version matches the
  installed release no longer `--clear`s the live venv (`current`'s target).
  It stops at "create venv" with the remedy instead of leaving running
  sessions with no stdlib ("No pyvenv.cfg file" on every hook).
- **server v1.6.2** — `replay_timeline` accepts `format="json"` (the REST
  `TimelineResponse` verbatim, with event ids, `agent_id` and `memory_ids`) and
  `offset`. The default Markdown output is unchanged. Needed for Firekeep Studio
  0.5 per-turn Keep receipts; older servers make Studio show "partial" receipts.
- **1.7.2** — `firekeep hands enable` installs Firekeep Hands from PyPI.
  `firekeep-hands` 0.1.0 was published on 2026-10-06 through the `pypi-hands`
  trusted publisher, byte-identical to the wheel on the dist host. With it
  published, the squat guard (`HANDS_PYPI_PUBLISHED`) is flipped, so a plain
  `enable` installs `firekeep-hands>=0.1,<0.2`. `--from` still installs from
  a checkout, a wheel, or a sha256-pinned URL. No other client change.
- **1.7.1** — The per-prompt recall push now carries the server's trust
  marker. A pushed memory the agent did not write shows Cortex's
  `metadata.trust_note` (for example `claim from teammate "Bob"`), so a memory
  pushed into the prompt is as clearly someone else's claim as one returned by
  `memory_recall` (THREAT-MODEL §5.20). Needs a server that sends the marker
  (v1.6.0); against an older server nothing changes. Release pipeline: the MCP
  Registry publish no longer skips when a non-client PyPI leg fails; it still
  waits for the client itself on PyPI.
- **1.7.0** — Hardening, and the first release that carries Firekeep Hands.
  - **Signed updates are now required.** `[dist] require_signed` defaults to
    true: an update whose `SHA256SUMS.minisig` does not verify against the
    pinned key is refused, and the error names the opt-out (`require_signed =
    false` under `[dist]`). The refusal is saved and shown in the next session
    briefing. The release job now fails if `FIREKEEP_SIGNING_KEY` is missing,
    so this build cannot ship unsigned.
  - **Gateway backends.** The gateway's MCP backends get an allowlisted
    environment instead of the whole parent environment, and symdex calls the
    Keep with the member's key. On Windows a Job Object ends every backend
    when the gateway exits.
  - **The shim** exits when stdin closes, instead of hanging in
    `stdio_server`'s join and leaving orphaned processes.
  - **Firekeep Hands 0.1.0** (opt-in, never bundled or seeded):
    - **Commands:** `firekeep hands enable|disable|status|allow|chord|config|evidence`,
      and a `hands` row in `firekeep doctor`.
    - **Policy:** reloads live, so `hands allow` takes effect mid-session.
    - **Phone approvals:** the broker refuses one coming from the credential
      that requested the step.
    - **Where the wheel ships:** on the dist host beside the client, for
      `firekeep hands enable --from`. The PyPI leg needs the `pypi-hands`
      trusted publisher (see "PyPI and the MCP registry").
  - **Needs the matching server.** Hands' phone-approval refusal relies on the
    Relay that stamps the completing principal, which ships in the same day's
    server deploy.
- **1.6.1** — The stop hook now asks the agent, at the end of a turn, to call
  `memory_feedback` with the id of any recalled skill that guided the work
  (`useful=true/false`). That thumb is the *applied* signal the server-side skill
  ladder promotes and demotes on (shadow mode; `docs/guides/knowledge-autopilot.md`
  §9) — until a kit carries this release, no installed machine emits it and the
  ladder's fortnight of shadow data measures only briefing impressions and
  `skill_recall` reaches. No other client change since 1.6.0.
- **1.6.0** — Fleet-as-GPU: Night Shift becomes the drain for the fleet job
  catalog (`distill_session`, `reauthor_stale_skill`, `propose_contested_verdict`)
  that the Keep's nightly pass posts through relay tasks; `session_start` spawns
  `firekeep night-shift` in the background when a local model port answers
  (`FIREKEEP_NO_AUTO_NIGHTSHIFT=1` to stop), and every output is a draft skill or a
  verdict *proposal* behind human review — the Autopilot tab shows the per-job
  approval ledger. Also fixed the stdio-capture tests that anyio 4.15 broke.
- **0.1.36** — Single-product conversion: the Solo/Team split and the signed
  licence-key system are removed — the BUSL-1.1 LICENSE is the only boundary
  (legal terms, no technical enforcement). On the client that removes the
  doctor `licence` row (it read the server's entitlement off `GET /workspace`)
  and the plan label the member-join used to print; joining now simply
  confirms the membership. Auth is untouched — API keys, scopes, join codes
  and member enrollment all remain. The server counterpart ships in the
  matching server release.
- **0.1.35** — Side-by-side venvs: every release installs to its own
  `~/.firekeep/venvs/<version>`, selected by a `~/.firekeep/current` link (NTFS
  junction / POSIX symlink) that every rendered surface routes through. Updates
  provision the new venv beside whatever is running and flip the link, so they
  no longer ask you to close agent sessions — the old Windows guard printed a
  wall of ~93 raw PIDs and refused; the one refusal left is a forced reinstall
  of the running version, and it counts holders by process name. The Windows
  updater runs the bootstrap as a foreground child streaming to the caller's
  console instead of a detached process tearing across it, `firekeep update
  --to <prev>` is an instant flip while the previous venv survives GC (keep
  current + previous; liveness proven by rename-probe, never process
  enumeration), and a venv held by open sessions is kept with one humane line.
  Also fixes the two update-path defects that made the update to 0.1.34 print
  success while installing nothing: the version probe now runs `python -I` so
  a checkout's working directory cannot shadow the installed version into a
  false "already up to date", and Windows PowerShell 5.1 no longer inherits a
  pwsh-7 `PSModulePath` that broke `Get-FileHash` inside the checksum gate.
- **0.1.34** — UTF-8 stdio: the Windows client spoke JSON on stdio at the ANSI
  code page, silently corrupting every non-ASCII character an agent wrote
  through it (an em dash landed in the live store as `â€"`; the server was
  never involved). Every stdio entry point now pins stdin/stdout/stderr to
  UTF-8 with literal-LF newlines. Releases are signed: Ed25519/minisign over
  SHA256SUMS, verified against the key pinned in client 0.1.42+ (minted
  2026-08-12; verify-if-present until `require_signed` flips on production
  evidence; an invalid signature is always fatal), with the verified sums
  threaded through to the bootstrap rather than fetched twice. The first
  signed release was 0.1.42, serve-verification green on first execution.

## PyPI and the MCP registry

The `pypi` job in `release.yml` publishes `firekeep-client`, `firekeep-symdex`,
`firekeep-docdex`, `firekeep-maildex` and `firekeep-hands` to PyPI on every
`client-v*` tag via **Trusted Publishing** (OIDC — no token secret to mint,
rotate, or leak). It fails loudly on a missing or misconfigured publisher
without touching the dist-host publication; `skip-existing` makes an
already-published version a no-op on every leg but the client, since those
bump on their own cadence (hands is 0.1.0 and will not track the client tag
either, even though it is not a dex).

**One-time setup — DONE 2026-08-13 for client/symdex/docdex:** trusted
publishers exist on pypi.org (account `kapella`) for those three names —
owner `kapella-hub`, repository `FirekeepHQ`, workflow `release.yml`,
environment **`pypi`** for `firekeep-client`, **`pypi-symdex`** for
`firekeep-symdex`, and **`pypi-docdex`** for `firekeep-docdex`. The
environments differ ON PURPOSE: PyPI refuses two pending publishers sharing
an identical (owner, repo, workflow, environment) tuple, and per-package
environments keep each matrix leg's OIDC token scoped to one project.

**`pypi-maildex`** (for `firekeep-maildex`) follows the identical pattern; this
file was never updated when that leg was added to `release.yml`, so its
one-time setup is undocumented here — confirm on pypi.org before relying on
it. **`pypi-hands`** (for `firekeep-hands`) is DONE (2026-10-06): its pending
publisher is project `firekeep-hands`, owner `kapella-hub`, repo `FirekeepHQ`,
workflow `release.yml`, environment `pypi-hands`, and 0.1.0 published from the
client-v1.7.1 run. For either, note that a GitHub environment named in a workflow is
auto-created on first reference, so the loud failure on a missing trusted
publisher comes from PyPI rejecting the OIDC token because no pending
publisher exists for that (owner, repo, workflow, environment) tuple, not
from a missing GitHub environment. `fail-fast: false` on the matrix means the
other legs, including the client, still publish even if one is missing.

The separate `mcp-registry` job waits for the complete PyPI matrix, then polls
PyPI until the exact `firekeep-client` version and its
`mcp-name: io.github.kapella-hub/firekeep` ownership marker are visible. It
downloads a checksum-pinned `mcp-publisher`, validates `server.json`,
authenticates with GitHub OIDC, publishes once, and polls the Registry's exact
version endpoint until the complete manifest is served as active. A rerun first
compares an existing immutable version and skips publication only when it is
identical. The `mcp-registry-publish` GitHub environment is tag-restricted; no
dedicated Registry secret exists.

If Registry publication fails after PyPI succeeds, rerun only the failed jobs;
the exact-version preflight makes that retry safe without repeating the client
upload. Never retag or try to overwrite a PyPI or Registry version. If an
immutable Registry entry itself is wrong, deprecate it and release the next
patch (for example, `1.0.2`). A machine that needs to retreat while that happens
can run `firekeep update --to 1.0.0`.

- **0.1.33** — Uncommitted work becomes recoverable: destructive git commands
  (`git checkout --`, `git restore`) snapshot the dirty tree locally before
  running — `firekeep restore --list|--apply` reads it back, and snapshots
  never leave the machine. Night Shift gains Ollama alongside LM Studio
  (detection, not protocol) and stops re-enqueuing per-turn duplicate distill
  tasks (193 of 200 pending tasks on the live queue were duplicates from
  unstamped sessions). Ships symdex 0.2.15 with the audited 12-language
  retrieval baseline.
- **0.1.32** — Windows updates preserve the optional `--non-interactive`
  handoff as a one-element argument array, so PowerShell does not splat it into
  individual characters before adapter re-rendering.
- **0.1.31** — Existing installs and forced reinstalls reuse their connection
  without prompting, and stored API keys are never rendered as prompt defaults.
  Kiro upgrades now remove the retired per-service MCP entries and grants from
  its named agent, leaving the single Firekeep gateway while preserving foreign
  servers and user grants.
- **0.1.30** — HTTP-backed MCP shims survive transient service restarts without
  replaying ambiguous requests; recovery covers POST failures, fragmented or
  terminated SSE bodies, and interrupted initialization. The package stays on
  supported MCP/httpx majors, and the release job installs the built wheel in a
  clean environment before publish. A runtime whose stdio child was already
  closed before this version is installed still needs one restart.
- **0.1.29** — Reliable Codex Decision Board wiring: gateway initialization
  carries compact recall/Decision Board guidance, installer failures to update
  `~/.codex/AGENTS.md` warn visibly, and `firekeep doctor` validates the local
  backends plus exact Codex MCP/instruction blocks.
- **0.1.28** — Single-entry `firekeep gateway` adapters for Claude Code, Codex,
  Kiro, and OpenCode; single-use device/member join codes; Solo/Team entitlement
  status; and verified `firekeep init` download/update of the public source-free
  server bundle. This is the first client paired with workspace-scoped member
  attribution and the one-member Solo product boundary.
- **0.1.27** — FIRST PUBLISHED RELEASE. Four version numbers were tagged before
  one published; every one was stopped by its own gate on a release path that had
  never executed before. 0.1.24: no pytest in the release job, then a malformed
  workflow file. 0.1.25: a staged-venv guard unsatisfiable under the test
  harness's stubbed uv. 0.1.26: the staged venv itself — a venv is not
  relocatable, so renaming it left every console script pointing at a directory
  that no longer existed. Provisioning is in place again, with the exposure it
  carries documented rather than wished away.
- **0.1.26** — tagged, never published. Superseded by 0.1.27. Original notes: 0.1.24 and 0.1.25 were tagged and never
  published; each was stopped by its own test gate, which is the gate working.
  0.1.24: no pytest in the release job, then a malformed workflow file. 0.1.25: the
  new staged-venv guard aborted every install under the test harness's stubbed uv.
  All fixed and guarded here.
- **0.1.25** — tagged, never published. Superseded by 0.1.26. Original notes: 0.1.24 was tagged and never published: its
  own test gate caught a missing pytest install, then a malformed workflow file
  (an empty `with:` GitHub rejects and PyYAML accepts). Both fixed here, both
  guarded. The gate working is why nothing broken shipped.
- **0.1.24** — tagged, never published. Superseded by 0.1.25. Original notes: Nothing before this was ever built or
  served by the release workflow, so there is no upgrade path to describe; every
  earlier version number exists only in the source history.
  - Agents now recall memory when they should. The rendered instruction layer had
    no memory protocol at all, so an agent asked "deploy to my vps" answered that
    it did not know while the answer sat in memory at 100% confidence.
  - Codex gets `~/.codex/AGENTS.md`. It has no hook surface, so it previously
    received the MCP tools and nothing about when to use them.
  - Vault reads no longer require `admin`: new `vault:read` scope, minted into
    teammate keys. Writes and deletes stay admin-only.
  - The bootstrap builds beside and swaps instead of clearing the live venv, so a
    background auto-update no longer breaks the hooks of running POSIX sessions.
  - Dashboard: Firekeep mark, ember palette, and a health check that stops
    reporting HTTP 404 as a healthy service.

- **0.1.2** — corporate-network users on ≤0.1.1: re-run the curl|sh bootstrap — pre-0.1.2
  updaters cannot reach the release manifest through an intercepting proxy.
