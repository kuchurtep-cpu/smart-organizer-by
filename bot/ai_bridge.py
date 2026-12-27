"""Мост к ИИ-бэкенду (backend/main.py, POST /parse).

Бот отправляет текст фразы в бэкенд и получает структурированный черновик.
Если бэкенд недоступен, не настроен или вернул ошибку — молча используем
локальный парсер (local_parser.parse_local). Бот не хранит данные о разборе.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx

from local_parser import parse_local


async def parse_phrase(text: str, now: datetime, backend_url: str = "", backend_token: str = "",
                       timeout: float = 20.0) -> dict[str, Any]:
    """Возвращает черновик записи. Всегда возвращает валидную структуру (type и т.д.)."""
    local = parse_local(text, now)
    if not backend_url:
        local["source"] = "local"
        return local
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
                return _merge(local, draft)
        # 401/422/429/502/503 — любой ответ не-200 означает переход на локальный разбор
    except (httpx.HTTPError, ValueError):
        pass
    local["source"] = "local"
    return local


def _merge(local: dict[str, Any], ai: dict[str, Any]) -> dict[str, Any]:
    """Берёт ИИ-разбор, но подстраховывает пустые поля локальным минимумом."""
    out = dict(local)
    # Важно перенести и метку источника: по ней бот пишет «ИИ: модель»,
    # помечает еду как «оценка ИИ» (ai_estimated) и показывает это в черновике.
    for key in ("source", "model"):
        if ai.get(key):
            out[key] = ai[key]
    for key in ("type", "title", "amount_byn", "store", "category", "weight_grams",
                "calories", "protein", "fat", "carbs", "reminder_time", "meal_type", "confidence"):
        if ai.get(key) not in (None, "", []):
            out[key] = ai[key]
    if isinstance(ai.get("items"), list) and ai["items"]:
        out["items"] = ai["items"]
    if isinstance(ai.get("vitamins"), dict):
        out["vitamins"] = ai["vitamins"]
    return out