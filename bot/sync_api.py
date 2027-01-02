"""Sync API в процессе бота: aiohttp-сервис рядом с aiogram-polling.

Эндпоинты:
  GET  /healthz                 — проверка живости
  POST /auth/telegram           — вход из Telegram Mini App (подпись initData)
  POST /auth/pair               — вход по одноразовому коду из команды бота /link
  POST /auth/unlink             — отозвать текущую сессию (Bearer)
  POST /sync                    — push дельты + pull дельты (Bearer), тело до SYNC_MAX_BODY_KB

Безопасность:
- bearer-токены хранятся только как SHA-256; TTL 90 дней;
- user_id берётся ИМЕНЬО из сессии/initData, никогда из тела запроса;
- initData проверяется по HMAC-SHA256 с ключом WebAppInitData из BotToken + свежесть auth_date;
- доступ только у разрешённых пользователей (та же проверка, что у бота);
- простой rate-limit на /auth/* по IP; CORS — из SYNC_CORS_ORIGINS (по умолчанию все, для dev).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from datetime import datetime
from ipaddress import ip_address, ip_network
from urllib.parse import parse_qsl

from aiohttp import web

from sync import SyncError, SyncService, now_utc_iso

log = logging.getLogger("smartlife.sync_api")

PAIR_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # без 0/O/1/I — код набивают вручную
INIT_DATA_MAX_AGE_SECONDS = 3600
AUTH_RATE_LIMIT_PER_MINUTE = 20


def _trusted_networks(raw: str | None = None) -> list:
    """Разбирает TRUSTED_PROXIES: IP-адреса и CIDR-подсети через запятую."""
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


def resolve_client_ip(peer_host: str | None, x_forwarded_for: str | None,
                      x_real_ip: str | None = None, trusted_raw: str | None = None) -> str:
    """IP клиента для rate limit: заголовки прокси принимаем только от доверенных сетей.

    Правила те же, что в backend/main.py: если непосредственный пир не входит в
    TRUSTED_PROXIES, X-Forwarded-For/X-Real-IP игнорируются; иначе цепочка XFF
    просматривается справа налево и берётся первый недоверенный адрес.
    """
    peer = (peer_host or "").strip() or "unknown"
    try:
        peer_norm = str(ip_address(peer))
    except ValueError:
        peer_norm = peer
    nets = _trusted_networks(trusted_raw)
    if not nets:
        return peer_norm
    try:
        peer_ip = ip_address(peer)
    except ValueError:
        return peer_norm
    if not any(peer_ip in net for net in nets):
        return peer_norm
    valid: list[str] = []
    for candidate in reversed([c.strip() for c in (x_forwarded_for or "").split(",") if c.strip()]):
        try:
            ip = ip_address(candidate)
        except ValueError:
            continue
        if not any(ip in net for net in nets):
            return str(ip)
        valid.append(str(ip))
    if valid:
        return valid[-1]
    real = (x_real_ip or "").strip()
    if real:
        try:
            return str(ip_address(real))
        except ValueError:
            pass
    return peer_norm


def client_ip(request: web.Request) -> str:
    return resolve_client_ip(
        request.remote,
        request.headers.get("X-Forwarded-For"),
        request.headers.get("X-Real-IP"),
    )


def verify_init_data(init_data: str, bot_token: str, max_age: int = INIT_DATA_MAX_AGE_SECONDS) -> int | None:
    """Проверка подписи Telegram.WebApp.initData. Возвращает user_id или None.

    Алгоритм из документации Telegram Mini Apps:
    secret = HMAC-SHA256(key="WebAppInitData", msg=bot_token);
    check_string = отсортированные k=v (кроме hash),joined '\\n';
    hash = HMAC-SHA256(key=secret, msg=check_string).hexdigest().
    """
    if not isinstance(init_data, str) or not init_data.strip() or not bot_token:
        return None
    try:
        pairs = parse_qsl(init_data, strict_parsing=False, keep_blank_values=True)
    except ValueError:
        return None
    received_hash = None
    clean: list[tuple[str, str]] = []
    auth_date = 0
    user_id = 0
    for k, v in pairs:
        if k == "hash":
            received_hash = v
            continue
        clean.append((k, v))
        if k == "auth_date":
            try:
                auth_date = int(v)
            except ValueError:
                auth_date = 0
        if k == "user":
            try:
                user_id = int(json.loads(v).get("id") or 0)
            except (ValueError, AttributeError, TypeError):
                user_id = 0
    if not received_hash or not user_id:
        return None
    if max_age > 0:
        if not auth_date or abs(time.time() - auth_date) > max_age:
            return None
    clean.sort()
    check_string = "\n".join(f"{k}={v}" for k, v in clean)
    secret = hmac.new(b"WebAppInitData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        return None
    return user_id


def make_pair_code() -> str:
    return "".join(secrets.choice(PAIR_CODE_ALPHABET) for _ in range(6))


class _RateLimiter:
    """Скользящее окно: не больше N событий за window секунд (для /auth/* и неудачных попыток)."""

    def __init__(self, limit: int = AUTH_RATE_LIMIT_PER_MINUTE, window: int = 60):
        self.limit = limit
        self.window = window
        self.hits: dict[str, list[float]] = {}

    def _prune(self) -> None:
        if len(self.hits) > 4096:  # не растём бесконечно: вычищаем IP без свежих запросов
            cutoff = time.monotonic() - self.window
            self.hits = {k: v for k, v in self.hits.items() if v and v[-1] > cutoff}

    def allow(self, key: str) -> bool:
        """Записывает событие и сообщает, не превышен ли лимит."""
        now = time.monotonic()
        cutoff = now - self.window
        arr = [t for t in self.hits.get(key, []) if t > cutoff]
        arr.append(now)
        self.hits[key] = arr
        if len(self.hits) > 4096:
            self._prune()
            if len(self.hits) > 4096:
                for old_key in list(self.hits)[:len(self.hits) - 4096]:
                    if old_key != key:
                        self.hits.pop(old_key, None)
        return len(arr) <= self.limit

    def blocked(self, key: str) -> bool:
        """Проверяет лимит без записи нового события."""
        now = time.monotonic()
        cutoff = now - self.window
        arr = [t for t in self.hits.get(key, []) if t > cutoff]
        if arr:
            self.hits[key] = arr
        else:
            self.hits.pop(key, None)
        return len(arr) >= self.limit


PAIR_FAIL_LIMIT_PER_IP = 10
PAIR_FAIL_LIMIT_GLOBAL = 60


def create_app(storage, cfg, sync_service: SyncService) -> web.Application:
    app = web.Application(client_max_size=5 * 1024 * 1024)  # 5 МБ на запрос (большие снимки /sync)
    app["storage"] = storage
    app["cfg"] = cfg
    app["sync"] = sync_service
    app["limiter"] = _RateLimiter()
    # Неудачные попытки /auth/pair: отдельно по IP и общий на процесс (защита от перебора кодов).
    app["pair_fail_ip"] = _RateLimiter(limit=PAIR_FAIL_LIMIT_PER_IP)
    app["pair_fail_global"] = _RateLimiter(limit=PAIR_FAIL_LIMIT_GLOBAL)

    cors_origins = {o.strip() for o in getattr(cfg, "sync_cors", "*").split(",") if o.strip()}

    @web.middleware
    async def cors_mw(request: web.Request, handler):
        if request.method == "OPTIONS":
            resp = web.Response(status=204)
        else:
            resp = await handler(request)
        origin = request.headers.get("Origin", "")
        if "*" in cors_origins:
            resp.headers["Access-Control-Allow-Origin"] = origin or "*"
        elif origin in cors_origins:
            resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Max-Age"] = "86400"
        return resp

    app.middlewares.append(cors_mw)

    @web.middleware
    async def errors_mw(request: web.Request, handler):
        """Единая обработка ошибок: SyncError -> JSON с его кодом, прочее -> 500."""
        try:
            return await handler(request)
        except SyncError as e:
            return web.json_response({"ok": False, "error": e.message}, status=e.status)
        except web.HTTPException as e:
            return e  # штатные ответы aiohttp (413, 404, ...) не превращаем в 500 и не теряем CORS-заголовки
        except Exception:
            log.exception("Внутренняя ошибка Sync API")
            return web.json_response({"ok": False, "error": "внутренняя ошибка сервера"}, status=500)

    app.middlewares.append(errors_mw)

    def _now_local() -> str:
        return datetime.now(cfg.tz).replace(microsecond=0).isoformat()

    async def _bearer_user(request: web.Request) -> int:
        auth = request.headers.get("Authorization", "")
        token = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        if not token:
            raise SyncError("нужен заголовок Authorization: Bearer <токен>", 401)
        user_id = await storage.session_user(token, _now_local())
        if user_id is None:
            raise SyncError("сессия недействительна или истекла", 401)
        if not await storage.is_allowed(user_id, cfg.allowed_user_ids):
            raise SyncError("доступ для пользователя закрыт", 403)
        request["sync_token"] = token
        return user_id

    async def healthz(request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "smartlife-sync"})

    async def auth_telegram(request: web.Request) -> web.Response:
        limiter: _RateLimiter = request.app["limiter"]
        if not limiter.allow(client_ip(request)):
            raise SyncError("слишком много попыток входа, подождите минуту", 429)
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            raise SyncError("некорректный JSON", 400)
        user_id = verify_init_data(str(body.get("initData") or ""), cfg.bot_token)
        if user_id is None:
            raise SyncError("initData не подписана или устарела", 403)
        if not await storage.is_allowed(user_id, cfg.allowed_user_ids):
            raise SyncError("доступ не разрешён — попросите одобрения в боте", 403)
        now = _now_local()
        await storage.add_user(user_id, None, now)
        token = secrets.token_urlsafe(32)
        await storage.create_session(user_id, token, "telegram-miniapp", now)
        return web.json_response({"ok": True, "token": token, "user_id": user_id})

    async def auth_pair(request: web.Request) -> web.Response:
        ip = client_ip(request)
        limiter: _RateLimiter = request.app["limiter"]
        if not limiter.allow(ip):
            raise SyncError("слишком много попыток входа, подождите минуту", 429)
        fail_ip: _RateLimiter = request.app["pair_fail_ip"]
        fail_global: _RateLimiter = request.app["pair_fail_global"]
        if fail_ip.blocked(ip) or fail_global.blocked("all"):
            raise SyncError("слишком много неудачных попыток, подождите минуту", 429)
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            raise SyncError("некорректный JSON", 400)
        code = "".join(str(body.get("code") or "").upper().split())
        if len(code) != 6:
            fail_ip.allow(ip); fail_global.allow("all")
            raise SyncError("нужен 6-значный код из команды /link в боте", 400)
        user_id = await storage.claim_pair_code(code, _now_local())
        if user_id is None:
            fail_ip.allow(ip); fail_global.allow("all")
            raise SyncError("код недействителен, истёк или уже использован", 400)
        if not await storage.is_allowed(user_id, cfg.allowed_user_ids):
            fail_ip.allow(ip); fail_global.allow("all")
            raise SyncError("доступ для пользователя закрыт", 403)
        now = _now_local()
        token = secrets.token_urlsafe(32)
        device = str(body.get("device") or "")[:80]
        await storage.create_session(user_id, token, device or "browser", now)
        return web.json_response({"ok": True, "token": token, "user_id": user_id})

    async def auth_unlink(request: web.Request) -> web.Response:
        await _bearer_user(request)
        await storage.drop_session(request["sync_token"])
        return web.json_response({"ok": True})

    async def sync_handler(request: web.Request) -> web.Response:
        user_id = await _bearer_user(request)
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            raise SyncError("некорректный JSON", 400)
        if not isinstance(body, dict):
            raise SyncError("payload должен быть объектом", 400)
        result = await request.app["sync"].sync(user_id, body)
        return web.json_response({"ok": True, **result})

    app.router.add_get("/healthz", healthz)
    app.router.add_post("/auth/telegram", auth_telegram)
    app.router.add_post("/auth/pair", auth_pair)
    app.router.add_post("/auth/unlink", auth_unlink)
    app.router.add_post("/sync", sync_handler)
    return app