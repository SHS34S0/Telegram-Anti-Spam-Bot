from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import aiosqlite
import pytest
import pytest_asyncio
from aiogram.exceptions import TelegramBadRequest

import filters as fl
import messages as msg
from handlers import reports

CHAT = -100123
SPAMMER = 555


@pytest_asyncio.fixture
async def db():
    async with aiosqlite.connect(":memory:") as db:
        with open("db/schema.sql", encoding="utf-8") as f:
            await db.executescript(f.read())
        await db.execute("INSERT INTO chat_links (chat_id) VALUES (?)", (CHAT,))
        fl.BOT_IS_ADMIN[CHAT] = False
        fl.GLOBAL_BANNED.add(SPAMMER)
        fl.ADMINS_CACHE[CHAT] = {1}
        with (
            patch("handlers.reports.db_manager.get_db", AsyncMock(return_value=db)),
            patch("handlers.reports.asyncio.sleep", AsyncMock()),
            patch("filters.send_error_log", AsyncMock()) as error_log,
        ):
            yield db
        error_log.assert_not_called()
    fl.BOT_IS_ADMIN.pop(CHAT, None)
    fl.GLOBAL_BANNED.discard(SPAMMER)
    fl.ADMINS_CACHE.pop(CHAT, None)


def report(text="/report"):
    spam = SimpleNamespace(
        from_user=SimpleNamespace(
            id=SPAMMER, is_bot=False, full_name="Spam", username=None
        ),
        message_id=77,
        text="spam",
        caption=None,
    )
    return SimpleNamespace(
        text=text,
        reply_to_message=spam,
        chat=SimpleNamespace(id=CHAT, title="Chat"),
        delete=AsyncMock(),
    )


def reminders(bot):
    return [
        c.kwargs
        for c in bot.send_message.call_args_list
        if c.kwargs["text"] == msg.NormalMessage.rights_reminder
    ]


@pytest.mark.parametrize(
    "text", ["/report", "/report@other_bot", "/admin@another_bot", "@admin"]
)
def test_reports_to_other_bots_are_recognised(text):
    assert reports._is_report_trigger(report(text))


@pytest.mark.asyncio
async def test_replies_to_spam_once_a_week_and_deletes_own_message(db):
    bot = AsyncMock()
    await reports.report_handler(report(), bot)
    await reports.report_handler(report(), bot)
    sent = reminders(bot)
    assert len(sent) == 1
    assert sent[0]["chat_id"] == CHAT and sent[0]["reply_parameters"].message_id == 77
    bot.send_message.return_value.delete.assert_awaited_once()

    await db.execute(
        "UPDATE chat_links SET rights_reminder_date = datetime('now', '-8 days')"
    )
    await reports.report_handler(report(), bot)
    assert len(reminders(bot)) == 2


@pytest.mark.asyncio
async def test_silent_if_admin_or_not_in_blacklist(db):
    bot = AsyncMock()
    fl.BOT_IS_ADMIN[CHAT] = True
    await reports.report_handler(report(), bot)
    fl.BOT_IS_ADMIN[CHAT] = False
    fl.GLOBAL_BANNED.discard(SPAMMER)
    await reports.report_handler(report(), bot)
    assert reminders(bot) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("can_ban, expected", [(False, 1), (True, 0)])
async def test_admin_without_rights_is_reminded(db, can_ban, expected):
    bot = AsyncMock()
    fl.BOT_IS_ADMIN[CHAT] = True
    fl.BOT_RIGHTS[CHAT] = {"delete": False, "ban": can_ban}
    await reports.report_handler(report(), bot)
    fl.BOT_RIGHTS.pop(CHAT)
    assert len(reminders(bot)) == expected


@pytest.mark.asyncio
async def test_failed_reply_does_not_use_up_the_week(db):
    bot = AsyncMock()
    bot.send_message.side_effect = Exception("message to be replied not found")
    await reports.report_handler(report(), bot)
    bot.send_message.side_effect = None
    await reports.report_handler(report(), bot)
    assert len(reminders(bot)) == 2  # the failed one and the sent one


@pytest.mark.asyncio
async def test_reminder_deleted_by_admin_is_not_an_error(db):
    bot = AsyncMock()
    bot.send_message.return_value.delete.side_effect = TelegramBadRequest(
        method=None, message="message to delete not found"
    )
    # the db fixture checks that nothing went to the error log
    await reports.report_handler(report(), bot)
    assert len(reminders(bot)) == 1
