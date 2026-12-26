from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import filters as fl
from handlers import group_messages, root

U_ID = 555
C_ID = -100123


async def first_message(result):
    """Run the new-user checks with the given has_spam_channel result, return the bot and user_info mocks."""
    profile = {
        "dc": 4,
        "photo": "photo",
        "photo_date": datetime.now(timezone.utc) - timedelta(days=3),
        "channel_title": "Some channel",
    }
    message = MagicMock()
    message.from_user.is_bot = False
    message.from_user.id = U_ID
    message.chat.id = C_ID
    message.chat.username = "chat"
    message.message_id = 7
    bot = AsyncMock()
    safe_ban = AsyncMock()
    with (
        patch("handlers.group_messages.mtproto.get_profile", AsyncMock(return_value=profile)),
        patch("handlers.group_messages.mtproto.download_avatar", AsyncMock(return_value=MagicMock())),
        patch("handlers.group_messages.fl.register_or_update_passport", AsyncMock()),
        patch("handlers.group_messages.fl.check_hash_bytes", AsyncMock(return_value=False)),
        patch("handlers.group_messages.fl.has_spam_channel", return_value=result),
        patch("handlers.group_messages.utils.safe_delete", AsyncMock()),
        patch("handlers.group_messages.utils.safe_ban", safe_ban),
        patch("handlers.group_messages.utils.send_timed_msg", AsyncMock()),
        patch("handlers.group_messages.utils.delete_user_history", AsyncMock()),
        patch.object(root, "user_info", AsyncMock()) as user_info,
    ):
        await group_messages.check_new_user(
            bot, message, AsyncMock(), U_ID, C_ID, "Name", None, "Chat", "hi", 1, False, False
        )
    banned = U_ID in fl.GLOBAL_BANNED
    fl.GLOBAL_BANNED.discard(U_ID)
    safe_ban.assert_called_once_with(bot, C_ID, U_ID, reason="bad channel")
    assert banned
    return user_info


@pytest.mark.asyncio
async def test_fancy_title_bans_and_sends_card():
    user_info = await first_message("fancy")
    user_info.assert_called_once()
    assert "Some channel" in user_info.call_args.args[5]


@pytest.mark.asyncio
async def test_spam_word_bans_without_card():
    user_info = await first_message(True)
    user_info.assert_not_called()
