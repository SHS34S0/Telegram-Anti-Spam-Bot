import asyncio
import sys
import time
from datetime import datetime, timedelta, timezone
import aiosqlite
import config
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import (
    Message,
)
import filters as fl
from handlers import root
from handlers.admin_panel import admin_router
from handlers.members_status import status_members
from handlers.reaction import message_reaction
from handlers.new_users import new_users
from handlers.reports import report_router
import logging
import messages as msg
import mtproto
import utils
from database import db_manager

# logger for this module
logger = logging.getLogger(__name__)

logging.basicConfig(
    handlers=[
        logging.FileHandler("my_log.log", encoding="utf-8"),  # write to log file
        logging.StreamHandler(),  # print to terminal
    ],
    level=logging.WARNING,
    format="[%(asctime)s] [%(name)s] %(levelname)s (line %(lineno)d): %(message)s",
)

TOKEN = config.TOKEN
ADMIN_STATUSES = {"administrator", "creator"}
###################################################################
# all handlers must be attached to a router or dispatcher
dp = Dispatcher()
dp.include_router(admin_router)
# report_router must be before root_router: root_router has a catch-all private handler
# that would eat /reports before report_router ever sees it
dp.include_router(report_router)
dp.include_router(root.root_router)
dp.include_router(status_members)
dp.include_router(message_reaction)
dp.include_router(new_users)

# Wrap echo_handler in its own router so report_router takes priority
main_router = Router()
dp.include_router(main_router)


@main_router.message(F.chat.type.in_({"group", "supergroup"}))
@main_router.edited_message(F.chat.type.in_({"group", "supergroup"}))
async def echo_handler(message: Message, bot: Bot) -> None:
    db: aiosqlite.Connection = await db_manager.get_db()
    if message.from_user and message.from_user.id == 777000:
        return
    if message.new_chat_members or message.left_chat_member:
        return
    ####################
    u_id = message.from_user.id
    fl.ACTIVE_USERS.add(u_id)
    username = message.from_user.username  # username may be None
    user_full_name = message.from_user.full_name
    c_id = message.chat.id
    # track message so we can bulk-delete on ban
    if u_id not in fl.MSG_HISTORY:
        fl.MSG_HISTORY[u_id] = {}
    if c_id not in fl.MSG_HISTORY[u_id]:
        fl.MSG_HISTORY[u_id][c_id] = {}
    chat_name = message.chat.title or "Особисті повідомлення"
    settings = await fl.get_chat_settings(c_id)
    # first message in this chat since restart — check if bot is still admin here
    if c_id not in fl.BOT_IS_ADMIN:
        await fl.check_bot_admin(bot, c_id)
    # caption is used when media has a text under it (photo, video, etc.)
    text = message.text or message.caption
    fl.MSG_HISTORY[u_id][c_id][message.message_id] = (
        time.time(),
        text[:200] if text else f"[{fl.massage_type_check(message)}]",
    )
    entities = message.entities or message.caption_entities
    # active chats
    if c_id not in root.chats_info:
        root.chats_info[c_id] = chat_name

    if u_id in fl.GLOBAL_BANNED:
        await utils.safe_delete(message)
        await utils.safe_ban(bot, c_id, u_id, reason="global ban")
        asyncio.create_task(
            utils.send_timed_msg(bot, c_id, msg.SpamMessage.spam(user_full_name))
        )
        logger.warning(
            f"User {u_id} banned in {c_id} — was already in global blacklist"
        )
        return
    if settings:
        (
            owner_id,
            rus_language,
            stop_word,
            stop_channel,
            stop_links,
            card_number,
            emoji_checker,
            reaction_spam,
        ) = settings

        if message.sender_chat and stop_channel == 1:
            if message.sender_chat.id == message.chat.id:
                return  # this is an admin
            elif message.is_automatic_forward:  # repost from linked channel
                return
            # spammer or anonymous user
            await utils.safe_delete(message)
            root.stats["stop channel"] += 1
            return

        # moved up from the new-user block: the Chinese check below needs is_new
        # before the links filter, which returns early on the first link
        passport_unchanged = await fl.register_or_update_passport(
            u_id, user_full_name, username
        )
        is_new = not await fl.msg_count(u_id, c_id)
        profile_changed_on_edit = message.edit_date and not passport_unchanged
        passport_hash = hash((u_id, user_full_name, username))

        # first message with Chinese characters: mute (testing, not ban yet)
        # TODO: after testing, probably replace mute with ban and remove the root alert (user_info)
        if is_new and text and fl.chinese_count(text) >= 2:
            await utils.safe_delete(message)
            await utils.safe_mute(message, u_id, reason="chinese")
            await root.user_info(
                bot,
                c_id,
                u_id,
                user_full_name,
                chat_name,
                f"Китайські символи\n{fl.generate_message_link(message)}\n\n{text[:200]}",
            )
            asyncio.create_task(
                utils.send_timed_msg(
                    bot, c_id, msg.SpamMessage.chinese_spam(user_full_name)
                )
            )
            return
        # check for spam Unicode chars
        if text and fl.has_weird_chars(text):
            await utils.safe_delete(message)
            await utils.safe_ban(bot, c_id, u_id, reason="bad chars")
            asyncio.create_task(
                utils.send_timed_msg(bot, c_id, msg.SpamMessage.spam(user_full_name))
            )
            return
        # get_chat_member below needs admin rights — skip the filter if bot is not admin here
        if text and card_number == 1 and fl.bot_is_admin(c_id) and fl.check_card(text):
            try:
                member_chat = await bot.get_chat_member(
                    chat_id=c_id, user_id=message.from_user.id
                )
                if member_chat.status in ADMIN_STATUSES:
                    pass  # admins are allowed
                else:
                    await utils.safe_delete(message)
                    asyncio.create_task(
                        utils.send_timed_msg(
                            bot,
                            c_id,
                            msg.SpamMessage.stop_card_number(u_id, user_full_name),
                        )
                    )
                    root.stats["card numbers"] += 1
                    return  # chat is clean, stop here
            except Exception as e:
                await fl.send_error_log(
                    f"Card filter error: chat={c_id} user={u_id} msg={message.message_id}: {e}"
                )
                await utils.safe_delete(message)
                asyncio.create_task(
                    utils.send_timed_msg(
                        bot,
                        c_id,
                        msg.SpamMessage.stop_card_number(u_id, user_full_name),
                    )
                )
                return
        if text and emoji_checker == 1:
            kef = fl.emoji_checker(text)
            if kef >= 90:
                pass
            elif kef >= 70:
                await utils.safe_delete(message)
                await root.user_info(
                    bot,
                    c_id,
                    u_id,
                    user_full_name,
                    chat_name,
                    f"emoji checker\n\n{(text or 'Медіа')[:200]}",
                )
                asyncio.create_task(
                    utils.send_timed_msg(
                        bot, c_id, msg.SpamMessage.emoji_spam(user_full_name)
                    )
                )
                root.stats["emoji checker"] += 1
                return
            else:
                await utils.safe_delete(message)
                await root.user_info(
                    bot,
                    c_id,
                    u_id,
                    user_full_name,
                    chat_name,
                    f"emoji checker\n\n{(text or 'Медіа')[:200]}",
                )
                # mute
                await utils.safe_mute(message, u_id, reason="emoji checker")
                asyncio.create_task(
                    utils.send_timed_msg(
                        bot, c_id, msg.SpamMessage.emoji_spam(user_full_name)
                    )
                )
                return
        # get_chat_member below needs admin rights — skip the filter if bot is not admin here
        if stop_links == 1 and fl.bot_is_admin(c_id):
            bad_types = {"mention", "url", "text_link"}
            if entities and any(e.type in bad_types for e in entities):
                try:
                    member_chat = await bot.get_chat_member(
                        chat_id=c_id, user_id=message.from_user.id
                    )
                    if member_chat.status in ADMIN_STATUSES:
                        pass  # admins are allowed
                    elif fl.is_good_mention(entities, text):
                        pass
                    else:
                        await utils.safe_delete(message)
                        root.stats["stop links"] += 1
                        if fl.count_links(u_id, c_id):
                            await utils.safe_mute(message, u_id)
                            asyncio.create_task(
                                utils.send_timed_msg(
                                    bot,
                                    c_id,
                                    msg.SpamMessage.stop_links_mute(
                                        u_id, user_full_name
                                    ),
                                )
                            )
                        else:
                            asyncio.create_task(
                                utils.send_timed_msg(
                                    bot,
                                    c_id,
                                    msg.SpamMessage.stop_links(u_id, user_full_name),
                                )
                            )
                            return
                except Exception as e:
                    await fl.send_error_log(
                        f"Link filter error: chat={c_id} user={u_id} msg={message.message_id}: {e}"
                    )
                    await utils.safe_delete(message)
                    asyncio.create_task(
                        utils.send_timed_msg(
                            bot, c_id, msg.SpamMessage.stop_links(u_id, user_full_name)
                        )
                    )
                    return

        ###################
        if is_new or profile_changed_on_edit:
            if profile_changed_on_edit:
                # roll back hash added by register_or_update_passport — re-add only if clean
                fl.PASSPORT_HASHES.discard(passport_hash)

            if is_new:
                await db.execute(
                    """
                    INSERT INTO chat_stats (user_id, channel_id, msg_count, join_date)
                    VALUES (?, ?, 1, CURRENT_TIMESTAMP) ON CONFLICT(user_id, channel_id)
                            DO
                    UPDATE SET msg_count = msg_count + 1
                    """,
                    (u_id, c_id),
                )
                await db.commit()
                fl.msg_count.cache_invalidate(u_id, c_id)
            # a bot can't join a group by itself, someone added it: skip new-user checks
            if message.from_user.is_bot:
                return
            # one MTProto request: bio, precise DC and avatar date (None if Telethon failed)
            profile = await mtproto.get_profile(u_id)
            # avatar downloaded once via Telethon, used for hash and NudeNet (None → old way)
            avatar = await mtproto.download_avatar(profile)
            # statistics: profile data (avatar age and DC, bio, gifts, profile channel), saved the first time
            if profile:
                await fl.register_or_update_passport(u_id, user_full_name, username, profile)
            if avatar:
                if await fl.check_hash_bytes(avatar):
                    dc_number = 100
                else:
                    dc_number = profile["dc"]
            else:
                # old way: Bot API photo, hash check and 5 s retry if no photo
                dc_number = await fl.check_dc_number(bot, u_id)
                # precise DC from Telethon instead of the file_unique_id suffix (hash result 100 stays)
                if dc_number != 100 and profile and profile["dc"]:
                    dc_number = profile["dc"]
            # avatar younger than 1 day (False if avatar date is unknown: no avatar or Telethon failed)
            avatar_fresh = bool(
                profile
                and profile["photo_date"]
                and datetime.now(timezone.utc) - profile["photo_date"] < timedelta(days=1)
            )
            if dc_number == 100:
                await utils.safe_delete(message)
                await utils.safe_ban(bot, c_id, u_id, reason="found hash")
                fl.GLOBAL_BANNED.add(int(u_id))
                await utils.delete_user_history(bot, u_id)
                # status 1 is ban
                await fl.change_user_status(
                    int(u_id), 1, f"хеш спам-аватарки ({chat_name})"
                )
                asyncio.create_task(
                    utils.send_timed_msg(
                        bot, c_id, msg.SpamMessage.spam(user_full_name)
                    )
                )
                return
            # DC1/5 with fresh avatar: mute in this chat only; the alert below counts,
            # so a second alert is a global auto-ban. Otherwise the user goes on to the other checks and AI
            elif dc_number in [1, 5] and avatar_fresh:
                await utils.safe_delete(message)
                await utils.safe_mute(message, u_id, reason="bad dc")
                await root.user_info(
                    bot,
                    c_id,
                    u_id,
                    user_full_name,
                    chat_name,
                    f"DC {dc_number}\n{mtproto.avatar_age_text(profile)}🚫🚫🚫🚫🚫🚫🚫🚫🚫🚫\n{fl.generate_message_link(message)}\n\n{(text or 'Медіа')[:200]}",
                )
                asyncio.create_task(
                    utils.send_timed_msg(
                        bot, c_id, msg.SpamMessage.mute(user_full_name)
                    )
                )
                return
            # spam word in the title of the channel shown in the profile: mute (testing, not ban yet)
            # TODO: after testing, probably replace mute with ban
            if fl.has_spam_channel(profile):
                await utils.safe_delete(message)
                await utils.safe_mute(message, u_id, reason="bad channel")
                await root.user_info(
                    bot,
                    c_id,
                    u_id,
                    user_full_name,
                    chat_name,
                    f"Канал у профілі\n{profile['channel_title']}\n{mtproto.avatar_age_text(profile)}\n{fl.generate_message_link(message)}\n\n{(text or 'Медіа')[:200]}",
                )
                asyncio.create_task(
                    utils.send_timed_msg(
                        bot, c_id, msg.SpamMessage.mute(user_full_name)
                    )
                )
                return
            bio =await fl.check_user_bio(bot, u_id, profile)
            if bio:
                if bio == 100:
                    await utils.safe_delete(message)
                    await utils.safe_ban(bot, c_id, u_id, reason="bad bio")
                    asyncio.create_task(
                        utils.send_timed_msg(
                            bot, c_id, msg.SpamMessage.spam(user_full_name)
                        )
                    )
                    fl.GLOBAL_BANNED.add(int(u_id))
                    await utils.delete_user_history(bot, u_id)
                    return
                else:  # notify admin for manual review
                    if profile:
                        bio = profile["bio"]
                    else:
                        chat_info = await bot.get_chat(u_id)
                        bio = chat_info.bio
                    await root.user_info(
                        bot,
                        c_id,
                        u_id,
                        user_full_name,
                        chat_name,
                        f"Біо\n{mtproto.avatar_age_text(profile)}\n{bio}\n\n{fl.generate_message_link(message)}\n\n{(text or '')[:200]}",
                        message.message_id,
                    )
            if await fl.check_user_avatar(bot, message.from_user.id, avatar):
                await root.user_info(
                    bot,
                    c_id,
                    u_id,
                    user_full_name,
                    chat_name,
                    f"Фото\n{mtproto.avatar_age_text(profile)}⛔️⛔️⛔️⛔️⛔️⛔️\n{fl.generate_message_link(message)}\n\n{(text or '')[:200]}",
                )
            # AI check for new users with high ID (fresh accounts), suspicious DC
            # (DC1/5 get here only with avatar older than 1 day) or avatar younger than 1 day
            if u_id > 7700000000 or dc_number in (1, 4, 5) or avatar_fresh:
                if text and await fl.is_spam(text):
                    await utils.safe_ban(bot, c_id, u_id, reason="premium work")
                    await utils.safe_delete(message)
                    asyncio.create_task(
                        utils.send_timed_msg(
                            bot, c_id, msg.SpamMessage.spam(user_full_name)
                        )
                    )
                    await root.user_info(
                        bot,
                        c_id,
                        u_id,
                        user_full_name,
                        chat_name,
                        f"РОБОТА AI\n{mtproto.avatar_age_text(profile)}🚫🚫🚫🚫🚫🚫🚫🚫🚫🚫\n{fl.generate_message_link(message)}\n\n{(text or 'Медіа')[:200]}",
                    )
                    fl.GLOBAL_BANNED.add(int(u_id))
                    await utils.delete_user_history(bot, u_id)
                    # status 1 is ban
                    await fl.change_user_status(int(u_id), 1, f"AI ({chat_name})")
                    return
            # DC1/4/5 that passed all checks above: alert only, to watch for holes in the filters
            if dc_number in (1, 4, 5):
                await root.user_info(
                    bot,
                    c_id,
                    u_id,
                    user_full_name,
                    chat_name,
                    f"DC {dc_number} (пройшов усі фільтри)\n{mtproto.avatar_age_text(profile)}\n{fl.generate_message_link(message)}\n\n{(text or 'Медіа')[:200]}",
                    message.message_id,
                )
            # remove this block after real tests
            fl.PASSPORT_HASHES.add(passport_hash)

        else:
            if text and rus_language == 1:
                if fl.rus_language(text):
                    await utils.safe_delete(message)
                    asyncio.create_task(
                        utils.send_timed_msg(
                            bot, c_id, msg.SpamMessage.russian_language(user_full_name)
                        )
                    )

            # admin-toggleable functions go here
            # stop words
    else:  # no settings — bot was just added, register the chat
        c_id = message.chat.id
        try:
            real_owner_id = await fl.get_channel_owner(bot, c_id)
            await db.execute(
                "INSERT OR IGNORE INTO chat_links (chat_id, owner_id) VALUES (?, ?)",
                (c_id, real_owner_id),
            )
            await db.commit()
            # cache
            fl.get_chat_settings.cache_invalidate(c_id)
            logger.warning(f"New chat added: {message.chat.title} ({c_id})")
        except Exception as e:
            await fl.send_error_log(
                f"Chat registration failed: chat={c_id} — bot has no rights or was kicked: {e}"
            )

            return


####
async def _flush_loop():
    """Background task: flush active users and prune history every 10 minutes."""
    while True:
        await asyncio.sleep(600)
        await fl.flush_active_users()
        fl.prune_history(fl.MSG_HISTORY, max_age=4 * 3600)
        fl.prune_history(fl.REACTION_HISTORY, max_age=4 * 3600)
        now = time.time()
        for u_id in list(fl.SUSPICIOUS_USERS):
            added_time = fl.SUSPICIOUS_USERS[u_id]
            if now - added_time > fl.SUSPICIOUS_TTL:
                del fl.SUSPICIOUS_USERS[u_id]


async def main() -> None:
    bot = Bot(token=TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        await db_manager.connect()
        await fl.load_hashes()
        await fl.load_banned_users()
        await fl.load_passport_cache()
        asyncio.create_task(_flush_loop())
        await bot.delete_webhook(drop_pending_updates=True)
        await mtproto.start()
        await dp.start_polling(
            bot,
            allowed_updates=[
                "message",
                "edited_message",
                "chat_member",
                "my_chat_member",
                "callback_query",
                "message_reaction",
            ],
        )
    finally:
        await mtproto.stop()
        await db_manager.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout)
    asyncio.run(main())
