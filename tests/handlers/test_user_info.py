import io
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image

import filters as fl
from handlers import root
from handlers.members_status import track_manual_bans

U_ID = 555
C_ID = -100123


def picture():
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64)).save(buffer, "PNG")
    return buffer


@pytest.fixture
def bot():
    """Bot whose user has a profile photo in Telethon."""
    bot = AsyncMock()
    with (
        patch("handlers.root.mtproto.get_profile", AsyncMock(return_value={"photo": "photo"})),
        patch("handlers.root.mtproto.download_avatar", AsyncMock(return_value=picture())),
        patch("handlers.root.fl.send_remote_log", AsyncMock()),
        patch("handlers.root.fl.send_error_log", AsyncMock()),
        patch("handlers.root.fl.save_trigger_reason", AsyncMock()),
        patch("handlers.root.fl.check_hash_bytes", AsyncMock(return_value=False)),
        patch("handlers.root.utils.delete_user_history", AsyncMock()),
    ):
        yield bot
    fl.SUSPICIOUS_USERS.pop(U_ID, None)
    fl.GLOBAL_BANNED.discard(U_ID)


async def alert(bot, text="AI", avatar=None):
    await root.user_info(bot, C_ID, U_ID, "Name <3", "Chat <3", text, avatar=avatar)


@pytest.mark.asyncio
async def test_first_alert_does_not_ban(bot):
    await alert(bot)
    bot.ban_chat_member.assert_not_called()
    assert U_ID in fl.SUSPICIOUS_USERS
    caption = bot.send_photo.call_args.kwargs["caption"]
    assert "авто-бан" not in caption
    assert 'href="https://t.me/c/123/999999999"' in caption


@pytest.mark.asyncio
async def test_second_alert_bans_and_sends_photo(bot):
    await alert(bot)
    # the photo hash was added after the first alert: the auto-ban must still be reported
    fl.check_hash_bytes.return_value = True
    await alert(bot, "AI\n\na < b")
    bot.ban_chat_member.assert_called_once_with(chat_id=C_ID, user_id=U_ID)
    assert U_ID in fl.GLOBAL_BANNED
    fl.save_trigger_reason.assert_called_once_with(U_ID, "auto-ban: AI")
    assert U_ID not in fl.SUSPICIOUS_USERS
    assert bot.send_photo.call_count == 2
    caption = bot.send_photo.call_args.kwargs["caption"]
    assert "авто-бан" in caption
    assert "a &lt; b" in caption and "Name &lt;3" in caption and "Chat &lt;3" in caption


@pytest.mark.asyncio
async def test_second_alert_without_photo(bot):
    root.mtproto.get_profile.return_value = {"photo": None}
    root.mtproto.download_avatar.return_value = None
    await alert(bot)
    await alert(bot)
    bot.send_photo.assert_not_called()
    card = bot.send_message.call_args.kwargs["text"]
    assert "авто-бан" in card and "Фото профілю відсутнє" in card
    assert "Chat &lt;3" in card
    assert U_ID not in fl.SUSPICIOUS_USERS


@pytest.mark.asyncio
async def test_ready_avatar_makes_no_requests(bot):
    avatar = picture()
    await alert(bot, avatar=avatar)
    root.mtproto.get_profile.assert_not_called()
    root.mtproto.download_avatar.assert_not_called()
    bot.get_user_profile_photos.assert_not_called()
    assert bot.send_photo.call_args.kwargs["photo"].data == avatar.getvalue()


@pytest.mark.asyncio
async def test_telethon_failed_card_still_sent(bot):
    root.mtproto.get_profile.return_value = None
    root.mtproto.download_avatar.return_value = None
    await alert(bot)
    assert "Фото не вдалося отримати" in bot.send_message.call_args.kwargs["text"]
    assert U_ID in fl.SUSPICIOUS_USERS


@pytest.mark.asyncio
async def test_manual_ban_reason_saved_only_for_suspicious_user(bot):
    event = MagicMock()
    event.chat.id = C_ID
    event.chat.title = "Chat"
    event.new_chat_member.status = "kicked"
    event.new_chat_member.user.id = U_ID
    event.new_chat_member.user.full_name = "Name"
    event.old_chat_member.status = "member"
    with (
        patch("handlers.members_status.db_manager.get_db", AsyncMock()),
        patch("handlers.members_status.fl.get_user_lifespan", AsyncMock(return_value=300)),
    ):
        # not suspicious yet: only a card, nothing in the database
        await track_manual_bans(event, bot)
        fl.save_trigger_reason.assert_not_called()
        assert U_ID not in fl.GLOBAL_BANNED
        # already suspicious: global ban with a short reason
        await track_manual_bans(event, bot)
    fl.save_trigger_reason.assert_called_once_with(U_ID, "auto-ban: Ручний бан адміном")
    assert U_ID in fl.GLOBAL_BANNED


@pytest.mark.asyncio
async def test_card_shows_dc_number_but_general_reason_is_saved(bot):
    await alert(bot)
    await root.user_info(bot, C_ID, U_ID, "Name", "Chat", "DC 5\ntext", reason="Поганий DC")
    assert "Фільтр: DC 5" in bot.send_photo.call_args.kwargs["caption"]
    fl.save_trigger_reason.assert_called_once_with(U_ID, "auto-ban: Поганий DC")
