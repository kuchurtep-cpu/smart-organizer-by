"""Мост к ИИ-бэкенду (backend/main.py, POST /parse).

Бот отправляет текст фразы в бэкенд и получает структурированный черновик.
Если бэкенд недоступен, не настроен или вернул ошибку — молча используем
локальный парсер (local_parser.parse_local). Бот не хранит данные о разборе.

Иерархия источников для еды (одинаковая в вебе, бэкенде и боте):
  1. «Мои продукты» пользователя (source='my') — таблица user_products;
  2. базовый справочник data/products_base.json (source='base');
  3. оценка ИИ (source='ai') — только для блюд, которых нет в каталогах.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from local_parser import parse_local

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from shared.products import resolve_food_draft, user_products_to_catalog  # noqa: E402


async def parse_phrase(text: str, now: datetime, backend_url: str = "", backend_token: str = "",
                       timeout: float = 20.0,
                       user_products: list[dict[str, Any]] | None = None,
                       base_products: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Возвращает черновик записи. Всегда возвращает валидную структуру (type и т.д.).

    user_products — каталог «Моих продуктов» пользователя (source='my').
    """
    local = parse_local(text, now, user_products=user_products, base_products=base_products)
    if not backend_url:
        local["source"] = "local"
        return _finalize(local, user_products, base_products)
    headers = {"Content-Type": "application/json"}
    if backend_token:
        headers["Authorization"] = f"Bearer {backend_token}"
    payload = {"text": text, "now": now.replace(microsecond=0).isoformat()}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{backend_url}/parse", json=payload, headers=headers)
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict) and data.get("ok") and isinstance(data.get("data"), dict):
                draft = data["data"]
                draft["source"] = "ai"
                draft["model"] = data.get("model")
                return _finalize(_merge(local, draft), user_products, base_products)
        # 401/422/429/502/503 — любой ответ не-200 означает переход на локальный разбор
    except (httpx.HTTPError, ValueError):
        pass
    local["source"] = "local"
    return _finalize(local, user_products, base_products)


def _finalize(draft: dict[str, Any], user_products: list[dict[str, Any]] | None,
              base_products: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Применяет иерархию «Мои продукты -> База -> ИИ» к food-черновику.

    Локальную заготовку без распознанных продуктов и без оценки ИИ не трогаем:
    иначе неизвестное блюдо с нулевыми калориями получило бы метку «оценка ИИ».
    """
    if not isinstance(draft, dict) or draft.get("type") != "food":
        return draft
    if not draft.get("items") and draft.get("source") != "ai":
        return draft
    return resolve_food_draft(draft, my_products=user_products, base_products=base_products)


def _merge(local: dict[str, Any], ai: dict[str, Any]) -> dict[str, Any]:
    """Берёт ИИ-разбор, но подстраховывает пустые поля локальным минимумом."""
    out = dict(local)
    # Важно перенести и метку источника: по ней бот пишет «ИИ: модель»,
    # помечает еду как «оценка ИИ» (ai_estimated) и показывает это в черновике.
    for key in ("source", "model"):
        if ai.get(key):
            out[key] = ai[key]
    for key in ("type", "title", "amount_byn", "store", "category", "date", "weight_grams",
                "calories", "protein", "fat", "carbs", "reminder_time", "meal_type", "confidence"):
        if ai.get(key) not in (None, "", []):
            out[key] = ai[key]
    if isinstance(ai.get("items"), list) and ai["items"]:
        out["items"] = ai["items"]
    if isinstance(ai.get("vitamins"), dict):
        out["vitamins"] = ai["vitamins"]
    return out


__all__ = ["parse_phrase", "_merge", "_finalize", "user_products_to_catalog"]
