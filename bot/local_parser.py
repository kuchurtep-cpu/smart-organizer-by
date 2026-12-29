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

# Сумма: «2 руб 50 коп», «5 рублей», число после «за/на/потратил…», десятичное число.
# Числа с единицами количества/веса («2 кг», «2 л», «2,5%») суммой не считаются.
_RUB_KOP_RE = re.compile(
    r"(\d+)\s*(?:руб[а-я]*|р\.?|бр)\s*(\d{1,2})\s*(?:коп[а-я]*|к\.?)(?![а-я])", re.IGNORECASE
)
_CURRENCY_RE = re.compile(
    r"(\d+(?:[.,]\d{1,2})?)\s*(?:руб[а-я]*|р\.(?![а-яa-z])|byn|бел\.?\s*руб[а-я]*|₽)", re.IGNORECASE
)
_AFTER_RE = re.compile(
    r"(?:за|на|потратил[аи]?|заплатил[аи]?|оплатил[аи]?|истратил[аи]?|цена|стоит|стоило|вышло|обошлось|всего|итого|чек)"
    r"\s*:?\s*(\d+(?:[.,]\d{1,2})?)(?!\s*(?:%|кг|г|гр|л|литр|мл|шт))",
    re.IGNORECASE,
)
_DECIMAL_RE = re.compile(r"(\d+[.,]\d{1,2})(?!\s*(?:%|кг|г|гр|л|литр|мл|шт))", re.IGNORECASE)
_HAS_CURRENCY_RE = re.compile(r"(?:руб|byn|коп|₽|(?:^|\s)р\.)", re.IGNORECASE)
_REMINDER_TIME_RE = re.compile(r"(?<![\d:])в\s+(\d{1,2})(?:[:.](\d{2}))?\s*(утра|вечера|дня|ночи)?(?=[\s,.!?]|$)", re.IGNORECASE)
# Без «в» время распознаём только через двоеточие: «12.50» — это сумма, а не 12:50
_HHMM_RE = re.compile(r"(?<![\d:])(\d{1,2}):(\d{2})(?![\d])")
_IN_REL_RE = re.compile(
    r"через\s+(полчаса|пол\s*часа|неделю|(\d+(?:[.,]\d+)?|полтора|один|два|три)\s*"
    r"(минут[аыу]?|мин|час[аов]*|ч|день|дня|дней|недел[юиь]?))(?![а-яa-z])", re.IGNORECASE
)
_WEEKDAY_RE = re.compile(
    r"(?<![а-яa-z])(воскресень[ея]|понедельник|вторник|сред(?:а|у|ы|ой)|четверг|пятниц(?:а|у|ы)?|суббот(?:а|у|ы)?)(?![а-яa-z])"
)
_WEEKDAYS = [
    (("воскресень",), 6), (("понедельник",), 0), (("вторник",), 1), (("сред",), 2),
    (("четверг",), 3), (("пятниц",), 4), (("суббот",), 5),
]
_DAY_PARTS = {"утром": 9, "днем": 13, "вечером": 19, "ночью": 23}
_NUMWORDS = {"один": 1, "одна": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
             "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10}
_EXPENSE_NOUN = re.compile(
    r"(?<![а-яa-z])(такси|метро|автобус|маршрутк[а-я]*|бензин|заправк[а-я]*|парковк[а-я]*|"
    r"кафе|ресторан|доставк[а-я]*|аптек[а-я]*|лекарств[а-я]*|кино|театр|концерт)(?![а-яa-z])"
)
_DATE_WORDS = {"сегодня": 0, "вчера": -1, "позавчера": -2}


def _amount(text: str) -> float | None:
    """Сумма в BYN из фразы (единицы веса/количества суммой не считаются)."""
    s = text.replace("₽", " руб ")
    m = _RUB_KOP_RE.search(s)
    if m:
        try:
            return float(f"{m.group(1)}.{m.group(2)}")
        except ValueError:
            pass
    for rx in (_CURRENCY_RE, _AFTER_RE, _DECIMAL_RE):
        m = rx.search(s)
        if m:
            try:
                val = float(m.group(1).replace(",", "."))
            except ValueError:
                continue
            if val > 0:
                return val
    return None


def _extract_date(text: str, now: datetime) -> str | None:
    """Дата расхода YYYY-MM-DD из «вчера»/«позавчера»/«сегодня» либо None."""
    low = text.lower()
    for word, off in _DATE_WORDS.items():
        if re.search(rf"(?<![а-яa-z]){word}(?![а-яa-z])", low):
            return (now + timedelta(days=off)).strftime("%Y-%m-%d")
    return None


# Основы названий магазинов с падежными формами (как STORE_ALIASES в docs/core.js):
# «в Копеечке», «в Санте», «в Евроопте» должны узнаваться так же, как в веб-приложении.
STORE_ALIASES: list[tuple[str, tuple[str, ...]]] = [
    ("Евроопт", ("евроопт",)),
    ("Копеечка", ("копеечк", "копейк")),
    ("Доброном", ("доброном", "добро ном")),
    ("Санта", ("санта", "санте", "санту", "санты", "сантой")),
    ("Гиппо", ("гиппо", "hippo")),
    ("Алми", ("алми", "almi")),
    ("ProStore", ("prostore", "просторе", "простор", "pro store")),
    ("Green", ("green", "грин")),
    ("Белмаркет", ("белмаркет", "бел маркет")),
    ("OSTROV", ("ostrov", "остров")),
    ("Мила", ("мила",)),
    ("Рублёвский", ("рублевск", "рублёвск")),
    ("Соседи", ("сосед",)),
    ("Хит!", ("хит",)),
]


def _store(text: str) -> str | None:
    low = text.lower()
    for name, aliases in STORE_ALIASES:
        if any(a in low for a in aliases):
            return name
    return None


def _category(text: str) -> str:
    low = " " + text.lower()
    for keys, cat in CATEGORY_HINTS:
        if any(k in low for k in keys):
            return cat
    return "Другое"


def _reminder_time(text: str, now: datetime) -> str | None:
    """Локальное ISO-время напоминания (до минуты, без смещения) или None.

    Понимает: «в 18:30», «в 9 вечера», «завтра в 9», «в пятницу в 10:00»,
    «через 30 минут / 2 часа / полчаса / неделю», «завтра утром», «утром».
    """
    low = " " + re.sub(r"\s+", " ", text.lower().replace("ё", "е")).strip() + " "
    # 1. Относительное время: «через …»
    m = _IN_REL_RE.search(low)
    if m:
        if m.group(2) is None:  # «через полчаса» / «через неделю»
            delta = timedelta(minutes=30) if "пол" in m.group(1) else timedelta(days=7)
            return _naive_iso(now + delta)
        raw, unit = m.group(2).lower(), m.group(3).lower()
        n: float | None = 1.5 if raw == "полтора" else _NUMWORDS.get(raw)
        if n is None:
            try:
                n = float(raw.replace(",", "."))
            except ValueError:
                n = None
        if n is not None:
            if unit.startswith("мин"):
                delta = timedelta(minutes=n)
            elif unit.startswith(("час", "ч")):
                delta = timedelta(hours=n)
            elif unit.startswith("недел"):
                delta = timedelta(days=7 * n)
            else:
                delta = timedelta(days=n)
            return _naive_iso(now + delta)

    # 2. День: сегодня/завтра/послезавтра или день недели
    day_off: int | None = None
    if re.search(r"(?<![а-яa-z])послезавтра(?![а-яa-z])", low):
        day_off = 2
    elif re.search(r"(?<![а-яa-z])завтра(?![а-яa-z])", low):
        day_off = 1
    elif re.search(r"(?<![а-яa-z])сегодня(?![а-яa-z])", low):
        day_off = 0
    target_wd: int | None = None
    wd = _WEEKDAY_RE.search(low)
    if wd:
        word = wd.group(1)
        for stems, py_wd in _WEEKDAYS:
            if any(word.startswith(s) for s in stems):
                target_wd = py_wd
                break
    explicit_day = day_off is not None or target_wd is not None
    base_day = now
    if target_wd is not None:
        shift = (target_wd - now.weekday()) % 7
        if shift == 0:
            shift = 7  # «в пятницу» в пятницу — следующая неделя
        base_day = now + timedelta(days=shift)
    elif day_off:
        base_day = now + timedelta(days=day_off)

    # 3. Явное время «в 18:30» / «в 9 вечера» / «18:30»
    tm = _REMINDER_TIME_RE.search(low) or _HHMM_RE.search(low)
    if tm:
        hh = int(tm.group(1))
        mm = int(tm.group(2)) if tm.lastindex and tm.lastindex >= 2 and tm.group(2) else 0
        part = (tm.group(3) or "") if tm.lastindex and tm.lastindex >= 3 else ""
        if part == "вечера" and hh < 12:
            hh += 12
        if part == "дня" and hh < 12:
            hh += 12
        if part == "ночи" and hh == 12:
            hh = 0
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            dt = base_day.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if not explicit_day and dt <= now:
                dt += timedelta(days=1)  # без уточнения — ближайшее такое время
            return _naive_iso(dt)

    # 4. «утром/днем/вечером/ночью» → 9/13/19/23
    dp = re.search(r"(?<![а-яa-z])(утром|днем|вечером|ночью)(?![а-яa-z])", low)
    if dp:
        dt = base_day.replace(hour=_DAY_PARTS[dp.group(1)], minute=0, second=0, microsecond=0)
        if not explicit_day and dt <= now:
            dt += timedelta(days=1)
        return _naive_iso(dt)

    # 5. Только день без времени — 9:00 (для «сегодня», если 9:00 прошло, — через час)
    if explicit_day:
        dt = base_day.replace(hour=9, minute=0, second=0, microsecond=0)
        if day_off == 0 and target_wd is None and dt <= now:
            dt = now + timedelta(hours=1)
        return _naive_iso(dt)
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

    amount = _amount(text)
    shop_intent = re.search(r"(^|\s)(купить|куплю|купим)(\s|$)", low) or "в покупки" in low or "в список" in low
    expense_hit = bool(EXPENSE_WORDS.search(low)) or (
        amount is not None and bool(_EXPENSE_NOUN.search(low))
        and (bool(_HAS_CURRENCY_RE.search(text)) or " за " in low)
    )
    # «Купить молоко за 5 рублей» — это список покупок, а не расход
    if expense_hit and not (shop_intent and not EXPENSE_WORDS.search(low) and "потрат" not in low):
        base["type"] = "expense"
        base["amount_byn"] = amount
        base["store"] = _store(text)
        base["category"] = _category(text)
        base["date"] = _extract_date(text, now)
        base["confidence"] = 0.6
        return base

    task_hit = bool(TASK_WORDS.search(low))
    shopping_hit = bool(SHOPPING_WORDS.search(low)) and not FOOD_WORDS.search(low)
    # «Напомни в 18:30 купить хлеб» — это дело с напоминанием, а не список покупок
    if task_hit and (not shopping_hit or "напомни" in low):
        base["type"] = "task"
        base["reminder_time"] = _reminder_time(text, now)
        if base["reminder_time"] is None and "напомн" in low:
            base["_reminderDefault"] = True  # «напомни…» без времени: предупредим в превью
        base["confidence"] = 0.5
        return base

    if shopping_hit:
        base["type"] = "shopping"
        base["confidence"] = 0.5
        # Простое извлечение: «купить молоко, хлеб и яйца» -> список названий
        body = re.sub(r"^(добавь\s+)?(в\s+список|в\s+покупки)?\s*(купить|надо\s+купить|надо\s+взять)?[:\s]*", "", low)
        # Запятая внутри числа («молоко 2,5%») — не разделитель списка
        parts = [p.strip(" .,;") for p in re.split(r"[,;](?!\d)|\bи\b", body) if p.strip(" .,;")]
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
    if base["reminder_time"] is None and "напомн" in low:
        base["_reminderDefault"] = True  # «напомни…» без времени: предупредим в превью
    base["confidence"] = 0.5
    return base