from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import filters as fl
from handlers import reaction

U_ID = 556
C_ID = -100124
CLEAN = {"bio": None, "channel_title": None, "dc": 2, "photo_date": None}


async def react(profile, hash_found=False, dc_number=2, chat=None, banned=False):
    """Run the handler for a first reaction. Return (safe_ban, bot, sleep) mocks and whether the user got blacklisted.
    The user_info mock (card to root) is bot.card."""
    event = MagicMock()
    event.user.id = U_ID
    event.user.full_name = "Name"
    event.chat.id = C_ID
    event.message_id = 7
    event.new_reaction = ["x"]
    bot = AsyncMock()
    if isinstance(chat, Exception):
        bot.get_chat.side_effect = chat
    else:
        bot.get_chat.return_value = chat
    fl.REACTION_HISTORY.pop(U_ID, None)
    if banned:
        fl.GLOBAL_BANNED.add(U_ID)
    with (
        patch("handlers.reaction.asyncio.sleep", AsyncMock()) as sleep,
        patch("handlers.reaction.mtproto.get_profile", AsyncMock(return_value=profile)),
        patch("handlers.reaction.mtproto.download_avatar", AsyncMock(return_value=MagicMock())),
        patch("handlers.reaction.fl.register_or_update_passport", AsyncMock()),
        patch("handlers.reaction.fl.msg_count", AsyncMock(return_value=False)),
        patch("handlers.reaction.fl.check_hash_bytes", AsyncMock(return_value=hash_found)),
        patch("handlers.reaction.fl.check_dc_number", AsyncMock(return_value=dc_number)),
        patch("handlers.reaction.fl.send_error_log", AsyncMock()),
        patch("handlers.reaction.fl.has_spam_channel", lambda p: {"bad": True, "fancy": "fancy"}.get(p["channel_title"], False)),
        patch("handlers.reaction.fl.check_user_bio", AsyncMock(side_effect=lambda b, u, p: p["bio"] == "bad")),
        patch("handlers.reaction.safe_ban", AsyncMock()) as safe_ban,
        patch("handlers.reaction.delete_user_history", AsyncMock()),
        patch("handlers.reaction.send_timed_msg", AsyncMock()),
        patch("handlers.reaction.root.user_info", AsyncMock()) as bot.card,
    ):
        await reaction.reaction_handler(event, bot)
    blacklisted = U_ID in fl.GLOBAL_BANNED
    fl.GLOBAL_BANNED.discard(U_ID)
    fl.REACTION_HISTORY.pop(U_ID, None)
    return safe_ban, bot, sleep, blacklisted


def chat_info(bio=None, title=None):
    chat = MagicMock()
    chat.bio = bio
    chat.personal_chat = None
    if title:
        chat.personal_chat = MagicMock()
        chat.personal_chat.title = title
    return chat


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"profile": {**CLEAN, "channel_title": "bad"}},
        {"profile": {**CLEAN, "bio": "bad"}},
        {"profile": CLEAN, "hash_found": True},
        # Telethon failed: Bot API gives the same answers
        {"profile": None, "chat": chat_info(title="bad")},
        {"profile": None, "chat": chat_info(bio="bad")},
        {"profile": None, "dc_number": 100, "chat": chat_info()},
        {"profile": None, "dc_number": 100, "chat": RuntimeError("flood")},
    ],
)
async def test_spam_profile_is_banned(kwargs):
    safe_ban, bot, _, blacklisted = await react(**kwargs)
    safe_ban.assert_called_once_with(bot, C_ID, U_ID, reason="reaction ban")
    assert blacklisted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"profile": CLEAN},
        {"profile": None, "chat": chat_info()},
        {"profile": None, "chat": RuntimeError("flood")},
    ],
)
async def test_clean_or_unknown_profile_is_not_banned(kwargs):
    safe_ban, _, _, blacklisted = await react(**kwargs)
    safe_ban.assert_not_called()
    assert not blacklisted


@pytest.mark.asyncio
async def test_telethon_answer_needs_no_bot_api_requests():
    _, bot, _, _ = await react(profile=CLEAN)
    bot.get_chat.assert_not_called()


@pytest.mark.asyncio
async def test_blacklisted_user_is_banned_without_pause():
    safe_ban, _, sleep, _ = await react(profile=CLEAN, banned=True)
    safe_ban.assert_called_once()
    sleep.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs",
    [
        {"profile": {**CLEAN, "channel_title": "fancy", "dc": 4}},
        {"profile": None, "dc_number": 5, "chat": chat_info(title="fancy")},
    ],
)
async def test_fancy_title_bans_and_sends_card(kwargs):
    safe_ban, bot, _, blacklisted = await react(**kwargs)
    safe_ban.assert_called_once()
    assert blacklisted
    bot.card.assert_called_once()
    assert "fancy" in bot.card.call_args.args[5]


@pytest.mark.asyncio
async def test_spam_word_bans_without_card():
    _, bot, _, _ = await react(profile={**CLEAN, "channel_title": "bad"})
    bot.card.assert_not_called()
