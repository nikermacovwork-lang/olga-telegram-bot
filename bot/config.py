"""Настройки бота. Всё берётся из переменных окружения (на хостинге — в разделе «Переменные»)."""
import os
from dataclasses import dataclass, field


def _ids(value: str) -> list[int]:
    return [int(x) for x in value.replace(";", ",").split(",") if x.strip()]


@dataclass
class Config:
    bot_token: str = ""
    admin_ids: list[int] = field(default_factory=list)
    db_path: str = "data/bot.db"
    texts_path: str = "texts.yaml"

    guide_price: int = 790
    review_price: int = 2000

    # Материалы
    lesson_video: str = ""       # видео урока: file_id (прислать видео боту от админа) или ссылка
    guide_file: str = ""         # PDF гайда: file_id (прислать PDF боту от админа)
    guide_url: str = ""          # или ссылка на гайд
    contact_url: str = ""        # контакт Оли, например https://t.me/olya
    guide_preview: list[str] = field(default_factory=list)  # фото обложки/разворотов для «Что внутри»

    # Оплата: "test" — кнопка-имитация; "link" — внешние страницы оплаты
    payment_mode: str = "test"
    guide_pay_url: str = ""      # {user_id} в ссылке заменится на ID покупательницы
    review_pay_url: str = ""

    # Задержки (в часах)
    lesson_followup_delay: float = 0.25   # после выдачи урока → «Надеюсь, урок оказался полезным»
    remind1_delay: float = 3
    remind2_delay: float = 24
    upsell_delay: float = 48

    # Тестовый режим: все задержки считаются в минутах вместо часов
    fast_mode: bool = False

    def hours(self, h: float) -> float:
        """Задержка в секундах с учётом быстрого режима."""
        return h * (60 if self.fast_mode else 3600)


def load_config() -> Config:
    e = os.environ.get
    return Config(
        bot_token=e("BOT_TOKEN", ""),
        admin_ids=_ids(e("ADMIN_IDS", "")),
        db_path=e("DB_PATH", "data/bot.db"),
        texts_path=e("TEXTS_PATH", "texts.yaml"),
        guide_price=int(e("GUIDE_PRICE", e("PRICE", "790"))),
        review_price=int(e("REVIEW_PRICE", e("UPSELL_PRICE", "2000"))),
        lesson_video=e("LESSON_VIDEO", e("FREE_VIDEO", "")),
        guide_file=e("GUIDE_FILE", ""),
        guide_url=e("GUIDE_URL", ""),
        contact_url=e("CONTACT_URL", ""),
        guide_preview=[x.strip() for x in e("GUIDE_PREVIEW", "").split(",") if x.strip()],
        payment_mode=e("PAYMENT_MODE", "test"),
        guide_pay_url=e("GUIDE_PAY_URL", e("PAYMENT_URL", "")),
        review_pay_url=e("REVIEW_PAY_URL", ""),
        lesson_followup_delay=float(e("LESSON_FOLLOWUP_HOURS", "0.25")),
        remind1_delay=float(e("REMIND1_HOURS", "3")),
        remind2_delay=float(e("REMIND2_HOURS", "24")),
        upsell_delay=float(e("UPSELL_DELAY_HOURS", "48")),
        fast_mode=e("FAST_MODE", "0") in ("1", "true", "yes"),
    )
