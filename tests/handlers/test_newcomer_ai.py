from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import filters as fl
from handlers import group_messages as gm

U_ID = 556
C_ID = -100124
SETTINGS = (1, 0, 0, 0, 0, 0, 0, 0)  # all chat filters are off


def message(text="spam text"):
    m = MagicMock(text=text, caption=None, entities=None, caption_entities=None)
    m.new_chat_members = m.left_chat_member = m.edit_date = None
    m.sender_chat = None
    m.message_id = 7
    m.chat.id = C_ID
    m.chat.title = "Chat"
    m.from_user.id = U_ID
    m.from_user.username = None
    m.from_user.full_name = "Name"
    m.from_user.is_bot = False
    return m


@pytest.fixture
def env():
    """echo_handler with Telegram, the database and the AI replaced; AI says SPAM."""
    fakes = {
        "handlers.group_messages.db_manager.get_db": AsyncMock(),
        "handlers.group_messages.check_new_user": AsyncMock(),
        "handlers.group_messages.root.user_info": AsyncMock(),
        "filters.get_chat_settings": AsyncMock(return_value=SETTINGS),
        "filters.check_bot_admin": AsyncMock(),
        "handlers.group_messages._get_admins": AsyncMock(),
        "filters.register_or_update_passport": AsyncMock(return_value=False),
        "filters.msg_count": AsyncMock(return_value=1),
        "filters.get_user_lifespan": AsyncMock(return_value=60),
        "filters.add_ai_check": AsyncMock(),
        "filters.is_spam": AsyncMock(return_value=True),
    }
    with ExitStack() as stack:
        for name, fake in fakes.items():
            stack.enter_context(patch(name, fake))
        yield
    for data in (fl.SUSPICIOUS_USERS, fl.MSG_HISTORY):
        data.pop(U_ID, None)
    fl.GLOBAL_BANNED.discard(U_ID)


@pytest.mark.asyncio
async def test_spam_in_later_message_bans(env):
    await gm.echo_handler(message(), AsyncMock())
    gm.root.user_info.assert_called_once()
    assert U_ID in fl.SUSPICIOUS_USERS  # so the real user_info bans at once


@pytest.mark.asyncio
async def test_normal_later_message(env):
    fl.is_spam.return_value = False
    await gm.echo_handler(message(), AsyncMock())
    fl.is_spam.assert_called_once()
    assert U_ID not in fl.SUSPICIOUS_USERS
    gm.root.user_info.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("earlier, checked", [(4, True), (5, False)])
async def test_only_first_five_messages(env, earlier, checked):
    fl.MSG_HISTORY[U_ID] = {C_ID: {100 + i: (0, "hi") for i in range(earlier)}}
    await gm.echo_handler(message(), AsyncMock())
    assert fl.is_spam.called is checked


@pytest.mark.asyncio
async def test_old_member_is_not_checked(env):
    fl.get_user_lifespan.return_value = 31 * 60
    await gm.echo_handler(message(), AsyncMock())
    fl.is_spam.assert_not_called()


@pytest.mark.asyncio
async def test_bot_account_is_not_checked(env):
    m = message()
    m.from_user.is_bot = True
    await gm.echo_handler(m, AsyncMock())
    fl.is_spam.assert_not_called()


@pytest.mark.asyncio
async def test_no_second_card_if_banned_meanwhile(env):
    async def ban_and_answer(text):
        fl.GLOBAL_BANNED.add(U_ID)
        return True

    fl.is_spam.side_effect = ban_and_answer
    await gm.echo_handler(message(), AsyncMock())
    gm.root.user_info.assert_not_called()
