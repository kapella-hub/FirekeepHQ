"""The vault password, the unlock it grants, and who a stand-in answers to."""
import asyncio

import fakeredis.aioredis
import pytest

from vault import activity, human, standins

PW = "correct horse battery"


@pytest.fixture
def r():
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


class TestPassword:
    @pytest.mark.asyncio
    async def test_unlock_works_for_the_credential_that_asked_and_no_other(self, r):
        await human.set_from_host(r, PW)
        token = await human.unlock(r, PW, "dash")
        assert await human.is_unlocked(r, token, "dash")
        assert not await human.is_unlocked(r, token, "agent")
        assert not await human.is_unlocked(r, None, "dash")
        assert not await human.is_unlocked(r, "guess", "dash")

    @pytest.mark.asyncio
    async def test_nothing_readable_is_stored(self, r):
        await human.set_from_host(r, PW)
        token = await human.unlock(r, PW, "dash")
        everything = [await r.get(k) for k in await r.keys("*") if await r.type(k) == "string"]
        everything += await r.keys("*")
        assert not any(PW in str(v) or token in str(v) for v in everything)

    @pytest.mark.asyncio
    async def test_a_reset_from_the_host_ends_a_lockout_and_open_unlocks(self, r):
        await human.set_from_host(r, PW)
        token = await human.unlock(r, PW, "dash")
        for _ in range(human.MAX_TRIES + 1):
            with pytest.raises(human.PasswordError):
                await human.unlock(r, "wrong wrong wrong", "dash")
        await human.set_from_host(r, "a brand new one")
        assert not await human.is_unlocked(r, token, "dash")
        assert await human.unlock(r, "a brand new one", "dash")

    @pytest.mark.asyncio
    async def test_short_passwords_are_refused(self, r):
        with pytest.raises(human.PasswordError, match="10"):
            await human.set_from_host(r, "short")

    @pytest.mark.asyncio
    async def test_five_wrong_tries_lock_out_even_the_right_one(self, r):
        await human.set_from_host(r, PW)
        for _ in range(human.MAX_TRIES):
            with pytest.raises(human.PasswordError):
                await human.unlock(r, "wrong wrong wrong", "dash")
        with pytest.raises(human.LockedOut):
            await human.unlock(r, PW, "someone-else")
        assert 0 < await r.ttl("vault:unlock_tries") <= human.LOCKOUT_SECONDS

    @pytest.mark.asyncio
    async def test_guessing_in_parallel_gets_no_extra_tries(self, r):
        await human.set_from_host(r, PW)
        results = await asyncio.gather(
            *(human.unlock(r, f"wrong guess {i}", "dash") for i in range(20)), return_exceptions=True)
        assert sum(not isinstance(x, human.LockedOut) for x in results) == human.MAX_TRIES

    @pytest.mark.asyncio
    async def test_changing_it_needs_the_old_one_and_ends_open_unlocks(self, r):
        await human.set_from_host(r, PW)
        token = await human.unlock(r, PW, "dash")
        with pytest.raises(human.PasswordError):
            await human.change(r, "not the old one", "a brand new one")
        await human.change(r, PW, "a brand new one")
        assert not await human.is_unlocked(r, token, "dash")
        assert await human.unlock(r, "a brand new one", "dash")

    @pytest.mark.asyncio
    async def test_unlocks_run_out(self, r):
        await human.set_from_host(r, PW)
        await human.unlock(r, PW, "dash")
        [name] = await r.keys("vault:unlock:*")
        assert 0 < await r.ttl(name) <= human.UNLOCK_SECONDS


class TestStandIns:
    @pytest.mark.asyncio
    async def test_only_the_credential_it_was_issued_to(self, r):
        s, _ = await standins.issue(r, key="k", credential_id="c1", member_id="m")
        assert (await standins.resolve(r, s, "c1"))["secret"] == "k"
        for other in ("c2", "", None):
            with pytest.raises(standins.StandInError) as e:
                await standins.resolve(r, s, other)
            assert e.value.reason == "other_device"

    @pytest.mark.asyncio
    async def test_expired_is_not_the_same_answer_as_unknown(self, r, monkeypatch):
        s, expires = await standins.issue(r, key="k", credential_id="c1", member_id="m", seconds=60)
        monkeypatch.setattr(standins.time, "time", lambda: expires)
        with pytest.raises(standins.StandInError) as e:
            await standins.resolve(r, s, "c1")
        assert e.value.reason == "expired"
        with pytest.raises(standins.StandInError) as e:
            await standins.resolve(r, standins.PREFIX + "made-up", "c1")
        assert e.value.reason == "unknown"

    @pytest.mark.asyncio
    async def test_the_stand_in_itself_is_not_stored(self, r):
        s, _ = await standins.issue(r, key="k", credential_id="c1", member_id="m")
        for name in await r.keys("*"):
            assert s not in name and s not in await r.get(name)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("seconds", [0, 59, standins.MAX_SECONDS + 1])
    async def test_lifetime_has_limits(self, r, seconds):
        with pytest.raises(ValueError):
            await standins.issue(r, key="k", credential_id="c1", member_id="m", seconds=seconds)


class TestActivity:
    @pytest.mark.asyncio
    async def test_newest_first_filtered_and_capped(self, r, monkeypatch):
        monkeypatch.setattr(activity, "KEEP", 3)
        for i in range(5):
            await activity.record(r, "used", key="k", identity={"member_id": "m"}, status=200 + i)
        await activity.record(r, "used", key="other", status=299)
        assert [x["status"] for x in await activity.recent(r)] == [299, 204, 203, 202]
        assert [x["status"] for x in await activity.recent(r, key="k", limit=2)] == [204, 203]

    @pytest.mark.asyncio
    async def test_one_secret_cannot_push_out_what_happened_to_another(self, r, monkeypatch):
        monkeypatch.setattr(activity, "KEEP", 5)
        await activity.record(r, "read_by_exception", key="ssh")
        for _ in range(50):
            await activity.record(r, "read_by_exception", key="harmless")
        assert [x["secret"] for x in await activity.recent(r)].count("ssh") == 1

    @pytest.mark.asyncio
    async def test_how_a_use_ended_is_shown_with_it(self, r):
        first = await activity.record(r, "used", key="k", path="/1")
        second = await activity.record(r, "used", key="k", path="/2")
        await activity.record(r, "used", key="k", path="/3")
        await activity.outcome(r, second, key="k", status=200)
        await activity.outcome(r, first, key="k", reason="left")
        assert [(x["path"], x.get("status"), x.get("reason")) for x in await activity.recent(r)] == \
            [("/3", None, None), ("/2", 200, None), ("/1", None, "left")]

    @pytest.mark.asyncio
    async def test_the_end_of_a_long_path_is_not_cut_off(self, r):
        await activity.record(r, "used", key="k", path="/v1/" + "a" * 500 + "/admin/keys")
        path = (await activity.recent(r))[0]["path"]
        assert path.startswith("/v1/aaa") and path.endswith("/admin/keys") and len(path) == 200

    @pytest.mark.asyncio
    async def test_control_characters_cannot_forge_a_row(self, r):
        await activity.record(r, "used", key="k", path="/a\n{\"what\":\"fake\"}")
        [row] = await activity.recent(r)
        assert "\n" not in row["path"] and row["what"] == "used"

    @pytest.mark.asyncio
    async def test_a_required_record_that_fails_stops_the_action(self):
        class Down:
            def pipeline(self):
                raise ConnectionError("redis://user:pw@host")
        await activity.record(Down(), "used")
        with pytest.raises(RuntimeError) as e:
            await activity.record(Down(), "revealed", required=True)
        assert "pw@host" not in str(e.value)

    @pytest.mark.asyncio
    async def test_alerts_once_an_hour_each(self, r):
        assert await activity.first_this_hour(r, "a", "wrong_host")
        assert not await activity.first_this_hour(r, "a", "wrong_host")
        assert await activity.first_this_hour(r, "a", "locked")
