"""What a secret may be used for. A rule that can be walked around is not a rule."""
import pytest

from vault.presets import PRESETS
from vault.rules import Rules, RulesError, check_request, normal_host, parse_rules


def _web(**kw):
    return parse_rules({"use": "web", "hosts": ["api.example.com"], **kw}, key="k", value="longenough")


class TestParsing:
    def test_defaults(self):
        r = _web()
        assert isinstance(r, Rules)
        assert r.slot == {"kind": "header", "header": "Authorization", "prefix": "Bearer "}
        assert r.per_hour == 600 and not r.internal

    def test_locked_needs_nothing_else(self):
        assert parse_rules({"use": "locked"}, key="k", value="short").use == "locked"

    def test_the_owners_exception_fits_secrets_that_are_not_web_keys(self):
        key = "-----BEGIN KEY-----\nabc\n-----END KEY-----"
        assert parse_rules({"use": "raw"}, key="ssh", value=key).use == "raw"

    def test_web_needs_a_host(self):
        with pytest.raises(RulesError, match="website"):
            parse_rules({"use": "web"}, key="k", value="longenough")

    def test_a_short_value_cannot_be_hidden_so_cannot_be_web(self):
        with pytest.raises(RulesError, match="8"):
            parse_rules({"use": "web", "hosts": ["a.example"]}, key="k", value="short")

    def test_a_connector_key_takes_no_rules(self):
        with pytest.raises(RulesError, match="maildex"):
            parse_rules({"use": "locked"}, key="maildex.acct", value="longenough")

    @pytest.mark.parametrize("host", [
        "*.example.com", "https://api.example.com", "api.example.com/path", "user@api.example.com",
        "", "api example.com", "api.example.com:0", "api.example.com:99999", "a..b", "exa\r\nmple.com",
    ])
    def test_hosts_are_exact_names(self, host):
        with pytest.raises(RulesError):
            _web(hosts=[host])

    @pytest.mark.parametrize("header", [
        "X-API-Key\r\nEvil", "Host", "Content-Length", "Transfer-Encoding", "Connection", "Cookie", "",
        "X-Firekeep-Stand-In",
    ])
    def test_the_slot_cannot_be_a_header_that_breaks_the_request(self, header):
        with pytest.raises(RulesError):
            _web(slot={"kind": "header", "header": header, "prefix": ""})

    def test_unknown_fields_are_refused_not_ignored(self):
        """A misspelt `blok` must not silently mean "nothing is blocked"."""
        with pytest.raises(RulesError, match="blok"):
            _web(blok=["DELETE /"])

    def test_round_trip(self):
        r = _web(block=["DELETE /"], per_hour=5)
        assert parse_rules(r.to_dict(), key="k", value="longenough") == r

    @pytest.mark.parametrize("name", sorted(PRESETS))
    def test_every_preset_is_valid(self, name):
        preset = {k: v for k, v in PRESETS[name].items() if k != "label"}
        assert parse_rules({"use": "web", **preset}, key="k", value="longenough").hosts


class TestHosts:
    def test_case_dot_and_default_port_do_not_matter(self):
        assert normal_host("API.Example.com.") == normal_host("api.example.com:443") == "api.example.com"

    def test_another_port_is_another_host(self):
        assert normal_host("api.example.com:8443") == "api.example.com:8443"


class TestRequests:
    def test_allowed(self):
        assert check_request(_web(), "api.example.com", "GET", "/v1/models") is None

    def test_only_a_web_secret_goes_through_the_exchange(self):
        assert check_request(parse_rules({"use": "raw", "hosts": ["api.example.com"]}, key="k", value="x"),
                             "api.example.com", "GET", "/") == "locked"

    def test_locked_beats_everything(self):
        assert check_request(parse_rules({"use": "locked"}, key="k", value="x"), "a", "GET", "/") == "locked"

    @pytest.mark.parametrize("host", ["evil.com", "api.example.com.evil.com", "example.com", "api.example.com:8443"])
    def test_wrong_host(self, host):
        assert check_request(_web(), host, "GET", "/") == "wrong_host"

    @pytest.mark.parametrize("path", [
        "/keys", "/keys/", "/keys/new", "/%6beys", "/%6Beys/new", "/KEYS",
    ])
    def test_a_blocked_path_stays_blocked_however_it_is_written(self, path):
        assert check_request(_web(block=["POST /keys"]), "api.example.com", "POST", path) == "blocked_path"

    @pytest.mark.parametrize("path", [
        "/v1/../keys", "/v1/%2e%2e/keys", "/v1/%2E./keys", "/v1/..%2fkeys", "/v1%2fkeys", "//keys", "/v1//keys",
        "/v1/./keys", "/v1\\keys", "/v1/%5ckeys", "/v1/%252e%252e/keys", "/keys%00", "/ke\nys", "/%zz", "keys",
        "/v1/..;/keys", "/keys;x=1",
    ])
    def test_a_path_with_two_readings_is_refused(self, path):
        assert check_request(_web(block=["POST /keys"]), "api.example.com", "POST", path) == "unclear_path"

    @pytest.mark.parametrize("path", ["/repos/a%20b/c", "/projects/group%2Fname", "/a//b"])
    def test_without_path_rules_there_is_nothing_to_walk_around(self, path):
        assert check_request(_web(), "api.example.com", "GET", path) is None

    @pytest.mark.parametrize("path", ["/v1/x/../admin", "/v1/x/%2e%2E/admin", "/v1/x%2f..%2fadmin", "/v1/x/..;a=b/admin",
                                      "/v1/x\\..\\admin", "/./a"])
    def test_stepping_back_is_refused_even_without_limits(self, path):
        """Nothing to walk around, but the owner would read one place and the request go to another."""
        assert check_request(_web(), "api.example.com", "GET", path) == "unclear_path"

    @pytest.mark.parametrize("path", ["keys", "/a b", "/a\r\nX: y", "/a?b", "/a#b", "/\u00e9"])
    def test_a_path_that_could_break_the_request_is_always_refused(self, path):
        assert check_request(_web(), "api.example.com", "GET", path) == "unclear_path"

    def test_an_allowed_path_is_matched_exactly(self):
        assert check_request(_web(allow=["GET /v1"]), "api.example.com", "GET", "/V1/x") == "blocked_path"

    def test_a_prefix_ends_at_a_slash(self):
        r = _web(block=["* /keys"])
        assert check_request(r, "api.example.com", "GET", "/keyserver") is None

    def test_block_wins_over_allow(self):
        r = _web(allow=["* /v1"], block=["DELETE /v1"])
        assert check_request(r, "api.example.com", "GET", "/v1/x") is None
        assert check_request(r, "api.example.com", "DELETE", "/v1/x") == "blocked_path"
        assert check_request(r, "api.example.com", "GET", "/v2") == "blocked_path"

    @pytest.mark.parametrize("method", ["CONNECT", "TRACE", "OPTIONS", "get", "FOO"])
    def test_only_ordinary_methods(self, method):
        assert check_request(_web(), "api.example.com", method, "/") == "method"


@pytest.mark.parametrize("path", ["/v1/keys", "/v1/keys/1", "/v1/keys.json", "/v1/keys%20", "/v1/keys.", "/V1/Keys:batch",
                                  "/v1/%6Beys.json"])
def test_a_block_covers_what_a_framework_may_read_as_the_same_place(path):
    rules = parse_rules({"use": "web", "hosts": ["a.example"], "block": ["* /v1/keys"]}, key="k", value="x" * 20)
    assert check_request(rules, "a.example", "GET", path) == "blocked_path"
    assert check_request(rules, "a.example", "GET", "/v1/keysets") is None


def test_letters_that_only_look_the_same_are_unclear():
    rules = parse_rules({"use": "web", "hosts": ["a.example"], "block": ["* /v1/keys"]}, key="k", value="x" * 20)
    assert check_request(rules, "a.example", "GET", "/v1/%EF%BD%8Beys") == "unclear_path"


def test_the_encrypted_port_cannot_be_named_for_an_unencrypted_connection():
    with pytest.raises(RulesError):
        parse_rules({"use": "web", "hosts": ["nas:443"], "internal": True, "plain_http": True}, key="k", value="x" * 20)
