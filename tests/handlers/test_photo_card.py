from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import filters as fl
from handlers import group_messages, root

U_ID = 555


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "verdict, advice",
    [
        ("EXPLICIT", "відверте → варто забанити"),
        ("SUGGESTIVE", "спокусливе → варто забанити"),
        ("NORMAL", "нормальне → не банити"),
        (None, "немає відповіді → глянь сам"),
    ],
)
async def test_advice_is_only_written_in_card(verdict, advice):
    photo_date = datetime.now(timezone.utc) - timedelta(days=3)
    profile = {"dc": 2, "photo": "photo", "photo_date": photo_date, "channel_title": None}
    message = MagicMock()
    message.from_user.is_bot = False
    with (
        patch("handlers.group_messages.TARGET_ID", U_ID + 1),
        patch("handlers.group_messages.mtproto.get_profile", AsyncMock(return_value=profile)),
        patch("handlers.group_messages.mtproto.download_avatar", AsyncMock(return_value=MagicMock())),
        patch("handlers.group_messages.fl.register_or_update_passport", AsyncMock()),
        patch("handlers.group_messages.fl.check_hash_bytes", AsyncMock(return_value=False)),
        patch("handlers.group_messages.fl.has_spam_channel", return_value=False),
        patch("handlers.group_messages.fl.check_user_bio", AsyncMock(return_value=False)),
        patch("handlers.group_messages.fl.check_user_avatar", AsyncMock(return_value=100)),
        patch("handlers.group_messages.fl.check_photo_ai", AsyncMock(return_value=verdict)),
        patch("handlers.group_messages.fl.is_spam", AsyncMock(return_value=False)),
        patch("handlers.group_messages.fl.add_ai_check", AsyncMock()),
        patch("handlers.group_messages.utils.safe_ban", AsyncMock()) as safe_ban,
        patch("handlers.group_messages.utils.safe_delete", AsyncMock()) as safe_delete,
        patch.object(root, "user_info", AsyncMock()) as user_info,
    ):
        await group_messages.check_new_user(
            AsyncMock(), message, AsyncMock(), U_ID, -100123, "Name", None, "Chat", "hi", 1, False, False
        )
    user_info.assert_called_once()
    text = user_info.call_args.args[5]
    assert text.startswith("Фото\n🤖 AI: ")
    assert advice in text
    # trial: no action, only the card
    safe_ban.assert_not_called()
    safe_delete.assert_not_called()
    assert U_ID not in fl.GLOBAL_BANNED
