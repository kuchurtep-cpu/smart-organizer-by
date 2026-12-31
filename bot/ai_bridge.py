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

import mimetypes
import os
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


def _backend_params(backend_url: str | None, backend_token: str | None,
                    timeout: float | None) -> tuple[str, str, float]:
    """Параметры бэкенда: явные аргументы, иначе из окружения (bot/.env)."""
    url = (backend_url if backend_url is not None else os.getenv("BACKEND_URL", "")).strip().rstrip("/")
    token = (backend_token if backend_token is not None else os.getenv("BACKEND_TOKEN", "")).strip()
    if timeout is None:
        try:
            timeout = float(os.getenv("PARSE_TIMEOUT_SECONDS", "60"))
        except ValueError:
            timeout = 60.0
        if not (timeout > 0):
            timeout = 60.0
    return url, token, float(timeout)


def _auth_headers(backend_token: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    if backend_token:
        headers["Authorization"] = f"Bearer {backend_token}"
    return headers


async def transcribe_voice(audio_bytes: bytes, filename: str = "voice.ogg", *,
                           backend_url: str | None = None, backend_token: str | None = None,
                           timeout: float | None = None) -> str | None:
    """Отправляет голосовое на POST /transcribe. Возвращает текст или None при любой ошибке."""
    url, token, tmo = _backend_params(backend_url, backend_token, timeout)
    if not url or not audio_bytes:
        return None
    ctype = mimetypes.guess_type(filename or "voice.ogg")[0] or "audio/ogg"
    files = {"file": (filename or "voice.ogg", audio_bytes, ctype)}
    try:
        async with httpx.AsyncClient(timeout=tmo) as client:
            resp = await client.post(f"{url}/transcribe", files=files, headers=_auth_headers(token))
        if resp.status_code != 200:
            return None
        data = resp.json()
        if isinstance(data, dict) and data.get("ok") and isinstance(data.get("text"), str):
            text = " ".join(data["text"].split())
            return text or None
    except Exception:
        pass
    return None


def _image_mime(photo_bytes: bytes, filename: str) -> str:
    if photo_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if photo_bytes[:4] == b"RIFF" and photo_bytes[8:12] == b"WEBP":
        return "image/webp"
    return mimetypes.guess_type(filename or "receipt.jpg")[0] or "image/jpeg"


async def parse_receipt_photo(photo_bytes: bytes, now_iso: str, *,
                              backend_url: str | None = None, backend_token: str | None = None,
                              timeout: float | None = None) -> dict[str, Any] | None:
    """Отправляет фото чека на POST /parse-receipt. Возвращает черновик расхода или None."""
    url, token, tmo = _backend_params(backend_url, backend_token, timeout)
    if not url or not photo_bytes:
        return None
    ext = ".png" if photo_bytes[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg"
    filename = f"receipt{ext}"
    files = {"file": (filename, photo_bytes, _image_mime(photo_bytes, filename))}
    form = {"now": now_iso}
    try:
        async with httpx.AsyncClient(timeout=tmo) as client:
            resp = await client.post(f"{url}/parse-receipt", files=files, data=form,
                                     headers=_auth_headers(token))
        if resp.status_code != 200:
            return None
        payload = resp.json()
        if isinstance(payload, dict) and payload.get("ok") and isinstance(payload.get("data"), dict):
            draft = dict(payload["data"])
            draft["source"] = "receipt"
            if payload.get("model"):
                draft["model"] = payload.get("model")
            return draft
    except Exception:
        pass
    return None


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


__all__ = [
    "parse_phrase", "transcribe_voice", "parse_receipt_photo",
    "_merge", "_finalize", "user_products_to_catalog",
]
