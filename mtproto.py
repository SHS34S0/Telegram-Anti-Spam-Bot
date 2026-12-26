"""Telethon (MTProto) client, used only to read user profiles.

It listens to updates but has no handlers: that is how it learns each user's
access_hash, without which Telegram rejects requests about the user.
All bot actions (bans, mutes, messages) stay in aiogram.
If anything here fails, callers get None: the spam checks then use the old Bot API way,
superadmin cards are sent without a photo.
"""

import asyncio
import io
import logging
from datetime import datetime, timezone

from async_lru import alru_cache
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.types import Photo

import config
import filters as fl

logger = logging.getLogger(__name__)

API_ID = getattr(config, "API_ID", 0)
API_HASH = getattr(config, "API_HASH", "")

client = None  # created in start(), stays None if Telethon is not used


async def start():
    """Log in as the bot. On failure the bot keeps working without Telethon."""
    global client
    if not API_ID or not API_HASH:
        await fl.send_error_log("MTProto: API_ID/API_HASH missing in config.py, Telethon not started")
        return
    try:
        # flood_sleep_threshold=0: on flood wait raise at once (we fall back to Bot API)
        # instead of sleeping inside the message filter
        client = TelegramClient("antispam", API_ID, API_HASH, flood_sleep_threshold=0)
        await client.start(bot_token=config.TOKEN)
        logger.warning("MTProto: Telethon connected")
    except Exception as e:
        await fl.send_error_log(f"MTProto: Telethon failed to start: {e}")


async def stop():
    if client is not None:
        await client.disconnect()


# 5 s cache: simultaneous requests about one user wait for the first answer instead of
# each asking Telegram (23.12.2026: 21 requests in 0.3 s → FloodWait). Short on purpose:
# the late avatar recheck and a first message in another chat must see a fresh profile.
# The 5 s are counted after the answer, so the retry below is inside the same cached call:
# everyone who asked meanwhile waits for it and gets the same result
@alru_cache(maxsize=1000, ttl=5)
async def get_profile(u_id):
    """One request: bio, avatar DC, avatar upload date, gifts and profile channel.
    If it fails, one more try after 2 s. None if Telethon failed."""
    if client is None or not client.is_connected():
        logger.warning(f"MTProto: not connected, no profile for user={u_id}")
        return None
    full = None
    for attempt in (1, 2):
        try:
            full = await asyncio.wait_for(client(GetFullUserRequest(u_id)), timeout=5)
            break
        except Exception as e:
            logger.warning(
                f"MTProto: profile failed for user={u_id} attempt={attempt}: {type(e).__name__}: {e}"
            )
            # flood wait is ~11 s, an earlier retry can't succeed
            if isinstance(e, FloodWaitError):
                return None
        if attempt == 1:
            # mostly ValueError: aiogram got the message first, Telethon does not know the user yet
            await asyncio.sleep(2)
    if full is None:
        return None

    photo = full.full_user.profile_photo
    if not isinstance(photo, Photo):
        photo = None  # no avatar
    avatar_age_min = None
    if photo:
        avatar_age_min = int((datetime.now(timezone.utc) - photo.date).total_seconds() // 60)
    # channel shown in the profile: its object comes in the same answer
    channel_id = full.full_user.personal_channel_id
    channel = next((c for c in full.chats if c.id == channel_id), None) if channel_id else None
    return {
        "bio": full.full_user.about,
        "dc": photo.dc_id if photo else None,
        "photo_date": photo.date if photo else None,
        "photo": photo,  # avatar itself, for download_avatar
        "avatar_age_min": avatar_age_min,
        "gifts_count": full.full_user.stargifts_count or 0,
        "channel_id": channel_id,
        "channel_title": channel.title if channel else None,
        "channel_username": getattr(channel, "username", None) if channel else None,
    }


async def download_avatar(profile):
    """Download the current avatar once (largest size, same as Bot API gives).
    Returns BytesIO for hash and NudeNet, or None if no avatar or download failed."""
    if not profile or not profile["photo"]:
        return None
    photo = profile["photo"]
    # video avatar: without this Telethon downloads the MP4, we need the still picture (as Bot API gives)
    photo.video_sizes = None
    try:
        data = await asyncio.wait_for(client.download_media(photo, file=bytes), timeout=10)
    except Exception as e:
        logger.warning(f"MTProto: avatar download failed (dc={profile['dc']}): {type(e).__name__}: {e}")
        return None
    if not data:
        return None
    return io.BytesIO(data)


def avatar_age_text(profile):
    """Line for superadmin alert: how long ago the avatar was set. Empty if unknown."""
    if not profile or not profile["photo_date"]:
        return ""
    minutes = int((datetime.now(timezone.utc) - profile["photo_date"]).total_seconds() // 60)
    if minutes < 60:
        age = f"{minutes} хв"
    elif minutes < 60 * 24:
        age = f"{minutes // 60} год"
    else:
        age = f"{minutes // (60 * 24)} дн"
    return f"🕐 аватарка поставлена {age} тому\n"
