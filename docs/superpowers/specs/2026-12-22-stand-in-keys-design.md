# Stand-in keys: agents use secrets they never see

Date: 2026-12-22 · Status: direction approved by the owner on 2026-12-22; the detail was written
afterwards and is marked where it is the author's call. Piece 1 of 3 (web keys) is built; this text
describes what was built.

## 1. Why

`vault_retrieve` decrypts a secret and returns it as text. From that moment the value is in the
model's context, in the runtime's transcript on disk, and at the model provider. The vault is
encrypted at rest and then read aloud.

Hiding the value on the laptop does not fix this. If the agent's own machine and own credential
can fetch the value, an agent that has been tricked by something it read can fetch it too.

So the value must not leave the Keep. The agent gets a **stand-in key**: a random string that
means "use secret X", which the Keep swaps for the real one on the way out. The nearest familiar
thing is Apple Pay, where the shop never holds the card number.

## 2. Decisions

| Decision | Choice | Whose |
|---|---|---|
| Where the swap happens | On the Keep. The real value never reaches the agent's machine. | Owner |
| Raw reads by agents | None. Only a human reveals a value, in the dashboard. Exceptions are marked per secret by the human. | Owner |
| Order | Web keys first, then SSH signing, then local fill-in for the rest. | Owner |
| Proof of being human | A **vault password**, separate from every key and from the dashboard login. | Author, §6 |
| How tools reach the Keep | A changed address through a small helper on `127.0.0.1`. No certificate to install. | Author, §7 |
| Tool name | `vault_retrieve` keeps its name and returns a stand-in, so existing habits and instructions keep working. | Author |
| Scope name | `vault:read` keeps its name; it now means "list and use". No credential needs re-issuing. | Author |

### Goals

- In normal use, a real value enters no prompt, transcript, tool result or log.
- A tricked agent holding a device's credential cannot obtain the value of a configured secret.
- Every use, reveal and refusal is recorded.
- Existing installs keep working after an update until their human switches over.

### Non-goals for this piece

SSH, databases, WebSockets, request signing (HMAC, wallets), tools whose address cannot be
changed, approval prompts per use, and spending limits in money (the Keep cannot know prices;
set those at the provider).

### Anti-goals

- Claiming a protection that does not exist. §10 lists what this does not stop.
- A machine-wide trusted certificate. It is the largest thing a user could be asked to accept,
  and a mistake in it exposes all of their traffic.

## 3. Approaches considered

| Approach | Trade-off | Outcome |
|---|---|---|
| **Fill in on the laptop** and scrub the output (Letta Code, `op run`) | Works with every kind of secret. Stops accidents only: the machine can still fetch the value. Hooks cannot do the scrubbing: Claude Code's `PostToolUseFailure` cannot replace output, and Codex does not support replacing it at all. | Fallback, piece 3 |
| **Intercepting proxy** with its own certificate (Infisical Agent Vault) | No address changes. Needs every tool to trust a new certificate. | Rejected machine-wide. Piece 3 may use one for a single child process. |
| **Stand-in swapped at the Keep** | The value stays on the server and is tied to one destination. Needs a tool that accepts a different address, and the Keep must be reachable. | **Chosen** |

## 4. What the agent sees

```text
vault_retrieve("openai-api-key")

## Stand-in for openai-api-key
- Key: fks_…            (use it exactly where the real key would go)
- Address: http://127.0.0.1:8799/api.openai.com
- Example: curl http://127.0.0.1:8799/api.openai.com/v1/models -H "Authorization: Bearer fks_…"
- Works for: api.openai.com, from this device, until 2026-12-23 08:10 UTC
```

One rule covers every service: put the helper's address in front of the real host.

## 5. Server

### 5.1 Rules per secret

Stored in the secret's existing hash as a JSON field, `rules`. A secret without it is
**not set up**.

| Field | Meaning | Default |
|---|---|---|
| `use` | `web` (stand-ins allowed), `raw` (the human's exception: agents may read the real value) or `locked` (nothing may use it) | required |
| `hosts` | Exact hostnames, optional `:port`. No wildcards. | required for `web` |
| `slot` | Where the real key goes: `{"kind":"header","header":"Authorization","prefix":"Bearer "}` or `{"kind":"basic","username":"…"}` | Bearer |
| `allow` / `block` | Lists of `"METHOD /path/prefix"`, `*` for any method. `block` wins, and matches loosely (`.json`, a trailing dot, any case). An empty `allow` allows all. | empty |
| `per_hour` | Requests per hour, all devices together | 600 |
| `internal` | May resolve to a private address: LAN, IPv6 ULA, 100.64/10. Never loopback, link-local, cloud metadata or the Keep's own container networks | false |
| `plain_http` | Call it without TLS. Only together with `internal` | false |

`vault/presets.py` holds host and slot for common services so the human picks a name instead of
filling in a form. Values under 8 characters cannot be `web`: they cannot be scrubbed from a
reply without mangling it. A short or guessable one gets a warning (§10). Keys under a dex prefix (`maildex.…`) take no rules (§9).

### 5.2 Stand-ins

`POST /vault/standins {key}` with `vault:read` returns `fks_` plus 32 random bytes. Redis holds
only its SHA-256, with the secret's name, the issuing credential, member, agent label and expiry.

- Lives 12 hours. Asking again issues another.
- Works only when presented with **the credential it was issued to**.
- Rules are read on every request, so locking a secret or changing its host takes effect at once.
- Replacing the real key does not disturb stand-ins, so keys can be rotated without touching
  scripts.
- For unattended scripts a human can issue one for up to 90 days, for a named device, in the
  dashboard with the vault unlocked.
- The dashboard lists every live one and can cancel it.

### 5.3 The exchange: `/out/{host}/{path}`

Mounted on Cortex beside the vault, behind the normal key check, never on a skip list. The
stand-in arrives in `X-Firekeep-Stand-In`. In order:

1. Credential valid, holds `vault:read`.
2. Stand-in known, unexpired, issued to this credential.
3. Secret exists and is `web`; host is in `hosts`; method and path pass. A path containing `..`,
   an encoded slash or backslash, or an empty segment that normalising would change is refused,
   so a rule cannot be walked around.
4. Hourly count under the cap.
5. Host resolves to public addresses only (unless `internal`), and the connection is pinned to the
   checked address. The crawler's guard is reused, not copied.
6. Forward over HTTPS with certificate checks. Plain HTTP only for `internal` hosts that say so.
   Removed first: `X-API-Key`, every `X-Firekeep-*`, `X-Agent-Id`, `X-Session-Id`, `Cookie`,
   `Host`, `Accept-Encoding`, `Accept-Charset`, `Range`, method-override, hop-by-hop and forwarding headers. Then the
   slot header is written. A compressed reply is refused, because it cannot be scrubbed.
   Certificates are checked against the system's list plus `certifi`'s; a failure is its own reason
   (`bad_certificate`) and raises an alert.
7. Redirects are returned, never followed.
8. The reply streams back with the secret scrubbed (§5.4) and `Set-Cookie` dropped.

A refusal by the Keep carries `X-Firekeep-Refused: <reason>`, so it cannot be mistaken for an
answer from the service. Request bodies stream, up to 50 MB (`VAULT_OUT_MAX_BODY_BYTES`).

### 5.4 Scrubbing a reply

The value becomes `[hidden by Firekeep]` in headers and body, and the owner is alerted. The scrubber does not work
from a list of encoders, which differ in what they escape and of which one is always missing: letters and digits
stand for themselves, and every other character is matched in each way it can be escaped, in any mixture. The same
for base64 (also inside a longer piece), hex, UTF-16 and UTF-32. `Accept-Charset` is not passed on, and a reply that
declares an alphabet the scrubber cannot read is refused, like a compressed one. So that a secret split across two network chunks is
caught, the scrubber holds back the end of what has arrived: **always the same number of bytes, or up to
the last line break**, never a number that depends on the secret. Streamed answers end each message with
a line break, so they are not delayed; a stream without line breaks runs a few KB behind. Not caught: a service
that puts the two halves in separate messages, with its own text in between, or that cuts the key off. A
beginning is not hidden on purpose, because that would confirm guesses one character at a time.

### 5.5 Raw reads

`GET /vault/secrets/{key}` returns a value only when one of these holds, and records which:

1. **Human**: `admin` scope and a valid unlock token (§6).
2. **Exception**: the secret's use is `raw`.
3. **Connector**: a dex key read by a non-admin device of the member who owns it (§9). Never an
   admin credential: the dashboard's belongs to the owner too, and its login is not proof of a human.
4. **Not switched over**: the install predates this feature, the secret is not set up, and the
   human has not closed raw reads yet. Which of the two an install is gets decided once, at the first
   start of this version, and a missing answer means closed.

New installs start closed. An install that already holds secrets starts open, and its dashboard
says so until the human presses "Stop agents reading real values". Setting up or locking one
secret closes that one immediately.

### 5.6 Asking for a secret

`vault_request(key, reason, host?)` leaves a note, never a value. The dashboard shows it under
"Waiting for you" and opens the form with the name filled in. This replaces pasting a key into a
chat. The note is an agent's claim: the website it names is shown as unverified and never filled in,
and names that look like a connector's are refused.

### 5.7 Activity

Capped lists in the vault's Redis, one for each secret and kind of event, so nothing done with one secret
can push out what happened to another. A use is recorded **before** the request leaves, and nothing leaves when that
fails: a caller could otherwise hang up once the service had acted. How it ended is added to it. An entry holds time, what happened, secret, member, credential, the agent the stand-in was given to, host,
method, path without its query string, status. Never a value or a stand-in. `GET /vault/activity`
needs `admin`. A stand-in used from another device, for another host or against a locked secret
also raises an alert, at most once an hour for each stand-in and reason.

## 6. The vault password

The threat model already says that the dashboard login is no proof of a human: nginx adds an
admin key to every call, and an agent may be able to read that login. So revealing a value,
changing the rules of an existing secret, issuing a 90-day stand-in, and closing or reopening raw
reads each need the vault unlocked. So do replacing a value and downloading the backup files that hold
the vault: `env` has `VAULT_KEY`, and `redis_data` has what it decrypts. So does deleting a secret, because
deleting and storing again would replace a value. Locking a secret, cancelling a
stand-in and closing raw reads never do.

- Set for the first time **on the Keep's own host**, `deploy/firekeep-admin vault-password set`, and
  never over HTTP: whoever reached that route first would own the vault. At least 10 characters,
  stored as scrypt. Changed later in the dashboard with the old one.
- `POST /vault/unlock` returns a token for 10 minutes, bound to the calling credential. The
  dashboard keeps it in memory only.
- Five wrong tries lock unlocking for 15 minutes and raise an alert. So do 20 in a day, for someone who stays
  under five each time; the owner's own unlock does not clear that count.
- Forgotten: run the same command again on the Keep's host.
- Until one is set, reveal behaves as it does today on an install that has not switched over (except for a
  secret its owner locked), and is refused on a closed one, as are the two backup files.
- **Unattended backup pulls** cannot type a password. They leave out the two guarded files, save the
  memories, and say what is missing; the last full pull is never pruned. The password is
  deliberately not accepted from a flag or a variable, where it would sit next to the admin key.

## 7. Client

**Helper** (`firekeep_client/out.py`, stdlib only): an HTTP server on `127.0.0.1`, port 8799 or
`[out] port`. It finds the stand-in wherever the tool put it (`Authorization`, `x-api-key`, any
header, or a Basic password), moves it to `X-Firekeep-Stand-In`, adds the device's own
credential, and streams both ways. It holds no secret. A request carrying an `Origin` header, a
`Sec-Fetch-Site` that says a page sent it, or a `Host` other than its own address is refused, which
keeps web pages out. It refuses everything in personal mode.

Started on demand by the gateway, one per machine, and kept running. Before an agent is given the
address the listener proves, by HMAC over its port and a fresh random value, that it holds this device's
key: another user of the machine could have opened the port first. It starts in Firekeep's own folder,
never the agent's, because Python runs modules it finds in the folder it starts in. A newer gateway
replaces an older helper; an older gateway leaves a newer one alone.
`firekeep out serve|status|stop` runs it by hand, for scripts that must survive a restart.

**Gateway**: when `vault_retrieve` returns, it makes sure the helper is up and writes the real
address into the text. The server sends the marker `{{FIREKEEP_OUT}}`. An older client, or a runtime
wired to the server without the gateway, shows the marker, and the text says what is needed.

**Secret scanners**: `fks_` strings are not secrets. `secret_scan.py` ignores them.

## 8. Dashboard

The Vault tab gains: a status word per secret (Protected, Locked, Not set up, Agents can read);
"Set up" with the preset picker; Lock; Unlock vault; "Waiting for you"; recent activity; and the
switch-over notice.

## 9. Compatibility and known exceptions

- **Mail passwords.** Maildex signs in to a mailbox from the member's machine, so it needs the
  real password there. Owner-only reads of `maildex.…` keys stay, are recorded, and are the one
  value an agent on that device can still obtain. Removing this needs mail to be read by the Keep.
- **Confluence collector** reads the vault inside the server and is unaffected.
- **Old clients** see a stand-in without a usable address, never a value.
- **One statement changes.** The institution thesis (2026-08-14, §2b) says the broker never holds
  a credential. The vault always has; this makes the Keep use what it holds. That section gets a
  dated correction.

## 10. What this does not stop

- **Misuse.** An agent can do anything the key allows at its own host, within the rules and cap.
- **A service that hands out keys.** If an API returns new credentials in a reply, the agent sees
  them. Block those paths.
- **A service that changes an echo.** One that sends the key back transformed, cut off, or in halves across
  separate messages, gets past the scrubber.
- **Checking a guess.** Where a service repeats what it is sent, a guess that comes back hidden was right.
  Useless against a random key, not against a guessable password, hence the warning when one is set up.
- **What agents have already read.** Setting a secret up does not take back a value that is in old
  transcripts. Replace the key at the service.
- **An agent on the Keep's own host.** Anyone who can run Docker there can read `VAULT_KEY` and
  decrypt everything. Full protection needs agents to run on a different machine, or as a user
  without Docker access.
- **Watching the human.** Malware, or Hands with screenshots, can see a value while it is shown.
- **Stand-ins sent straight to a stranger.** They are useless there, but the Keep never sees the
  attempt, so it cannot raise an alert about it.
- **An unencrypted link.** Over plain HTTP between device and Keep, the device's own credential
  can be read off the network. That is true today; use TLS or a VPN.

## 11. Tests that must exist

- No route, tool result, log line, activity row or error contains a configured secret's value:
  one test plants a marker value and searches everything.
- Another credential's stand-in, an expired one, a wrong host, a blocked path in five encodings,
  a locked secret, a private address and a host whose DNS changes after the check: all refused.
- A redirect to another host is returned, and the real key is not sent there.
- A reply that echoes the key in each encoding, split at every byte position, comes back scrubbed.
- `X-API-Key` and `X-Firekeep-*` never reach the service.
- An unlock token from one credential fails for another; wrong tries lock out.
- An existing install reads as before until closed; a new one starts closed.
- End to end: a real helper, a real server and a fake service, with the OpenAI library pointed at
  the helper.

## 12. Later pieces

2. **SSH**: the Keep holds the private key and signs; the kit offers a standard agent socket.
3. **`firekeep run`**: for databases, and for tools with a fixed address (for example `fal_client`,
   which always builds `https://` URLs). Fills in for one child process and scrubs its output.
   Labelled as protection from accidents, not from a tricked agent. Per-use approval belongs here.

## 13. Found while building

- **The nightly backup was a way round the vault.** It holds `.env` and the Redis data, and the
  dashboard's login could download both. Closed by §6 once a password is set.
- **The dashboard could run text from outside as script** in an admin's browser, which would have been
  enough to steal an unlock. Three causes: `esc()` did not escape quotes, the Replay and Evals tabs did not
  escape at all, and text inside `onclick` handlers needs escaping for script as well (`escJs`).
- **Holding back "as much as could begin a match" gave the key away.** The first scrubber did that, and
  the size of each chunk then told an agent, one character at a time, whether its guess was right. An
  independent review recovered a whole key in 170 requests. Hence the fixed length in §5.4.
- **A listed set of encodings is never complete.** Two reviews each found one that was missing: .NET's and Go's
  JSON, then Gson's and UTF-16, which the caller could simply ask for. Hence matching by character in §5.4.
- **Recording a use afterwards could be avoided**, by never finishing the request. Hence §5.7.
- **`fal_client` always builds `https://` URLs**, so it cannot be pointed at the helper. `openai` and
  `replicate` can.
