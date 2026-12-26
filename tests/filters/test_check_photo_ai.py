import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import filters as fl


def answer(text):
    response = MagicMock(is_success=True)
    response.json.return_value = {"choices": [{"message": {"content": text}}]}
    return response


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result, verdict",
    [
        (answer("EXPLICIT"), "EXPLICIT"),
        (answer(" suggestive.\n"), "SUGGESTIVE"),
        (answer("NORMAL"), "NORMAL"),
        (answer("I cannot help"), None),
        (answer(None), None),
        (MagicMock(is_success=False), None),
        (TimeoutError("no answer"), None),
    ],
)
async def test_verdict(result, verdict):
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.post = AsyncMock(side_effect=[result])
    with (
        patch("filters.httpx.AsyncClient", return_value=client),
        patch("filters.send_error_log", AsyncMock()),
    ):
        assert await fl.check_photo_ai(io.BytesIO(b"photo")) == verdict
    client.post.assert_called_once()
