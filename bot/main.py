"""Точка входа: python -m bot.main"""
import asyncio
import logging

from aiogram import Bot, Dispatcher

from .config import load_config
from .db import DB
from .funnel import Funnel, load_texts
from .handlers import build_router

log = logging.getLogger("bot")


async def scheduler_loop(funnel: Funnel, interval: float):
    while True:
        try:
            await funnel.run_due_jobs()
        except Exception:  # noqa: BLE001
            log.exception("scheduler error")
        await asyncio.sleep(interval)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    if not cfg.bot_token:
        raise SystemExit("Не задан BOT_TOKEN (токен от @BotFather)")
    if cfg.payment_mode == "test":
        log.warning("PAYMENT_MODE=test: оплата имитируется кнопкой, деньги не принимаются")
    if cfg.fast_mode:
        log.warning("FAST_MODE включён: задержки идут в минутах вместо часов")

    db = DB(cfg.db_path)
    await db.connect()
    bot = Bot(cfg.bot_token)
    funnel = Funnel(bot, db, cfg, load_texts(cfg.texts_path))
    dp = Dispatcher()
    dp.include_router(build_router(funnel))

    task = asyncio.create_task(scheduler_loop(funnel, 10 if cfg.fast_mode else 30))
    try:
        await dp.start_polling(bot)
    finally:
        task.cancel()
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
