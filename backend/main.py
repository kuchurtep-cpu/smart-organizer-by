"""SmartLife BY API — тонкий шлюз между веб-интерфейсом и LLM.

Запуск:  uvicorn main:app --host 127.0.0.1 --port 8000 --reload
Эндпоинты:
  GET  /health  — проверка связи и настроек ИИ
  POST /parse   — {"text": "...", "now": "ISO-время", "context": "..."} -> структурированный черновик записи
Сервер не хранит персональные данные: запись в журналы делает сам пользователь в браузере после подтверждения.
"""
from __future__ import annotations

import os
import time
from collections import defaultdict, deque
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ai_parser import AIConfigError, AIUpstreamError, get_settings, is_configured, parse_with_ai

load_dotenv()

APP_NAME = "smartlife-by-api"
VERSION = "0.1.0"

app = FastAPI(title="SmartLife BY API", version=VERSION, description="ИИ-разбор фраз для органайзера SmartLife BY")

_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins or ["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
    max_age=86400,
)

# Простейший rate limit в памяти процесса: защита бесплатного ключа от перерасхода.
_RATE_LIMIT = int(os.getenv("RATE_LIMIT_PER_MINUTE", "20"))
_hits: dict[str, deque[float]] = defaultdict(deque)


def _rate_ok(client_key: str) -> bool:
    now = time.monotonic()
    q = _hits[client_key]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= _RATE_LIMIT:
        return False
    q.append(now)
    if len(_hits) > 5000:  # не даём словарю разрастаться
        for k in list(_hits.keys())[:1000]:
            if not _hits[k]:
                _hits.pop(k, None)
    return True


class ParseRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1200)
    now: str | None = Field(default=None, max_length=40, description="Локальное время пользователя, ISO 8601")
    context: str | None = Field(default=None, max_length=600)


@app.get("/")
async def root() -> dict[str, Any]:
    return {"service": APP_NAME, "version": VERSION, "docs": "/docs", "endpoints": ["/health", "/parse"]}


@app.get("/health")
async def health() -> dict[str, Any]:
    s = get_settings()
    return {"ok": True, "service": APP_NAME, "version": VERSION, "ai_configured": is_configured(), "model": s["model"] or None}


@app.post("/parse")
async def parse(request: ParseRequest, req: Request, authorization: str | None = Header(default=None)) -> Any:
    expected_token = os.getenv("API_TOKEN", "").strip()
    if expected_token and authorization != f"Bearer {expected_token}":
        raise HTTPException(status_code=401, detail="Неверный или отсутствующий токен API")

    client_key = req.client.host if req.client else "unknown"
    if not _rate_ok(client_key):
        return JSONResponse(status_code=429, content={"ok": False, "error": "rate_limited", "fallback": True, "detail": "Слишком много запросов. Попробуйте через минуту — или используйте локальный разбор."})

    text = request.text.strip()
    if not text:
        raise HTTPException(status_code=422, detail="Пустой текст")
    try:
        result = await parse_with_ai(text, request.now, request.context)
        return {"ok": True, "source": "ai", "model": result["model"], "data": result["data"]}
    except AIConfigError as exc:
        # 503 + fallback=true: клиент молча переключится на локальный парсер
        return JSONResponse(status_code=503, content={"ok": False, "error": "ai_not_configured", "fallback": True, "detail": str(exc)})
    except AIUpstreamError as exc:
        return JSONResponse(status_code=502, content={"ok": False, "error": "ai_unavailable", "fallback": True, "detail": str(exc)})


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8000")), reload=False)
