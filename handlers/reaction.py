import asyncio
import time

from aiogram import Router, Bot
import logging
from aiogram.types import MessageReactionUpdated
import config
import filters as fl
import messages as msg
from utils import send_timed_msg, delete_user_history
from handlers import root

message_reaction = Router()
logger = logging.getLogger(__name__)


@message_reaction.message_reaction()
async def reaction_handler(reaction: MessageReactionUpdated, bot: Bot):
    user = reaction.user
    if not user:
        return  # це може бути анонімний адмін або канал

    u_id = user.id
    c_id = reaction.chat.id
    user_full_name = reaction.user.full_name
    fl.ACTIVE_USERS.add(u_id)
    await fl.register_or_update_passport(u_id, user_full_name, user.username)
    #  Щоб мати можливість видаляти повідомлення вручну де я не є модератором
    if str(u_id) == str(config.root):
        for react in reaction.new_reaction:
            if getattr(react, "emoji", None) in ("🤡", "👎", "💩"):
                try:
                    await bot.delete_message(
                        chat_id=c_id, message_id=reaction.message_id
                    )
                except Exception as e:
                    logger.error(
                        f"Помилка {e} при спробі видалити повідомлення через реакцію 🤡 від користувача {user_full_name} ({u_id})\nГрупа {reaction.chat.title} ({c_id})"
                    )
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
    if await fl.msg_count(u_id, c_id) or already_seen:
        return
    # Ставить реакції. чи забирає ?
    if not reaction.new_reaction:
        return
    dc_number = await fl.check_dc_number(bot, u_id)
    if dc_number == 100 or u_id in fl.GLOBAL_BANNED:
        await bot.ban_chat_member(chat_id=c_id, user_id=u_id)
        await delete_user_history(bot, u_id)
        logger.warning(
            f"Заблоковано {user_full_name} {u_id}\nГрупа {reaction.chat.title} {c_id} \nПричина: Reaction Spam"
        )
        await fl.send_remote_log(config.help_token, config.root, "BAN REACTION SPAM", user_id=u_id, user_name=user_full_name, chat_name=reaction.chat.title)
        asyncio.create_task(
            send_timed_msg(bot, c_id, msg.SpamMessage.reaction_spam(user_full_name))
        )
        return
    chat_name = reaction.chat.title or str(c_id)
    bio = await fl.check_user_bio(bot, u_id)
    if bio == 100:
        await bot.ban_chat_member(chat_id=c_id, user_id=u_id)
        fl.GLOBAL_BANNED.add(u_id)
        await delete_user_history(bot, u_id)
        asyncio.create_task(
            send_timed_msg(bot, c_id, msg.SpamMessage.spam(user_full_name))
        )
        logger.warning(
            f"Заблоковано {user_full_name} {u_id}\nГрупа {reaction.chat.title} {c_id}\nПричина: Bad bio"
        )
        await fl.send_remote_log(config.help_token, config.root, "BAN BAD BIO (reaction)", user_id=u_id, user_name=user_full_name, chat_name=reaction.chat.title)
        return
    if bio:
        chat_info = await bot.get_chat(u_id)
        await root.user_info(
            bot, c_id, u_id, user_full_name, chat_name,
            f"Біо (реакція)\n\n{chat_info.bio}",
        )
