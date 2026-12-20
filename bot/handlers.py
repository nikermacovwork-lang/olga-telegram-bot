"""Обработчики Telegram: команды, кнопки, текст и фото, служебные функции для Оли."""
import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, Message

from .funnel import PRODUCTS, Funnel
from .stats import build_stats

log = logging.getLogger(__name__)

ADMIN_HELP = """Команды для Оли:
/stats — статистика за всё время, /stats 7 — за 7 дней
/links — ссылки на бота для Reels, сторис и канала
/paid ID guide — подтвердить оплату гайда (или review — разбора)
/reset — сбросить себя и пройти сценарии заново
/menu — открыть меню бота как покупательница

Ответить покупательнице: сделай reply (ответить) на уведомление с её вопросом или заявкой.
Пришли боту видео, фото или PDF — он ответит file_id для настроек."""


def build_router(funnel: Funnel) -> Router:
    r = Router()
    cfg = funnel.cfg

    def is_admin(m: Message | CallbackQuery) -> bool:
        return m.from_user is not None and m.from_user.id in cfg.admin_ids

    # ── покупательницы ──
    @r.message(CommandStart())
    async def start(m: Message, command: CommandObject):
        u = m.from_user
        await funnel.start(u.id, u.username, u.first_name, command.args)

    @r.message(Command("menu"))
    async def menu(m: Message):
        u = m.from_user
        await funnel.db.upsert_user(u.id, u.username, u.first_name)
        await funnel.db.set_state(u.id, None)
        await funnel.send_menu(u.id)

    @r.message(Command("guide", "review", "free"))
    async def scenario_cmd(m: Message, command: CommandObject):
        u = m.from_user
        word = {"guide": "макияж", "review": "косметичка", "free": "урок"}[command.command]
        await funnel.keyword(u.id, u.username, u.first_name, word)

    @r.message(Command("help"))
    async def help_cmd(m: Message):
        if is_admin(m):
            return await m.answer(ADMIN_HELP)
        u = m.from_user
        await funnel.db.upsert_user(u.id, u.username, u.first_name)
        await funnel.act_ask(u.id, None)

    @r.callback_query(F.data.startswith("a:"))
    async def button(c: CallbackQuery):
        await c.answer()
        # убираем кнопки у нажатого сообщения, чтобы шаг нельзя было пройти дважды
        if c.message and not c.data.startswith(("a:watch", "a:photos_done")):
            try:
                await c.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001 — сообщение могло устареть, это не страшно
                pass
        u = c.from_user
        await funnel.db.upsert_user(u.id, u.username, u.first_name)
        await funnel.on_callback(u.id, c.data)

    # ── для Оли ──
    @r.message(Command("admin"))
    async def admin_help(m: Message):
        if is_admin(m):
            await m.answer(ADMIN_HELP)

    @r.message(Command("stats"))
    async def stats(m: Message, command: CommandObject):
        if not is_admin(m):
            return
        days = int(command.args) if command.args and command.args.isdigit() else None
        await m.answer(await build_stats(funnel.db, days), parse_mode="HTML")

    @r.message(Command("links"))
    async def links(m: Message):
        if not is_admin(m):
            return
        me = await m.bot.get_me()
        base = f"https://t.me/{me.username}?start="
        await m.answer(
            "Ссылки на бота. Слово после дефиса — метка источника: её можно менять "
            "(латиница, цифры, без пробелов), и в /stats будет видно, откуда пришли.\n\n"
            f"1. Урок → гайд:\n{base}lesson_guide-reels1\n\n"
            f"2. Урок → разбор косметички:\n{base}lesson_review-reels1\n\n"
            f"3. Прямая продажа гайда:\n{base}guide-reels1\n\n"
            f"4. Прямая продажа разбора:\n{base}review-reels1\n\n"
            f"Главное меню:\nhttps://t.me/{me.username}\n\n"
            "Кодовые слова в боте: МАКИЯЖ → гайд, КОСМЕТИЧКА → разбор, УРОК → бесплатный урок.",
            disable_web_page_preview=True)

    @r.message(Command("paid"))
    async def paid(m: Message, command: CommandObject):
        if not is_admin(m):
            return
        args = (command.args or "").split()
        if len(args) != 2 or not args[0].isdigit() or args[1] not in PRODUCTS:
            return await m.answer("Напиши так: /paid 123456789 guide  (или review для разбора)")
        ok = await funnel.handle_paid(int(args[0]), args[1], via="подтвердила вручную")
        await m.answer("Готово, покупательница получила всё нужное ✅" if ok
                       else "Не нашла такую покупательницу или эта оплата уже отмечена.")

    @r.message(Command("reset"))
    async def reset(m: Message):
        if not is_admin(m):
            return
        await funnel.db.reset_user(m.from_user.id)
        await m.answer("Сбросила тебя. Открой ссылку из /links или нажми /start, чтобы пройти заново.")

    @r.message(F.reply_to_message, lambda m: m.from_user and m.from_user.id in cfg.admin_ids)
    async def admin_reply(m: Message):
        """Оля отвечает reply на уведомление → ответ уходит покупательнице."""
        texts = funnel.texts["admin"]
        user_id = await funnel.db.user_for_admin_message(m.from_user.id, m.reply_to_message.message_id)
        if not user_id:
            return await m.answer("Не поняла, кому ответить. Сделай reply на уведомление с вопросом или заявкой.")
        try:
            await m.bot.copy_message(user_id, m.chat.id, m.message_id)
            await m.answer(texts["reply_sent"])
        except Exception as e:  # noqa: BLE001
            await m.answer(texts["reply_failed"].format(error=e))

    # ── фото и файлы ──
    @r.message(F.photo | F.video | F.document | F.animation)
    async def media(m: Message):
        u = m.from_user
        user = await funnel.db.get_user(u.id)
        if user and user["state"] == "photos" and (m.photo or m.document):
            return await funnel.form_photo(u.id, m.chat.id, m.message_id)
        if is_admin(m):
            if m.video:
                fid, kind = m.video.file_id, "видео"
            elif m.photo:
                fid, kind = m.photo[-1].file_id, "фото"
            elif m.animation:
                fid, kind = m.animation.file_id, "анимации"
            else:
                fid, kind = m.document.file_id, "файла"
            return await m.answer(f"file_id {kind}:\n<code>{fid}</code>", parse_mode="HTML")
        # фото не в анкете — передаём Оле как вопрос
        await funnel.on_text(u.id, u.username, u.first_name, m.caption or "[фото/файл]")
        for admin in cfg.admin_ids:
            try:
                await m.bot.copy_message(admin, m.chat.id, m.message_id)
            except Exception:  # noqa: BLE001
                pass

    @r.message(F.text)
    async def text(m: Message):
        u = m.from_user
        if is_admin(m):
            user = await funnel.db.get_user(u.id)
            # админ, проходящий анкету или задающий тест-вопрос, работает как обычная покупательница
            if not (user and user["state"]) and not await funnel.keyword(u.id, u.username, u.first_name, m.text):
                await m.answer(ADMIN_HELP)
            elif user and user["state"]:
                await funnel.on_text(u.id, u.username, u.first_name, m.text)
            return
        await funnel.on_text(u.id, u.username, u.first_name, m.text)

    return r
