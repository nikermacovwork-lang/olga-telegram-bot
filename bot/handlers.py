"""Обработчики Telegram: команды, кнопки, служебные функции для Оли."""
import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

from .funnel import Funnel
from .stats import build_stats

log = logging.getLogger(__name__)

ADMIN_HELP = """Команды для Оли:
/stats — статистика за всё время
/stats 7 — статистика за 7 дней
/links — ссылки на бота для Reels и сторис
/paid ID — вручную подтвердить оплату (ID покупательницы из уведомления)
/reset — сбросить себя и пройти воронку заново (для проверки)

Пришли боту видео или фото — он ответит его file_id, чтобы вставить в настройки."""


def build_router(funnel: Funnel) -> Router:
    r = Router()
    cfg = funnel.cfg

    def is_admin(m: Message | CallbackQuery) -> bool:
        return m.from_user is not None and m.from_user.id in cfg.admin_ids

    @r.message(CommandStart())
    async def start(m: Message, command: CommandObject):
        u = m.from_user
        await funnel.start(u.id, u.username, u.first_name, command.args)

    @r.callback_query(F.data.startswith("f:"))
    async def button(c: CallbackQuery):
        await c.answer()
        # убираем кнопки у нажатого сообщения, чтобы шаг нельзя было пройти дважды
        if c.message:
            try:
                await c.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001 — сообщение могло устареть, это не страшно
                pass
        await funnel.on_callback(c.from_user.id, c.data)

    # ── для Оли ──
    @r.message(Command("admin", "help"))
    async def admin_help(m: Message):
        if is_admin(m):
            await m.answer(ADMIN_HELP)
        else:
            await m.answer("Чтобы начать, нажми /start 🤍")

    @r.message(Command("stats"))
    async def stats(m: Message, command: CommandObject):
        if not is_admin(m):
            return
        days = int(command.args) if command.args and command.args.isdigit() else None
        await m.answer(await build_stats(funnel.db, cfg.price, days), parse_mode="HTML")

    @r.message(Command("links"))
    async def links(m: Message):
        if not is_admin(m):
            return
        me = await m.bot.get_me()
        base = f"https://t.me/{me.username}?start="
        await m.answer(
            "Ссылки на бота. Слово после дефиса — метка источника, её можно менять "
            "(латиница, цифры, без пробелов), и в /stats будет видно, откуда пришли.\n\n"
            f"Прямая продажа гайда:\n{base}guide-reels1\n\n"
            f"Бесплатное видео «5 ошибок»:\n{base}free-reels1\n\n"
            f"Без метки (воронка по умолчанию):\nhttps://t.me/{me.username}",
            disable_web_page_preview=True)

    @r.message(Command("paid"))
    async def paid(m: Message, command: CommandObject):
        if not is_admin(m):
            return
        if not command.args or not command.args.strip().isdigit():
            return await m.answer("Напиши так: /paid 123456789")
        ok = await funnel.handle_paid(int(command.args.strip()))
        await m.answer("Готово, гайд отправлен ✅" if ok else "Не нашла такую покупательницу или оплата уже была отмечена.")

    @r.message(Command("reset"))
    async def reset(m: Message):
        if not is_admin(m):
            return
        await funnel.db.reset_user(m.from_user.id)
        await m.answer("Сбросила тебя. Нажми /start или открой ссылку из /links, чтобы пройти воронку заново.")

    @r.message(F.video | F.photo | F.document | F.animation)
    async def media_id(m: Message):
        if not is_admin(m):
            return
        if m.video:
            fid, kind = m.video.file_id, "видео"
        elif m.photo:
            fid, kind = m.photo[-1].file_id, "фото"
        elif m.animation:
            fid, kind = m.animation.file_id, "анимации"
        else:
            fid, kind = m.document.file_id, "файла"
        await m.answer(f"file_id {kind}:\n<code>{fid}</code>", parse_mode="HTML")

    @r.message(F.text)
    async def text(m: Message):
        if is_admin(m):
            return await m.answer(ADMIN_HELP)
        word = (m.text or "").strip().lower()
        if word in ("макияж", "makeup", "старт", "start"):
            u = m.from_user
            return await funnel.start(u.id, u.username, u.first_name, None)
        await m.answer("Я бот Оли 🤍 Нажимай на кнопки в сообщениях выше, а если хочешь начать заново — /start")

    return r
