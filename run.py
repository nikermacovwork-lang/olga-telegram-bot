"""Запуск бота (для хостинга Amvera: python3 run.py)."""
import asyncio

from bot.main import main

if __name__ == "__main__":
    asyncio.run(main())
