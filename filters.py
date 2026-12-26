import re
import asyncio
import base64
import os
import uuid
from nudenet import NudeDetector  # type: ignore[import-untyped]
from async_lru import alru_cache
import json
import imagehash
import io
from PIL import Image
import aiosqlite
import aiohttp
import logging
import httpx
import config
from config import HF_TOKEN, MODEL, API_URL, TIMEOUT
import messages as msg
from spam_patterns import BIO_SPAM_RE, RUS_CHARS, RUS_WORDS, WEIRD_CHARS_RE, CHANNEL_SPAM_RE, CHANNEL_FANCY_RE, SYSTEM_SPAM_PROMPT, PHOTO_PROMPT
from collections import deque
import time
from database import db_manager

logger = logging.getLogger(__name__)
#######################################################
with open("dc.json", "r", encoding="utf-8") as f:
    DC_DICT = json.load(f)
########################################################


PHOTO_HASH: set = set()
LINKS_HISTORY = {}
GLOBAL_BANNED = set()
REACTION_HISTORY = {}
MSG_HISTORY = {}
SUSPICIOUS_USERS: dict[int, float] = {}  # {user_id: time added}, pruned in _flush_loop
SUSPICIOUS_TTL = 3 * 3600  # seconds a user stays suspicious
LATE_AVATAR_USERS: dict[int, int] = {}  # {user_id: chat_id of the first message}, users with a running recheck_late_avatar
ADMINS_CACHE: dict[int, set[int]] = {}  # {chat_id: {admin_user_id, ...}}
PASSPORT_HASHES: set[int] = (
    set()
)  # hashes of (user_id, name, username) to skip unchanged passports
ACTIVE_USERS: set[int] = set()  # user_ids active since last flush
BOT_IS_ADMIN: dict[int, bool] = {}  # {chat_id: is bot admin}, checked once per chat after restart
BOT_RIGHTS: dict[int, dict] = {}  # {chat_id: {"delete": bool, "ban": bool}}, only chats where bot is admin


async def load_banned_users():
    db: aiosqlite.Connection = await db_manager.get_db()
    async with db.execute(
        "SELECT user_id FROM users_global WHERE status = 1"
    ) as cursor:
        rows = await cursor.fetchall()
        for row in rows:
            GLOBAL_BANNED.add(int(row[0]))
        logger.warning(f"Loaded {len(GLOBAL_BANNED)} users in global blacklist")


async def load_hashes():
    db: aiosqlite.Connection = await db_manager.get_db()
    PHOTO_HASH.clear()  # clear before loading (just in case)
    async with db.execute(
        "SELECT hash FROM photo_hash WHERE last_seen > date('now', '-6 months')"
    ) as cursor:
        rows = await cursor.fetchall()
        for row in rows:
            hash_text = row[0]
            PHOTO_HASH.add(imagehash.hex_to_hash(hash_text))
    logger.warning(f"Loaded {len(PHOTO_HASH)} photo hashes")


async def load_passport_cache():
    """Warm up PASSPORT_HASHES with users active in the last 5 days."""
    db: aiosqlite.Connection = await db_manager.get_db()
    async with db.execute(
        "SELECT user_id, name, username FROM users_global WHERE last_seen > date('now', '-5 days')"
    ) as cursor:
        rows = await cursor.fetchall()
        for row in rows:
            PASSPORT_HASHES.add(hash((row[0], row[1], row[2])))
    logger.warning(f"Warmed {len(PASSPORT_HASHES)} passport hashes")


async def flush_active_users():
    """Batch-update last_seen for all active users and clear the set."""
    if not ACTIVE_USERS:
        return
    db: aiosqlite.Connection = await db_manager.get_db()
    users = list(ACTIVE_USERS)
    ACTIVE_USERS.clear()
    chunk_size = 900  # stay under SQLite's 999-variable limit
    for i in range(0, len(users), chunk_size):
        chunk = users[i : i + chunk_size]
        placeholders = ",".join("?" * len(chunk))
        await db.execute(
            f"UPDATE users_global SET last_seen = CURRENT_TIMESTAMP WHERE user_id IN ({placeholders})",
            chunk,
        )
    await db.commit()


def prune_history(history: dict, max_age: float) -> None:
    """Remove entries older than max_age seconds from a nested history dict."""
    cutoff = time.time() - max_age
    for u_id in list(history):
        for c_id in list(history[u_id]):
            fresh = {}
            for msg_id, value in history[u_id][c_id].items():
                timestamp = value[0]
                content = value[1]
                if timestamp > cutoff:
                    fresh[msg_id] = (timestamp, content)
            history[u_id][c_id] = fresh
            if not history[u_id][c_id]:
                del history[u_id][c_id]
        if not history[u_id]:
            del history[u_id]


##########################################################################
# init detector
try:
    _nude_detector = NudeDetector()
except Exception as er:
    logger.error(f"Failed to start NudeDetector: {er}")
    _nude_detector = None
_nude_semaphore: asyncio.Semaphore | None = None  # created lazily inside the event loop
# 0.60
BAN_LIST = {
    # exposed skin
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "BUTTOCKS_EXPOSED",
    "ANUS_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "MALE_BREAST_EXPOSED",
}

MUTE_LIST = {
    "FEMALE_BREAST_COVERED",
    "BUTTOCKS_COVERED",
    "FEMALE_GENITALIA_COVERED",
}


async def check_user_avatar(bot, user_id: int, avatar=None):
    """Check profile photo with NudeNet. Returns True if nudity found, False if clean or no photo.
    avatar: photo already downloaded via Telethon (BytesIO); if None, it is downloaded via Bot API.
    Max 2 checks run at the same time (semaphore) to not overload the server."""
    global _nude_semaphore
    # if detector failed to start, skip the check
    if _nude_detector is None:
        return False

    # Create semaphore here, inside the running loop (avoids "wrong loop" error in Python 3.8)
    if _nude_semaphore is None:
        _nude_semaphore = asyncio.Semaphore(2)
    semaphore = _nude_semaphore

    file_path = f"temp_avatar_{user_id}_{uuid.uuid4().hex[:8]}.jpg"

    try:
        if avatar:
            # already downloaded, just save it for the detector
            with open(file_path, "wb") as f:
                f.write(avatar.getvalue())
        else:
            # get profile photo
            photos = await bot.get_user_profile_photos(user_id, limit=1)

            # no photo, skip
            if not photos.total_count:
                return False

            # latest photo
            photo_file_id = photos.photos[0][-1].file_id

            # download file
            file = await bot.get_file(photo_file_id)
            await bot.download_file(file.file_path, file_path)

        # run detector in thread pool
        loop = asyncio.get_running_loop()
        async with semaphore:
            detections = await loop.run_in_executor(
                None, _nude_detector.detect, file_path
            )

        for item in detections:
            label = item["class"]
            score = item["score"]

            if label in BAN_LIST and score > 0.60:
                return 100  # ban
            if label in MUTE_LIST and score > 0.80:
                return 50  # mute

    except Exception as e:
        await send_error_log(f"Avatar check failed for user={user_id}: {e}")

    finally:
        # delete temp file
        if os.path.exists(file_path):
            os.remove(file_path)

    return False


async def check_photo_ai(avatar: io.BytesIO) -> str | None:
    """Ask the AI model about a photo flagged by NudeNet.
    Returns "EXPLICIT", "SUGGESTIVE" or "NORMAL", None on an error or an unclear answer."""
    photo = base64.b64encode(avatar.getvalue()).decode()
    body = {
        "model": MODEL,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": PHOTO_PROMPT},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{photo}"}},
                ],
            }
        ],
        "max_tokens": 8,
        "temperature": 0,
    }
    try:
        async with httpx.AsyncClient() as client:
            response = await client.post(
                API_URL, headers={"Authorization": f"Bearer {HF_TOKEN}"}, json=body, timeout=TIMEOUT
            )
        if not response.is_success:
            await send_error_log(f"Photo AI error {response.status_code}: {response.text[:300]}")
            return None
        answer = response.json()["choices"][0]["message"]["content"].strip().upper()
    except Exception as e:
        await send_error_log(f"Photo AI failed: {e!r}")
        return None
    for verdict in ("EXPLICIT", "SUGGESTIVE", "NORMAL"):
        if answer.startswith(verdict):
            return verdict
    return None


async def register_or_update_passport(user_id, full_name, username, profile=None) -> bool:
    """Returns True if the user is new or the name/username changed, False if unchanged.
    profile: result of mtproto.get_profile; if given, its data is saved the first time we see the user
    and again while no avatar is saved (statistics)."""
    passport_hash = hash((user_id, full_name, username))
    if passport_hash in PASSPORT_HASHES and profile is None:
        return False  # data unchanged, skip DB write
    db: aiosqlite.Connection = await db_manager.get_db()
    # rowcount = how many rows the query really changed (0 or 1), so we know without an extra SELECT
    # whether the user is new or the name changed; a cache miss alone (e.g. not seen for 5+ days
    # before a restart) is not a change
    inserted = await db.execute(
        "INSERT OR IGNORE INTO users_global (user_id, name, username) VALUES (?, ?, ?)",
        (user_id, full_name, username),
    )
    # update name/username only if they changed (IS NOT also compares NULL correctly)
    updated = await db.execute(
        "UPDATE users_global SET name = ?, username = ? WHERE user_id = ? AND (name IS NOT ? OR username IS NOT ?)",
        (full_name, username, user_id, full_name, username),
    )
    changed = False
    if inserted.rowcount == 1 or updated.rowcount == 1:  # new user added or name/username updated
        changed = True
    if profile is not None:
        # the first time we see the user (gifts_count is always written, 0 if no gifts, so NULL
        # means the profile was never saved), and again while no avatar is saved: the late avatar
        # recheck then saves the avatar, bio and channel the spammer set later.
        # Age and DC already saved before are kept.
        await db.execute(
            """
            UPDATE users_global SET
                avatar_age_min = COALESCE(avatar_age_min, ?), avatar_dc = COALESCE(avatar_dc, ?),
                bio = ?, channel_id = ?, channel_title = ?, channel_username = ?, gifts_count = ?
            WHERE user_id = ? AND (gifts_count IS NULL OR avatar_dc IS NULL)
            """,
            (
                profile["avatar_age_min"], profile["dc"],
                profile["bio"], profile["channel_id"], profile["channel_title"],
                profile["channel_username"], profile["gifts_count"],
                user_id,
            ),
        )
    await db.commit()
    # call with profile comes in the middle of the new-user check: don't touch the cache here,
    # echo_handler decides itself when to add the hash (edited message re-check)
    if profile is None:
        PASSPORT_HASHES.add(passport_hash)
    return changed


@alru_cache(maxsize=1000)
async def get_chat_settings(c_id):  # returns settings tuple or None
    db: aiosqlite.Connection = await db_manager.get_db()
    c = await db.cursor()
    await c.execute(
        "SELECT owner_id, rus_language, stop_word, stop_channel, stop_links, card_number, emoji_checker, reaction_spam FROM chat_links WHERE chat_id = ?",
        (c_id,),
    )
    respond = await c.fetchone()
    if respond:
        return respond
    return None


def has_weird_chars(text):
    """Return True if text has IPA or small-caps Unicode letters used by spammers."""
    if WEIRD_CHARS_RE.search(text):
        return True
    return False


def has_spam_channel(profile):
    """Return True if the channel shown in the user's profile has a spam word in its title,
    "fancy" if the title is decorated like the spam farm's ones and the avatar is on DC1/4/5.
    profile: result of mtproto.get_profile (None if Telethon failed)."""
    if not profile or not profile["channel_title"]:
        return False
    # spammers stretch words ("голееенькая"): squeeze 3+ same letters into one before the check
    squeezed = re.sub(r"(\w)\1{2,}", r"\1", profile["channel_title"])
    if CHANNEL_SPAM_RE.search(squeezed):
        return True
    if profile["dc"] in (1, 4, 5) and CHANNEL_FANCY_RE.search(profile["channel_title"]):
        return "fancy"
    return False


def chinese_count(text):
    """Return how many Chinese characters (Han) are in the text."""
    count = 0
    for char in text:
        if "一" <= char <= "鿿":
            count += 1
    return count


@alru_cache(maxsize=50000)
async def msg_count(user_id, channel_id):
    """Return True if user has written at least one message in this chat before."""
    db: aiosqlite.Connection = await db_manager.get_db()
    c = await db.cursor()
    await c.execute(
        "SELECT * FROM chat_stats WHERE user_id = ? AND channel_id = ? AND msg_count > 0",
        (user_id, channel_id),
    )
    result = await c.fetchone()
    return result is not None


def emoji_checker(text):
    """Return a score 0-100: how much of the text is normal letters/digits.
    100 = clean (short text or enough normal chars).
    70-89 = delete only. Below 70 = delete + mute."""
    allowed = set(
        "абвгґдеєжзиіїйклмнопрстуфхцчшщьюяАБВГҐДЕЄЖЗИІЇЙКЛМНОПРСТУФХЦЧШЩЬЮЯabcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890!?,. "
    )
    try:
        total_len = len(text)

        if total_len < 25:
            return 100  # short text, skip

        clean_count = 0
        for char in text:
            if char in allowed:
                clean_count += 1

        ratio = (clean_count * 100) / total_len

        # short message (< 100 chars)
        if total_len < 100:
            if ratio >= 60:  # allow more emoji
                return 100
            else:
                return ratio

        # long message (> 100 chars)
        else:
            if ratio >= 85:
                return 100
            else:
                return ratio
    except TypeError:  # not text (gif, sticker, etc.)
        return 100


from aiogram import Bot


async def get_channel_owner(bot: Bot, channel_id: int):
    try:
        # get admin list
        admins = await bot.get_chat_administrators(chat_id=channel_id)
        for admin in admins:
            if admin.status == "creator":
                return admin.user.id

    except Exception as e:
        logger.warning(f"Failed to get admins for chat {channel_id}: {e}")

    return None


async def check_user_bio(bot, user_id, profile=None):
    """Return True if user bio has a spam word (auto-ban), False if clean or bio unavailable.
    profile: result of mtproto.get_profile; if None, bio is fetched via Bot API."""
    try:
        if profile:
            bio = profile["bio"]
        else:
            chat_info = await bot.get_chat(user_id)
            bio = chat_info.bio
        if not bio:
            return False  # no bio, skip
        # spammers stretch words ("киииска"): squeeze 3+ same letters into one before the check
        squeezed = re.sub(r"(\w)\1{2,}", r"\1", bio)
        if BIO_SPAM_RE.search(squeezed):
            return True

    except Exception as e:
        await send_error_log(f"Failed to get bio for user={user_id}: {e}")
    # if profile unavailable, don't ban

    return False  # clean


def rus_language(text):
    for i in text.lower():
        if i in RUS_CHARS:
            return True

    have = RUS_WORDS & set(text.lower().split())
    if have:
        return True
    else:
        return False


def check_card(text):
    # look for 16 digits with at most 3 non-digit chars between them
    pattern = r"\d(?:\D{0,3}\d){15}"
    for match in re.finditer(pattern, text):
        digits = re.sub(r"\D", "", match.group())
        if luhn_check(digits):
            return True
    return False


def luhn_check(card_number):
    """Return True if card number passes the Luhn algorithm (real card format)."""
    sum_ = 0
    parity = len(card_number) % 2
    for i, digit in enumerate(card_number):
        digit = int(digit)
        if i % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        sum_ += digit
    return sum_ % 10 == 0


# heavy math in a plain sync function
def _calculate_phash(image_bytes):
    return imagehash.phash(Image.open(image_bytes))


# -------------------------------------------
async def check_hash(bot, photo):
    """Download photo via Bot API and check its perceptual hash against known spam hashes."""
    try:
        file = await bot.get_file(photo.file_id)

        photo_bytes = io.BytesIO()
        await bot.download_file(file.file_path, photo_bytes)
    except Exception as e:
        await send_error_log(f"Photo hash check failed (file_id={photo.file_id}): {e}")
        return False
    return await check_hash_bytes(photo_bytes)


async def check_hash_bytes(photo_bytes):
    """Check perceptual hash of an already downloaded photo against known spam hashes (exact match)."""
    try:
        photo_bytes.seek(0)
        loop = asyncio.get_running_loop()
        new_hash = await loop.run_in_executor(None, _calculate_phash, photo_bytes)

        if new_hash in PHOTO_HASH:
            logger.warning(f"HASH match: {new_hash}")
            db = await db_manager.get_db()
            await db.execute(
                """
                INSERT INTO photo_hash (hash, last_seen) VALUES (?, CURRENT_TIMESTAMP)
                ON CONFLICT(hash) DO UPDATE SET last_seen = CURRENT_TIMESTAMP
                """,
                (str(new_hash),),
            )
            await db.commit()
            return True

    except Exception as e:
        await send_error_log(f"Photo hash check failed: {e}")
    return False


def massage_type_check(message):
    """Return message content type as a string: text, photo, sticker, animation, video, document, or other."""
    if message.text:
        return "text"
    elif message.photo:
        return "photo"
    elif message.sticker:
        return "sticker"
    elif message.animation:
        return "animation"
    elif message.video:
        return "video"
    elif message.document:
        return "document"
    else:
        return "other"


@alru_cache(maxsize=50000)
async def check_dc_number(bot, u_id):
    """Check user profile photo datacenter and known spam hashes.
    Returns 100 (hash match → ban), 1 or 5 (suspicious DC → mute), other DC number, or None (no photo).
    """
    photos = await bot.get_user_profile_photos(u_id, limit=1)
    # in practice this gives better results
    if photos.total_count == 0:
        await asyncio.sleep(5)
        photos = await bot.get_user_profile_photos(u_id, limit=1)

    if photos.total_count > 0:
        photo = photos.photos[0][-1]
        # hash is checked via check_hash called above
        if await check_hash(bot, photo):
            return 100
        suffix = photo.file_unique_id[-3:]
        return DC_DICT.get(suffix) or photo.file_unique_id
    return None


def is_good_mention(entities, message):
    """Return True if the only mention in the message is @admin (allowed, not spam)."""
    for e in entities:
        if e.type == "mention":
            mention_text = message[e.offset : e.offset + e.length]
            if mention_text.lower() == "@admin":
                return True
    return False


async def send_error_log(text: str):
    logger.error(text)
    url = f"https://api.telegram.org/bot{config.help_token}/sendMessage"
    payload = {"chat_id": config.error_chat_id, "text": f"🔴 <code>{text[:4000]}</code>", "parse_mode": "HTML"}
    try:
        async with aiohttp.ClientSession() as session:
            await session.post(url, json=payload)
    except Exception as e:
        logging.error(f"Failed to send message to error chat: {e}")


async def send_remote_log(token, admin_id, action, *, message=None, user_id=None, user_name=None, chat_name=None):
    if message:
        u_id = message.from_user.id
        u_name = message.from_user.full_name
        c_name = message.chat.title
        link = message.get_url() if message.chat.type in ["supergroup", "channel"] else None
        msg_text = message.text or "Медіа/Інше"
    else:
        u_id, u_name, c_name, link, msg_text = user_id, user_name, chat_name, None, None

    log_text = (
        f"🚨 <b>{action}</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"👤 <b>Юзер:</b> {u_name} (<code>{u_id}</code>)\n"
        f"📍 <b>Чат:</b> {c_name}\n"
    )
    if link:
        log_text += f"🔗 <a href='{link}'>Посилання на пост</a>\n"
    if msg_text:
        log_text += f"📝 <b>Текст:</b> <code>{msg_text}</code>"

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {"chat_id": admin_id, "text": log_text, "parse_mode": "HTML", "disable_web_page_preview": False}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload) as response:
                return await response.json()
    except Exception as e:
        logger.warning(f"Remote log send failed: {e}")


@alru_cache(maxsize=512)
async def is_spam(message: str) -> bool:
    """Send message to HuggingFace LLM and return True if the model says it is spam.
    Called for new users with a target ID, DC1/4/5 or a fresh avatar, and for later messages
    of all newcomers (see handlers/group_messages.py).
    Answers are cached by text; on an error False is returned but not cached."""
    headers = {
        "Authorization": f"Bearer {HF_TOKEN}",
        "Content-Type": "application/json",
    }
    body = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM_SPAM_PROMPT},
            {"role": "user", "content": message},
        ],
        "max_tokens": 5,
        "temperature": 0.1,
    }
    async with httpx.AsyncClient() as client:
        try:
            response = await client.post(
                API_URL, headers=headers, json=body, timeout=TIMEOUT
            )
            if not response.is_success:
                is_spam.cache_invalidate(message)  # no answer: ask again next time
                await send_error_log(f"AI API error {response.status_code}: {response.text}")
                return False
            data = response.json()
            answer = data["choices"][0]["message"]["content"].strip().upper()
            return "SPAM" in answer
        except Exception as e:
            is_spam.cache_invalidate(message)
            await send_error_log(f"AI analysis failed: {e}: {message[:100]!r}")
            return False


def generate_message_link(message):
    if message.chat.username:
        # public chats
        return f"https://t.me/{message.chat.username}/{message.message_id}"
    else:
        # private chats and supergroups
        clean_chat_id = str(message.chat.id).replace("-100", "", 1)
        return f"https://t.me/c/{clean_chat_id}/{message.message_id}"


def count_links(user_id, chat_id):
    """Track link posts with a 3-minute sliding window. Return True if user posted 3+ links in 3 min (trigger mute)."""
    now = time.time()
    if user_id not in LINKS_HISTORY:
        LINKS_HISTORY[user_id] = deque()

    LINKS_HISTORY[user_id].append(now)
    LINKS_HISTORY[user_id].append(chat_id)
    # 3 minutes
    while LINKS_HISTORY[user_id] and now - LINKS_HISTORY[user_id][0] > 180:
        LINKS_HISTORY[user_id].popleft()
        LINKS_HISTORY[user_id].popleft()
    # 3 messages = len 6
    if len(LINKS_HISTORY[user_id]) > 5:
        return True  # Mute
    return False


async def change_user_status(user_id, status: int, reason: str | None = None):
    """Status 1 is ban or 0 unban. On ban, save reason and date; on unban, clear them."""
    db: aiosqlite.Connection = await db_manager.get_db()
    try:
        if status == 1:
            await db.execute(
                "UPDATE users_global SET status = 1, ban_reason = ?, ban_date = CURRENT_TIMESTAMP WHERE user_id = ?",
                (reason, user_id),
            )
        else:
            await db.execute(
                "UPDATE users_global SET status = 0, ban_reason = NULL, ban_date = NULL WHERE user_id = ?",
                (user_id,),
            )
        await db.commit()
    except Exception as e:
        await send_error_log(f"Failed to update user status for user={user_id}: {e}")


async def add_ai_check(user_id):
    """Statistics: +1 to the number of this user's texts checked by AI."""
    db: aiosqlite.Connection = await db_manager.get_db()
    try:
        await db.execute(
            "UPDATE users_global SET ai_checks = COALESCE(ai_checks, 0) + 1 WHERE user_id = ?",
            (user_id,),
        )
        await db.commit()
    except Exception as e:
        await send_error_log(f"Failed to save AI check for user={user_id}: {e}")


async def save_trigger_reason(user_id, reason: str):
    """Statistics: which filter banned or muted the user. Admin buttons don't change it."""
    db: aiosqlite.Connection = await db_manager.get_db()
    try:
        await db.execute(
            "UPDATE users_global SET trigger_reason = ? WHERE user_id = ?",
            (reason, user_id),
        )
        await db.commit()
    except Exception as e:
        await send_error_log(f"Failed to save trigger reason for user={user_id}: {e}")


async def get_user_lifespan(user_id, chat_id):
    """Return seconds since user first joined this chat, or None if not found in DB."""
    db: aiosqlite.Connection = await db_manager.get_db()
    cursor = await db.execute(
        "SELECT join_date, (strftime('%s','now') - strftime('%s', join_date)) FROM chat_stats WHERE user_id = ? AND channel_id = ?",
        (user_id, chat_id),
    )
    seconds = await cursor.fetchone()
    if seconds:
        return seconds[1]
    return None


async def save_bot_admin_status(chat_id, is_admin: bool):
    """Remember whether the bot is admin in this chat (memory + chat_links.bot_is_admin)."""
    BOT_IS_ADMIN[chat_id] = is_admin
    db: aiosqlite.Connection = await db_manager.get_db()
    try:
        await db.execute(
            "UPDATE chat_links SET bot_is_admin = ? WHERE chat_id = ?",
            (int(is_admin), chat_id),
        )
        await db.commit()
    except Exception as e:
        await send_error_log(f"Failed to save bot admin status for chat={chat_id}: {e}")


async def check_bot_admin(bot, chat_id):
    """Ask Telegram if the bot is admin in this chat and save the answer."""
    try:
        member = await bot.get_chat_member(chat_id, bot.id)
    except Exception as e:
        await send_error_log(f"Failed to check bot admin status in chat={chat_id}: {e}")
        BOT_IS_ADMIN[chat_id] = True  # unknown — keep old behavior, don't ask again
        return
    await remember_bot_member(chat_id, member)


async def remember_bot_member(chat_id, member):
    """Save bot status and its delete/ban rights in this chat (member = bot's ChatMember)."""
    is_admin = member.status in ("administrator", "creator")
    if is_admin:
        BOT_RIGHTS[chat_id] = {
            # creator has no can_* fields and can do everything
            "delete": bool(getattr(member, "can_delete_messages", True)),
            "ban": bool(getattr(member, "can_restrict_members", True)),
        }
    else:
        BOT_RIGHTS.pop(chat_id, None)
    await save_bot_admin_status(chat_id, is_admin)


def bot_is_admin(chat_id) -> bool:
    """True if bot is admin in this chat, or if status is not known yet.
    An admin with neither delete nor ban rights can't do anything, so it counts as not admin."""
    rights = BOT_RIGHTS.get(chat_id)
    if rights and not rights["delete"] and not rights["ban"]:
        return False
    return BOT_IS_ADMIN.get(chat_id, True)
