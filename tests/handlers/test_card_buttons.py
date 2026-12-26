from unittest.mock import AsyncMock, patch

import pytest

import config
import filters as fl
from handlers import root

U_ID = 555


@pytest.fixture
def status():
    """Nothing real is called; returns the mock that saves the user status."""
    with (
        patch("handlers.root.db_manager.get_db", AsyncMock()),
        patch("handlers.root.utils.delete_user_history", AsyncMock()),
        patch("handlers.root.mass_unban", AsyncMock()),
        patch("handlers.root.fl.change_user_status", AsyncMock()) as status,
    ):
        yield status
    fl.GLOBAL_BANNED.discard(U_ID)


async def press(user_id, data):
    callback = AsyncMock()
    callback.from_user.id = user_id
    callback.data = data
    await root.admin_settings(callback, AsyncMock())


@pytest.mark.asyncio
async def test_stranger_cannot_use_card_buttons(status):
    stranger = config.root + 1
    await press(stranger, f"black_list:{U_ID}")
    assert U_ID not in fl.GLOBAL_BANNED

    fl.GLOBAL_BANNED.add(U_ID)
    await press(stranger, f"unblock:{U_ID}")
    await press(stranger, f"skip_suspect:{U_ID}")
    assert U_ID in fl.GLOBAL_BANNED

    hashes = set(fl.PHOTO_HASH)
    await press(stranger, f"add_photo:{U_ID}:ffffffffffffffff")
    assert fl.PHOTO_HASH == hashes
    status.assert_not_called()


@pytest.mark.asyncio
async def test_superadmin_buttons_work(status):
    await press(config.root, f"black_list:{U_ID}")
    assert U_ID in fl.GLOBAL_BANNED
    await press(config.root, f"unblock:{U_ID}")
    assert U_ID not in fl.GLOBAL_BANNED
