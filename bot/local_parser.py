"""Локальный разбор фраз без ИИ — запасной вариант, если бэкенд недоступен.

Это упрощённый аналог docs/parser.js: определяет тип записи (расход/покупка/еда/дело),
вытаскивает сумму, время напоминания и магазин по ключевым словам. Сложные фразы
лучше разбирает ИИ-бэкенд (BACKEND_URL); здесь — разумный минимум, чтобы бот
оставался полезным офлайн.
"""
from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

# Корень проекта — чтобы импортировать общий модуль shared.products (единый справочник).
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from shared.products import (  # noqa: E402
    load_base_products,
    parse_food_phrase,
    sum_food_items,
)

STORES = ["Евроопт", "Копеечка", "Доброном", "Санта", "Гиппо", "Алми", "ProStore",
          "Green", "Белмаркет", "OSTROV", "Мила", "Рублёвский", "Соседи", "Хит!"]

EXPENSE_WORDS = re.compile(r"(купил|купила|купили|потратил|потратила|заплатил|заплатила|оплатил|оплатила)")
SHOPPING_WORDS = re.compile(r"(купить|надо (?:купить|взять)|в список|в покупки|добавь)")
FOOD_WORDS = re.compile(r"(съел|съела|съели|выпил|выпила|ел|ела|пила|завтракал|обедал|ужинал|перекусал)")
TASK_WORDS = re.compile(r"(напомни|не забыть|позвонить|встреча|записаться|проверить|нужно)")

CATEGORY_HINTS = [
    (("кафе", "кофе", "доставка", "ресторан", "бар", "пицц"), "Кафе и доставка"),
    (("продукт", "молоко", "магазин", "евроопт", "копеечка", "доброном", "санта", "гиппо", "алми",
      "простор", "green", "белмаркет", "остров", "мила", "рублёвск", "соседи", "хит!"), "Продукты"),
    (("такси", "автобус", "метро", "бензин", "заправк", "парковк"), "Транспорт"),
    (("аптек", "лекарств", "таблетк", "витамин"), "Здоровье и аптека"),
    ((" ЖКХ", "коммунал", "квартплат", "свет", "интернет", "мобильн", "связь"), "Жильё и ЖКХ"),
    (("одежд", "обувь", "ботинки", "куртк"), "Одежда и обувь"),
    (("развлеч", "кино", "театр", "концерт", "игр"), "Развлечения"),
    (("быт", "хозяйств", "моющ", "губк", "тетрад"), "Быт и товары"),
]

MEAL_BY_HOUR = [(11, "Завтрак"), (16, "Обед"), (22, "Ужин")]

_AMOUNT_RE = re.compile(r"(\d+(?:[.,]\d{1,2})?)\s*(?:руб|byn|р\.|б\.|коп|копейк)?", re.IGNORECASE)
_TIME_RE = re.compile(r"\bв\s+(\d{1,2})[:.](\d{2})\b")
# Без «в» время распознаём только через двоеточие: «12.50» — это сумма, а не 12:50
_HHMM_RE = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_HOUR_RE = re.compile(r"\bв\s+(\d{1,2})\b(?![.:]\d)")
_IN_N_MIN_RE = re.compile(r"через\s+(\d+)\s*(мин|минут)", re.IGNORECASE)
_IN_N_H_RE = re.compile(r"через\s+(\d+)\s*(ч|час|часа|часов)", re.IGNORECASE)


def _amount(text: str) -> float | None:
    """Первое правдоподобное число в тексте (сумма в BYN)."""
    m = _AMOUNT_RE.search(text)
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", "."))
    except ValueError:
        return None


def _store(text: str) -> str | None:
    low = text.lower()
    for s in STORES:
        if s.lower() in low:
            return s
    return None


def _category(text: str) -> str:
    low = " " + text.lower()
    for keys, cat in CATEGORY_HINTS:
        if any(k in low for k in keys):
            return cat
    return "Другое"


def _reminder_time(text: str, now: datetime) -> str | None:
    """Локальное ISO-время напоминания (до минуты, без смещения) или None."""
    m = _TIME_RE.search(text) or _HHMM_RE.search(text)
    if m is None:
        m = _HOUR_RE.search(text)  # «в 9» без минут
    if m:
        hh, mm = int(m.group(1)), int(m.group(2)) if m.lastindex and m.lastindex >= 2 else 0
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            dt = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if re.search(r"завтра", text, re.IGNORECASE):
                dt += timedelta(days=1)
            elif dt <= now and not re.search(r"сегодня|завтра", text, re.IGNORECASE):
                dt += timedelta(days=1)  # «в 9:00» без уточнения — ближайшее такое время
            return _naive_iso(dt)
    m = _IN_N_MIN_RE.search(text)
    if m:
        return _naive_iso(now + timedelta(minutes=int(m.group(1))))
    m = _IN_N_H_RE.search(text)
    if m:
        return _naive_iso(now + timedelta(hours=int(m.group(1))))
    if re.search(r"(завтра\s+утром|утром)", text, re.IGNORECASE):
        return _naive_iso((now + timedelta(days=1)).replace(hour=9, minute=0))
    return None


def _naive_iso(dt: datetime) -> str:
    """Локальная ISO-строка без смещения — единый формат хранения времени в проекте."""
    return dt.replace(second=0, microsecond=0, tzinfo=None).isoformat()


def _meal_type(text: str, now: datetime) -> str:
    low = text.lower()
    if "завтрак" in low:
        return "Завтрак"
    if "обед" in low:
        return "Обед"
    if "ужин" in low:
        return "Ужин"
    if "перекус" in low:
        return "Перекус"
    for limit, name in MEAL_BY_HOUR:
        if now.hour < limit:
            return name
    return "Ужин"


def parse_local(text: str, now: datetime | None = None,
                user_products: list[dict[str, Any]] | None = None,
                base_products: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Разбирает фразу в тот же формат, что и бэкенд /parse (type, title, amount_byn, ...).

    Еда разбирается по единому справочнику: сначала «Мои продукты» пользователя
    (source='my'), затем базовый справочник data/products_base.json. Без справочника
    (или для неизвестного блюда) возвращается черновик-заготовка, который оценит ИИ.
    """
    now = now or datetime.now()
    low = text.strip().lower()
    base: dict[str, Any] = {
        "type": "task", "title": text.strip()[:160], "amount_byn": None, "store": None,
        "category": None, "weight_grams": None, "calories": None, "protein": None,
        "fat": None, "carbs": None, "vitamins": {"C": 0, "D": 0, "B12": 0, "iron": 0},
        "reminder_time": None, "meal_type": None, "items": [], "confidence": 0.4,
    }

    if EXPENSE_WORDS.search(low):
        base["type"] = "expense"
        base["amount_byn"] = _amount(text)
        base["store"] = _store(text)
        base["category"] = _category(text)
        base["confidence"] = 0.6
        return base

    task_hit = bool(TASK_WORDS.search(low))
    shopping_hit = bool(SHOPPING_WORDS.search(low)) and not FOOD_WORDS.search(low)
    # «Напомни в 18:30 купить хлеб» — это дело с напоминанием, а не список покупок
    if task_hit and (not shopping_hit or "напомни" in low):
        base["type"] = "task"
        base["reminder_time"] = _reminder_time(text, now)
        base["confidence"] = 0.5
        return base

    if shopping_hit:
        base["type"] = "shopping"
        base["confidence"] = 0.5
        # Простое извлечение: «купить молоко, хлеб и яйца» -> список названий
        body = re.sub(r"^(добавь\s+)?(в\s+список|в\s+покупки)?\s*(купить|надо\s+купить|надо\s+взять)?[:\s]*", "", low)
        parts = [p.strip(" .,;") for p in re.split(r"[,;]|\bи\b", body) if p.strip(" .,;")]
        base["items"] = [{"name": p.title(), "qty": 1.0, "unit": "шт"} for p in parts[:20] if p]
        if not base["items"]:
            base["items"] = [{"name": text.strip().title(), "qty": 1.0, "unit": "шт"}]
        return base

    if FOOD_WORDS.search(low):
        base["type"] = "food"
        base["meal_type"] = _meal_type(text, now)
        base["confidence"] = 0.5
        catalog = list(user_products or []) + (list(base_products) if base_products is not None else load_base_products())
        try:
            items, unknown = parse_food_phrase(text, catalog)
        except Exception:  # справочник недоступен — остаётся заготовка для ИИ
            items, unknown = [], []
        if items:
            totals = sum_food_items(items)
            base["title"] = ", ".join(str(i.get("name", "")) for i in items)[:160]
            base["weight_grams"] = totals["weight_grams"]
            base["calories"] = totals["calories"]
            base["protein"] = totals["protein"]
            base["fat"] = totals["fat"]
            base["carbs"] = totals["carbs"]
            base["vitamins"] = totals["vitamins"]
            base["items"] = items
            base["confidence"] = 0.7 if not unknown else 0.6
            base["has_ai_estimate"] = False
        return base

    # Дело / напоминание
    base["type"] = "task"
    base["reminder_time"] = _reminder_time(text, now)
    base["confidence"] = 0.5
    return base