import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telethon.errors import FloodWaitError

import mtproto

U_ID = 557
ANSWER = SimpleNamespace(
    full_user=SimpleNamespace(
        profile_photo=None, personal_channel_id=None, about="bio", stargifts_count=0
    ),
    chats=[],
)
UNKNOWN = ValueError("Could not find the input entity")
FLOOD = FloodWaitError(request=None, capture=11)


async def ask(answers, callers=1, connected=True):
    """Call get_profile `callers` times at once. Return results, number of requests and the sleep mock."""
    client = AsyncMock(side_effect=answers)
    client.is_connected = MagicMock(return_value=connected)
    mtproto.get_profile.cache_clear()
    with (
        patch("mtproto.client", client),
        patch("mtproto.GetFullUserRequest", MagicMock()),
        patch("mtproto.asyncio.sleep", AsyncMock()) as sleep,
    ):
        results = await asyncio.gather(*(mtproto.get_profile(U_ID) for _ in range(callers)))
    mtproto.get_profile.cache_clear()
    return results, client.await_count, sleep


@pytest.mark.asyncio
async def test_first_answer_needs_no_retry():
    results, requests, sleep = await ask([ANSWER])
    assert results[0]["bio"] == "bio"
    assert requests == 1
    sleep.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [UNKNOWN, asyncio.TimeoutError()])
async def test_retry_after_failure(error):
    results, requests, sleep = await ask([error, ANSWER])
    assert results[0]["bio"] == "bio"
    assert requests == 2
    sleep.assert_awaited_once_with(2)


@pytest.mark.asyncio
async def test_only_one_retry():
    results, requests, _ = await ask([UNKNOWN, UNKNOWN, ANSWER])
    assert results == [None]
    assert requests == 2


@pytest.mark.asyncio
async def test_no_retry_on_flood():
    results, requests, _ = await ask([FLOOD, ANSWER])
    assert results == [None]
    assert requests == 1


@pytest.mark.asyncio
async def test_simultaneous_checks_share_the_retry():
    results, requests, _ = await ask([UNKNOWN, ANSWER], callers=5)
    assert [r["bio"] for r in results] == ["bio"] * 5
    assert requests == 2


@pytest.mark.asyncio
async def test_not_connected():
    results, requests, _ = await ask([ANSWER], connected=False)
    assert results == [None]
    assert requests == 0
