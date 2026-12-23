#!/usr/bin/env bash
# Syntax + dry-run POST-body test for deploy/firekeep-admin.
# Asserts NON_ADMIN_SCOPES == auth.middleware.SCOPES - {"admin"} (live sync
# check against the real scope table). Run from the repo root:
#   PYTHONPATH=. bash deploy/tests/test_firekeep_admin.sh
set -euo pipefail
cd "$(dirname "$0")/../.."

PYTHON_BIN="${PYTHON_BIN:-python3}"
command -v "$PYTHON_BIN" > /dev/null || PYTHON_BIN=python

bash -n deploy/firekeep-admin || { echo "FAIL: syntax error"; exit 1; }

OUT="$(FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin keys create --agent alice)"
echo "$OUT" | "$PYTHON_BIN" -c '
import json, sys
lines = sys.stdin.read().splitlines()
assert lines[0] == "POST http://localhost:8100/auth/keys", lines[0]
body = json.loads(lines[1])
assert body["agent_id"] == "alice", body

from auth.keys import ENROLLABLE_SCOPES
expected = ENROLLABLE_SCOPES
got = set(body["scopes"])
assert "admin" not in got, "teammate key must never carry admin"
assert "*" not in got, "teammate key must never be wildcard"
assert "twin:read" not in got, "twin:read is retired"
assert "eval:write" in got, "eval:write required for POST /agent/action/after"
assert "eval:grade" not in got, "eval:grade is service-only, never a teammate scope"
assert got == expected, f"drifted from ENROLLABLE_SCOPES: extra={got-expected} missing={expected-got}"
print(f"DRY-RUN OK: {len(got)} non-admin scopes match auth.keys.ENROLLABLE_SCOPES")
'

# --expires-days is threaded into the body
OUT2="$(FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin keys create --agent bob --expires-days 90)"
echo "$OUT2" | grep -q '"expires_days": 90' || { echo "FAIL: expires_days missing"; echo "$OUT2"; exit 1; }

# missing --agent -> usage error
if FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin keys create 2>/dev/null; then
    echo "FAIL: missing --agent should exit nonzero"
    exit 1
fi

# No admin key, no TTY, no reachable Redis -> must FAIL FAST with a diagnosis.
# Regression guard: this used to call `read` unconditionally, so under BatchMode or
# CI it blocked on a prompt nobody could answer until the caller timed out, with no
# indication of why. Onboarding a teammate died here.
START="$(date +%s)"
OUT3="$(BOOTSTRAP_REDIS_CMD=false bash deploy/firekeep-admin keys create --agent carol </dev/null 2>&1 || true)"
ELAPSED=$(( $(date +%s) - START ))
echo "$OUT3" | grep -q "no FIREKEEP_ADMIN_KEY" || { echo "FAIL: no diagnosis on the unusable path"; echo "$OUT3"; exit 1; }
[ "$ELAPSED" -lt 10 ] || { echo "FAIL: took ${ELAPSED}s - it is prompting again"; exit 1; }
if BOOTSTRAP_REDIS_CMD=false bash deploy/firekeep-admin keys create --agent carol </dev/null >/dev/null 2>&1; then
    echo "FAIL: unusable path should exit nonzero"; exit 1
fi

# All three subcommands must reach their own dispatch branch.
REVOKE_OUT="$(FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin keys revoke 0123456789abcdef)"
echo "$REVOKE_OUT" | grep -q "REVOKE 0123456789abcdef" || {
    echo "FAIL: keys revoke dispatch missing"; exit 1;
}
TMP_ENV="$(mktemp)"
printf 'AUTH_ENABLED=true\nBIND_ADDR=127.0.0.1\nVPS_IP=203.0.113.9\n' > "$TMP_ENV"
INVITE_OUT="$(ENV_FILE="$TMP_ENV" FIREKEEP_ADMIN_DRY_RUN=1 USER=root bash deploy/firekeep-admin invite --agent alice --json)"
rm -f "$TMP_ENV"
echo "$INVITE_OUT" | grep -q "app.enroll.mint" || { echo "FAIL: invite does not use Python schema"; exit 1; }
echo "$INVITE_OUT" | grep -q -- "--transport tunnel" || { echo "FAIL: loopback invite not tunnel"; exit 1; }
echo "$INVITE_OUT" | grep -q -- "--ssh-target root@203.0.113.9" || { echo "FAIL: tunnel target wrong"; exit 1; }

# An explicit tunnel target must work without VPS_IP, and a host CA file must
# be carried into the cortex-api container rather than passed as an unmounted path.
TMP_ENV="$(mktemp)"; TMP_CA="$(mktemp)"
printf 'AUTH_ENABLED=true\nBIND_ADDR=127.0.0.1\n' > "$TMP_ENV"
printf '%s\n' '-----BEGIN CERTIFICATE-----' 'test' '-----END CERTIFICATE-----' > "$TMP_CA"
EXPLICIT_OUT="$(ENV_FILE="$TMP_ENV" FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin invite --ssh-target alice@example --json)"
echo "$EXPLICIT_OUT" | grep -q -- "--ssh-target alice@example" || { echo "FAIL: explicit tunnel target rejected"; exit 1; }
printf 'AUTH_ENABLED=true\nBIND_ADDR=127.0.0.1\nVPS_IP=203.0.113.9\n' > "$TMP_ENV"
CA_OUT="$(ENV_FILE="$TMP_ENV" FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin invite --host firekeep.example --ca-file "$TMP_CA" --json)"
rm -f "$TMP_ENV" "$TMP_CA"
echo "$CA_OUT" | grep -q -- "--ca-pem-b64" || { echo "FAIL: CA bytes not carried into container"; exit 1; }
echo "$CA_OUT" | grep -q -- "--transport tls" || { echo "FAIL: explicit CA did not select TLS"; exit 1; }
if echo "$CA_OUT" | grep -q -- "--ca-file"; then
    echo "FAIL: host CA path leaked into container command"; exit 1
fi

# The local create path must remain reachable without the printed-once admin key.
grep -q "nxs_" deploy/firekeep-admin || { echo "FAIL: local nxs_ mint path missing"; exit 1; }
grep -q "BOOTSTRAP_REDIS_CMD" deploy/firekeep-admin || { echo "FAIL: redis override missing"; exit 1; }

# Single-product conversion: the licence subcommands are retired. Their
# reappearance would mean the entitlement system grew back — fail on it.
if grep -qE 'licence|fk_lic_v1' deploy/firekeep-admin; then
    echo "FAIL: retired licence subcommands resurfaced in firekeep-admin"; exit 1
fi
if bash deploy/firekeep-admin licence status >/dev/null 2>&1; then
    echo "FAIL: 'firekeep-admin licence' dispatched instead of failing usage"; exit 1
fi

# keys audit (2026-10-04): read-only classifier. It must dispatch, refuse to
# run blind, and know every scope auth.keys knows — a scope missing from its
# lists would be reported as "unknown" on every key that holds it.
AUDIT_OUT="$(FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin keys audit)"
echo "$AUDIT_OUT" | grep -q "AUDIT (local Redis DB 7, read-only)" || {
    echo "FAIL: keys audit dispatch missing"; exit 1;
}
if BOOTSTRAP_REDIS_CMD=false bash deploy/firekeep-admin keys audit >/dev/null 2>&1; then
    echo "FAIL: keys audit with no Redis should exit nonzero"; exit 1
fi
SERVICE_ONLY_LINE="$(grep -E "^SERVICE_ONLY_SCOPES='" deploy/firekeep-admin)"
printf '%s\n' "$SERVICE_ONLY_LINE" | "$PYTHON_BIN" -c '
import json, sys
literal = sys.stdin.read().split("=", 1)[1].strip().strip("\x27")
from auth.keys import SERVICE_ONLY_SCOPES
got = set(json.loads(literal))
assert got == set(SERVICE_ONLY_SCOPES), f"SERVICE_ONLY_SCOPES drifted: {got} != {set(SERVICE_ONLY_SCOPES)}"
'
# The audit is read-only by construction: no write verb appears in it.
AUDIT_BODY="$(sed -n '/^keys_audit()/,/^}/p' deploy/firekeep-admin)"
printf '%s\n' "$AUDIT_BODY" | grep -q 'rcli HGET' || { echo "FAIL: audit body not found"; exit 1; }
if printf '%s\n' "$AUDIT_BODY" | grep -E 'rcli (HSET|SET|ZADD|DEL|ZREM|EXPIRE|HDEL|HSETNX)\b'; then
    echo "FAIL: keys audit issues a Redis write"; exit 1
fi

# members (2026-10-05, THREAT-MODEL §5.17): remove/restore/list dispatch to
# the shared Python implementation inside cortex-api, never a bash port.
for sub in "list" "remove member-abc" "restore member-abc"; do
    # shellcheck disable=SC2086
    MEMBERS_OUT="$(FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin members $sub)"
    echo "$MEMBERS_OUT" | grep -q "cortex-api python -m app.members.admin ${sub}" || {
        echo "FAIL: members ${sub} dispatch wrong: $MEMBERS_OUT"; exit 1;
    }
done
for bad in "" "remove" "remove a b" "remove bad*id" "purge member-abc"; do
    # shellcheck disable=SC2086
    if FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin members $bad >/dev/null 2>&1; then
        echo "FAIL: 'members ${bad}' should exit nonzero"; exit 1
    fi
done
TMP_ENV="$(mktemp)"
printf 'AUTH_ENABLED=true\nBIND_ADDR=127.0.0.1\nVPS_IP=203.0.113.9\n' > "$TMP_ENV"
MEMBER_INVITE_OUT="$(ENV_FILE="$TMP_ENV" FIREKEEP_ADMIN_DRY_RUN=1 USER=root bash deploy/firekeep-admin invite --member member-abc --json)"
echo "$MEMBER_INVITE_OUT" | grep -q -- "--member-id member-abc" || {
    echo "FAIL: invite --member not passed to mint"; echo "$MEMBER_INVITE_OUT"; rm -f "$TMP_ENV"; exit 1;
}
if ENV_FILE="$TMP_ENV" FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin invite --member 'bad id' >/dev/null 2>&1; then
    echo "FAIL: invite --member with a malformed id should exit nonzero"; rm -f "$TMP_ENV"; exit 1
fi
rm -f "$TMP_ENV"

# memory revert / revert-undo (docs/THREAT-MODEL.md §5.19): dispatch, the
# exact REST body, dry run unless --apply, and refusal of malformed input
# BEFORE anything is sent.
REVERT_OUT="$(FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin memory revert \
    --credential 0123456789abcdef --since 2026-10-05T10:00:00+00:00 2>/dev/null)"
echo "$REVERT_OUT" | "$PYTHON_BIN" -c '
import json, sys
lines = sys.stdin.read().splitlines()
assert lines[0] == "POST http://localhost:8100/admin/memory/revert", lines[0]
body = json.loads(lines[1])
assert body == {"credential_id": "0123456789abcdef",
                "since": "2026-10-05T10:00:00+00:00", "apply": False}, body
' || { echo "FAIL: memory revert dry-run body"; echo "$REVERT_OUT"; exit 1; }
APPLY_OUT="$(FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin memory revert \
    --credential 0123456789abcdef --since 2026-10-05T10:00:00Z \
    --until 2026-10-05T12:00:00+02:00 --apply 2>/dev/null)"
echo "$APPLY_OUT" | grep -q '"until": "2026-10-05T12:00:00+02:00", "apply": true}' \
    || { echo "FAIL: memory revert --until/--apply not threaded"; echo "$APPLY_OUT"; exit 1; }
UNDO_OUT="$(FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin memory revert-undo \
    --revert-id 0123456789abcdef0123456789abcdef --apply)"
echo "$UNDO_OUT" | grep -q "POST http://localhost:8100/admin/memory/revert/undo" \
    && echo "$UNDO_OUT" | grep -q '"revert_id": "0123456789abcdef0123456789abcdef", "apply": true' \
    || { echo "FAIL: memory revert-undo dispatch"; echo "$UNDO_OUT"; exit 1; }
for bad in \
    "revert --credential 'not hex' --since 2026-10-05T10:00:00+00:00" \
    "revert --credential 0123456789abcdef --since 2026-10-05T10:00:00" \
    "revert --credential 0123456789abcdef --since yesterday" \
    "revert --since 2026-10-05T10:00:00+00:00" \
    "revert-undo --revert-id abc" \
    "purge --credential 0123456789abcdef"; do
    # shellcheck disable=SC2086
    if eval FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin memory $bad >/dev/null 2>&1; then
        echo "FAIL: memory $bad should exit nonzero"; exit 1
    fi
done
grep -q 'printf .X-API-Key: %s' deploy/firekeep-admin \
    || { echo "FAIL: memory_api must pass the admin key on stdin, not argv"; exit 1; }

# vault-password (2026-12-22): set on this host only, never as an argument.
VAULT_OUT="$(FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin vault-password set < /dev/null)"
[ "$VAULT_OUT" = "docker compose exec -T cortex-api python -m vault.admin set-password --stdin " ] \
    || { echo "FAIL: vault-password set dispatch: $VAULT_OUT"; exit 1; }
for bad in "" "show" "set hunter2"; do
    # shellcheck disable=SC2086
    if FIREKEEP_ADMIN_DRY_RUN=1 bash deploy/firekeep-admin vault-password $bad >/dev/null 2>&1; then
        echo "FAIL: 'vault-password ${bad}' should exit nonzero"; exit 1
    fi
done

# Every Redis call must go through rcli (stdin closed). `docker compose exec`
# reads stdin, so a direct "${REDIS[@]}" call inside a `while read` loop eats
# the loop's input and the loop stops after one record (2026-10-04, live VPS).
for f in deploy/firekeep-admin deploy/bootstrap-keys.sh; do
    direct="$(grep -nF '"${REDIS[@]}"' "$f" | grep -vE '^[0-9]+:(rcli\(\) \{|#)' || true)"
    [ -z "$direct" ] || { echo "FAIL: $f calls \"\${REDIS[@]}\" directly, bypassing rcli:"; echo "$direct"; exit 1; }
    grep -qE '^rcli\(\) \{ "\$\{REDIS\[@\]\}" "\$@" < /dev/null; \}$' "$f" \
        || { echo "FAIL: $f has no stdin-closed rcli helper"; exit 1; }
done

echo "PASS: firekeep-admin create/revoke/invite/audit/members/memory/vault-password dispatch + scope sync + fail-fast"
