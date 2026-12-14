"""Логика воронок. Не зависит от того, как приходят апдейты: её вызывают обработчики и планировщик."""
import logging
import re

import yaml
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto

from .config import Config
from .db import DB

log = logging.getLogger(__name__)

FUNNELS = ("guide", "free")
FUNNEL_NAMES = {"guide": "прямая продажа", "free": "бесплатное видео"}
_PAYLOAD_RE = re.compile(r"^(guide|free)(?:[-_](.+))?$")


def parse_payload(payload: str | None, default_funnel: str) -> tuple[str, str]:
    """'guide-reels1' → ('guide', 'reels1'). Пустая/чужая метка → (воронка по умолчанию, источник)."""
    payload = (payload or "").strip()
    m = _PAYLOAD_RE.match(payload)
    if m:
        return m.group(1), (m.group(2) or "direct")[:40]
    return default_funnel, (payload or "direct")[:40]


def load_texts(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def cb(funnel: str, action: str, arg: str | int | None = None) -> str:
    return f"f:{funnel}:{action}" + (f":{arg}" if arg is not None else "")


class Funnel:
    def __init__(self, bot, db: DB, cfg: Config, texts: dict):
        self.bot, self.db, self.cfg, self.texts = bot, db, cfg, texts

    # ── вспомогательное ──
    def t(self, funnel: str, key: str) -> dict:
        return self.texts[funnel][key]

    def fmt(self, s: str, **extra) -> str:
        return s.format(price=self.cfg.price, upsell_price=self.cfg.upsell_price, **extra)

    async def send(self, user_id: int, text: str, buttons: list[tuple[str, str]] | None = None):
        """buttons: [(надпись, callback_data или ссылка http...)] — по одной кнопке в ряд."""
        markup = None
        if buttons:
            rows = []
            for label, target in buttons:
                if target.startswith(("http://", "https://", "tg://")):
                    rows.append([InlineKeyboardButton(text=label, url=target)])
                else:
                    rows.append([InlineKeyboardButton(text=label, callback_data=target)])
            markup = InlineKeyboardMarkup(inline_keyboard=rows)
        try:
            await self.bot.send_message(user_id, self.fmt(text).strip(), reply_markup=markup)
            return True
        except TelegramForbiddenError:
            log.info("user %s blocked the bot", user_id)
            await self.db.mark_blocked(user_id)
            return False

    async def send_block(self, user_id: int, funnel: str, key: str, target: str | None = None):
        block = self.t(funnel, key)
        buttons = [(self.fmt(block["button"]), target)] if target and block.get("button") else None
        return await self.send(user_id, block["text"], buttons)

    async def notify_admins(self, text: str):
        for admin in self.cfg.admin_ids:
            try:
                await self.bot.send_message(admin, text)
            except Exception:  # noqa: BLE001 — уведомление не должно ронять воронку
                log.exception("cannot notify admin %s", admin)

    async def user_funnel(self, user_id: int) -> str:
        u = await self.db.get_user(user_id)
        return u["funnel"] if u and u["funnel"] in FUNNELS else self.cfg.default_funnel

    # ── вход ──
    async def start(self, user_id: int, username: str | None, first_name: str | None, payload: str | None):
        funnel, source = parse_payload(payload, self.cfg.default_funnel)
        user = await self.db.get_user(user_id)
        if user and user["paid_at"]:
            # купившим не продаём гайд повторно — показываем меню
            await self.db.log(user_id, user["funnel"], "menu")
            return await self.send_menu(user_id, user["funnel"] or self.cfg.default_funnel)
        await self.db.upsert_user(user_id, username, first_name, funnel, source)
        await self.db.cancel_jobs(user_id)  # перезапуск воронки с начала
        await self.db.log(user_id, funnel, "start", source)
        next_action = "video" if funnel == "free" else "survey"
        await self.send_block(user_id, funnel, "welcome", cb(funnel, next_action))

    async def send_menu(self, user_id: int, funnel: str):
        block = self.texts["common"]["menu"]
        buttons = []
        if self.cfg.guide_url:
            buttons.append((self.fmt(block["guide_button"]), self.cfg.guide_url))
        buttons.append((self.fmt(block["upsell_button"]), cb(funnel, "upsell")))
        if self.cfg.contact_url:
            buttons.append((self.fmt(block["contact_button"]), self.cfg.contact_url))
        await self.send(user_id, block["text"], buttons)

    # ── кнопки ──
    async def on_callback(self, user_id: int, data: str):
        parts = data.split(":")
        if len(parts) < 3 or parts[0] != "f":
            return
        funnel, action = parts[1], parts[2]
        arg = parts[3] if len(parts) > 3 else None
        if funnel not in FUNNELS:
            funnel = await self.user_funnel(user_id)
        handler = getattr(self, f"act_{action}", None)
        if handler:
            await handler(user_id, funnel, arg)

    async def act_video(self, user_id, funnel, arg):
        """Воронка 1: выдача бесплатного видео."""
        block = self.t("free", "video")
        video = self.cfg.free_video
        if video.startswith("http"):
            await self.send(user_id, block["text"], [("▶️ Смотреть видео", video)])
        else:
            await self.send(user_id, block["text"])
            if video:
                await self.bot.send_video(user_id, video)
        if not await self.db.has_event(user_id, "lead"):
            await self.db.log(user_id, "free", "lead")
            await self.db.schedule(user_id, "free_engage", self.cfg.hours(self.cfg.free_engage_delay))

    async def act_survey(self, user_id, funnel, arg):
        """Воронка 2: «Давай!» → опрос."""
        await self.send_survey(user_id, "guide")

    async def send_survey(self, user_id: int, funnel: str):
        key = "engage" if funnel == "free" else "survey"
        block = self.t(funnel, key)
        buttons = [(opt, cb(funnel, "answer", i)) for i, opt in enumerate(block["options"])]
        await self.send(user_id, block["text"], buttons)

    async def act_answer(self, user_id, funnel, arg):
        key = "engage" if funnel == "free" else "survey"
        options = self.t(funnel, key)["options"]
        try:
            answer = options[int(arg)]
        except (TypeError, ValueError, IndexError):
            return
        first_answer = not await self.db.has_event(user_id, "survey")
        await self.db.set_survey(user_id, answer)
        await self.db.log(user_id, funnel, "survey", answer)
        if not first_answer:
            return  # повторное нажатие старой кнопки — ответ обновили, но цепочку не дублируем
        if funnel == "free":
            await self.send_block(user_id, "free", "problem")
        else:
            await self.send_block(user_id, "guide", "problem", cb("guide", "offer"))

    async def act_offer(self, user_id, funnel, arg):
        await self.show_offer(user_id, funnel)

    async def show_offer(self, user_id: int, funnel: str):
        """Презентация гайда. С неё отсчитываются напоминания."""
        await self.send_preview(user_id)
        await self.send_block(user_id, funnel, "offer", cb(funnel, "close"))
        if not await self.db.has_event(user_id, "offer"):
            await self.db.log(user_id, funnel, "offer")
            await self.db.schedule(user_id, "remind", self.cfg.hours(self.cfg.remind_delay))

    async def send_preview(self, user_id: int):
        photos = self.cfg.guide_preview
        if not photos:
            return
        try:
            if len(photos) == 1:
                await self.bot.send_photo(user_id, photos[0])
            else:
                await self.bot.send_media_group(user_id, [InputMediaPhoto(media=p) for p in photos[:10]])
        except TelegramForbiddenError:
            await self.db.mark_blocked(user_id)
        except Exception:  # noqa: BLE001 — без картинок воронка всё равно должна идти дальше
            log.exception("cannot send guide preview")

    async def act_close(self, user_id, funnel, arg):
        """Сообщение с ценой и кнопкой покупки."""
        if await self.is_paid(user_id):
            return await self.send_block(user_id, "common", "already_paid", self.cfg.guide_url or None)
        await self.send_block(user_id, funnel, "close", cb(funnel, "buy"))
        await self.db.log(user_id, funnel, "close")

    async def act_buy(self, user_id, funnel, arg):
        if await self.is_paid(user_id):
            return await self.send_block(user_id, "common", "already_paid", self.cfg.guide_url or None)
        await self.db.log(user_id, funnel, "checkout")
        if self.cfg.payment_mode == "test":
            await self.send_block(user_id, "common", "pay_test", cb(funnel, "testpay"))
        else:
            url = self.cfg.payment_url.replace("{user_id}", str(user_id))
            await self.send_block(user_id, "common", "pay", url)

    async def act_testpay(self, user_id, funnel, arg):
        if self.cfg.payment_mode == "test":
            await self.handle_paid(user_id)

    async def act_upsell(self, user_id, funnel, arg):
        await self.db.log(user_id, funnel, "upsell_click")
        await self.send_block(user_id, "common", "upsell_contact", self.cfg.contact_url or None)
        u = await self.db.get_user(user_id)
        await self.notify_admins(self.fmt(self.texts["common"]["admin_upsell_lead"],
                                          name=u["first_name"] if u else "?",
                                          username=(u["username"] if u else None) or "—"))

    # ── оплата ──
    async def is_paid(self, user_id: int) -> bool:
        u = await self.db.get_user(user_id)
        return bool(u and u["paid_at"])

    async def handle_paid(self, user_id: int) -> bool:
        """Вызывается после подтверждённой оплаты (тестовая кнопка, вебхук платёжки или /paid)."""
        if await self.db.get_user(user_id) is None:
            return False
        if not await self.db.mark_paid(user_id):
            return False  # уже оплачено — второй раз не выдаём и не считаем
        funnel = await self.user_funnel(user_id)
        await self.db.cancel_jobs(user_id, sales_only=True)
        await self.db.log(user_id, funnel, "paid", str(self.cfg.price))
        await self.send_block(user_id, "common", "paid", self.cfg.guide_url or None)
        await self.db.schedule(user_id, "upsell", self.cfg.hours(self.cfg.upsell_delay), sales=False)
        u = await self.db.get_user(user_id)
        await self.notify_admins(self.fmt(self.texts["common"]["admin_new_sale"],
                                          name=u["first_name"] or "?", username=u["username"] or "—",
                                          funnel=FUNNEL_NAMES.get(funnel, funnel), source=u["source"]))
        return True

    # ── отложенные сообщения ──
    async def run_job(self, job) -> None:
        user_id, kind = job["user_id"], job["kind"]
        user = await self.db.get_user(user_id)
        if user is None or user["blocked"]:
            return
        if job["sales"] and user["paid_at"]:
            return
        funnel = user["funnel"] if user["funnel"] in FUNNELS else self.cfg.default_funnel

        if kind == "free_engage":
            await self.send_survey(user_id, "free")
            await self.db.schedule(user_id, "free_offer", self.cfg.hours(self.cfg.free_offer_delay))
        elif kind == "free_offer":
            await self.show_offer(user_id, "free")
        elif kind == "remind":
            if await self.send_block(user_id, funnel, "remind", cb(funnel, "close")):
                await self.db.log(user_id, funnel, "remind")
                await self.db.schedule(user_id, "final", self.cfg.hours(self.cfg.final_delay))
        elif kind == "final":
            if await self.send_block(user_id, funnel, "final", cb(funnel, "close")):
                await self.db.log(user_id, funnel, "final")
        elif kind == "upsell":
            if await self.send_block(user_id, "common", "upsell", cb(funnel, "upsell")):
                await self.db.log(user_id, funnel, "upsell")
        else:
            log.warning("unknown job kind %s", kind)

    async def run_due_jobs(self) -> int:
        jobs = await self.db.due_jobs()
        for job in jobs:
            await self.db.finish_job(job["id"])
            try:
                await self.run_job(job)
            except Exception:  # noqa: BLE001 — одна ошибка не должна останавливать остальные рассылки
                log.exception("job %s failed", job["id"])
        return len(jobs)
