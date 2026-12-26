import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

import aiosqlite
from aiogram import Bot, F, Router
from aiogram.types import Message

import filters as fl
import messages as msg
import mtproto
import utils
from config import TARGET_ID
from database import db_manager
from handlers import root
from handlers.reports import _get_admins

logger = logging.getLogger(__name__)

ADMIN_STATUSES = {"administrator", "creator"}

# echo_handler has its own router, registered last in bot.py, so report_router takes priority
main_router = Router()


async def check_new_user(
    bot: Bot,
    message: Message,
    db: aiosqlite.Connection,
    u_id,
    c_id,
    user_full_name,
    username,
    chat_name,
    text,
    passport_hash,
    is_new,
    profile_changed_on_edit,
) -> None:
    """Checks for a new user's first message in a chat (or an edited message after a name change):
    profile via Telethon, photo hash, profile channel and bio, DC, NudeNet, AI."""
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
    # statistics: profile data (avatar age and DC, bio, gifts, profile channel), saved the first
    # time and again while no avatar is saved (so the late avatar recheck saves it too)
    if profile:
        await fl.register_or_update_passport(u_id, user_full_name, username, profile)
    if avatar:
        hash_found = await fl.check_hash_bytes(avatar)
        dc_number = profile["dc"]
    elif profile is None:
        # Telethon failed: old way, Bot API photo, hash check and 5 s retry if no photo
        dc_number = await fl.check_dc_number(bot, u_id)
        hash_found = dc_number == 100  # check_dc_number returns 100 when the hash matches
    else:
        # Telethon answered: no avatar (or its download failed), nothing to hash
        hash_found = False
        dc_number = profile["dc"]  # None if no avatar
    # avatar younger than 1 day (False if avatar date is unknown: no avatar or Telethon failed)
    avatar_fresh = bool(
        profile
        and profile["photo_date"]
        and datetime.now(timezone.utc) - profile["photo_date"] < timedelta(days=1)
    )
    if hash_found:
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
    # spam word in the profile channel title or in bio: global ban
    ban_reason = None
    spam_channel = fl.has_spam_channel(profile)
    if spam_channel:
        ban_reason = "bad channel"
    elif await fl.check_user_bio(bot, u_id, profile):
        ban_reason = "bad bio"
    if ban_reason:
        await utils.safe_delete(message)
        await utils.safe_ban(bot, c_id, u_id, reason=ban_reason)
        asyncio.create_task(
            utils.send_timed_msg(
                bot, c_id, msg.SpamMessage.spam(user_full_name)
            )
        )
        fl.GLOBAL_BANNED.add(int(u_id))
        await utils.delete_user_history(bot, u_id)
        # TEMPORARY (added 2026-12-26): card for the new "fancy" title rule only, so the owner can
        # check it and unban a mistake with the Human button. Remove this block once the rule is proven
        if spam_channel == "fancy":
            await root.user_info(
                bot,
                c_id,
                u_id,
                user_full_name,
                chat_name,
                f"Оформлення каналу (вже забанено)\nКанал: {profile['channel_title']}\nDC {dc_number}\n{mtproto.avatar_age_text(profile)}{fl.generate_message_link(message)}\n\n{(text or 'Медіа')[:200]}",
                avatar=avatar,
                reason="Оформлення каналу",
            )
        return
    # DC1/5 with fresh avatar: mute in this chat only (after the ban checks above, so a spam
    # channel or bio gets a ban, not just a mute); the alert below counts,
    # so a second alert is a global auto-ban. Otherwise the user goes on to NudeNet and AI
    if dc_number in [1, 5] and avatar_fresh:
        await utils.safe_delete(message)
        await utils.safe_mute(message, u_id, reason="bad dc")
        await root.user_info(
            bot,
            c_id,
            u_id,
            user_full_name,
            chat_name,
            f"DC {dc_number}\n{mtproto.avatar_age_text(profile)}🚫🚫🚫🚫🚫🚫🚫🚫🚫🚫\n{fl.generate_message_link(message)}\n\n{(text or 'Медіа')[:200]}",
            avatar=avatar,
            reason="Поганий DC",
        )
        asyncio.create_task(
            utils.send_timed_msg(
                bot, c_id, msg.SpamMessage.mute(user_full_name)
            )
        )
        return
    if await fl.check_user_avatar(bot, message.from_user.id, avatar):
        # trial since 2026-12-26: AI looks at the same photo, its advice is only written in the card,
        # nobody is banned for it. After a week the owner compares the advice with the bans
        verdict = await fl.check_photo_ai(avatar) if avatar else None
        if verdict == "EXPLICIT":
            advice = "відверте → варто забанити"
        elif verdict == "SUGGESTIVE":
            advice = "спокусливе → варто забанити"
        elif verdict == "NORMAL":
            advice = "нормальне → не банити"
        else:
            advice = "немає відповіді → глянь сам"
        await root.user_info(
            bot,
            c_id,
            u_id,
            user_full_name,
            chat_name,
            f"Фото\n🤖 AI: {advice}\n{mtproto.avatar_age_text(profile)}⛔️⛔️⛔️⛔️⛔️⛔️\n{fl.generate_message_link(message)}\n\n{(text or '')[:200]}",
            avatar=avatar,
        )
    # AI check for new users: target ID, suspicious DC
    # (DC1/5 get here only with avatar older than 1 day) or avatar younger than 1 day
    if u_id > TARGET_ID or dc_number in (1, 4, 5) or avatar_fresh:
        if text:
            await fl.add_ai_check(u_id)  # counted here: is_spam is cached and does not know the user
        if text and await fl.is_spam(text):
            await utils.safe_ban(bot, c_id, u_id, reason="ai")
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
                f"AI\n{mtproto.avatar_age_text(profile)}🚫🚫🚫🚫🚫🚫🚫🚫🚫🚫\n{fl.generate_message_link(message)}\n\n{(text or 'Медіа')[:200]}",
                avatar=avatar,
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
            avatar=avatar,
            reason="Підозрілий DC",
        )
    # no avatar on the first message (Telethon answered) and a target ID:
    # spammers often set a spam avatar later and never write again, so check again in the background
    if is_new and profile and not profile["photo"] and u_id > TARGET_ID:
        # already queued from another chat within the last 25 min: one recheck is enough.
        # The log line is kept on purpose: data for the "quarantine" idea (IMPROVEMENTS.md)
        if u_id in fl.LATE_AVATAR_USERS:
            root.stats["late avatar repeat"] += 1
            logger.warning(
                f"Late avatar repeat: user={u_id} chat={c_id} first_chat={fl.LATE_AVATAR_USERS[u_id]}"
            )
        else:
            fl.LATE_AVATAR_USERS[u_id] = c_id
            root.stats["late avatar queued"] += 1
            logger.warning(f"Late avatar queued: user={u_id} chat={c_id}")
            asyncio.create_task(
                recheck_late_avatar(
                    bot,
                    message,
                    db,
                    u_id,
                    c_id,
                    user_full_name,
                    username,
                    chat_name,
                    text,
                    passport_hash,
                )
            )
    fl.PASSPORT_HASHES.add(passport_hash)


async def recheck_late_avatar(
    bot: Bot,
    message: Message,
    db: aiosqlite.Connection,
    u_id,
    c_id,
    user_full_name,
    username,
    chat_name,
    text,
    passport_hash,
) -> None:
    """Check the profile again 5, 10, 15, 20 and 25 min after the first message.
    When an avatar appears, run the same new-user checks once more and stop."""
    try:
        # pauses between attempts, in minutes (owner's decision 2026-12-25: every 5 min, 5 attempts)
        for attempt, pause in enumerate((5, 5, 5, 5, 5), start=1):
            await asyncio.sleep(pause * 60)
            if u_id in fl.GLOBAL_BANNED:
                return  # already banned by another filter or chat
            profile = await mtproto.get_profile(u_id)
            if profile and profile["photo"]:
                root.stats[f"late avatar found {attempt}"] += 1
                logger.warning(f"Late avatar: user={u_id} chat={c_id} attempt={attempt}")
                # is_new=False: chat_stats is already written and no new recheck is started
                await check_new_user(
                    bot,
                    message,
                    db,
                    u_id,
                    c_id,
                    user_full_name,
                    username,
                    chat_name,
                    text,
                    passport_hash,
                    is_new=False,
                    profile_changed_on_edit=False,
                )
                return
    except Exception as e:
        await fl.send_error_log(f"Late avatar recheck failed: user={u_id} chat={c_id}: {e}")
    finally:
        fl.LATE_AVATAR_USERS.pop(u_id, None)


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
    # first message in this chat since restart — check if bot is still admin here and load chat admins
    if c_id not in fl.BOT_IS_ADMIN:
        await fl.check_bot_admin(bot, c_id)
        try:
            await _get_admins(bot, c_id)  # fills fl.ADMINS_CACHE
        except Exception as e:
            await fl.send_error_log(f"Cannot get admin list for chat={c_id}: {e}")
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

    # chat admins are never checked. No settings = new chat: go on, so it gets registered below
    if settings and u_id in fl.ADMINS_CACHE.get(c_id, set()):
        return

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
        passport_changed = await fl.register_or_update_passport(
            u_id, user_full_name, username
        )
        is_new = not await fl.msg_count(u_id, c_id)
        profile_changed_on_edit = message.edit_date and passport_changed
        passport_hash = hash((u_id, user_full_name, username))

        # first message with Chinese characters: global ban saved to the DB, same as photo hash.
        # Not for bots and not for messages sent on behalf of a channel or an anonymous admin:
        # their from_user is a Telegram service account shared by all channels/admins
        if (
            is_new
            and text
            and not message.from_user.is_bot
            and not message.sender_chat
            and fl.chinese_count(text) >= 2
        ):
            await utils.safe_delete(message)
            await utils.safe_ban(bot, c_id, u_id, reason="chinese")
            fl.GLOBAL_BANNED.add(int(u_id))
            await utils.delete_user_history(bot, u_id)
            # status 1 is ban
            await fl.change_user_status(
                int(u_id), 1, f"китайські символи ({chat_name})"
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
                    f"emoji checker\n{fl.generate_message_link(message)}\n\n{(text or 'Медіа')[:200]}",
                )
                asyncio.create_task(
                    utils.send_timed_msg(
                        bot, c_id, msg.SpamMessage.emoji_spam(user_full_name)
                    )
                )
                root.stats["emoji delete"] += 1
                return
            else:
                await utils.safe_delete(message)
                await root.user_info(
                    bot,
                    c_id,
                    u_id,
                    user_full_name,
                    chat_name,
                    f"emoji checker\n{fl.generate_message_link(message)}\n\n{(text or 'Медіа')[:200]}",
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
                            await utils.safe_mute(message, u_id, reason="links mute")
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
            await check_new_user(
                bot,
                message,
                db,
                u_id,
                c_id,
                user_full_name,
                username,
                chat_name,
                text,
                passport_hash,
                is_new,
                profile_changed_on_edit,
            )

        else:
            # any user who first wrote in this chat less than 30 min ago: the AI checks messages 2-5
            # too (spam often comes in the 2nd or 3rd message, after a harmless first one).
            # Not for bots: channels and anonymous admins also write from shared bot accounts
            messages = fl.MSG_HISTORY.get(u_id, {}).get(c_id, {})
            if text and len(messages) <= 5 and not message.from_user.is_bot:
                lifespan = await fl.get_user_lifespan(u_id, c_id)
                if lifespan is not None and lifespan < 30 * 60:
                    await fl.add_ai_check(u_id)
                    if await fl.is_spam(text) and u_id not in fl.GLOBAL_BANNED:
                        root.stats["ai later message"] += 1
                        # user_info bans only suspicious users, so mark the user as suspicious first
                        if u_id not in fl.SUSPICIOUS_USERS:
                            fl.SUSPICIOUS_USERS[u_id] = time.time()
                        await root.user_info(
                            bot,
                            c_id,
                            u_id,
                            user_full_name,
                            chat_name,
                            f"AI\n{fl.generate_message_link(message)}\n\n{text[:200]}",
                            message.message_id,
                        )
                        return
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
