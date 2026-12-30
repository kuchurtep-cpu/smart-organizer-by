"""Единый справочник продуктов и правила сопоставления (Python-сторона).

Тот же data/products_base.json читают веб-приложение (через docs/products.js,
который собирается scripts/build-products.mjs), бэкенд и Telegram-бот.

Порядок поиска (строгая иерархия):
  1. «Мои продукты» пользователя (source='my'): localStorage в вебе, таблица
     user_products в SQLite бота.
  2. Базовый справочник data/products_base.json (source='base').
  3. Оценка ИИ (source='ai') — только если продукта нет ни в одном каталоге.

Сырые/сухие продукты (state='raw') сопоставляются только при явном указании
«сухой», «сырой», «крупа» и т.п. По умолчанию берётся готовый вариант.
"""
from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BASE_PATH = ROOT / "data" / "products_base.json"

SUM_KEYS = [
    "kcal", "p", "f", "c", "fib",
    "C", "D", "B12", "Fe", "Ca", "Mg", "K", "Zn", "Fol", "A", "E", "B1", "B2", "B6", "PP",
]
MICRO_KEYS = SUM_KEYS[4:]

# Те же окончания и порядок, что в docs/parser.js — чтобы веб и бот сопоставляли слова одинаково.
ENDINGS = [
    "иями", "ями", "ами", "ого", "его", "ому", "ему", "ыми", "ими", "ых", "их", "ым", "им",
    "ою", "ею", "ую", "юю", "ая", "яя", "ое", "ее", "ые", "ие", "ой", "ей", "ий", "ый",
    "ов", "ев", "ам", "ям", "ах", "ях", "ом", "ем", "а", "я", "о", "е", "у", "ю", "ы", "и", "ь",
]

# Явные маркеры сухого/сырого продукта (проверяются по словам, поэтому «(сырая)» в скобках
# тоже подходит). «Сыр»/«сыром»/«сыра» сюда не попадают — только «сырой/сырая/...».
RAW_MARKERS_RE = re.compile(
    r"^(?:сух[а-я]*|сыр(?:ой|ая|ое|ые|ым|ую|ого|ых|ыми|ою)|круп(?:а|ы|у|е|ой|ою)|суш[её]н[а-я]*)$"
)

NUMWORDS = {
    "один": 1, "одна": 1, "одно": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "полтора": 1.5,
}
MEASURE_WORDS = {
    "г", "гр", "мл", "л", "кг", "шт", "ст", "ч", "ложка", "ложки", "стакан", "стакана",
    "чашка", "кружка", "тарелка", "порция",
}


def norm(s: Any) -> str:
    """Нижний регистр, ё -> е, кавычки/неразрывные пробелы -> пробел, схлопывание пробелов."""
    s = str(s or "").lower().replace("ё", "е")
    s = re.sub(r"[«»\"„“”]", " ", s)
    s = s.replace("\u00a0", " ")
    return re.sub(r"\s+", " ", s).strip()


def tokens(s: Any) -> list[str]:
    return [t for t in re.split(r"[^a-zа-я0-9%,.]+", norm(s)) if t]


def stem(w: str) -> str:
    if not w or re.match(r"^\d", w) or len(w) < 3:
        return w or ""
    for e in ENDINGS:
        if len(w) - len(e) >= 2 and w.endswith(e):
            return w[: -len(e)]
    return w


def capitalize(s: Any) -> str:
    s = str(s or "").strip()
    return s[0].upper() + s[1:] if s else s


def js_round(x: Any, digits: int = 0) -> float | int:
    """Округление как Math.round в JS (половина — в сторону +∞), чтобы веб и Python совпадали."""
    try:
        x = float(x or 0)
    except (TypeError, ValueError):
        x = 0.0
    if x != x or x in (float("inf"), float("-inf")):
        x = 0.0
    m = 10 ** digits
    if x >= 0:
        r = math.floor(x * m + 0.5) / m
    else:
        r = -math.floor(-x * m + 0.5) / m
    return int(r) if digits == 0 else r


def _num(v: Any, default: float = 0.0) -> float:
    if v is None or isinstance(v, bool):
        return default
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(f) or math.isinf(f):
        return default
    return max(0.0, f)


@lru_cache(maxsize=1)
def _load_base() -> tuple[dict[str, Any], ...]:
    with open(BASE_PATH, encoding="utf-8") as fh:
        data = json.load(fh)
    products: list[dict[str, Any]] = []
    for raw in data.get("products", []):
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        per100_raw = raw.get("per100") if isinstance(raw.get("per100"), dict) else {}
        per100 = {k: _num(per100_raw.get(k)) for k in SUM_KEYS}
        aliases: list[str] = []
        for a in raw.get("aliases") or []:
            na = norm(a)
            if na and na not in aliases:
                aliases.append(na)
        nm = norm(name)
        if nm and nm not in aliases:
            aliases.insert(0, nm)
        products.append({
            "id": str(raw.get("id") or f"p{len(products) + 1}"),
            "name": name,
            "cat": str(raw.get("cat") or ""),
            "state": str(raw.get("state") or "any"),
            "per100": per100,
            "piece": _num(raw.get("piece")),
            "aliases": aliases,
            "source": "base",
        })
    return tuple(products)


def load_base_products() -> list[dict[str, Any]]:
    """Базовый справочник (только чтение; не мутируйте элементы)."""
    return list(_load_base())


def _aliases_of(p: dict[str, Any]) -> list[str]:
    aliases = [norm(a) for a in (p.get("aliases") or []) if norm(a)]
    nm = norm(p.get("name", ""))
    if nm and nm not in aliases:
        aliases.insert(0, nm)
    return aliases


def _build_index(products: list[dict[str, Any]]) -> list[tuple[dict[str, Any], list[str], int, bool]]:
    idx: list[tuple[dict[str, Any], list[str], int, bool]] = []
    for p in products:
        is_my = p.get("source") == "my"
        for a in _aliases_of(p):
            st = [stem(w) for w in tokens(a)]
            if st:
                idx.append((p, st, len(a), is_my))
    return idx


def match_product_info(text: str, products: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Лучшее совпадение алиаса продукта в тексте с учётом приоритета и сырого/готового.

    Слова сравниваются по основам в любом порядке (для составных названий вроде
    «макароны сухие» / «сухих макарон»), но точное вхождение подряд получает бонус.
    Приоритет «Моим продуктам» строгий: любое совпадение из ЛС важнее базового.
    """
    t = [stem(w) for w in tokens(text)]
    if not t:
        return None
    raw_marker = any(RAW_MARKERS_RE.match(w) for w in tokens(text))
    t_set = set(t)
    best: dict[str, Any] | None = None
    best_score = -1
    best_len = 0
    for p, st, alen, is_my in _build_index(products):
        if p.get("state") == "raw" and not raw_marker:
            continue
        if len(st) > len(t):
            continue
        score = -1
        matched_len = 0
        for j in range(0, len(t) - len(st) + 1):
            if t[j:j + len(st)] == st:
                score = (1_000_000_000 if is_my else 0) + len(st) * 100 + alen + 50
                matched_len = len(st)
                break
        if score < 0 and len(st) >= 2 and all(w in t_set for w in st):
            score = (1_000_000_000 if is_my else 0) + len(st) * 100 + alen
            matched_len = len(st)
        if score > best_score:
            best_score = score
            best = p
            best_len = matched_len
    if best is None:
        return None
    return {"product": best, "alias_tokens": best_len, "score": best_score}


def match_product(text: str, products: list[dict[str, Any]]) -> dict[str, Any] | None:
    info = match_product_info(text, products)
    return info["product"] if info else None


def _words_to_digits(s: str) -> str:
    keys = "|".join(NUMWORDS.keys())
    pattern = re.compile(r"(^|\s)(" + keys + r")(?=\s|$)")

    def repl(m: re.Match[str]) -> str:
        return m.group(1) + str(NUMWORDS[m.group(2)]).replace(".", ",")

    return pattern.sub(repl, s)


def extract_quantity(seg: str, product: dict[str, Any] | None = None) -> dict[str, Any]:
    """Вес/объём из фрагмента фразы. Возвращает {'grams': int, 'cleaned': str}."""
    s = _words_to_digits(norm(seg))
    cleaned = s
    grams: float | None = None

    def cut(m: re.Match[str]) -> None:
        nonlocal cleaned
        cleaned = cleaned[: m.start()] + " " + cleaned[m.end():]

    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:кг|килограмм(?:ов|а)?)(?![а-яa-z])", s)
    if m:
        grams = float(m.group(1).replace(",", ".")) * 1000
        cut(m)
    if grams is None:
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:г|гр|грамм(?:ов|а)?)(?![а-яa-z])", s)
        if m:
            grams = float(m.group(1).replace(",", "."))
            cut(m)
    if grams is None:
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*(мл|ml|л|литр(?:ов|а)?)(?![а-яa-z])", s)
        if m:
            g = float(m.group(1).replace(",", "."))
            grams = g * 1000 if m.group(2).startswith("л") or m.group(2).startswith("литр") else g
            cut(m)
    if grams is None:
        m = re.search(
            r"(?:(\d+(?:[.,]\d+)?)\s*)?(ст\.?\s*л\.?|столов(?:ая|ых|ой|ую)\s+ложк[а-я]*|"
            r"ч\.?\s*л\.?|чайн(?:ая|ых|ой|ую)\s+ложк[а-я]*|стакан(?:ов|а)?|тарелк[а-я]*|"
            r"порци[а-я]*|ломт[а-я]*|кусоч[а-я]*|кусок)",
            s,
        )
        if m:
            cnt = float(m.group(1).replace(",", ".")) if m.group(1) else 1.0
            u = m.group(2)
            piece = _num((product or {}).get("piece"), 0)
            if u.startswith("ст.") or u.startswith("столов"):
                per = 15.0
            elif u.startswith("ч.") or u.startswith("чайн"):
                per = 5.0
            elif u.startswith("стакан"):
                per = 200.0
            elif u.startswith("тарелк") or u.startswith("порци"):
                per = 250.0
            else:
                per = piece or 30.0
            grams = cnt * per
            cut(m)
    if grams is None:
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*(шт[а-я]*|штук[а-я]*)?", s)
        if m:
            n = float(m.group(1).replace(",", "."))
            piece = _num((product or {}).get("piece"), 0)
            is_pieces = bool(m.group(2)) or (piece > 0 and n <= 20)
            grams = n * (piece or 100.0) if is_pieces else n
            cut(m)
    if grams is None or not (grams > 0):
        grams = _num((product or {}).get("piece"), 0) or 100.0
    return {"grams": int(js_round(grams)), "cleaned": re.sub(r"\s+", " ", cleaned).strip()}


def make_food_item(p: dict[str, Any], grams: Any) -> dict[str, Any]:
    g = int(js_round(_num(grams, 0)))
    per100 = p.get("per100") or {}
    item: dict[str, Any] = {
        "productId": p.get("id"),
        "name": p.get("name"),
        "grams": g,
        "source": "my" if p.get("source") == "my" else "base",
    }
    for k in SUM_KEYS:
        item[k] = js_round(_num(per100.get(k)) * g / 100.0, 0 if k == "kcal" else 2)
    return item


def item_per100(item: dict[str, Any]) -> dict[str, float | int]:
    """Пересчёт КБЖУ порции в значения на 100 г (для «Моих продуктов»)."""
    g = _num(item.get("grams"), 0)
    if g <= 0:
        g = 100.0
    per100: dict[str, float | int] = {}
    for k in SUM_KEYS:
        per100[k] = js_round(_num(item.get(k)) * 100.0 / g, 0 if k == "kcal" else 2)
    return per100


def parse_food_phrase(text: str, products: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Локальный разбор фразы о еде по каталогу. Возвращает (items, unknown)."""
    food_trig_strip = re.compile(
        r"^\s*(?:на\s+)?(?:съел[аи]?|съели|поел[аи]?|перекусил[аи]?|выпил[аи]?|ел|ела|ем|пью|"
        r"завтрак[ае]?|обед[ае]?|ужин[ае]?|перекус[ае]?|утром|днем|вечером)(?![а-яa-z])[\s:,.-]*",
        re.IGNORECASE,
    )
    rest = norm(text)
    guard = 0
    while food_trig_strip.match(rest) and guard < 5:
        rest = food_trig_strip.sub("", rest, count=1)
        guard += 1
    rest = re.sub(r"\s+", " ", rest).strip()
    if not rest:
        return [], []

    items: list[dict[str, Any]] = []
    unknown: list[str] = []

    def content_token_count(seg: str) -> int:
        return len([w for w in tokens(seg) if not re.match(r"^\d", w) and w not in MEASURE_WORDS])

    def parse_segment(seg: str) -> None:
        seg = re.sub(r"^\s*(?:и|а|ещё|еще|плюс)\s+", "", seg.strip(), flags=re.IGNORECASE)
        seg = re.sub(r"[.!?]+$", "", seg).strip()
        if not seg:
            return
        p = match_product(seg, products)
        if not p:
            words = [w for w in seg.split() if len(w) > 2 and not re.match(r"^\d", w)]
            if words:
                unknown.append(capitalize(" ".join(words)))
            return
        q = extract_quantity(seg, p)
        items.append(make_food_item(p, q["grams"]))

    parts = [x.strip() for x in re.split(r"\s*[,;+]\s*|\s+и\s+", rest) if x.strip()]
    for part in parts:
        info = match_product_info(part, products)
        whole = bool(info and info["alias_tokens"] >= content_token_count(part))
        if not whole and re.search(r"\s+со?\s+", part, re.IGNORECASE):
            # «со сметаной», «с салата» — союз «с/со» не часть названия продукта
            for sub in re.split(r"\s+со?\s+", part, flags=re.IGNORECASE):
                parse_segment(sub)
        else:
            parse_segment(part)
    return items, unknown


def sum_food_items(items: list[dict[str, Any]]) -> dict[str, Any]:
    totals = {k: 0.0 for k in SUM_KEYS}
    weight = 0.0
    for it in items:
        weight += _num(it.get("grams"))
        for k in SUM_KEYS:
            totals[k] += _num(it.get(k))
    return {
        "weight_grams": int(js_round(weight)),
        "calories": int(js_round(totals["kcal"])),
        "protein": js_round(totals["p"], 1),
        "fat": js_round(totals["f"], 1),
        "carbs": js_round(totals["c"], 1),
        "vitamins": {
            "C": js_round(totals["C"], 1),
            "D": js_round(totals["D"], 2),
            "B12": js_round(totals["B12"], 2),
            "iron": js_round(totals["Fe"], 1),
        },
    }


def resolve_food_items(
    items: list[dict[str, Any]] | None,
    my_products: list[dict[str, Any]] | None = None,
    base_products: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Иерархия для позиций еды: Мои продукты -> Базовый справочник -> оценка ИИ.

    Для совпавших с каталогом позиций КБЖУ пересчитываются по справочнику (единые цифры
    в вебе и боте). Для отсутствующих остаются округлённые значения ИИ с source='ai'.
    """
    if base_products is None:
        base_products = load_base_products()
    catalog = list(my_products or []) + list(base_products)
    out: list[dict[str, Any]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or it.get("title") or "").strip()[:120]
        if not name:
            continue
        grams = _num(it.get("grams", it.get("weight_grams")), 100.0)
        if grams <= 0:
            grams = 100.0
        p = match_product(name, catalog)
        if p is not None:
            out.append(make_food_item(p, grams))
            continue
        vit = it.get("vitamins") if isinstance(it.get("vitamins"), dict) else {}
        out.append({
            "productId": None,
            "name": name,
            "grams": int(js_round(grams)),
            "source": "ai",
            "kcal": int(js_round(_num(it.get("kcal", it.get("calories"))), 0)),
            "p": js_round(_num(it.get("p", it.get("protein"))), 1),
            "f": js_round(_num(it.get("f", it.get("fat"))), 1),
            "c": js_round(_num(it.get("c", it.get("carbs"))), 1),
            "fib": js_round(_num(it.get("fib", it.get("fiber"))), 1),
            "C": js_round(_num(it.get("C", vit.get("C"))), 2),
            "D": js_round(_num(it.get("D", vit.get("D"))), 2),
            "B12": js_round(_num(it.get("B12", vit.get("B12"))), 2),
            "Fe": js_round(_num(it.get("Fe", it.get("iron", vit.get("iron", vit.get("Fe"))))), 2),
        })
    return out


def resolve_food_draft(
    draft: dict[str, Any],
    my_products: list[dict[str, Any]] | None = None,
    base_products: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Применяет иерархию «Мои продукты -> Базовый справочник -> оценка ИИ» к food-черновику.

    Позиции, найденные в каталоге, получают КБЖУ справочника, остальные — округлённую
    оценку ИИ (source='ai'). Итоги черновика пересчитываются из items, чтобы веб, бот
    и бэкенд показывали одинаковые цифры. Черновики других типов возвращаются как есть.
    """
    if not isinstance(draft, dict) or draft.get("type") != "food":
        return draft
    raw_items = draft.get("items") if isinstance(draft.get("items"), list) else []
    if not raw_items:
        # ИИ вернул только итог без позиций — сворачиваем в одну позицию, чтобы её тоже
        # можно было проверить по каталогу (и сохранить в «Мои продукты» в боте).
        totals = _num(draft.get("calories") or draft.get("kcal"))
        grams = _num(draft.get("weight_grams"), 100.0) or 100.0
        if totals > 0 or draft.get("title"):
            vit = draft.get("vitamins") if isinstance(draft.get("vitamins"), dict) else {}
            raw_items = [{
                "name": draft.get("title") or "Приём пищи",
                "grams": grams,
                "kcal": totals,
                "p": _num(draft.get("protein")),
                "f": _num(draft.get("fat")),
                "c": _num(draft.get("carbs")),
                "C": _num(vit.get("C")),
                "D": _num(vit.get("D")),
                "B12": _num(vit.get("B12")),
                "Fe": _num(vit.get("iron", vit.get("Fe"))),
            }]
    if not raw_items:
        return draft
    items = resolve_food_items(raw_items, my_products=my_products, base_products=base_products)
    if not items:
        return draft
    totals = sum_food_items(items)
    out = dict(draft)
    out["items"] = items
    out["weight_grams"] = totals["weight_grams"]
    out["calories"] = totals["calories"]
    out["protein"] = totals["protein"]
    out["fat"] = totals["fat"]
    out["carbs"] = totals["carbs"]
    out["vitamins"] = totals["vitamins"]
    out["has_ai_estimate"] = any(it.get("source") == "ai" for it in items)
    return out


def row_get(row: Any, key: str, default: Any = None) -> Any:
    try:
        keys = row.keys()
    except AttributeError:
        return default
    return row[key] if key in keys else default


def user_product_from_row(row: Any) -> dict[str, Any]:
    """Строка таблицы user_products -> продукт каталога с source='my'."""
    per100 = {k: 0.0 for k in SUM_KEYS}
    per100.update({
        "kcal": _num(row_get(row, "kcal")),
        "p": _num(row_get(row, "protein")),
        "f": _num(row_get(row, "fat")),
        "c": _num(row_get(row, "carbs")),
        "fib": _num(row_get(row, "fiber")),
        "C": _num(row_get(row, "vit_c")),
        "D": _num(row_get(row, "vit_d")),
        "B12": _num(row_get(row, "vit_b12")),
        "Fe": _num(row_get(row, "iron")),
    })
    name = str(row_get(row, "name", "") or "").strip()
    rid = row_get(row, "id")
    aliases: list[str] = []
    raw_aliases = row_get(row, "aliases", "") or ""
    if isinstance(raw_aliases, str):
        for part in raw_aliases.split("|"):
            na = norm(part)
            if na and na not in aliases:
                aliases.append(na)
    elif isinstance(raw_aliases, (list, tuple)):
        for part in raw_aliases:
            na = norm(part)
            if na and na not in aliases:
                aliases.append(na)
    nm = norm(name)
    if nm and nm not in aliases:
        aliases.insert(0, nm)
    return {
        "id": f"u{rid}" if rid is not None else f"u:{nm}",
        "name": name,
        "cat": "Мои продукты",
        "state": "any",
        "per100": per100,
        "piece": 0.0,
        "aliases": aliases,
        "source": "my",
    }


def user_products_to_catalog(rows: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows or []:
        name = str(row_get(row, "name", "") or "").strip()
        if name:
            out.append(user_product_from_row(row))
    return out
