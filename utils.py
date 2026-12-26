import asyncio
import time
import logging
import filters as fl
import config
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    ChatPermissions,
)
from handlers import root

logger = logging.getLogger(__name__)


async def safe_delete(message):
    """Delete a message and send a remote log to the superadmin. Ignores 'already deleted' errors."""
    if not fl.bot_is_admin(message.chat.id):
        return
    try:
        await message.delete()
        logger.warning(
            f"Deleted: user={message.from_user.id} ({message.from_user.first_name} {message.from_user.username}) chat={message.chat.id} ({message.chat.title}) type={fl.massage_type_check(message)} text={message.text}"
        )

        if not message.from_user.is_bot:
            await fl.send_remote_log(config.help_token, config.root, "DELETE MESSAGE", message=message)
            root.stats["total delete messages"] += 1
    except TelegramBadRequest as e:
        # Message was already deleted by admin or expired — not a real error
        logger.warning(f"Message already gone, skipping delete: {e}")
    except Exception as e:
        await fl.send_error_log(f"Delete failed: user={message.from_user.id} ({message.from_user.full_name}) chat={message.chat.id} msg={message.message_id}: {e}")
        await fl.send_remote_log(config.help_token, config.root, "Delete message error", message=message)


async def safe_ban(bot, chat_id, user_id, sec=0, reason: str | None = None):
    """Ban user from the chat. If sec > 0, ban is temporary (lifted after that many seconds)."""
    # saved even if the bot is not admin here: the filter did fire. Users already in the blacklist
    # keep the reason that put them there
    if reason and user_id not in fl.GLOBAL_BANNED:
        await fl.save_trigger_reason(user_id, reason)
    if not fl.bot_is_admin(chat_id):
        return
    try:
        if sec > 0:
            end_date = int(time.time()) + sec
            await bot.ban_chat_member(chat_id=chat_id, user_id=user_id, until_date=end_date)
        else:
            await bot.ban_chat_member(chat_id=chat_id, user_id=user_id)
        logger.warning(f"Banned: user={user_id} chat={chat_id} reason={reason}")
        action = f"BAN USER ({reason})" if reason else "BAN USER"
        await fl.send_remote_log(config.help_token, config.root, action, user_id=user_id, chat_name=str(chat_id))
        root.stats["total ban"] += 1
        if reason:
            root.stats[reason] += 1
    except Exception as e:
        await fl.send_error_log(f"Ban failed: user={user_id} chat={chat_id} sec={sec}: {e}")
        await fl.send_remote_log(config.help_token, config.root, "Ban user error", user_id=user_id, chat_name=str(chat_id))


async def safe_mute(message, u_id, sec=0, reason: str | None = None):
    """Restrict user so they cannot send messages. sec=0 means until manually lifted."""
    if reason and u_id not in fl.GLOBAL_BANNED:  # same as in safe_ban
        await fl.save_trigger_reason(u_id, reason)
    if not fl.bot_is_admin(message.chat.id):
        return
    try:
        end_date = int(time.time()) + sec

        await message.bot.restrict_chat_member(
            chat_id=message.chat.id,
            user_id=u_id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=end_date,
        )
        logger.warning(
            f"Muted: user={message.from_user.id} ({message.from_user.first_name} {message.from_user.username}) chat={message.chat.id} ({message.chat.title})"
        )
        await fl.send_remote_log(config.help_token, config.root, "MUTE USER", message=message)
        root.stats["total mute"] += 1
        if reason:
            root.stats[reason] += 1

    except Exception as e:
        await fl.send_error_log(f"Mute failed: user={message.from_user.id} ({message.from_user.full_name}) chat={message.chat.id} ({message.chat.title}) sec={sec}: {e}")
        await fl.send_remote_log(config.help_token, config.root, "Mute user error", message=message)


async def delete_user_history(bot, u_id: int):
    """Ban user in all known chats, delete their messages and remove their reactions from MSG_HISTORY and REACTION_HISTORY."""
    all_chats = set(fl.REACTION_HISTORY.get(u_id, {})) | set(
        fl.MSG_HISTORY.get(u_id, {})
    )
    for c_id in all_chats:
        try:
            await bot.ban_chat_member(chat_id=c_id, user_id=u_id)
            logger.warning(f"[history] banned user={u_id} chat={c_id}")
        except Exception as e:
            logger.warning(f"[history] could not ban user={u_id} chat={c_id}: {e}")

    for c_id, messages in list(fl.REACTION_HISTORY.get(u_id, {}).items()):
        for msg_id in list(messages):
            try:
                await bot.delete_message_reaction(
                    chat_id=c_id, message_id=msg_id, user_id=u_id
                )
                logger.warning(
                    f"[history] deleted reaction msg={msg_id} chat={c_id} user={u_id}"
                )
            except Exception as e:
                logger.warning(
                    f"[history] could not delete reaction msg={msg_id} chat={c_id} user={u_id}: {e}"
                )
    fl.REACTION_HISTORY.pop(u_id, None)

    for c_id, messages in list(fl.MSG_HISTORY.get(u_id, {}).items()):
        for msg_id in list(messages):
            try:
                await bot.delete_message(chat_id=c_id, message_id=msg_id)
                logger.warning(
                    f"[history] deleted message msg={msg_id} chat={c_id} user={u_id}"
                )
            except Exception as e:
                logger.warning(
                    f"[history] could not delete message msg={msg_id} chat={c_id} user={u_id}: {e}"
                )
    fl.MSG_HISTORY.pop(u_id, None)
    logger.warning(f"[history] done for user {u_id}")


async def send_timed_msg(bot, chat_id, text, delay=60):
    """Send a message to the chat and auto-delete it after `delay` seconds (default 60s)."""
    if not fl.bot_is_admin(chat_id):
        return
    try:
        msg_info = await bot.send_message(chat_id=chat_id, text=text)
        await asyncio.sleep(delay)
        await safe_delete(msg_info)
    except Exception as e:
        logging.error(f"Failed to delete own timed message: {e}")
