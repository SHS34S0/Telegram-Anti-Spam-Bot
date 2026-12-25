import pytest
from unittest.mock import AsyncMock, MagicMock
from filters import check_user_bio


@pytest.mark.asyncio
async def test_check_user_bio_no_bio():
    mock_bot = MagicMock()
    # use AsyncMock instead of MagicMock when the method is called with await
    mock_bot.get_chat = AsyncMock(return_value=MagicMock(bio=None))
    # call the real function with a mock bot instead of a real Telegram bot
    result = await check_user_bio(mock_bot, user_id=123)
    assert result == False
    # assert on get_chat specifically because that is what the function calls
    mock_bot.get_chat.assert_called_once_with(123)


@pytest.mark.asyncio
async def test_check_user_bio_invite_link():
    mock_bot = MagicMock()
    mock_bot.get_chat = AsyncMock(
        return_value=MagicMock(bio="мій канал https://t.me/+PlMp5xVP6r1lNjA0 ✨")
    )
    result = await check_user_bio(mock_bot, user_id=123)
    # invite link alone is not spam any more (the admin alert for it was removed)
    assert result == False
    mock_bot.get_chat.assert_called_once_with(123)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bio, expected",
    [
        ("Лучший экспресс дня, коэф 2.5", True),
        ("💙 Переходь у мій секретний блог з відвертими фото - @...", True),
        ("Лучший кэээф дня", True),  # stretched letters are squeezed
    ],
)
async def test_check_user_bio_stop_words(bio, expected):
    mock_bot = MagicMock()
    mock_bot.get_chat = AsyncMock(return_value=MagicMock(bio=bio))
    result = await check_user_bio(mock_bot, user_id=123)
    assert result == expected


@pytest.mark.asyncio
async def test_check_user_bio_clean():
    mock_bot = MagicMock()
    mock_bot.get_chat = AsyncMock(return_value=MagicMock(bio=""))
    result = await check_user_bio(mock_bot, user_id=123)
    assert result == False
    mock_bot.get_chat.assert_called_once_with(123)
