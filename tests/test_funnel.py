from types import SimpleNamespace

import pytest

from bot.config import Config
from bot.db import DB
from bot.funnel import Funnel, load_texts, parse_payload
from bot.stats import build_stats

U = 111
ADMIN = 999
T0 = 1_000_000.0


class FakeBot:
    def __init__(self):
        self.sent = []  # (chat_id, text, buttons)
        self.next_id = 1

    async def send_message(self, chat_id, text, reply_markup=None, **kw):
        buttons = []
        if reply_markup:
            for row in reply_markup.inline_keyboard:
                for b in row:
                    buttons.append((b.text, b.callback_data or b.url))
        self.sent.append((chat_id, text, buttons))
        self.next_id += 1
        return SimpleNamespace(message_id=self.next_id)

    async def send_video(self, chat_id, video, **kw):
        self.sent.append((chat_id, f"<video {video}>", []))

    async def send_document(self, chat_id, document, **kw):
        self.sent.append((chat_id, f"<document {document}>", []))

    async def send_photo(self, chat_id, photo, **kw):
        self.sent.append((chat_id, f"<photo {photo}>", []))

    async def send_media_group(self, chat_id, media, **kw):
        self.sent.append((chat_id, f"<album {len(media)}>", []))

    async def copy_message(self, chat_id, from_chat_id, message_id, **kw):
        self.sent.append((chat_id, f"<copy {message_id}>", []))

    def to(self, chat_id):
        return [s for s in self.sent if s[0] == chat_id]

    def last(self, chat_id=U):
        return self.to(chat_id)[-1]

    def texts(self, chat_id=U):
        return [s[1] for s in self.to(chat_id)]


@pytest.fixture
async def env():
    cfg = Config(admin_ids=[ADMIN], guide_url="https://example.com/guide", guide_file="PDF_ID",
                 contact_url="https://t.me/olya", lesson_video="VIDEO_ID")
    db = DB(":memory:")
    db.clock = lambda: T0
    await db.connect()
    bot = FakeBot()
    f = Funnel(bot, db, cfg, load_texts("texts.yaml"))
    yield f, bot, db, cfg
    await db.close()


async def advance(f, hours):
    """Перемотать время на `hours` часов от начала теста и выполнить отложенные сообщения."""
    f.db.clock = lambda: T0 + hours * 3600 + 1
    await f.run_due_jobs()


def btn(bot, label_part, user=U):
    """Найти кнопку по части надписи в последних сообщениях пользователю."""
    for _, _, buttons in reversed(bot.to(user)):
        for label, target in buttons:
            if label_part in label:
                return target
    raise AssertionError(f"нет кнопки «{label_part}»: {bot.to(user)[-3:]}")


async def press(f, bot, label_part, user=U):
    await f.on_callback(user, btn(bot, label_part, user))


def test_parse_payload():
    assert parse_payload("guide-reels1") == ("guide", "reels1")
    assert parse_payload("lesson_review-stories") == ("lesson_review", "stories")
    assert parse_payload("lesson_guide") == ("lesson_guide", "direct")
    assert parse_payload("free-old") == ("lesson_guide", "old")
    assert parse_payload(None) == (None, "direct")
    assert parse_payload("instagram") == (None, "instagram")


async def test_menu_on_plain_start(env):
    f, bot, db, cfg = env
    await f.start(U, "girl", "Маша", None)
    labels = [b[0] for b in bot.last()[2]]
    assert labels == ["💄 Хочу научиться краситься", "👜 Хочу разобраться со своей косметичкой",
                      "🎁 Бесплатный урок «5 ошибок в макияже»", "💌 Задать вопрос"]
    assert "START" in await db.get_tags(U)


async def test_scenario1_lesson_to_guide_and_upsell(env):
    f, bot, db, cfg = env
    await f.start(U, "girl", "Маша", "lesson_guide-reels1")
    assert "бесплатный урок" in bot.last()[1]
    await press(f, bot, "Получить бесплатный урок")
    assert "Лови мой бесплатный урок" in bot.last()[1]
    await press(f, bot, "Смотреть урок")
    assert bot.last()[1] == "<video VIDEO_ID>"
    assert {"LESSON_REQUEST", "LESSON_WATCHED"} <= await db.get_tags(U)
    await advance(f, 0.25)                               # «Надеюсь, урок оказался полезным» + гайд
    texts = bot.texts()
    assert texts[-2].startswith("Надеюсь, урок оказался полезным")
    assert texts[-1].startswith("Твой идеальный макияж — 790 ₽")
    await press(f, bot, "Посмотреть подробнее")
    assert "Что внутри гайда" in bot.last()[1]
    await press(f, bot, "Купить гайд за 790")
    assert "Тестовый режим" in bot.last()[1]
    assert "PAYMENT_PENDING" in await db.get_tags(U)
    await press(f, bot, "Сымитировать оплату")
    texts = bot.texts()
    assert texts[-2].startswith("Ура! 🤍 Теперь гайд")
    assert texts[-1] == "<document PDF_ID>"
    tags = await db.get_tags(U)
    assert "GUIDE_PAID" in tags and "PAYMENT_PENDING" not in tags
    assert "гайд" in bot.last(ADMIN)[1] and "reels1" in bot.last(ADMIN)[1]

    # напоминания не приходят, через 2 дня — допродажа разбора
    n = len(bot.to(U))
    await advance(f, 47)
    assert len(bot.to(U)) == n
    await advance(f, 49)
    assert bot.last()[1].startswith("А теперь представь")
    await press(f, bot, "Хочу разбор косметички за 2000")
    assert bot.last()[1].startswith("Онлайн-разбор косметички — 2000 ₽")


async def test_scenario2_lesson_to_review_with_form(env):
    f, bot, db, cfg = env
    await f.start(U, "girl", "Маша", "lesson_review-stories")
    assert "разобраться в своей косметике" in bot.last()[1]
    await press(f, bot, "Получить урок")
    await advance(f, 0.3)
    texts = bot.texts()
    assert texts[-2].startswith("Если тебе знакома ситуация")
    assert texts[-1].startswith("Онлайн-разбор косметички")
    await press(f, bot, "Хочу разбор за 2000")
    await press(f, bot, "Сымитировать оплату")
    assert "REVIEW_PAID" in await db.get_tags(U)
    assert await db.has_purchase(U, "guide")              # гайд в подарок
    texts = bot.texts()
    assert any(t.startswith("Спасибо за доверие") for t in texts)
    assert "<document PDF_ID>" in texts
    assert bot.last()[1] == "Как тебя зовут?"

    await f.on_text(U, "girl", "Маша", "Маша")
    assert "лет" in bot.last()[1]
    await press(f, bot, "Пропустить")
    await f.on_text(U, "girl", "Маша", "Тон ложится пятнами")
    await f.on_text(U, "girl", "Маша", "Собрать базовую косметичку")
    await f.on_text(U, "girl", "Маша", "@girl в телеграм")
    assert "пришли фотографии" in bot.last()[1]
    await press(f, bot, "Готово")
    assert "хотя бы одно фото" in bot.last()[1]
    await f.form_photo(U, U, 555)
    await f.form_photo(U, U, 556)
    assert bot.texts(ADMIN).count("<copy 555>") == 1
    await press(f, bot, "Готово")
    assert bot.last()[1].startswith("Всё получила")
    summary = bot.last(ADMIN)[1]
    assert "Заявка на разбор" in summary and "Тон ложится пятнами" in summary and "Фото: 2 шт." in summary
    # ответ Оли reply-ем доходит до покупательницы
    admin_msg_id = bot.next_id
    assert await db.user_for_admin_message(ADMIN, admin_msg_id) == U

    # допродажи гайда и напоминания после разбора не приходят
    n = len(bot.to(U))
    await advance(f, 200)
    assert len(bot.to(U)) == n


async def test_scenario3_direct_guide_reminders(env):
    f, bot, db, cfg = env
    await f.start(U, None, "Маша", "guide-bio")
    assert "Стоимость — 790 ₽" in bot.last()[1]
    await press(f, bot, "Что внутри гайда")
    assert "Что внутри гайда" in bot.last()[1]
    await advance(f, 2.9)
    assert "Что внутри" in bot.last()[1]
    await advance(f, 3)
    assert bot.last()[1].startswith("Ты успела посмотреть предложение")
    await press(f, bot, "Задать вопрос")
    await f.on_text(U, None, "Маша", "А гайд подойдёт новичку?")
    assert "Передала твой вопрос" in bot.last()[1]
    assert "А гайд подойдёт новичку?" in bot.last(ADMIN)[1]
    assert "QUESTION" in await db.get_tags(U)
    await advance(f, 24)
    assert bot.last()[1].startswith("Напомню о своём предложении")
    await press(f, bot, "Вернуться к предложению")
    assert "Стоимость — 790 ₽" in bot.last()[1]


async def test_scenario4_direct_review_and_keyword(env):
    f, bot, db, cfg = env
    assert await f.keyword(U, None, "Маша", "Косметичка!")
    assert "навести порядок в косметичке" in bot.last()[1]
    assert (await db.get_user(U))["scenario"] == "review"
    await press(f, bot, "Узнать подробнее")
    assert bot.last()[1].startswith("Онлайн-разбор косметички")
    await press(f, bot, "Хочу разбор за 2000")
    await advance(f, 1)
    await press(f, bot, "Сымитировать оплату")
    n = len(bot.to(U))
    await advance(f, 30)                                 # напоминания отменены — в анкете ничего лишнего
    assert len(bot.to(U)) == n


async def test_purchase_stops_reminders(env):
    f, bot, db, cfg = env
    await f.start(U, None, "Маша", "guide")
    await press(f, bot, "Купить гайд")
    await press(f, bot, "Сымитировать оплату")
    n = len(bot.to(U))
    await advance(f, 30)
    assert not any("предложение" in t for t in bot.texts()[n:])
    # повторная оплата не дублирует выдачу
    assert await f.handle_paid(U, "guide") is False
    # повторный заход в продажу гайда — просто выдача
    await f.start(U, None, "Маша", "guide")
    assert "Гайд уже у тебя" in bot.texts()[-3]


async def test_link_payment_mode_and_manual_confirm(env):
    f, bot, db, cfg = env
    cfg.payment_mode = "link"
    cfg.guide_pay_url = "https://pay.example/?client={user_id}"
    await f.start(U, None, "Маша", "guide")
    await press(f, bot, "Купить гайд")
    assert bot.last()[2] == [("Оплатить 790 ₽", "https://pay.example/?client=111"),
                             ("Я оплатила", "a:claim:guide")]
    await f.on_callback(U, "a:testpay:guide")           # в боевом режиме имитация не работает
    assert not await db.has_purchase(U, "guide")
    await press(f, bot, "Я оплатила")
    assert "/paid 111 guide" in bot.last(ADMIN)[1]
    assert await f.handle_paid(U, "guide", via="вручную")
    assert await db.has_purchase(U, "guide")


async def test_free_text_goes_to_olya(env):
    f, bot, db, cfg = env
    await f.on_text(U, "girl", "Маша", "Здравствуйте, а вы делаете макияж на свадьбу?")
    assert "Передала твоё сообщение" in bot.last()[1]
    assert "свадьбу" in bot.last(ADMIN)[1]


async def test_stats(env):
    f, bot, db, cfg = env
    for uid in (1, 2, 3):
        await f.start(uid, None, "x", "guide-reels1")
    await f.start(4, None, "y", "review-tg")
    await f.handle_paid(1, "guide")
    await f.handle_paid(4, "review")
    report = await build_stats(db)
    assert "гайд «Твой идеальный макияж»: 2 шт., 790 ₽" in report   # 1 покупка + 1 подарок к разбору
    assert "разбор косметички: 1 шт., 2000 ₽" in report
    assert "Выручка: 2790 ₽" in report
    assert "Сценарий «прямая продажа гайда»" in report
    assert "• Оплатили: 1 (33%)" in report
    assert "reels1: 3" in report
    assert "GUIDE_INTEREST: 3" in report
