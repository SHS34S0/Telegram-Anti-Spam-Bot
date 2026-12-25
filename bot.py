import asyncio
import sys
import time
import config
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
import filters as fl
from handlers import root
from handlers.admin_panel import admin_router
from handlers.group_messages import main_router
from handlers.members_status import status_members
from handlers.reaction import message_reaction
from handlers.new_users import new_users
from handlers.reports import report_router
import logging
import mtproto
from database import db_manager

logging.basicConfig(
    handlers=[
        logging.FileHandler("my_log.log", encoding="utf-8"),  # write to log file
        logging.StreamHandler(),  # print to terminal
    ],
    level=logging.WARNING,
    format="[%(asctime)s] [%(name)s] %(levelname)s (line %(lineno)d): %(message)s",
)

TOKEN = config.TOKEN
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

# echo_handler has its own router so report_router takes priority
dp.include_router(main_router)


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
            added_time = fl.SUSPICIOUS_USERS[u_id][0]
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
