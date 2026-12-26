from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import filters as fl


def answer(text):
    response = MagicMock(is_success=True)
    response.json.return_value = {"choices": [{"message": {"content": text}}]}
    return response


@pytest.fixture
def post():
    """Fake AI: set post.side_effect to the list of answers."""
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.post = AsyncMock()
    fl.is_spam.cache_clear()
    with (
        patch("filters.httpx.AsyncClient", return_value=client),
        patch("filters.send_error_log", AsyncMock()),
    ):
        yield client.post
    fl.is_spam.cache_clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TimeoutError("no answer"), MagicMock(is_success=False)])
async def test_error_is_not_cached(post, error):
    post.side_effect = [answer("NORM"), error, answer("SPAM")]
    assert await fl.is_spam("hello") is False
    assert await fl.is_spam("spam") is False  # AI is down
    assert await fl.is_spam("spam") is True  # AI is back: the same text is checked again
    # other texts stay in the cache
    assert await fl.is_spam("hello") is False
    assert post.call_count == 3


@pytest.mark.asyncio
async def test_normal_answer_is_cached(post):
    post.side_effect = [answer("SPAM")]
    assert await fl.is_spam("spam") is True
    assert await fl.is_spam("spam") is True
    assert post.call_count == 1
