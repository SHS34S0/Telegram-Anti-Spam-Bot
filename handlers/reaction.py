import asyncio
import time

import logging

from aiogram import Router, Bot
from aiogram.types import MessageReactionUpdated
import config
import filters as fl
import messages as msg
import mtproto
from handlers import root
from utils import send_timed_msg, delete_user_history, safe_ban

message_reaction = Router()
logger = logging.getLogger(__name__)


@message_reaction.message_reaction()
async def reaction_handler(reaction: MessageReactionUpdated, bot: Bot):
    user = reaction.user
    if not user:
        return  # anonymous admin or channel

    u_id = user.id
    c_id = reaction.chat.id
    user_full_name = reaction.user.full_name
    fl.ACTIVE_USERS.add(u_id)
    await fl.register_or_update_passport(u_id, user_full_name, user.username)
    # allow superadmin to delete messages in chats where bot is not admin
    if str(u_id) == str(config.root):
        for react in reaction.new_reaction:
            if getattr(react, "emoji", None) in ("🤡", "👎", "💩"):
                try:
                    await bot.delete_message(
                        chat_id=c_id, message_id=reaction.message_id
                    )
                except Exception as e:
                    await fl.send_error_log(f"Delete failed (reaction spam): user={u_id} chat={c_id} msg={reaction.message_id}: {e}")
                return
    # example: {123456: {-100987: {99: (1715000000, [ReactionTypeEmoji(emoji='👍'), ReactionTypeEmoji(emoji='❤️')])}}}
    now = time.time()
    # capture before update — True means we already checked this user in this chat
    already_seen = u_id in fl.REACTION_HISTORY and c_id in fl.REACTION_HISTORY.get(u_id, {})
    if reaction.new_reaction:
        if u_id not in fl.REACTION_HISTORY:
            fl.REACTION_HISTORY[u_id] = {}
        if c_id not in fl.REACTION_HISTORY[u_id]:
            fl.REACTION_HISTORY[u_id][c_id] = {}
        fl.REACTION_HISTORY[u_id][c_id][reaction.message_id] = (
            now,
            reaction.new_reaction,
        )
    else:
        if u_id in fl.REACTION_HISTORY:
            if c_id in fl.REACTION_HISTORY[u_id]:
                fl.REACTION_HISTORY[u_id][c_id].pop(reaction.message_id, None)
    # ==========================================================
    # chat admins are never checked (their messages are not counted in chat_stats)
    if u_id in fl.ADMINS_CACHE.get(c_id, set()):
        return
    if await fl.msg_count(u_id, c_id) or already_seen:
        return
    # user is adding reactions, not removing
    if not reaction.new_reaction:
        return
    is_spammer = u_id in fl.GLOBAL_BANNED
    spam_channel = False
    avatar = None
    if not is_spammer:
        # a short pause: Telethon needs the same reaction update to learn the user's access_hash
        await asyncio.sleep(3)
        profile = await mtproto.get_profile(u_id)
        if profile:
            avatar = await mtproto.download_avatar(profile)
            if avatar:
                is_spammer = await fl.check_hash_bytes(avatar)
        else:
            # Telethon failed: the same data via Bot API
            try:
                dc_number = await fl.check_dc_number(bot, u_id)
                is_spammer = dc_number == 100  # 100 when the photo hash matches
                chat_info = await bot.get_chat(u_id)
                channel = chat_info.personal_chat
                profile = {
                    "bio": chat_info.bio,
                    "channel_title": channel.title if channel else None,
                    "dc": dc_number,
                    "photo_date": None,
                }
            except Exception as e:
                await fl.send_error_log(f"Reaction check failed: user={u_id} chat={c_id}: {e}")
        if profile and not is_spammer:
            spam_channel = fl.has_spam_channel(profile)
            is_spammer = spam_channel or await fl.check_user_bio(bot, u_id, profile)
    if is_spammer:
        await safe_ban(bot, c_id, u_id, reason="reaction ban")
        fl.GLOBAL_BANNED.add(u_id)
        await delete_user_history(bot, u_id)
        asyncio.create_task(
            send_timed_msg(bot, c_id, msg.SpamMessage.reaction_spam(user_full_name))
        )
        # TEMPORARY (added 2026-12-26): card for the new "fancy" title rule only, same as in
        # check_new_user. Remove both once the rule is proven
        if spam_channel == "fancy":
            await root.user_info(
                bot,
                c_id,
                u_id,
                user_full_name,
                reaction.chat.title,
                f"Оформлення каналу, реакція (вже забанено)\nКанал: {profile['channel_title']}\nDC {profile['dc']}\n{mtproto.avatar_age_text(profile)}{fl.generate_message_link(reaction)}",
                avatar=avatar,
                reason="Оформлення каналу",
            )
