"""Отчёт /stats для Оли."""
import time

from .db import DB
from .funnel import PRODUCT_NAMES, SCENARIO_NAMES

STEPS = [
    ("start", "Запустили"),
    ("lesson", "Запросили урок"),
    ("lesson_watched", "Открыли урок"),
    ("interest_guide", "Смотрели гайд"),
    ("interest_review", "Смотрели разбор"),
    ("checkout", "Перешли к оплате"),
    ("paid", "Оплатили"),
]
TAGS = ["START", "LESSON_REQUEST", "LESSON_WATCHED", "GUIDE_INTEREST", "GUIDE_PAID",
        "REVIEW_INTEREST", "REVIEW_PAID", "PAYMENT_PENDING", "QUESTION"]


def _pct(a: int, b: int) -> str:
    return f" ({a / b * 100:.0f}%)" if b else ""


async def build_stats(db: DB, days: int | None = None) -> str:
    since = db.clock() - days * 86400 if days else 0
    period = f"за {days} дн." if days else "за всё время"
    lines = [f"📊 <b>Статистика {period}</b>", ""]

    purchases = await db.purchase_stats(since)
    total = 0
    for product in ("guide", "review"):
        n, revenue = purchases.get(product, (0, 0))
        total += revenue
        lines.append(f"• {PRODUCT_NAMES[product]}: {n} шт., {revenue} ₽")
    lines += [f"<b>Выручка: {total} ₽</b>", ""]

    counts = await db.event_counts(since)
    scenarios = sorted({s for (s, e) in counts if e == "start"}, key=lambda s: str(s))
    if not scenarios:
        lines.append("Пока никто не запускал бота.")
        return "\n".join(lines)
    for sc in scenarios:
        starts = counts.get((sc, "start"), 0)
        lines.append(f"<b>Сценарий «{SCENARIO_NAMES.get(sc, sc)}»</b>")
        for event, label in STEPS:
            n = counts.get((sc, event), 0)
            if n or event in ("start", "paid"):
                lines.append(f"• {label}: {n}" + ("" if event == "start" else _pct(n, starts)))
        lines.append("")

    sources = await db.starts_by_source(since)
    if sources:
        lines.append("<b>Источники (запуски)</b>")
        lines += [f"• {r['source']}: {r['n']}" for r in sources]
        lines.append("")

    tags = await db.tag_counts()
    lines.append("<b>Теги</b>")
    lines += [f"• {t}: {tags.get(t, 0)}" for t in TAGS]
    return "\n".join(lines)
