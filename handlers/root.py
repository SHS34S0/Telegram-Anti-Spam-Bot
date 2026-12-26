import html
import logging
import time
from collections import Counter

from pympler import asizeof

from aiogram import Bot, F, Router
import aiosqlite
import filters as fl
import mtproto
import utils
from database import db_manager
import io
import asyncio
import imagehash
from PIL import Image

from aiogram.types import (
    BufferedInputFile,
    Message,
    CallbackQuery,
    InlineKeyboardButton,
    ChatPermissions,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
import config

chats_info = {}
stats = Counter()
START_TIME = time.time()


def _format_uptime() -> str:
    delta = int(time.time() - START_TIME)
    days, remainder = divmod(delta, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, seconds = divmod(remainder, 60)
    if days:
        return f"{days} д {hours} год {minutes} хв"
    if hours:
        return f"{hours} год {minutes} хв"
    return f"{minutes} хв {seconds} с"


def _format_bytes(size: int) -> str:
    if size >= 1_048_576:
        return f"{size / 1_048_576:.1f} МБ"
    if size >= 1024:
        return f"{size / 1024:.1f} КБ"
    return f"{size} Б"


def _hit_rate(ci) -> str:
    """Return cache hit rate as a percent string, or '—' if cache was never used."""
    total = ci.hits + ci.misses
    return f"{ci.hits / total * 100:.0f}%" if total else "—"


def _get_proc_info() -> dict:
    """Read memory and thread stats from /proc/self/status. Returns dict with human-readable sizes."""
    fields = {"VmRSS", "VmPeak", "VmHWM", "VmSwap", "Threads", "FDSize"}
    result = {}
    try:
        with open("/proc/self/status") as f:
            for line in f:
                key = line.split(":")[0]
                if key in fields:
                    parts = line.split()
                    # lines with kB: ["VmRSS:", "187432", "kB"]
                    # lines without: ["Threads:", "3"]
                    value = int(parts[1])
                    result[key] = (
                        _format_bytes(value * 1024) if len(parts) == 3 else str(value)
                    )
    except Exception:
        pass
    return result


logger = logging.getLogger(__name__)


async def mass_unban(bot, db, user_id, ignore_chat_id):
    # All permissions enabled used to restore a muted user
    full_permissions = ChatPermissions(
        can_send_messages=True,
        can_send_media_messages=True,
        can_send_polls=True,
        can_send_other_messages=True,
        can_add_web_page_previews=True,
        can_change_info=False,
        can_invite_users=True,
        can_pin_messages=False,
    )

    try:
        async with db.execute(
            "SELECT chat_id FROM chat_links WHERE chat_id != ? AND chat_id LIKE '-100%'",
            (ignore_chat_id,),
        ) as cursor:
            all_chats = await cursor.fetchall()

        if not all_chats:
            return

        logger.warning(
            f"Starting mass unban for user {user_id} in {len(all_chats)} chats"
        )
        for row in all_chats:
            await asyncio.sleep(0.9)
            target_chat_id = row[0]  # rows are tuples like [(123,), (456,)]
            dead_chat_reason = None  # set if chat is gone or bot was kicked

            # Step 1: try to unmute (restore permissions). Fails if user is banned — that's ok.
            try:
                await bot.restrict_chat_member(
                    chat_id=target_chat_id,
                    user_id=user_id,
                    permissions=full_permissions,
                )
            except Exception as e:
                logger.warning(f"Restrict failed in chat {target_chat_id}: {e}")
                if "chat not found" in str(e) or "bot was kicked" in str(e):
                    dead_chat_reason = str(e)

            # Step 2: unban only if actually banned (safe for non-banned users)
            try:
                await bot.unban_chat_member(
                    chat_id=target_chat_id,
                    user_id=user_id,
                    only_if_banned=True,
                )
            except Exception as e:
                logger.warning(f"Unban failed in chat {target_chat_id}: {e}")
                if dead_chat_reason is None and (
                    "chat not found" in str(e) or "bot was kicked" in str(e)
                ):
                    dead_chat_reason = str(e)

            # Remove chat from DB if it no longer exists or bot was kicked
            if dead_chat_reason:
                await db.execute(
                    "DELETE FROM chat_links WHERE chat_id = ?", (target_chat_id,)
                )
                await db.commit()
                logger.warning(
                    f"Removed dead chat {target_chat_id} from DB: {dead_chat_reason}"
                )

    except Exception as e:
        logger.warning(f"Error in mass_unban for user {user_id}: {e}")


async def mass_blocking(bot, db, user_id, ignore_chat_id):
    try:
        async with db.execute(
            "SELECT chat_id FROM chat_links WHERE chat_id != ? AND chat_id LIKE '-100%'",
            (ignore_chat_id,),
        ) as cursor:
            all_chats = await cursor.fetchall()

        if not all_chats:
            return

        logger.warning(
            f"Starting mass ban for user {user_id} in {len(all_chats)} chats"
        )
        for row in all_chats:
            await asyncio.sleep(0.9)
            target_chat_id = row[0]  # rows are tuples like [(123,), (456,)]
            try:
                await bot.ban_chat_member(chat_id=target_chat_id, user_id=user_id)
            except Exception as e:
                logger.warning(f"Failed to ban {user_id} in chat {target_chat_id}: {e}")
                if "chat not found" in str(e) or "bot was kicked" in str(e):
                    await db.execute(
                        "DELETE FROM chat_links WHERE chat_id = ?", (target_chat_id,)
                    )
                    await db.commit()
                    logger.warning(f"Removed dead chat {target_chat_id} from DB: {e}")
    except Exception as e:
        logger.warning(f"Error in mass_blocking for user {user_id}: {e}")


def _get_phash_str(bio):
    return str(imagehash.phash(Image.open(bio)))


async def user_info(
    bot,
    c_id,
    u_id,
    user_full_name,
    chat_name,
    text,
    message_id: int | None = None,
    avatar: io.BytesIO | None = None,
    reason: str | None = None,
):
    """Send a moderation alert to the superadmin with user photo and inline buttons.
    First alert: photo + buttons for manual review. Second alert (same user): auto-ban immediately,
    then the same card with an auto-ban title.
    avatar: photo already downloaded by the new-user checks; if None, it is taken via Telethon.
    reason: filter name for the database on auto-ban; if None, the first line of the card text."""
    # user name, chat name and message text may contain "<", which breaks parse_mode="HTML"
    title = f'⚠️ <a href="tg://user?id={u_id}">{html.escape(user_full_name)}</a>'
    card_text = html.escape(text)
    clean_c_id = (
        str(c_id).replace("-100", "", 1) if str(c_id).startswith("-100") else str(c_id)
    )
    # phones don't open t.me/c/<chat> without a message number; a number that doesn't exist opens the chat
    chat_line = f'Чат: <a href="https://t.me/c/{clean_c_id}/999999999">{html.escape(chat_name)}</a>'

    # Second alert for same user = auto-ban, the card below is sent as a notice
    second_alert = u_id in fl.SUSPICIOUS_USERS
    if second_alert:
        logger.warning(
            f"User {u_id} ({user_full_name}) triggered alert twice in {c_id}: {text}"
        )
        fl.SUSPICIOUS_USERS.pop(int(u_id), None)
        fl.GLOBAL_BANNED.add(u_id)
        await fl.save_trigger_reason(u_id, f"auto-ban: {reason or text.strip().splitlines()[0]}")
        await utils.delete_user_history(bot, u_id)

        # Delete the message that triggered this alert
        if message_id:
            try:
                await bot.delete_message(chat_id=c_id, message_id=message_id)
            except Exception as e:
                await fl.send_error_log(f"Auto-ban: failed to delete msg={message_id} in chat={c_id} for user={u_id}: {e}")

        # Ban user in the current chat immediately
        try:
            await bot.ban_chat_member(chat_id=c_id, user_id=u_id)
            await fl.send_remote_log(config.help_token, config.root, "AUTO-BAN (second alert)", user_id=u_id, user_name=user_full_name, chat_name=chat_name)
        except Exception as e:
            await fl.send_error_log(f"Auto-ban: failed to ban {u_id} ({user_full_name}) in {c_id}: {e}")

        title = title.replace("⚠️", "🚫", 1) + " — авто-бан (повторне спрацювання)"

    no_photo_text = "Фото профілю відсутнє"
    if avatar is None:
        profile = await mtproto.get_profile(u_id)
        avatar = await mtproto.download_avatar(profile)
        if profile is None or profile["photo"]:
            no_photo_text = "Фото не вдалося отримати"

    if avatar is None:
        await bot.send_message(
            chat_id=str(config.root),
            text=f"{title}\n{chat_line}\nФільтр: {card_text}\n({no_photo_text})",
            parse_mode="HTML",
            reply_markup=moder_menu(u_id),
        )
        if not second_alert:
            fl.SUSPICIOUS_USERS[u_id] = [time.time(), 0]  # [time added, AI checks of later messages]
        return

    # skip if hash already in DB (but always report an auto-ban)
    if not second_alert and await fl.check_hash_bytes(avatar):
        return

    # hash for the "add photo" button
    avatar.seek(0)
    loop = asyncio.get_running_loop()
    photo_phash = await loop.run_in_executor(None, _get_phash_str, avatar)

    info_text = (
        f"{title}\n"
        f"{chat_line}\n"
        f"Фільтр: {card_text}"
    )

    # First alert — remember the user and send photo for manual review
    if not second_alert:
        fl.SUSPICIOUS_USERS[u_id] = [time.time(), 0]  # [time added, AI checks of later messages]

    await bot.send_photo(
        chat_id=str(config.root),
        photo=BufferedInputFile(avatar.getvalue(), filename="avatar.jpg"),
        caption=info_text,
        reply_markup=moder_menu(u_id, photo_phash),
        parse_mode="HTML",
    )


def moder_menu(user_id, photo_hash=None):
    builder = InlineKeyboardBuilder()

    builder.add(
        InlineKeyboardButton(
            text="Bot", callback_data=f"black_list:{user_id}", style="danger"
        )
    )

    if photo_hash is not None:
        builder.add(
            InlineKeyboardButton(
                text=f"📷 Додати фото",
                callback_data=f"add_photo:{user_id}:{photo_hash}",
            )
        )
    builder.add(
        InlineKeyboardButton(
            text="Human", callback_data=f"unblock:{user_id}", style="success"
        )
    )
    builder.add(
        InlineKeyboardButton(text="Skip", callback_data=f"skip_suspect:{user_id}")
    )

    builder.adjust(3, 1)
    return builder.as_markup()


async def build_user_card(user_id: int):
    """Build text and buttons with everything the DB knows about a user (no Telegram API calls)."""
    db = await db_manager.get_db()

    cursor = await db.execute(
        "SELECT name, username, status, last_seen, ban_reason, ban_date FROM users_global WHERE user_id = ?",
        (user_id,),
    )
    user = await cursor.fetchone()
    if not user:
        return f"🤷 Користувача <code>{user_id}</code> немає в базі", None
    name, username, status, last_seen, ban_reason, ban_date = user

    cursor = await db.execute(
        "SELECT old_name, old_username FROM name_history WHERE user_id = ? ORDER BY change_date DESC LIMIT 5",
        (user_id,),
    )
    old_names = await cursor.fetchall()

    cursor = await db.execute(
        "SELECT channel_id, join_date FROM chat_stats WHERE user_id = ? ORDER BY join_date DESC LIMIT 30",
        (user_id,),
    )
    chats = await cursor.fetchall()

    text = f'👤 <a href="tg://user?id={user_id}">{name}</a> (@{username or "—"})  ID <code>{user_id}</code>\n'
    if old_names:
        old_list = []
        for old_name, old_username in old_names:
            old_list.append(f"«{old_name}» (@{old_username or '—'})")
        text += f"Колишні імена: {', '.join(old_list)}\n"
    text += f"Остання активність: {last_seen}\n\n"

    if status == 1:
        text += f"Чорний список (база): 🚫 так, з {ban_date or 'невідомо'}\n"
        text += f"Причина: {ban_reason or 'невідома (бан до 22.12.2026)'}\n"
    else:
        text += "Чорний список (база): ✅ ні\n"
    in_memory = "так" if user_id in fl.GLOBAL_BANNED else "ні"
    is_suspicious = "так" if user_id in fl.SUSPICIOUS_USERS else "ні"
    text += f"Зараз у пам'яті: {in_memory} · у підозрілих: {is_suspicious}\n\n"

    builder = InlineKeyboardBuilder()
    if chats:
        text += "Спільноти, де бот його бачив:\n"
        for chat_id, join_date in chats:
            chat_name = chats_info.get(chat_id, str(chat_id))
            text += f"• {chat_name} (вступив {str(join_date)[:10]})\n"
            builder.row(
                InlineKeyboardButton(
                    text="⛔ Бан", callback_data=f"uc_ban:{chat_id}:{user_id}", style="danger"
                ),
                InlineKeyboardButton(
                    text=chat_name[:25], callback_data=f"uc_none:{chat_id}:{user_id}"
                ),
                InlineKeyboardButton(
                    text="🔓 Розбан", callback_data=f"uc_unban:{chat_id}:{user_id}", style="success"
                ),
            )
    else:
        text += "Спільнот у базі немає\n"

    builder.row(
        InlineKeyboardButton(
            text="🚫 Global +", callback_data=f"uc_gadd:0:{user_id}", style="danger"
        ),
        InlineKeyboardButton(
            text="✅ Global −", callback_data=f"uc_gdel:0:{user_id}", style="success"
        ),
    )
    builder.row(
        InlineKeyboardButton(
            text="🌍 Бан у всіх чатах", callback_data=f"uc_massban:0:{user_id}", style="danger"
        ),
    )
    return text, builder.as_markup()


########################################################################3
root_router = Router()
root_router.message.filter(F.chat.type == "private")


@root_router.message()
async def root_info(message: Message, bot: Bot):
    db = await db_manager.get_db()
    c_id = message.chat.id
    if c_id == config.root:
        user_full_name = message.from_user.full_name
        chat_name = message.chat.title or "Особисті повідомлення"
        if message.text and message.text.isdigit():
            # user ID — show user card with ban/unban buttons
            card_text, card_buttons = await build_user_card(int(message.text))
            await message.answer(card_text, reply_markup=card_buttons, parse_mode="HTML")
        if message.text and message.text.lower() == "cache":
            ci_chat = fl.get_chat_settings.cache_info()
            ci_msg = fl.msg_count.cache_info()
            ci_dc = fl.check_dc_number.cache_info()
            ci_spam = fl.is_spam.cache_info()
            await bot.send_message(
                chat_id=str(config.root),
                text=(
                    f"💾 <b>Кеш (alru_cache):</b>\n\n"
                    f"  chat_settings: <b>{ci_chat.currsize}</b> / {ci_chat.maxsize} зап. | ⚡ <b>{_hit_rate(ci_chat)}</b> ({ci_chat.hits}↑ {ci_chat.misses}↓)\n"
                    f"  msg_count: <b>{ci_msg.currsize}</b> / {ci_msg.maxsize} зап. | ⚡ <b>{_hit_rate(ci_msg)}</b> ({ci_msg.hits}↑ {ci_msg.misses}↓)\n"
                    f"  check_dc: <b>{ci_dc.currsize}</b> / {ci_dc.maxsize} зап. | ⚡ <b>{_hit_rate(ci_dc)}</b> ({ci_dc.hits}↑ {ci_dc.misses}↓)\n"
                    f"  is_spam: <b>{ci_spam.currsize}</b> / {ci_spam.maxsize} зап. | ⚡ <b>{_hit_rate(ci_spam)}</b> ({ci_spam.hits}↑ {ci_spam.misses}↓)"
                ),
                parse_mode="HTML",
            )
        if message.text and message.text.lower() == "chats":
            chats_text = ""
            for index, chat in enumerate(chats_info.items(), start=1):
                c_id = chat[0]
                clean_c_id = (
                    str(c_id).replace("-100", "", 1)
                    if str(c_id).startswith("-100")
                    else str(c_id)
                )
                chat_name = chat[1]
                # bot status in this chat (from BOT_IS_ADMIN / BOT_RIGHTS)
                rights = fl.BOT_RIGHTS.get(c_id)
                if fl.BOT_IS_ADMIN.get(c_id) is False:
                    status = "🚫 не адмін"
                elif rights is None:
                    status = "❔"  # not checked yet or check failed
                elif not rights["delete"] and not rights["ban"]:
                    status = "⚠️ без права видаляти і банити"
                elif not rights["ban"]:
                    status = "⚠️ без права банити"
                elif not rights["delete"]:
                    status = "⚠️ без права видаляти"
                else:
                    status = "✅ всі права"
                chats_text += (
                    f'{index} <a href="https://t.me/c/{clean_c_id}/999999999">{html.escape(chat_name)}</a> — {status}\n'
                )
            await bot.send_message(
                chat_id=str(config.root),
                text=f"📊 Список активних чатів з моменту перезавантаження:\n⏱ Час роботи: <b>{_format_uptime()}</b>\n\n{chats_text}",
                parse_mode="HTML",
            )
        if message.text and message.text.lower() == "mem":
            p = _get_proc_info()
            msg_total = sum(
                len(msgs)
                for chats in fl.MSG_HISTORY.values()
                for msgs in chats.values()
            )
            swap_line = (
                f"  Swap: <b>{p.get('VmSwap', 'н/д')}</b>\n"
                if p.get("VmSwap", "0 Б") != "0 Б"
                else ""
            )
            await bot.send_message(
                chat_id=str(config.root),
                text=(
                    f"🧠 <b>Пам'ять процесу</b>  ⏱ {_format_uptime()}\n"
                    f"  Зараз (RSS): <b>{p.get('VmRSS', 'н/д')}</b>\n"
                    f"  Пік (HWM):   <b>{p.get('VmHWM', 'н/д')}</b>\n"
                    f"  Пік (Peak):  <b>{p.get('VmPeak', 'н/д')}</b>\n"
                    f"{swap_line}"
                    f"  Потоки: <b>{p.get('Threads', 'н/д')}</b>  |  "
                    f"FD: <b>{p.get('FDSize', 'н/д')}</b>\n\n"
                    f"📦 <b>Структури:</b>\n"
                    f"  GLOBAL_BANNED: <b>{len(fl.GLOBAL_BANNED)}</b> зап. — {_format_bytes(asizeof.asizeof(fl.GLOBAL_BANNED))}\n"
                    f"  PHOTO_HASH: <b>{len(fl.PHOTO_HASH)}</b> зап. — {_format_bytes(asizeof.asizeof(fl.PHOTO_HASH))}\n"
                    f"  MSG_HISTORY: <b>{len(fl.MSG_HISTORY)}</b> юз. / <b>{msg_total}</b> пов. — {_format_bytes(asizeof.asizeof(fl.MSG_HISTORY))}\n"
                    f"  REACTION_HISTORY: <b>{len(fl.REACTION_HISTORY)}</b> юз. — {_format_bytes(asizeof.asizeof(fl.REACTION_HISTORY))}\n"
                    f"  SUSPICIOUS_USERS: <b>{len(fl.SUSPICIOUS_USERS)}</b> зап. — {_format_bytes(asizeof.asizeof(fl.SUSPICIOUS_USERS))}\n"
                    f"  LINKS_HISTORY: <b>{len(fl.LINKS_HISTORY)}</b> зап. — {_format_bytes(asizeof.asizeof(fl.LINKS_HISTORY))}\n"
                    f"  PASSPORT_HASHES: <b>{len(fl.PASSPORT_HASHES)}</b> зап. — {_format_bytes(asizeof.asizeof(fl.PASSPORT_HASHES))}\n\n"
                    f"💾 <b>Кеш (alru_cache):</b>\n"
                    f"  msg_count: <b>{fl.msg_count.cache_info().currsize}</b> зап. — {_format_bytes(asizeof.asizeof(getattr(fl.msg_count, '_LRUCacheWrapper__cache', {})))}\n"
                    f"  chat_settings: <b>{fl.get_chat_settings.cache_info().currsize}</b> зап. — {_format_bytes(asizeof.asizeof(getattr(fl.get_chat_settings, '_LRUCacheWrapper__cache', {})))}\n"
                    f"  check_dc: <b>{fl.check_dc_number.cache_info().currsize}</b> зап. — {_format_bytes(asizeof.asizeof(getattr(fl.check_dc_number, '_LRUCacheWrapper__cache', {})))}\n"
                    f"  is_spam: <b>{fl.is_spam.cache_info().currsize}</b> зап. — {_format_bytes(asizeof.asizeof(getattr(fl.is_spam, '_LRUCacheWrapper__cache', {})))}"
                ),
                parse_mode="HTML",
            )
        if message.text and message.text.lower() in ["stats", "stat", "statistics"]:
            # bot admin status in chats seen since restart
            active_chats = len(fl.BOT_IS_ADMIN)
            admin_chats = 0
            for is_admin in fl.BOT_IS_ADMIN.values():
                if is_admin:
                    admin_chats += 1
            not_admin_chats = active_chats - admin_chats
            no_delete_chats = 0
            no_ban_chats = 0
            for rights in fl.BOT_RIGHTS.values():
                if not rights["delete"]:
                    no_delete_chats += 1
                if not rights["ban"]:
                    no_ban_chats += 1
            await bot.send_message(
                chat_id=str(config.root),
                text=(
                    f"📊 <b>Статистика з моменту перезапуску</b>\n"
                    f"⏱ Час роботи: <b>{_format_uptime()}</b>\n\n"
                    f"🚫 <b>Бани: {stats['total ban']}</b>\n"
                    f"  Глобальний чорний список: <b>{stats['global ban']}</b>\n"
                    f"  Хеш фото: <b>{stats['found hash']}</b>\n"
                    f"  Китайські символи: <b>{stats['chinese']}</b>\n"
                    f"  Підозрілі символи: <b>{stats['bad chars']}</b>\n"
                    f"  Канал у профілі: <b>{stats['bad channel']}</b>\n"
                    f"  Погане біо: <b>{stats['bad bio']}</b>\n"
                    f"  AI: <b>{stats['ai']}</b>\n"
                    f"  AI на наступних повідомленнях: <b>{stats['ai later message']}</b>\n"
                    f"  Реакції: <b>{stats['reaction ban']}</b>\n\n"
                    f"🔇 <b>Мути: {stats['total mute']}</b>\n"
                    f"  Поганий DC: <b>{stats['bad dc']}</b>\n"
                    f"  Емодзі спам: <b>{stats['emoji checker']}</b>\n"
                    f"  Посилання (3 за 3 хв): <b>{stats['links mute']}</b>\n\n"
                    f"🗑 <b>Видалено повідомлень: {stats['total delete messages']}</b>\n"
                    f"  Тільки видалено, без покарання:\n"
                    f"    Посилання: <b>{stats['stop links']}</b>\n"
                    f"    Номер карти: <b>{stats['card numbers']}</b>\n"
                    f"    Стоп канал: <b>{stats['stop channel']}</b>\n"
                    f"    Емодзі: <b>{stats['emoji delete']}</b>\n\n"
                    f"🕐 <b>Пізня аватарка</b> (новачки ID &gt; 7,7 млрд без аватарки):\n"
                    f"  Перевірялось: <b>{stats['late avatar queued']}</b>\n"
                    f"  Знову без аватарки в іншому чаті (нова перевірка не ставилась): <b>{stats['late avatar repeat']}</b>\n"
                    f"  З'явилась на спробі 1/2/3/4/5 (+5/+10/+15/+20/+25 хв): <b>{stats['late avatar found 1']}</b> / <b>{stats['late avatar found 2']}</b> / <b>{stats['late avatar found 3']}</b> / <b>{stats['late avatar found 4']}</b> / <b>{stats['late avatar found 5']}</b>\n\n"
                    f"🤖 <b>AI (is_spam):</b> запитів: <b>{fl.is_spam.cache_info().misses}</b>, з кешу: <b>{fl.is_spam.cache_info().hits}</b>\n\n"
                    f"🛡 <b>Адмінка бота (активні чати з моменту перезапуску):</b>\n"
                    f"  Активних чатів: <b>{active_chats}</b>\n"
                    f"  Бот адмін: <b>{admin_chats}</b>\n"
                    f"     без права видаляти: <b>{no_delete_chats}</b>\n"
                    f"     без права банити: <b>{no_ban_chats}</b>\n"
                    f"  Бот не адмін: <b>{not_admin_chats}</b>"
                ),
                parse_mode="HTML",
            )
        return


@root_router.callback_query(
    F.data.startswith(
        (
            "black_list:",
            "unblock:",
            "add_photo:",
            "skip_suspect:",
        )
    )
)
async def admin_settings(callback: CallbackQuery, bot: Bot):
    """Buttons under the alert cards: Bot, Human, Skip, Add photo. Superadmin only."""
    if callback.from_user.id != config.root:
        await callback.answer()
        return
    db = await db_manager.get_db()
    list_data = callback.data
    value = list_data.split(":")[1]
    result = list_data.split(":")[0]
    if result.startswith("black_list"):
        fl.GLOBAL_BANNED.add(int(value))
        await utils.delete_user_history(bot, int(value))
        # status 1 is ban
        await fl.change_user_status(int(value), 1, "кнопка Bot (root)")
        await callback.answer(f"✅ Додано в чорний список", show_alert=True)
    elif result in ("unblock", "skip_suspect"):
        fl.GLOBAL_BANNED.discard(int(value))
        fl.SUSPICIOUS_USERS.pop(int(value), None)
        await fl.change_user_status(int(value), 0)
        if result == "unblock":
            await callback.answer("Відправляю запит зняття обмежень", show_alert=True)
            await mass_unban(bot, db, int(value), 111)
        else:
            await callback.answer(
                "✅ Юзера прибрано зі списку підозрюваних та чорного списку",
                show_alert=True,
            )

    elif result.startswith("add_photo"):
        parts = list_data.split(":")
        user_to_clear = int(parts[1])
        hash_value = parts[2]
        await db.execute(
            """
            INSERT INTO photo_hash (hash, last_seen) VALUES (?, CURRENT_TIMESTAMP)
            ON CONFLICT(hash) DO UPDATE SET last_seen = CURRENT_TIMESTAMP
            """,
            (hash_value,),
        )
        await db.commit()

        try:
            new_hash_obj = imagehash.hex_to_hash(hash_value)
            fl.PHOTO_HASH.add(new_hash_obj)
            # clear user cache for this session
            fl.check_dc_number.cache_invalidate(bot, user_to_clear)
            await callback.answer(
                "✅ Фото додано в базу\nКеш юзера очищено!", show_alert=True
            )

        except Exception as e:
            logger.warning(f"Failed to update photo hash dict: {e}")
            await callback.answer()

@root_router.callback_query(F.data.startswith("uc_"))
async def user_card_buttons(callback: CallbackQuery, bot: Bot):
    """Buttons under the user card: ban/unban in one chat, add/remove from global blacklist."""
    if callback.from_user.id != config.root:
        await callback.answer()
        return
    action, chat_id, user_id = callback.data.split(":")
    chat_id = int(chat_id)
    user_id = int(user_id)

    if action == "uc_none":
        await callback.answer()
        return

    if action == "uc_ban":
        try:
            await bot.ban_chat_member(chat_id=chat_id, user_id=user_id)
            result = "⛔ Забанено в цьому чаті"
        except Exception as e:
            result = f"❌ Не вдалося забанити: {e}"
    elif action == "uc_unban":
        try:
            await bot.unban_chat_member(chat_id=chat_id, user_id=user_id, only_if_banned=True)
            result = "🔓 Розбанено в цьому чаті"
        except Exception as e:
            result = f"❌ Не вдалося розбанити: {e}"
    elif action == "uc_gadd":
        fl.GLOBAL_BANNED.add(user_id)
        await fl.change_user_status(user_id, 1, "Global + (root)")
        result = "🚫 Додано в глобальний чорний список"
    elif action == "uc_massban":
        # runs in background: ~0.9 s per chat, takes a few minutes
        db = await db_manager.get_db()
        asyncio.create_task(mass_blocking(bot, db, user_id, 111))
        result = "🌍 Масовий бан запущено у фоні (кілька хвилин)"
    elif action == "uc_gdel":
        fl.GLOBAL_BANNED.discard(user_id)
        fl.SUSPICIOUS_USERS.pop(user_id, None)
        await fl.change_user_status(user_id, 0)
        result = "✅ Прибрано з глобального чорного списку"
    else:
        await callback.answer()
        return

    await callback.answer(result[:200], show_alert=True)

    # refresh the card so it shows the new status
    card_text, card_buttons = await build_user_card(user_id)
    try:
        await callback.message.edit_text(card_text, reply_markup=card_buttons, parse_mode="HTML")
    except Exception:
        pass  # text did not change (e.g. per-chat ban) — Telegram refuses to edit
