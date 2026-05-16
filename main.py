import asyncio
import logging

from database import init_db, get_all_active_users
from worker import start_worker
from bot import bot, dp

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)


async def main() -> None:
    init_db()

    for user in get_all_active_users():
        await start_worker(
            telegram_id=user.telegram_id,
            email_addr=user.email,
            encrypted_password=user.encrypted_password,
            imap_host=user.imap_host,
            send_message=bot.send_message,
        )

    await dp.start_polling(bot, drop_pending_updates=True)


if __name__ == "__main__":
    asyncio.run(main())
