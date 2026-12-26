from unittest.mock import AsyncMock

import pytest

import filters as fl
import utils

CHAT = -100125


@pytest.fixture(autouse=True)
def clean_state():
    yield
    fl.BOT_IS_ADMIN.pop(CHAT, None)
    fl.BOT_RIGHTS.pop(CHAT, None)


@pytest.mark.parametrize(
    "delete, ban, expected",
    [
        (True, True, True),
        (True, False, True),
        (False, True, True),
        (False, False, False),  # admin that can't do anything
    ],
)
def test_admin_rights(delete, ban, expected):
    fl.BOT_IS_ADMIN[CHAT] = True
    fl.BOT_RIGHTS[CHAT] = {"delete": delete, "ban": ban}
    assert fl.bot_is_admin(CHAT) is expected


def test_not_admin_and_unknown():
    assert fl.bot_is_admin(CHAT) is True  # not known yet
    fl.BOT_IS_ADMIN[CHAT] = False
    assert fl.bot_is_admin(CHAT) is False


@pytest.mark.asyncio
async def test_no_banned_notice_without_rights():
    fl.BOT_IS_ADMIN[CHAT] = True
    fl.BOT_RIGHTS[CHAT] = {"delete": False, "ban": False}
    bot = AsyncMock()
    await utils.send_timed_msg(bot, CHAT, "banned", delay=0)
    bot.send_message.assert_not_called()
