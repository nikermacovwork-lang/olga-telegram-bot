"""Отчёт /stats для Оли."""
import time

from .db import DB
from .funnel import FUNNEL_NAMES

STEPS = {
    "guide": [("start", "Запустили бота"), ("survey", "Ответили на опрос"), ("offer", "Увидели презентацию"),
              ("close", "Увидели цену"), ("checkout", "Нажали «Купить»"), ("paid", "Купили")],
    "free": [("start", "Запустили бота"), ("lead", "Забрали видео"), ("survey", "Ответили на опрос"),
             ("offer", "Увидели презентацию"), ("close", "Увидели цену"), ("checkout", "Нажали «Купить»"),
             ("paid", "Купили")],
}


def _pct(a: int, b: int) -> str:
    return f"{a / b * 100:.0f}%" if b else "—"


async def build_stats(db: DB, price: int, days: int | None = None) -> str:
    since = time.time() - days * 86400 if days else 0
    counts = await db.funnel_counts(since)
    period = f"за {days} дн." if days else "за всё время"
    lines = [f"📊 Статистика {period}", ""]
    total_paid = 0
    for funnel, steps in STEPS.items():
        starts = counts.get((funnel, "start"), 0)
        if not starts:
            continue
        lines.append(f"<b>Воронка «{FUNNEL_NAMES[funnel]}»</b>")
        for event, label in steps:
            n = counts.get((funnel, event), 0)
            lines.append(f"• {label}: {n}" + (f" ({_pct(n, starts)})" if event != "start" else ""))
        paid = counts.get((funnel, "paid"), 0)
        total_paid += paid
        lines.append(f"Выручка: {paid * price} ₽")
        lines.append("")
    if total_paid == 0 and not any(k[1] == "start" for k in counts):
        lines.append("Пока никто не запускал бота.")
        return "\n".join(lines)

    upsell = sum(v for (f, e), v in counts.items() if e == "upsell_click")
    lines.append(f"Всего покупок: {total_paid}, выручка {total_paid * price} ₽")
    lines.append(f"Интерес к разбору косметички: {upsell}")

    sources = await db.source_counts(since)
    if sources:
        lines += ["", "<b>Источники</b> (запуски → покупки)"]
        lines += [f"• {r['source']}: {r['starts']} → {r['paid']}" for r in sources]

    survey = await db.survey_counts(since)
    if survey:
        lines += ["", "<b>Ответы на опрос</b>"]
        lines += [f"• {r['value']} — {r['n']}" for r in survey]
    return "\n".join(lines)
