"""Точка входа: python -m bot.main"""
import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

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


async def sync_profile(bot: Bot, texts: dict):
    """Описание бота из texts.yaml → Telegram (чтобы не настраивать вручную в @BotFather)."""
    profile = texts.get("profile") or {}
    try:
        if profile.get("description"):
            await bot.set_my_description(profile["description"].strip()[:512])
        if profile.get("short_description"):
            await bot.set_my_short_description(profile["short_description"].strip()[:120])
        if profile.get("commands"):
            await bot.set_my_commands([BotCommand(command=k, description=v)
                                       for k, v in profile["commands"].items()])
    except Exception:  # noqa: BLE001 — оформление не должно мешать запуску
        log.exception("cannot update bot profile")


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
    texts = load_texts(cfg.texts_path)
    funnel = Funnel(bot, db, cfg, texts)
    await sync_profile(bot, texts)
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
