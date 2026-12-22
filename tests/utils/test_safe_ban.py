import pytest
from unittest.mock import AsyncMock, patch

import filters as fl
from utils import safe_ban


@pytest.fixture
def bot():
    return AsyncMock()


@patch("utils.fl.send_error_log")
@patch("utils.fl.send_remote_log")
@pytest.mark.asyncio
async def test_safe_ban(mock_remote_log, mock_error_log, bot):
    await safe_ban(bot, -100123, 555)
    bot.ban_chat_member.assert_called_once_with(chat_id=-100123, user_id=555)
    mock_remote_log.assert_called_once()
    mock_error_log.assert_not_called()


@patch("utils.fl.send_error_log")
@patch("utils.fl.send_remote_log")
@pytest.mark.asyncio
async def test_safe_ban_timed(mock_remote_log, mock_error_log, bot):
    await safe_ban(bot, -100123, 555, sec=60)
    kwargs = bot.ban_chat_member.call_args.kwargs
    assert kwargs["user_id"] == 555
    assert "until_date" in kwargs  # temporary ban has an end date


@patch("utils.fl.send_error_log")
@patch("utils.fl.send_remote_log")
@pytest.mark.asyncio
async def test_safe_ban_error(mock_remote_log, mock_error_log, bot):
    bot.ban_chat_member.side_effect = Exception("not enough rights")
    await safe_ban(bot, -100123, 555)
    mock_error_log.assert_called_once()  # error goes to error chat
    mock_remote_log.assert_called_once()  # and root gets "Ban user error"


@patch("utils.fl.send_remote_log")
@pytest.mark.asyncio
async def test_safe_ban_bot_not_admin(mock_remote_log, bot):
    fl.BOT_IS_ADMIN[-100123] = False
    try:
        await safe_ban(bot, -100123, 555)
        bot.ban_chat_member.assert_not_called()  # skipped, no API call
        mock_remote_log.assert_not_called()
    finally:
        fl.BOT_IS_ADMIN.pop(-100123, None)
