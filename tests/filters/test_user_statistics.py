from unittest.mock import AsyncMock, patch

import aiosqlite
import pytest
import pytest_asyncio

import filters as fl
from utils import safe_ban


@pytest_asyncio.fixture
async def db():
    """In-memory database with the real schema and one user."""
    async with aiosqlite.connect(":memory:") as db:
        with open("db/schema.sql", encoding="utf-8") as f:
            await db.executescript(f.read())
        await db.execute("INSERT INTO users_global (user_id, name) VALUES (555, 'Test')")
        with patch("filters.db_manager.get_db", AsyncMock(return_value=db)):
            yield db
    fl.GLOBAL_BANNED.discard(555)


async def saved(db):
    cursor = await db.execute(
        "SELECT ai_checks, trigger_reason, status FROM users_global WHERE user_id = 555"
    )
    return await cursor.fetchone()


@pytest.mark.asyncio
async def test_ai_checks_add_up(db):
    await fl.add_ai_check(555)
    await fl.add_ai_check(555)
    assert await saved(db) == (2, None, 0)


@pytest.mark.asyncio
async def test_reason_saved_without_admin_rights_and_not_overwritten(db):
    fl.BOT_IS_ADMIN[-100123] = False
    try:
        await safe_ban(AsyncMock(), -100123, 555, reason="ai")
        fl.GLOBAL_BANNED.add(555)
        await safe_ban(AsyncMock(), -100123, 555, reason="global ban")
    finally:
        fl.BOT_IS_ADMIN.pop(-100123, None)
    assert await saved(db) == (0, "ai", 0)  # status stays 0: automatic bans are not persisted

    # admin button changes ban_reason only
    await fl.change_user_status(555, 1, "кнопка Bot (root)")
    await fl.change_user_status(555, 0)
    assert (await saved(db))[1] == "ai"


@pytest.mark.asyncio
async def test_missing_columns_do_not_raise(db):
    await db.execute("ALTER TABLE users_global DROP COLUMN ai_checks")
    with patch("filters.send_error_log", AsyncMock()) as error_log:
        await fl.add_ai_check(555)
    error_log.assert_called_once()
