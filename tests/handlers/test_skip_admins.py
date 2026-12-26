from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import filters as fl
from handlers import group_messages as gm
from tests.handlers.test_newcomer_ai import C_ID, SETTINGS, U_ID, message
from tests.handlers.test_reaction import CLEAN, react


@pytest.fixture(autouse=True)
def clean_state():
    yield
    fl.ADMINS_CACHE.pop(C_ID, None)
    fl.BOT_IS_ADMIN.pop(C_ID, None)
    fl.MSG_HISTORY.pop(U_ID, None)


async def write(bot, settings=SETTINGS, times=1):
    """The user writes to the chat. Return the check_new_user mock and the database mock."""

    async def bot_checked(bot, chat_id):
        fl.BOT_IS_ADMIN[chat_id] = True

    db = AsyncMock()
    with (
        patch("handlers.group_messages.db_manager.get_db", AsyncMock(return_value=db)),
        patch("handlers.group_messages.check_new_user", AsyncMock()) as check,
        patch("filters.get_chat_settings", AsyncMock(return_value=settings)) as get_settings,
        patch("filters.check_bot_admin", bot_checked),
        patch("filters.send_error_log", AsyncMock()),
        patch("filters.get_channel_owner", AsyncMock(return_value=U_ID)),
        patch("filters.register_or_update_passport", AsyncMock(return_value=False)),
        patch("filters.msg_count", AsyncMock(return_value=False)),
    ):
        get_settings.cache_invalidate = lambda c_id: None
        for _ in range(times):
            await gm.echo_handler(message(), bot)
    return check, db


def bot_with_admin(user_id):
    bot = AsyncMock()
    user = SimpleNamespace(id=user_id, is_bot=False)
    bot.get_chat_administrators.return_value = [SimpleNamespace(user=user)]
    return bot


@pytest.mark.asyncio
async def test_admin_is_skipped_with_one_request():
    bot = bot_with_admin(U_ID)
    check, _ = await write(bot, times=3)
    check.assert_not_called()
    bot.get_chat_administrators.assert_called_once()


@pytest.mark.asyncio
async def test_other_users_are_checked():
    check, _ = await write(bot_with_admin(1))
    check.assert_called_once()


@pytest.mark.asyncio
async def test_failed_request_keeps_checks_and_is_not_repeated():
    bot = AsyncMock()
    bot.get_chat_administrators.side_effect = RuntimeError
    check, _ = await write(bot, times=3)
    assert check.call_count == 3
    bot.get_chat_administrators.assert_called_once()


@pytest.mark.asyncio
async def test_new_chat_is_registered_when_admin_writes_first():
    _, db = await write(bot_with_admin(U_ID), settings=None)
    assert "INSERT OR IGNORE INTO chat_links" in db.execute.call_args.args[0]


@pytest.mark.asyncio
async def test_admin_reaction_is_not_checked():
    fl.ADMINS_CACHE[C_ID] = {U_ID}
    safe_ban, _, _, blacklisted = await react({**CLEAN, "bio": "bad"})
    safe_ban.assert_not_called()
    assert not blacklisted
