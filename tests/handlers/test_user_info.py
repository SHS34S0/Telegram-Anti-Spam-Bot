import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

import filters as fl
from handlers import root

U_ID = 555
C_ID = -100123


@pytest.fixture
def bot():
    """Bot whose user has one profile photo."""
    bot = AsyncMock()
    photo = SimpleNamespace(file_id="file", file_unique_id="AQADtestVEB")
    bot.get_user_profile_photos.return_value = SimpleNamespace(
        total_count=1, photos=[[photo]]
    )

    async def download(path, buffer):
        Image.new("RGB", (64, 64)).save(buffer, "PNG")

    bot.download_file.side_effect = download
    with (
        patch("handlers.root.fl.send_remote_log", AsyncMock()),
        patch("handlers.root.fl.send_error_log", AsyncMock()),
        patch("handlers.root.fl.check_hash", AsyncMock(return_value=False)),
        patch("handlers.root.utils.delete_user_history", AsyncMock()),
    ):
        yield bot
    fl.SUSPICIOUS_USERS.pop(U_ID, None)
    fl.GLOBAL_BANNED.discard(U_ID)


async def alert(bot, text="AI"):
    await root.user_info(bot, C_ID, U_ID, "Name <3", "Chat", text)


@pytest.mark.asyncio
async def test_first_alert_does_not_ban(bot):
    await alert(bot)
    bot.ban_chat_member.assert_not_called()
    assert U_ID in fl.SUSPICIOUS_USERS
    assert "авто-бан" not in bot.send_photo.call_args.kwargs["caption"]


@pytest.mark.asyncio
async def test_second_alert_bans_and_sends_photo(bot):
    await alert(bot)
    # the photo hash was added after the first alert: the auto-ban must still be reported
    fl.check_hash.return_value = True
    await alert(bot, "AI\n\na < b")
    bot.ban_chat_member.assert_called_once_with(chat_id=C_ID, user_id=U_ID)
    assert U_ID in fl.GLOBAL_BANNED
    assert U_ID not in fl.SUSPICIOUS_USERS
    assert bot.send_photo.call_count == 2
    caption = bot.send_photo.call_args.kwargs["caption"]
    assert "авто-бан" in caption
    assert "a &lt; b" in caption and "Name &lt;3" in caption


@pytest.mark.asyncio
async def test_second_alert_without_photo(bot):
    bot.get_user_profile_photos.return_value = SimpleNamespace(total_count=0, photos=[])
    await alert(bot)
    await alert(bot)
    bot.send_photo.assert_not_called()
    assert "авто-бан" in bot.send_message.call_args.kwargs["text"]
    assert U_ID not in fl.SUSPICIOUS_USERS
