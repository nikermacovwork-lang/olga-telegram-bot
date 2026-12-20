"""Логика бота: 4 сценария, оплата, анкета, вопросы. Не зависит от того, как приходят апдейты:
её вызывают обработчики Telegram и планировщик."""
import logging
import re

import yaml
from aiogram.exceptions import TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto

from .config import Config
from .db import DB

log = logging.getLogger(__name__)

SCENARIOS = ("lesson_guide", "lesson_review", "guide", "review")
SCENARIO_NAMES = {
    "lesson_guide": "урок → гайд",
    "lesson_review": "урок → разбор",
    "guide": "прямая продажа гайда",
    "review": "прямая продажа разбора",
    None: "меню",
}
PRODUCTS = ("guide", "review")
PRODUCT_NAMES = {"guide": "гайд «Твой идеальный макияж»", "review": "разбор косметички"}
PAID_TAG = {"guide": "GUIDE_PAID", "review": "REVIEW_PAID"}
INTEREST_TAG = {"guide": "GUIDE_INTEREST", "review": "REVIEW_INTEREST"}
REMIND_KINDS = ("remind1", "remind2")

# метки старых ссылок первой версии бота
_ALIASES = {"free": "lesson_guide", "lesson": "lesson_guide"}
_PAYLOAD_RE = re.compile(r"^(lesson_guide|lesson_review|guide|review|free|lesson)(?:-(.+))?$")

KEYWORDS = {
    "макияж": "guide", "makeup": "guide", "гайд": "guide",
    "косметичка": "review", "разбор": "review",
    "урок": "lesson",
}


def parse_payload(payload: str | None) -> tuple[str | None, str]:
    """'guide-reels1' → ('guide', 'reels1'); пустая или чужая метка → (None, источник) = главное меню."""
    payload = (payload or "").strip()
    m = _PAYLOAD_RE.match(payload)
    if m:
        scenario = _ALIASES.get(m.group(1), m.group(1))
        return scenario, (m.group(2) or "direct")[:40]
    return None, (payload or "direct")[:40]


def load_texts(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def cb(action: str, arg: str | int | None = None) -> str:
    return f"a:{action}" + (f":{arg}" if arg is not None else "")


def who(user) -> str:
    """Подпись покупательницы для уведомлений Оле."""
    if user is None:
        return "?"
    name = user["first_name"] or "Без имени"
    nick = f" (@{user['username']})" if user["username"] else ""
    return f"{name}{nick}, ID {user['user_id']}"


class Funnel:
    def __init__(self, bot, db: DB, cfg: Config, texts: dict):
        self.bot, self.db, self.cfg, self.texts = bot, db, cfg, texts

    # ───────────── вспомогательное ─────────────
    def fmt(self, s: str, **extra) -> str:
        return s.format(guide_price=self.cfg.guide_price, review_price=self.cfg.review_price, **extra)

    def price(self, product: str) -> int:
        return self.cfg.guide_price if product == "guide" else self.cfg.review_price

    async def send(self, user_id: int, text: str, buttons: list[tuple[str, str]] | None = None, **fmt):
        """buttons: [(надпись, callback или ссылка http...)] — по одной кнопке в ряд."""
        markup = None
        if buttons:
            rows = []
            for label, target in buttons:
                label = self.fmt(label, **fmt)
                if target.startswith(("http://", "https://", "tg://")):
                    rows.append([InlineKeyboardButton(text=label, url=target)])
                else:
                    rows.append([InlineKeyboardButton(text=label, callback_data=target)])
            markup = InlineKeyboardMarkup(inline_keyboard=rows)
        try:
            return await self.bot.send_message(user_id, self.fmt(text, **fmt).strip(), reply_markup=markup)
        except TelegramForbiddenError:
            log.info("user %s blocked the bot", user_id)
            await self.db.mark_blocked(user_id)
            return None

    async def notify_admins(self, text: str, link_user: int | None = None):
        """Уведомление Оле. link_user — чтобы она могла ответить покупательнице через reply."""
        for admin in self.cfg.admin_ids:
            try:
                msg = await self.bot.send_message(admin, text)
                if link_user and msg is not None and hasattr(msg, "message_id"):
                    await self.db.link_admin_message(admin, msg.message_id, link_user)
            except Exception:  # noqa: BLE001 — уведомление не должно ронять сценарий
                log.exception("cannot notify admin %s", admin)

    async def scenario(self, user_id: int) -> str | None:
        u = await self.db.get_user(user_id)
        return u["scenario"] if u else None

    async def log(self, user_id: int, event: str, value: str | None = None):
        await self.db.log(user_id, await self.scenario(user_id), event, value)

    async def is_paid(self, user_id: int, product: str) -> bool:
        return await self.db.has_purchase(user_id, product)

    # ───────────── вход ─────────────
    async def start(self, user_id: int, username: str | None, first_name: str | None, payload: str | None):
        scenario, source = parse_payload(payload)
        await self.db.upsert_user(user_id, username, first_name, scenario,
                                  source if (scenario or payload) else None)
        await self.db.set_state(user_id, None)
        await self.db.add_tag(user_id, "START")
        await self.db.log(user_id, scenario, "start", source)
        await self.open_scenario(user_id, scenario)

    async def open_scenario(self, user_id: int, scenario: str | None):
        if scenario == "lesson_guide":
            t = self.texts["lesson_guide"]["welcome"]
            await self.send(user_id, t["text"], [(t["lesson_button"], cb("lesson")),
                                                 (t["review_button"], cb("direct", "review"))])
        elif scenario == "lesson_review":
            t = self.texts["lesson_review"]["welcome"]
            await self.send(user_id, t["text"], [(t["lesson_button"], cb("lesson"))])
        elif scenario in PRODUCTS:
            await self.show_direct(user_id, scenario)
        else:
            await self.send_menu(user_id)

    async def keyword(self, user_id: int, username: str | None, first_name: str | None, word: str) -> bool:
        """Кодовые слова МАКИЯЖ / КОСМЕТИЧКА / УРОК. True — если слово узнали."""
        target = KEYWORDS.get(word.strip().lower().strip("!.?«»\"' "))
        if not target:
            return False
        scenario = "lesson_guide" if target == "lesson" else target
        await self.db.upsert_user(user_id, username, first_name, scenario, f"word_{target}")
        await self.db.set_state(user_id, None)
        await self.db.add_tag(user_id, "START")
        await self.db.log(user_id, scenario, "start", f"word_{target}")
        if target == "lesson":
            await self.send_lesson(user_id)
        else:
            await self.show_direct(user_id, target)
        return True

    async def send_menu(self, user_id: int):
        t = self.texts["menu"]
        buttons = []
        if await self.is_paid(user_id, "guide") and (self.cfg.guide_url or self.cfg.guide_file):
            buttons.append((t["open_guide_button"], cb("open_guide")))
        buttons += [(t["guide_button"], cb("direct", "guide")),
                    (t["review_button"], cb("direct", "review")),
                    (t["lesson_button"], cb("lesson")),
                    (t["question_button"], cb("ask"))]
        await self.send(user_id, t["text"], buttons)

    # ───────────── кнопки ─────────────
    async def on_callback(self, user_id: int, data: str):
        parts = data.split(":")
        if len(parts) < 2 or parts[0] != "a":
            return
        action, arg = parts[1], (parts[2] if len(parts) > 2 else None)
        if arg is not None and action not in ("answer",) and arg not in PRODUCTS:
            return
        handler = getattr(self, f"act_{action}", None)
        if handler:
            await handler(user_id, arg)

    async def act_menu(self, user_id, arg):
        await self.send_menu(user_id)

    async def act_lesson(self, user_id, arg):
        await self.send_lesson(user_id)

    async def act_watch(self, user_id, arg):
        await self.db.add_tag(user_id, "LESSON_WATCHED")
        await self.log(user_id, "lesson_watched")
        video = self.cfg.lesson_video
        if video.startswith("http"):
            await self.send(user_id, "▶️", [(self.texts["lesson"]["button"], video)])
        elif video:
            try:
                await self.bot.send_video(user_id, video)
            except TelegramForbiddenError:
                await self.db.mark_blocked(user_id)
        else:
            await self.send(user_id, self.texts["lesson"]["not_ready"])

    async def act_direct(self, user_id, arg):
        await self.show_direct(user_id, arg)

    async def act_offer(self, user_id, arg):
        await self.show_offer(user_id, arg)

    async def act_more(self, user_id, arg):
        if arg == "guide":
            await self.send_preview(user_id)
            t = self.texts["guide"]["details"]
            await self.send(user_id, t["text"], [(t["buy_button"], cb("buy", "guide"))])
            await self.mark_interest(user_id, "guide")
        else:
            await self.show_offer(user_id, "review")

    async def act_buy(self, user_id, arg):
        await self.start_payment(user_id, arg)

    async def act_testpay(self, user_id, arg):
        if self.cfg.payment_mode == "test":
            await self.handle_paid(user_id, arg, via="тест")

    async def act_claim(self, user_id, arg):
        """«Я оплатила» в режиме ссылок: просим Олю проверить и подтвердить вручную."""
        await self.send(user_id, self.texts["pay"]["claimed"])
        await self.log(user_id, "pay_claim", arg)
        u = await self.db.get_user(user_id)
        await self.notify_admins(self.texts["admin"]["claim"].format(
            who=who(u), product=PRODUCT_NAMES[arg], user_id=user_id, product_key=arg), link_user=user_id)

    async def act_open_guide(self, user_id, arg):
        if await self.is_paid(user_id, "guide"):
            await self.deliver_guide(user_id, with_text=False)

    async def act_ask(self, user_id, arg):
        await self.db.set_state(user_id, "question")
        await self.send(user_id, self.texts["question"]["ask"])

    async def act_skip(self, user_id, arg):
        u = await self.db.get_user(user_id)
        if u and (u["state"] or "").startswith("form:"):
            await self.form_answer(user_id, None)

    async def act_photos_done(self, user_id, arg):
        u = await self.db.get_user(user_id)
        if not u or u["state"] != "photos":
            return
        form = await self.db.get_form(user_id)
        if not form.get("_photos"):
            return await self.send(user_id, self.texts["review"]["no_photos"])
        await self.db.set_state(user_id, None)
        await self.send(user_id, self.texts["review"]["done"]["text"])
        await self.log(user_id, "review_form_done")
        answers = []
        for q in self.texts["review"]["form"]:
            answers.append(f"{q['question']}\n→ {form.get(q['key']) or '—'}")
        answers.append(f"Фото: {form.get('_photos', 0)} шт.")
        await self.notify_admins(self.texts["admin"]["review_form"].format(
            who=who(u), answers="\n\n".join(answers)), link_user=user_id)

    # ───────────── урок ─────────────
    async def send_lesson(self, user_id: int):
        t = self.texts["lesson"]
        await self.send(user_id, t["text"], [(t["button"], cb("watch"))])
        await self.db.add_tag(user_id, "LESSON_REQUEST")
        await self.log(user_id, "lesson")
        if not await self.db.has_job(user_id, "lesson_followup"):
            await self.db.schedule(user_id, "lesson_followup", self.cfg.hours(self.cfg.lesson_followup_delay))

    async def lesson_followup(self, user_id: int):
        """После урока: сценарий 2 ведёт к разбору, остальные — к гайду."""
        if await self.scenario(user_id) == "lesson_review":
            if await self.is_paid(user_id, "review"):
                return
            await self.send(user_id, self.texts["lesson_review"]["after_lesson"]["text"])
            await self.show_offer(user_id, "review")
        else:
            if await self.is_paid(user_id, "guide"):
                return
            await self.send(user_id, self.texts["lesson_guide"]["after_lesson"]["text"])
            await self.show_offer(user_id, "guide")

    # ───────────── предложения ─────────────
    async def show_direct(self, user_id: int, product: str):
        """Прямая продажа (сценарии 3 и 4)."""
        if await self.already_paid(user_id, product):
            return
        t = self.texts[product]["direct"]
        await self.send(user_id, t["text"], [(t["buy_button"], cb("buy", product)),
                                             (t["more_button"], cb("more", product))])
        await self.mark_interest(user_id, product)

    async def show_offer(self, user_id: int, product: str):
        """Подробная презентация (после урока и по «подробнее»)."""
        if await self.already_paid(user_id, product):
            return
        t = self.texts[product]["offer"]
        if product == "guide":
            buttons = [(t["buy_button"], cb("buy", "guide")), (t["more_button"], cb("more", "guide"))]
        else:
            buttons = [(t["buy_button"], cb("buy", "review")), (t["question_button"], cb("ask"))]
        await self.send(user_id, t["text"], buttons)
        await self.mark_interest(user_id, product)

    async def already_paid(self, user_id: int, product: str) -> bool:
        if not await self.is_paid(user_id, product):
            return False
        if product == "guide":
            await self.send(user_id, self.texts["pay"]["already_guide"])
            await self.deliver_guide(user_id, with_text=False)
        else:
            await self.send(user_id, self.texts["pay"]["already_review"])
            u = await self.db.get_user(user_id)
            if u and not u["state"] and not await self.db.get_form(user_id):
                await self.start_form(user_id)
        return True

    async def mark_interest(self, user_id: int, product: str):
        first = INTEREST_TAG[product] not in await self.db.get_tags(user_id)
        await self.db.add_tag(user_id, INTEREST_TAG[product])
        await self.log(user_id, f"interest_{product}")
        # Напоминания: одна цепочка на человека, про последний интересный продукт
        if first or await self.db.has_job(user_id, "remind1") or await self.db.has_job(user_id, "remind2"):
            await self.db.cancel_jobs(user_id, REMIND_KINDS)
            await self.db.schedule(user_id, "remind1", self.cfg.hours(self.cfg.remind1_delay), product)
            await self.db.schedule(user_id, "remind2", self.cfg.hours(self.cfg.remind2_delay), product)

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
        except Exception:  # noqa: BLE001 — без картинок продажа всё равно должна идти дальше
            log.exception("cannot send guide preview")

    # ───────────── оплата ─────────────
    async def start_payment(self, user_id: int, product: str):
        if await self.already_paid(user_id, product):
            return
        await self.db.add_tag(user_id, "PAYMENT_PENDING")
        await self.log(user_id, "checkout", product)
        price = self.price(product)
        if self.cfg.payment_mode == "test":
            t = self.texts["pay"]["test"]
            await self.send(user_id, t["text"], [(t["button"], cb("testpay", product))])
            return
        url = self.cfg.guide_pay_url if product == "guide" else self.cfg.review_pay_url
        t = self.texts["pay"]["link"]
        buttons = []
        if url:
            buttons.append((t["button"], url.replace("{user_id}", str(user_id))))
        buttons.append((t["paid_button"], cb("claim", product)))
        await self.send(user_id, t["text"], buttons, price=price)

    async def handle_paid(self, user_id: int, product: str, via: str = "") -> bool:
        """Подтверждённая оплата (тест, вебхук платёжки или /paid от Оли)."""
        u = await self.db.get_user(user_id)
        if u is None or product not in PRODUCTS:
            return False
        if not await self.db.add_purchase(user_id, product, self.price(product), u["scenario"], u["source"]):
            return False  # уже оплачено — второй раз не выдаём и не считаем
        await self.db.add_tag(user_id, PAID_TAG[product])
        await self.db.remove_tag(user_id, "PAYMENT_PENDING")
        await self.db.cancel_jobs(user_id, REMIND_KINDS, product)
        await self.log(user_id, "paid", product)
        await self.notify_admins(self.texts["admin"]["sale"].format(
            product=PRODUCT_NAMES[product], price=self.price(product), who=who(u) + (f" [{via}]" if via else ""),
            scenario=SCENARIO_NAMES.get(u["scenario"], u["scenario"]), source=u["source"]), link_user=user_id)

        if product == "guide":
            await self.deliver_guide(user_id, with_text=True)
            if not await self.is_paid(user_id, "review"):
                await self.db.schedule(user_id, "upsell", self.cfg.hours(self.cfg.upsell_delay))
        else:
            # гайд — подарок к разбору: больше не продаём и не допродаём
            await self.db.add_purchase(user_id, "guide", 0, u["scenario"], u["source"])
            await self.db.cancel_jobs(user_id, REMIND_KINDS + ("upsell", "lesson_followup"))
            await self.send(user_id, self.texts["review"]["paid"]["text"])
            if self.cfg.guide_file or self.cfg.guide_url:
                t = self.texts["review"]["gift"]
                await self.send_guide_material(user_id, t["text"], t["button"])
            await self.start_form(user_id)
        return True

    async def deliver_guide(self, user_id: int, with_text: bool):
        t = self.texts["guide"]["paid"]
        text = t["text"] if with_text else "📖"
        await self.send_guide_material(user_id, text, t["button"])

    async def send_guide_material(self, user_id: int, text: str, button: str):
        if self.cfg.guide_url:
            await self.send(user_id, text, [(button, self.cfg.guide_url)])
        else:
            await self.send(user_id, text)
        if self.cfg.guide_file:
            try:
                await self.bot.send_document(user_id, self.cfg.guide_file)
            except TelegramForbiddenError:
                await self.db.mark_blocked(user_id)

    # ───────────── анкета для разбора ─────────────
    async def start_form(self, user_id: int):
        await self.db.set_state(user_id, "form:0", {})
        await self.ask_form_question(user_id, 0)

    async def ask_form_question(self, user_id: int, i: int):
        q = self.texts["review"]["form"][i]
        buttons = [(self.texts["review"]["skip_button"], cb("skip"))] if q.get("optional") else None
        await self.send(user_id, q["question"], buttons)

    async def form_answer(self, user_id: int, answer: str | None):
        u = await self.db.get_user(user_id)
        i = int(u["state"].split(":")[1])
        questions = self.texts["review"]["form"]
        form = await self.db.get_form(user_id)
        form[questions[i]["key"]] = answer
        if i + 1 < len(questions):
            await self.db.set_state(user_id, f"form:{i + 1}", form)
            await self.ask_form_question(user_id, i + 1)
        else:
            await self.db.set_state(user_id, "photos", form)
            t = self.texts["review"]["photos"]
            await self.send(user_id, t["text"], [(t["button"], cb("photos_done"))])

    async def form_photo(self, user_id: int, chat_id: int, message_id: int):
        """Фото для разбора: пересылаем Оле сразу, считаем количество."""
        form = await self.db.get_form(user_id)
        form["_photos"] = form.get("_photos", 0) + 1
        await self.db.set_state(user_id, "photos", form)
        u = await self.db.get_user(user_id)
        for admin in self.cfg.admin_ids:
            try:
                if form["_photos"] == 1:
                    await self.bot.send_message(admin, self.texts["admin"]["photo"].format(who=who(u)))
                await self.bot.copy_message(admin, chat_id, message_id)
            except Exception:  # noqa: BLE001
                log.exception("cannot forward photo to admin %s", admin)
        t = self.texts["review"]
        await self.send(user_id, t["photo_received"], [(t["photos"]["button"], cb("photos_done"))])

    # ───────────── входящий текст ─────────────
    async def on_text(self, user_id: int, username: str | None, first_name: str | None, text: str):
        u = await self.db.get_user(user_id)
        if u is None:
            await self.db.upsert_user(user_id, username, first_name)
            await self.db.add_tag(user_id, "START")
            u = await self.db.get_user(user_id)
        state = u["state"] or ""
        if state.startswith("form:"):
            return await self.form_answer(user_id, text.strip())
        if state == "photos":
            t = self.texts["review"]
            return await self.send(user_id, t["no_photos"], [(t["photos"]["button"], cb("photos_done"))])
        if state != "question" and await self.keyword(user_id, username, first_name, text):
            return
        # вопрос Оле: по кнопке «Задать вопрос» или просто написанное сообщение
        await self.db.set_state(user_id, None)
        await self.db.add_tag(user_id, "QUESTION")
        await self.log(user_id, "question")
        await self.notify_admins(self.texts["admin"]["question"].format(who=who(u), text=text), link_user=user_id)
        await self.send(user_id, self.texts["question"]["sent" if state == "question" else "free_text"])

    # ───────────── отложенные сообщения ─────────────
    async def run_job(self, job) -> None:
        user_id, kind, arg = job["user_id"], job["kind"], job["arg"]
        user = await self.db.get_user(user_id)
        if user is None or user["blocked"]:
            return
        if kind == "lesson_followup":
            await self.lesson_followup(user_id)
        elif kind == "remind1":
            if arg in PRODUCTS and not await self.is_paid(user_id, arg):
                t = self.texts["remind"]["first"]
                await self.send(user_id, t["text"], [(t["button"], cb("ask"))])
                await self.log(user_id, "remind1", arg)
        elif kind == "remind2":
            if arg in PRODUCTS and not await self.is_paid(user_id, arg):
                t = self.texts["remind"]["second"]
                await self.send(user_id, t["text"], [(t["button"], cb("direct", arg))])
                await self.log(user_id, "remind2", arg)
        elif kind == "upsell":
            if not await self.is_paid(user_id, "review"):
                t = self.texts["guide"]["upsell"]
                await self.send(user_id, t["text"], [(t["button"], cb("offer", "review"))])
                await self.log(user_id, "upsell")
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
