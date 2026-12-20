"""`resource_id` must accept the paths the pre-edit hook actually sends.

WHY THIS EXISTS. `_normalize_resource_id` validated against `_validate_name`'s
charset — `[a-zA-Z0-9._-]` — which is right for a channel or an agent id and
wrong for a FILE PATH. Two consequences, both proven live:

  * every Windows absolute path was rejected, because of the drive-letter
    colon: `relay_lease(resource_id="E:\\Documents\\...\\main.py")` returned
    `{"error": "Invalid resource_id: ...", "status": "unavailable"}`;
  * so was any path containing a space, on every OS.

The consumer is what makes that fatal rather than merely inconvenient.
`client/firekeep_client/hooks/pre_tool.py` computes its resource_id as
`os.path.normpath(file_path).replace("\\\\", "/")`, i.e. exactly the string
above, and then tests `lease.get("held")`. `"held"` is absent from an error
dict, so the test was falsy, the edit was allowed, no warning printed and no
failure logged — indistinguishable from "nobody holds this file". The lease
coordination gate therefore could not fire at all on Windows.

These tests pin the charset at the boundary the hook uses, not at
`_validate_name`, which must stay narrow for channel/agent names.
"""

from __future__ import annotations

import pytest

from app.mcp_server import _VALID_RESOURCE_ID, _normalize_resource_id, _validate_name


class TestResourceIdAcceptsRealPaths:
    def test_windows_absolute_path(self):
        """The exact string pre_tool._resource_id produces on Windows."""
        assert _normalize_resource_id(
            "E:\\Documents\\Projects\\Firekeep\\cortex\\app\\main.py"
        ) == "E:.Documents.Projects.Firekeep.cortex.app.main.py"

    def test_path_containing_a_space(self):
        """Not Windows-specific — 'docs/my notes.md' failed on every OS."""
        assert _normalize_resource_id("docs/my notes.md") == "docs.my notes.md"

    def test_posix_absolute_path_still_works(self):
        """No regression on the shape that always worked."""
        assert _normalize_resource_id("/srv/app/main.py") == "srv.app.main.py"


class TestResourceIdStillRefusesTheDangerousShapes:
    def test_path_traversal_still_refused(self):
        with pytest.raises(ValueError, match="path traversal"):
            _normalize_resource_id("../../etc/passwd")

    def test_empty_still_refused(self):
        with pytest.raises(ValueError, match="must not be empty"):
            _normalize_resource_id("   ")

    def test_a_bare_slash_is_empty_not_a_lease_on_the_hash_of_nothing(self):
        with pytest.raises(ValueError, match="must not be empty"):
            _normalize_resource_id("/")

    @pytest.mark.parametrize("bad", ["a\nb", "a\x00b", "a\tb", "a\x7fb"])
    def test_control_characters_still_refused(self, bad):
        with pytest.raises(ValueError, match="control characters"):
            _normalize_resource_id(bad)

    def test_absurd_length_still_refused(self):
        """The id is hashed, so its length is work a caller can make us do."""
        with pytest.raises(ValueError, match="longer than"):
            _normalize_resource_id("a" * 4097)

    @pytest.mark.parametrize("raw", ["a{b}", "a*b", "a?b", "a[b]", "x" * 4096])
    def test_no_glob_or_brace_ever_reaches_the_redis_key(self, raw):
        """Canonicalising must not become 'anything goes' in the KEY.

        These used to be refused. They are accepted now, but the id that is
        concatenated into `nr:lease:<id>` is still drawn from the narrow
        charset and still at most 200 chars — which was the point of refusing.
        """
        assert _VALID_RESOURCE_ID.match(_normalize_resource_id(raw))


class TestResourceIdCanonicalisesWhatDoesNotFit:
    """WHY THIS EXISTS. Colon and space were not the end of it. One Windows
    workstation logged 131 refused pre-edit lease checks in six weeks
    (2026-11-09..12-20): paths over 200 chars (an agent scratch workspace) and
    filenames with an ordinary character outside the set (`@`). The hook fails
    open, so each was an edit made with the coordination gate off. Both strings
    below follow the shapes in that log.
    """

    SCRATCH = (
        "C:.Users.someone.AppData.Local.Claude-Data.claude_pzs8sxrjxfjjc."
        "scratch-workspaces.a1f4ebce-2ec7-417a-af05-19245bf83814."
        "771fdfc6-4443-46e2-8e3e-caa6612a65a2.scratch-2026-12-06-7c60e4."
        "make_wedge_project.py"
    )
    PRESET = "E:.Projects.presets.H3C.Overture High Speed TPU @BBL H3C.json"

    def test_the_two_logged_shapes_are_accepted(self):
        assert len(self.SCRATCH) > 200
        for raw in (self.SCRATCH, self.PRESET):
            rid = _normalize_resource_id(raw)
            assert _VALID_RESOURCE_ID.match(rid), rid

    def test_the_filename_survives_so_a_human_can_read_it(self):
        assert "make_wedge_project.py.sha256-" in _normalize_resource_id(self.SCRATCH)
        assert "TPU _BBL H3C.json.sha256-" in _normalize_resource_id(self.PRESET)

    def test_same_path_same_id_whatever_separator_the_caller_used(self):
        """The hook sends dots, an agent calling relay_lease sends a path."""
        as_path = self.PRESET.replace(".", "/", 5).replace("E:/", "E:\\", 1)
        assert as_path != self.PRESET
        assert _normalize_resource_id(as_path) == _normalize_resource_id(
            as_path.replace("\\", "/")
        )
        assert (_normalize_resource_id("E:\\a\\b @c.json")
                == _normalize_resource_id("E:/a/b @c.json")
                == _normalize_resource_id("E:.a.b @c.json"))

    def test_paths_sharing_a_long_tail_do_not_share_a_lease(self):
        tail = "x" * 250
        assert _normalize_resource_id("one/" + tail) != _normalize_resource_id("two/" + tail)

    def test_characters_folded_to_the_same_tail_do_not_collide(self):
        """`@` and `#` both print as `_` in the tail; the digest tells them apart."""
        assert _normalize_resource_id("a@b") != _normalize_resource_id("a#b")

    def test_idempotent_so_an_echoed_resource_id_releases_the_same_lease(self):
        once = _normalize_resource_id(self.SCRATCH)
        assert _normalize_resource_id(once) == once

    def test_exactly_200_safe_chars_is_untouched(self):
        """The boundary: what fitted before is byte-identical now, so no lease
        taken before the upgrade is orphaned by it."""
        assert _normalize_resource_id("a" * 200) == "a" * 200
        assert _normalize_resource_id("a" * 201) != "a" * 201

    def test_non_ascii_filenames_are_accepted(self):
        assert _VALID_RESOURCE_ID.match(_normalize_resource_id("docs/résumé (final).md"))


class TestNameValidationUnchanged:
    def test_channel_and_agent_names_stay_narrow(self):
        """The widened charset is scoped to resource_id ONLY.

        A channel or agent id has no reason to contain a colon or a space, and
        widening `_validate_name` would have loosened every one of its ~15
        other call sites for a defect that belongs to one of them.
        """
        with pytest.raises(ValueError, match="Invalid channel"):
            _validate_name("has spaces", "channel")
        with pytest.raises(ValueError, match="Invalid agent_id"):
            _validate_name("agent:1", "agent_id")
