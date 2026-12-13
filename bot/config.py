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

    price: int = 790
    upsell_price: int = 2000

    # Воронка, если человек пришёл без метки (просто нажал «Старт»): "guide" или "free"
    default_funnel: str = "guide"

    # Ссылки на материалы
    guide_url: str = ""          # ссылка на сам гайд (выдаётся после оплаты)
    free_video: str = ""         # file_id видео в Telegram или ссылка на видео
    contact_url: str = ""        # куда писать Оле (например https://t.me/olya_username)
    guide_preview: list[str] = field(default_factory=list)  # фото обложки/разворотов: file_id или ссылки

    # Оплата: "test" — кнопка-имитация; "link" — внешняя страница оплаты
    payment_mode: str = "test"
    payment_url: str = ""        # в ссылку можно вставить {user_id}, чтобы платёжка вернула его нам

    # Задержки (в часах)
    free_engage_delay: float = 2.5
    free_offer_delay: float = 24
    remind_delay: float = 24
    final_delay: float = 48
    upsell_delay: float = 48

    # Тестовый режим: все задержки считаются в минутах вместо часов
    fast_mode: bool = False

    def hours(self, h: float) -> float:
        """Перевести задержку в секунды с учётом быстрого режима."""
        return h * (60 if self.fast_mode else 3600)


def load_config() -> Config:
    e = os.environ.get
    return Config(
        bot_token=e("BOT_TOKEN", ""),
        admin_ids=_ids(e("ADMIN_IDS", "")),
        db_path=e("DB_PATH", "data/bot.db"),
        texts_path=e("TEXTS_PATH", "texts.yaml"),
        price=int(e("PRICE", "790")),
        upsell_price=int(e("UPSELL_PRICE", "2000")),
        default_funnel=e("DEFAULT_FUNNEL", "guide"),
        guide_url=e("GUIDE_URL", ""),
        free_video=e("FREE_VIDEO", ""),
        contact_url=e("CONTACT_URL", ""),
        guide_preview=[x.strip() for x in e("GUIDE_PREVIEW", "").split(",") if x.strip()],
        payment_mode=e("PAYMENT_MODE", "test"),
        payment_url=e("PAYMENT_URL", ""),
        free_engage_delay=float(e("FREE_ENGAGE_DELAY_HOURS", "2.5")),
        free_offer_delay=float(e("FREE_OFFER_DELAY_HOURS", "24")),
        remind_delay=float(e("REMIND_DELAY_HOURS", "24")),
        final_delay=float(e("FINAL_DELAY_HOURS", "48")),
        upsell_delay=float(e("UPSELL_DELAY_HOURS", "48")),
        fast_mode=e("FAST_MODE", "0") in ("1", "true", "yes"),
    )
