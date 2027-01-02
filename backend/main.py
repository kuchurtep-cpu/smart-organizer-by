"""SmartLife BY API — тонкий шлюз между веб-интерфейсом и LLM.

Запуск:  uvicorn main:app --host 127.0.0.1 --port 8000 --reload
Эндпоинты:
  GET  /health        — проверка связи и настроек ИИ
  POST /parse         — {"text": "...", "now": "ISO-время", "context": "..."} -> структурированный черновик записи
  POST /transcribe    — multipart file (ogg/mp3/wav до 10 МБ) -> {"ok": true, "text": "..."} (faster-whisper, локально)
  POST /parse-receipt — multipart file (фото чека до 10 МБ) + now -> нормализованный расход с позициями (QR СКНО + OCR + LLM)
Сервер не хранит персональные данные: запись в журналы делает сам пользователь в браузере после подтверждения.
"""
from __future__ import annotations

import asyncio
import datetime
import hmac
import io
import logging
import os
import time
from collections import defaultdict, deque
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from PIL import Image
from pydantic import BaseModel, Field

from ai_parser import (
    AIConfigError, AIUpstreamError, get_settings, is_configured, parse_receipt_text, parse_with_ai,
)
from receipt_parser import (
    ALLOWED_IMAGE_EXTENSIONS, ReceiptOCRError, ReceiptOCRNotConfigured,
    extract_qr_data, extract_text_ocr,
)
from transcriber import (
    ALLOWED_AUDIO_EXTENSIONS, MAX_AUDIO_BYTES, TranscriptionError, WhisperNotConfigured,
    is_configured as whisper_configured, transcribe_audio,
)

log = logging.getLogger("smartlife.backend")

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 МБ на аудио/изображение
MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 1024 * 1024  # запас на multipart-заголовки/границы
MAX_IMAGE_PIXELS = 50_000_000
MAX_JSON_BYTES = 64 * 1024  # JSON-запросы (/parse) маленькие

load_dotenv()
# Одновременные тяжёлые задачи (Whisper/OCR) ограничиваем, чтобы не переполнить RAM.
_HEAVY = asyncio.Semaphore(max(1, int(os.getenv("HEAVY_CONCURRENCY", "2") or "2")))

APP_NAME = "smartlife-by-api"
VERSION = "0.2.0"

app = FastAPI(title="SmartLife BY API", version=VERSION, description="ИИ-разбор фраз для органайзера SmartLife BY")


@app.middleware("http")
async def _limit_body_size(request: Request, call_next):
    """Ранний отказ по Content-Length: не читаем в память заведомо огромное тело."""
    if request.method == "POST":
        raw = request.headers.get("content-length")
        if raw and raw.isdigit():
            size = int(raw)
            path = request.url.path
            if path == "/parse" and size > MAX_JSON_BYTES:
                return JSONResponse(status_code=413, content={"ok": False, "error": "payload_too_large", "fallback": True, "detail": "Слишком большой запрос"})
            if path in ("/transcribe", "/parse-receipt") and size > MAX_REQUEST_BYTES:
                return JSONResponse(status_code=413, content={"ok": False, "error": "payload_too_large", "fallback": True, "detail": "Файл больше 10 МБ"})
    return await call_next(request)

class _GuardPost:
    """Токен и фактический размер тела проверяются ДО разбора multipart/JSON."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)
        token = os.getenv("API_TOKEN", "").strip()
        auth = dict(scope["headers"]).get(b"authorization", b"")
        if token and not hmac.compare_digest(auth, f"Bearer {token}".encode()):
            resp = JSONResponse(status_code=401, content={"detail": "Неверный или отсутствующий токен API"})
            return await resp(scope, receive, send)
        limit = MAX_JSON_BYTES if scope["path"] == "/parse" else MAX_REQUEST_BYTES
        seen, over = 0, False

        async def limited():
            nonlocal seen, over
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > limit:
                over = True
                raise ValueError("body too large")  # обрывает чтение тела
            return message

        async def guarded_send(message):
            if over and message["type"] == "http.response.start":
                message = {**message, "status": 413}
            await send(message)

        await self.app(scope, limited, guarded_send)


app.add_middleware(_GuardPost)  # до CORS, чтобы CORS остался внешним слоем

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


def _check_token(authorization: str | None) -> None:
    expected_token = os.getenv("API_TOKEN", "").strip()
    if expected_token and not hmac.compare_digest(authorization or "", f"Bearer {expected_token}"):
        raise HTTPException(status_code=401, detail="Неверный или отсутствующий токен API")


def _rate_limited(req: Request) -> JSONResponse | None:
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
    return None


def _sniff_ok(ext: str, data: bytes) -> bool:
    """Проверка сигнатуры (magic bytes): расширение должно соответствовать содержимому."""
    if ext in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if ext == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == ".webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if ext == ".bmp":
        return data.startswith(b"BM")
    if ext in (".ogg", ".oga"):
        return data.startswith(b"OggS")
    if ext == ".wav":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    if ext == ".mp3":
        return data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0)
    return False


async def _read_upload(file: UploadFile, allowed_extensions: set[str], kind: str) -> tuple[bytes, str]:
    """Проверяет расширение/размер/сигнатуру загруженного файла (не больше 10 МБ)."""
    filename = (file.filename or "").strip()
    ext = Path(filename).suffix.lower()
    if ext not in allowed_extensions:
        allowed = ", ".join(sorted(allowed_extensions))
        raise HTTPException(status_code=422, detail=f"Неподдерживаемый формат {kind}: нужен один из {allowed}")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"{kind.capitalize()} больше 10 МБ")
    if not data:
        raise HTTPException(status_code=422, detail=f"Пустой {kind}-файл")
    if not _sniff_ok(ext, data):
        raise HTTPException(status_code=422, detail=f"Содержимое {kind}-файла не соответствует формату {ext}")
    if allowed_extensions is ALLOWED_IMAGE_EXTENSIONS:
        try:
            with Image.open(io.BytesIO(data)) as im:  # читает только заголовок
                too_big = im.width * im.height > MAX_IMAGE_PIXELS
        except Image.DecompressionBombError:
            too_big = True
        except Exception:
            too_big = False  # битый файл отклонит OCR
        if too_big:
            raise HTTPException(status_code=413, detail="Слишком большое разрешение изображения")
    return data, filename


async def _run_heavy(fn, *args):
    """Запускает блокирующую тяжёлую функцию в потоке с ограничением параллельности."""
    async with _HEAVY:
        return await asyncio.to_thread(fn, *args)


@app.get("/")
async def root() -> dict[str, Any]:
    return {"service": APP_NAME, "version": VERSION, "docs": "/docs",
            "endpoints": ["/health", "/parse", "/transcribe", "/parse-receipt"]}


@app.get("/health")
async def health() -> dict[str, Any]:
    s = get_settings()
    return {"ok": True, "service": APP_NAME, "version": VERSION, "ai_configured": is_configured(), "model": s["model"] or None}


@app.post("/parse")
async def parse(request: ParseRequest, req: Request, authorization: str | None = Header(default=None)) -> Any:
    _check_token(authorization)
    limited = _rate_limited(req)
    if limited is not None:
        return limited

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


@app.post("/transcribe")
async def transcribe_endpoint(
    req: Request,
    file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
) -> Any:
    """Голосовое сообщение -> текст (faster-whisper локально). Тело: multipart/form-data, поле file."""
    _check_token(authorization)
    limited = _rate_limited(req)
    if limited is not None:
        return limited
    # Не держим загруженные файлы в памяти, пока заняты все слоты Whisper/OCR.
    if _HEAVY.locked():
        return JSONResponse(status_code=503, headers={"Retry-After": "10"},
                            content={"ok": False, "error": "busy", "fallback": True})
    data, filename = await _read_upload(file, ALLOWED_AUDIO_EXTENSIONS, "аудио")
    if len(data) > MAX_AUDIO_BYTES:  # страховка, если лимиты разойдутся
        raise HTTPException(status_code=413, detail="Аудио больше 10 МБ")
    if not whisper_configured():
        return JSONResponse(
            status_code=503,
            content={"ok": False, "error": "whisper_not_configured", "fallback": True,
                     "detail": "WHISPER_MODEL не задан — голосовой ввод отключён"},
        )
    try:
        async with _HEAVY:
            text = await transcribe_audio(data, filename)
    except WhisperNotConfigured as exc:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "error": "whisper_not_configured", "fallback": True, "detail": str(exc)},
        )
    except TranscriptionError as exc:
        return JSONResponse(
            status_code=502,
            content={"ok": False, "error": "transcription_failed", "fallback": True, "detail": str(exc)},
        )
    return {"ok": True, "text": text}


@app.post("/parse-receipt")
async def parse_receipt_endpoint(
    req: Request,
    file: UploadFile = File(...),
    now: str | None = Form(default=None),
    authorization: str | None = Header(default=None),
) -> Any:
    """Фото чека -> нормализованный расход. Тело: multipart/form-data (file, now)."""
    _check_token(authorization)
    limited = _rate_limited(req)
    if limited is not None:
        return limited
    # Как и для /transcribe: при занятой очереди отвечаем сразу, не читая файл в память.
    if _HEAVY.locked():
        return JSONResponse(status_code=503, headers={"Retry-After": "10"},
                            content={"ok": False, "error": "busy", "fallback": True})
    data, _filename = await _read_upload(file, ALLOWED_IMAGE_EXTENSIONS, "изображение")
    if now is not None and len(now.strip()) > 40:
        raise HTTPException(status_code=422, detail="Слишком длинное поле now")
    now_iso = (now or "").strip() or datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()

    try:
        qr_meta = await _run_heavy(extract_qr_data, data)
    except Exception:  # QR — необязательный источник: без него парсим по OCR
        log.warning("Не удалось извлечь QR из чека", exc_info=True)
        qr_meta = {}
    if not isinstance(qr_meta, dict):
        qr_meta = {}

    try:
        ocr_text = await _run_heavy(extract_text_ocr, data)
    except ReceiptOCRNotConfigured as exc:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "error": "ocr_not_configured", "fallback": True, "detail": str(exc)},
        )
    except ReceiptOCRError as exc:
        return JSONResponse(
            status_code=502,
            content={"ok": False, "error": "ocr_failed", "fallback": True, "detail": str(exc)},
        )

    if not (ocr_text or "").strip() and not qr_meta.get("raw"):
        raise HTTPException(status_code=422, detail="Не удалось распознать чек: на фото нет QR-кода и читаемого текста")

    try:
        result = await parse_receipt_text(ocr_text or "", qr_meta, now_iso)
        return {"ok": True, "source": "ai", "model": result["model"], "data": result["data"]}
    except AIConfigError as exc:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "error": "ai_not_configured", "fallback": True, "detail": str(exc)},
        )
    except AIUpstreamError as exc:
        return JSONResponse(
            status_code=502,
            content={"ok": False, "error": "ai_unavailable", "fallback": True, "detail": str(exc)},
        )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", "8000")), reload=False)
