import pytest

from bot.config import Config
from bot.db import DB
from bot.funnel import Funnel, load_texts, parse_payload
from bot.stats import build_stats

U = 111
ADMIN = 999


class FakeBot:
    def __init__(self):
        self.sent = []  # (chat_id, text, buttons)

    async def send_message(self, chat_id, text, reply_markup=None, **kw):
        buttons = []
        if reply_markup:
            for row in reply_markup.inline_keyboard:
                for b in row:
                    buttons.append((b.text, b.callback_data or b.url))
        self.sent.append((chat_id, text, buttons))

    async def send_video(self, chat_id, video, **kw):
        self.sent.append((chat_id, f"<video {video}>", []))

    async def send_photo(self, chat_id, photo, **kw):
        self.sent.append((chat_id, f"<photo {photo}>", []))

    async def send_media_group(self, chat_id, media, **kw):
        self.sent.append((chat_id, f"<album {len(media)}>", []))

    def to(self, chat_id):
        return [s for s in self.sent if s[0] == chat_id]

    def last(self, chat_id=U):
        return self.to(chat_id)[-1]


@pytest.fixture
async def env():
    cfg = Config(admin_ids=[ADMIN], guide_url="https://example.com/guide",
                 contact_url="https://t.me/olya", free_video="VIDEO_ID")
    db = DB(":memory:")
    clock = {"now": 1_000_000.0}
    db.clock = lambda: clock["now"]
    await db.connect()
    bot = FakeBot()
    f = Funnel(bot, db, cfg, load_texts("texts.yaml"))
    yield f, bot, db, cfg
    await db.close()


T0 = 1_000_000.0


async def advance(f, hours):
    """Перемотать время на `hours` часов от начала теста и выполнить отложенные сообщения."""
    f.db.clock = lambda: T0 + hours * 3600 + 1
    await f.run_due_jobs()


async def press(f, bot, idx=0, user=U):
    """Нажать кнопку idx в последнем сообщении пользователю."""
    _, _, buttons = bot.last(user)
    await f.on_callback(user, buttons[idx][1])


def test_parse_payload():
    assert parse_payload("guide-reels1", "guide") == ("guide", "reels1")
    assert parse_payload("free", "guide") == ("free", "direct")
    assert parse_payload("free_stories", "guide") == ("free", "stories")
    assert parse_payload(None, "guide") == ("guide", "direct")
    assert parse_payload("instagram", "free") == ("free", "instagram")


async def test_guide_funnel_purchase(env):
    f, bot, db, cfg = env
    await f.start(U, "girl", "Маша", "guide-reels1")
    assert bot.last()[1].startswith("Привет!")
    await press(f, bot)                      # Давай!
    assert len(bot.last()[2]) == 5           # опрос
    await press(f, bot, 2)                   # ответ
    assert "ЧТО наносить" in bot.last()[1]
    assert (await db.get_user(U))["survey"].startswith("Покупаю")
    await press(f, bot)                      # Хочу узнать!
    assert bot.last()[1].startswith("Знакомься")
    await press(f, bot)                      # Посмотреть гайд
    assert "790 ₽" in bot.last()[1] and bot.last()[2][0][0] == "Купить гайд за 790 ₽"
    await press(f, bot)                      # Купить
    assert "Тестовый" in bot.last()[1]
    await press(f, bot)                      # имитация оплаты
    assert bot.last()[1].startswith("Ура!")
    assert bot.last()[2] == [("📖 Открыть гайд", "https://example.com/guide")]
    assert "Новая покупка" in bot.last(ADMIN)[1] and "reels1" in bot.last(ADMIN)[1]

    # дожим не приходит, а через 2 дня приходит допродажа
    n = len(bot.to(U))
    await advance(f, 100)
    msgs = bot.to(U)[n:]
    assert len(msgs) == 1 and "Разбор косметички" in msgs[0][1] and "2000" in msgs[0][1]
    await press(f, bot)
    assert bot.last()[2] == [("Написать Оле", "https://t.me/olya")]
    assert "разбору" in bot.last(ADMIN)[1]

    # повторная оплата не дублирует выдачу
    assert await f.handle_paid(U) is False


async def test_guide_reminders_when_not_paid(env):
    f, bot, db, cfg = env
    await f.start(U, None, "Маша", "guide")
    await press(f, bot); await press(f, bot, 0); await press(f, bot)   # до презентации
    n = len(bot.to(U))
    await advance(f, 23)
    assert len(bot.to(U)) == n                                         # ещё рано
    await advance(f, 24)
    assert bot.last()[1].startswith("Привет! 🤍\n\nВчера")             # напоминание 24 ч
    # финальное — через 48 ч после напоминания
    await advance(f, 24 + 47)
    assert bot.last()[1].startswith("Привет! 🤍\n\nВчера")
    await advance(f, 24 + 49)
    assert bot.last()[1].startswith("Небольшое напоминание от меня")
    await press(f, bot)                                                # Перейти к покупке
    assert "Стоимость — 790 ₽" in bot.last()[1]
    await advance(f, 500)
    assert "Стоимость — 790 ₽" in bot.last()[1]                       # больше ничего не шлём


async def test_purchase_between_reminders_stops_chain(env):
    f, bot, db, cfg = env
    await f.start(U, None, "Маша", "guide")
    await press(f, bot); await press(f, bot, 0); await press(f, bot)
    await advance(f, 25)                                    # пришло напоминание
    await press(f, bot)                                                # Хочу гайд → цена
    await press(f, bot); await press(f, bot)                           # купить → оплатить
    n = len(bot.to(U))
    await advance(f, 30 + 48)
    texts = [m[1] for m in bot.to(U)[n:]]
    assert not any("Небольшое напоминание от меня" in t for t in texts)


async def test_free_funnel_full(env):
    f, bot, db, cfg = env
    await f.start(U, None, "Маша", "free-stories")
    assert "Забрать бесплатное видео" in bot.last()[2][0][0]
    await press(f, bot)
    assert bot.last()[1] == "<video VIDEO_ID>"
    await advance(f, 2)
    assert not bot.last()[1].startswith("А теперь")
    await advance(f, 2.5)
    assert bot.last()[1].startswith("А теперь хочу") and len(bot.last()[2]) == 4
    await press(f, bot, 3)
    assert bot.last()[1].startswith("Знаешь, что я замечаю")
    await advance(f, 2.5 + 24)
    assert bot.last()[1].startswith("Хочу рассказать тебе о своём гайде")
    await advance(f, 2.5 + 24 + 24)
    assert bot.last()[1].startswith("Небольшое напоминание о твоём")
    await advance(f, 2.5 + 24 + 24 + 48)
    assert bot.last()[1].startswith("И напоследок")
    await press(f, bot)
    assert bot.last()[1].startswith("Представь")
    report = await build_stats(db, cfg.price)
    assert "бесплатное видео" in report and "stories" in report


async def test_free_video_as_link(env):
    f, bot, db, cfg = env
    cfg.free_video = "https://youtu.be/x"
    await f.start(U, None, "Маша", "free")
    await press(f, bot)
    assert bot.last()[2] == [("▶️ Смотреть видео", "https://youtu.be/x")]


async def test_restart_and_paid_user(env):
    f, bot, db, cfg = env
    await f.start(U, None, "Маша", "guide")
    await press(f, bot); await press(f, bot, 1)
    # перезапуск — воронка снова работает с начала
    await f.start(U, None, "Маша", "guide")
    await press(f, bot); await press(f, bot, 1)
    assert "ЧТО наносить" in bot.last()[1]
    await f.handle_paid(U)
    await f.start(U, None, "Маша", "free")
    text, buttons = bot.last()[1], bot.last()[2]
    assert text.startswith("С возвращением")
    assert buttons == [("📖 Открыть гайд", "https://example.com/guide"),
                       ("💄 Разбор косметички (2000 ₽)", "f:guide:upsell"),
                       ("💌 Написать Оле", "https://t.me/olya")]


async def test_link_payment_mode(env):
    f, bot, db, cfg = env
    cfg.payment_mode = "link"
    cfg.payment_url = "https://pay.example/?client={user_id}"
    await f.start(U, None, "Маша", "guide")
    await f.on_callback(U, "f:guide:buy")
    assert bot.last()[2] == [("Оплатить 790 ₽", "https://pay.example/?client=111")]
    await f.on_callback(U, "f:guide:testpay")           # в боевом режиме имитация не работает
    assert not (await db.get_user(U))["paid_at"]


async def test_stats(env):
    f, bot, db, cfg = env
    for uid in (1, 2, 3):
        await f.start(uid, None, "x", "guide-reels1")
    await f.on_callback(1, "f:guide:answer:0")
    await f.handle_paid(1)
    report = await build_stats(db, cfg.price)
    assert "Запустили бота: 3" in report
    assert "Купили: 1 (33%)" in report
    assert "Выручка: 790 ₽" in report
    assert "reels1: 3 → 1" in report
