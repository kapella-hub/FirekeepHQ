"""Dashboard Vault tab — filter and a reveal that stays inside the card.

Reported 2026-10-03: the vault had no search, and Reveal drew the value as a
`white-space:nowrap` tooltip beside the button, so a long token ran off the
right edge (the user had to scroll sideways) and vanished after 5 s. Layout was
measured in a real browser at 800-1920 px wide (no horizontal overflow in the
list); these assertions pin the pieces that made that true so a refactor can't
quietly bring the tooltip back.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = ROOT / "dashboard" / "index.html"


def _src() -> str:
    return HTML.read_text(encoding="utf-8")


def test_vault_has_a_filter_over_key_category_description_and_tags():
    src = _src()
    assert 'id="vaultSearch"' in src and 'id="vaultSearchCount"' in src
    assert "function vaultSecretMatches(" in src
    assert ".concat(secret.tags || [])" in src
    # The filter re-renders from the cached list; it must not refetch per keystroke.
    assert "$('vaultSearch').addEventListener('input', renderVaultSecrets)" in src


def test_reveal_opens_a_wrapping_row_not_a_nowrap_tooltip():
    src = _src()
    vault_js = src[src.index("function toggleVaultReveal("):src.index("function hideVaultReveal(")]
    assert "vault-reveal-row" in vault_js and "colspan: tr.children.length" in vault_js
    assert "white-space:nowrap;z-index:10" not in src
    assert "className: 'vault-reveal-value', textContent: String(data.value)" in vault_js, \
        "the secret must be set as text, never as HTML"
    css = src[src.index(".vault-reveal-value {"):]
    css = css[:css.index("}")]
    assert "overflow-wrap: anywhere" in css and "white-space: pre-wrap" in css


def test_revealed_value_stays_long_enough_to_copy():
    src = _src()
    assert "var VAULT_REVEAL_MS = 30000;" in src
    assert "vaultCopy(String(data.value)" in src


def test_every_copy_button_survives_plain_http():
    """navigator.clipboard is undefined outside a secure context, and the
    dashboard is routinely served over plain http on a LAN/tailnet IP -- where
    every Copy button used to throw silently. All copies go through copyText(),
    which is the only place allowed to touch navigator.clipboard and which falls
    back to execCommand('copy')."""
    src = _src()
    assert src.count("navigator.clipboard.writeText(") == 1
    helper = src[src.index("function copyText(text)"):]
    helper = helper[:helper.index("\nfunction copyFailed")]
    assert "window.isSecureContext" in helper
    assert "navigator.clipboard.writeText(text)" in helper
    assert "document.execCommand('copy')" in helper
    for button in ("deviceInviteCommand", "memberInviteCommand"):
        assert f"copyText($('{button}').textContent)" in src


def test_vault_layout_gives_the_list_room_and_lets_it_shrink():
    src = _src()
    assert '<div class="two-col section vault-layout">' in src
    assert ".two-col.vault-layout { grid-template-columns: minmax(0, 2fr) minmax(0, 1fr); }" in src
    assert ".two-col.vault-layout > * { min-width: 0; }" in src


def test_the_vault_tab_never_builds_html_from_text():
    """Names, notes, agents and paths there are written by agents, and script on this page could take the unlock."""
    src = _src()
    vault_js = src[src.index("var VAULT_STATUS = {"):src.index("$('vaultStoreForm').addEventListener")]
    assert "innerHTML" not in vault_js and "onclick=" not in vault_js


def test_text_inside_a_click_handler_is_escaped_for_script_too():
    """The browser undoes HTML escaping before it runs the handler, so esc() alone lets a quote end the argument."""
    handlers = [line for line in _src().splitlines() if 'onclick="' in line and "\\'' + " in line]
    assert len(handlers) > 10, "looking for the wrong thing"
    assert [line.strip()[:120] for line in handlers if re.search(r"[(,]\\'' \+ (?!(?:escJs|procAttr|apAttr)\()", line)] == []


def test_replay_and_evals_escape_what_agents_wrote():
    src = _src()
    part = src[src.index("function loadReplayTimeline()"):src.index("// ===================== EVALS")]
    for field in ("ev.event_type", "f.event_type", "detail", "k"):
        assert f"+ {field} +" not in part, f"{field} goes into the page unescaped"
    for field in ("ev.trigger", "ev.session_id.substring(0,12)"):
        assert f"+ {field} +" not in src


def test_every_reason_and_every_kind_of_activity_has_words():
    src = _src()

    def words(name):
        block = src[src.index(f"var {name} = {{"):]
        return set(re.findall(r"(\w+): '", block[:block.index("\n};")]))
    exchange = (ROOT / "vault" / "exchange.py").read_text(encoding="utf-8")
    says = exchange[exchange.index("_SAYS = {"):]
    reasons = set(re.findall(r'^    "(\w+)": \(\d', says[:says.index("\n}\n")], re.M)) | {"raw_read"}
    assert len(reasons) > 15 and reasons <= words("VAULT_WHY")
    kinds = set()
    for file in [*(ROOT / "vault").glob("*.py"), ROOT / "cortex" / "app" / "ops_backups.py"]:
        text = file.read_text(encoding="utf-8")
        for call in re.findall(r"activity\.record\([^,]+, ([^,)]+)", text):
            kinds |= set(re.findall(r'"(\w+)"', call))
    # Reading a value is recorded under the reason it was allowed, which _raw_allowed returns.
    api = (ROOT / "vault" / "api.py").read_text(encoding="utf-8")
    allowed = api[api.index("async def _raw_allowed("):]
    kinds |= set(re.findall(r'return "(\w+)"', allowed[:allowed.index("\n    @router")]))
    assert {"used", "revealed", "stored", "unlock_failed"} <= kinds
    assert kinds - {"refused"} <= words("VAULT_DID")


def test_no_other_site_can_frame_the_dashboard():
    conf = (ROOT / "dashboard" / "nginx.conf.template").read_text(encoding="utf-8")
    assert "frame-ancestors 'none'" in conf and "object-src 'none'" in conf
