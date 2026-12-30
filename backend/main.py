"""SmartLife BY API — тонкий шлюз между веб-интерфейсом и LLM.

Запуск:  uvicorn main:app --host 127.0.0.1 --port 8000 --reload
Эндпоинты:
  GET  /health  — проверка связи и настроек ИИ
  POST /parse   — {"text": "...", "now": "ISO-время", "context": "..."} -> структурированный черновик записи
Сервер не хранит персональные данные: запись в журналы делает сам пользователь в браузере после подтверждения.
"""
from __future__ import annotations

import hmac
import os
import time
from collections import defaultdict, deque
from ipaddress import ip_address, ip_network
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ai_parser import AIConfigError, AIUpstreamError, get_settings, is_configured, parse_with_ai

load_dotenv()

APP_NAME = "smartlife-by-api"
VERSION = "0.2.0"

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

# Rate limit в памяти процесса: защита ключа провайдера от перерасхода.
# Ограничения: счётчики живут в одном процессе (несколько воркеров uvicorn или несколько
# инстансов считают лимит отдельно) и сбрасываются при рестарте. Для продакшена:
# один воркер + внешний лимитер (nginx limit_req / Cloudflare / API Gateway) или общий
# Redis-счётчик. Переменные RATE_LIMIT_PER_MINUTE и TRUSTED_PROXIES читаются на старте.
_RATE_LIMIT = int(os.getenv("RATE_LIMIT_PER_MINUTE", "20"))
_RATE_LIMIT_WINDOW = 60.0  # секунд
_hits: dict[str, deque[float]] = defaultdict(deque)


def _rate_ok(client_key: str) -> bool:
    now = time.monotonic()
    q = _hits[client_key]
    while q and now - q[0] > _RATE_LIMIT_WINDOW:
        q.popleft()
    if len(q) >= _RATE_LIMIT:
        return False
    q.append(now)
    if len(_hits) > 5000:  # не даём словарю разрастаться: вычищаем устаревшие записи
        stale = [k for k, v in _hits.items() if not v or now - v[-1] > _RATE_LIMIT_WINDOW]
        for k in stale[:2000]:
            _hits.pop(k, None)
    return True


def _trusted_networks(raw: str | None = None) -> list:
    """Разбирает TRUSTED_PROXIES: IP-адреса и CIDR-подсети через запятую. Некорректные значения игнорируются."""
    src = os.getenv("TRUSTED_PROXIES", "") if raw is None else raw
    nets = []
    for part in src.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ip_network(part, strict=False))
        except ValueError:
            continue
    return nets


def _ip_in_networks(host: str, nets: list) -> bool:
    try:
        ip = ip_address((host or "").strip())
    except ValueError:
        return False
    return any(ip in net for net in nets)


def resolve_client_ip(peer_host: str | None, x_forwarded_for: str | None, x_real_ip: str | None, trusted_raw: str | None = None) -> str:
    """Возвращает IP клиента для rate limit, учитывая reverse-proxy только из доверенных сетей.

    - Если непосредственный пир (req.client.host) не входит в TRUSTED_PROXIES, заголовки
      X-Forwarded-For / X-Real-IP полностью игнорируются: иначе любой абонент мог бы
      подставить чужой адрес и обойти лимит.
    - Если входит — цепочка X-Forwarded-For просматривается справа налево (каждый прокси
      дописывает адрес, с которого пришёл запрос), берётся первый адрес, не являющийся
      доверенным прокси. Это защищает и от подделки левой части заголовка клиентом.
    """
    peer = (peer_host or "").strip() or "unknown"
    nets = _trusted_networks(trusted_raw)
    if not nets or not _ip_in_networks(peer, nets):
        return peer
    valid: list[str] = []
    for candidate in reversed([c.strip() for c in (x_forwarded_for or "").split(",") if c.strip()]):
        try:
            ip = ip_address(candidate)
        except ValueError:
            continue  # мусор в заголовке — пропускаем
        if not any(ip in net for net in nets):
            return str(ip)
        valid.append(str(ip))
    if valid:
        return valid[-1]  # вся цепочка состоит из доверенных прокси — берём самый левый адрес
    real = (x_real_ip or "").strip()
    if real:
        try:
            return str(ip_address(real))
        except ValueError:
            pass
    return peer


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
    if expected_token and not hmac.compare_digest(authorization or "", f"Bearer {expected_token}"):
        raise HTTPException(status_code=401, detail="Неверный или отсутствующий токен API")

    client_key = resolve_client_ip(
        req.client.host if req.client else "",
        req.headers.get("x-forwarded-for"),
        req.headers.get("x-real-ip"),
    )
    if not _rate_ok(client_key):
        return JSONResponse(
            status_code=429,
            headers={"Retry-After": "60"},
            content={"ok": False, "error": "rate_limited", "fallback": True, "detail": "Слишком много запросов. Попробуйте через минуту — или используйте локальный разбор."},
        )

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
