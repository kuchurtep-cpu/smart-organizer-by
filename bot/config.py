"""Конфигурация Telegram-бота SmartLife BY.

Все настройки — из переменных окружения / файла bot/.env (см. .env.example).
Файл .env не коммитится в Git (.gitignore уже это покрывает).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

# bot/.env ищется рядом с этим файлом, а не относительно текущего каталога:
# так «python bot/main.py» из корня проекта и «python main.py» из bot/ работают одинаково.
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


@dataclass(frozen=True)
class Config:
    bot_token: str = ""
    allowed_user_ids: tuple[int, ...] = ()
    tz_name: str = "Europe/Minsk"
    db_path: str = "smartlife_bot.db"
    backend_url: str = ""          # URL бэкенда (http://127.0.0.1:8000) для ИИ-разбора
    backend_token: str = ""        # значение API_TOKEN бэкенда, если задан
    parse_timeout: float = 20.0
    catchup_hours: float = 24.0    # догонять пропущенные напоминания не старше этого
    app_url: str = ""              # публичная ссылка на PWA (GitHub Pages) для /app, /start, /help
    sync_port: int = 8085          # порт Sync API (синхронизация бот <-> PWA) внутри процесса бота
    sync_cors: str = "*"           # разрешённые Origin через запятую (для прода — origin GitHub Pages)
    sync_public_url: str = ""      # публичный URL Sync API для подсказки в /link (пусто -> localhost:sync_port)
    tz: ZoneInfo = field(default_factory=lambda: ZoneInfo("Europe/Minsk"))


def _parse_ids(raw: str) -> tuple[int, ...]:
    ids = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.append(int(part))
        except ValueError:
            # мусорные значения игнорируем — бот не должен падать из-за опечатки в .env
            pass
    return tuple(ids)


def _float_env(name: str, default: float) -> float:
    """Положительное число из окружения; пустое или некорректное значение -> default."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        return default
    return value if value > 0 and value < 65536 else default


def get_config() -> Config:
    # BOT_TZ важнее TZ: системная TZ на Linux-сервере обычно UTC, и без приоритета
    # бот начал бы слать напоминания не по минскому времени.
    tz_name = (os.getenv("BOT_TZ", "").strip() or os.getenv("TZ", "").strip() or "Europe/Minsk")
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        # Неизвестный пояс (или опечатка) — работаем по Минску, а не падаем на планировщике
        tz_name = "Europe/Minsk"
        tz = ZoneInfo(tz_name)
    raw_db = os.getenv("DB_PATH", "smartlife_bot.db").strip() or "smartlife_bot.db"
    db_path = raw_db if os.path.isabs(raw_db) else str(BASE_DIR / raw_db)
    return Config(
        bot_token=os.getenv("BOT_TOKEN", "").strip(),
        allowed_user_ids=_parse_ids(os.getenv("ALLOWED_USER_IDS", "")),
        tz_name=tz_name,
        tz=tz,
        db_path=db_path,
        backend_url=os.getenv("BACKEND_URL", "").strip().rstrip("/"),
        backend_token=os.getenv("BACKEND_TOKEN", "").strip(),
        parse_timeout=_float_env("PARSE_TIMEOUT_SECONDS", 20.0),
        catchup_hours=_float_env("CATCHUP_HOURS", 24.0),
        app_url=os.getenv("APP_URL", "").strip().rstrip("/"),
        sync_port=_int_env("SYNC_PORT", 8085),
        sync_cors=os.getenv("SYNC_CORS_ORIGINS", "").strip() or "*",
        sync_public_url=os.getenv("SYNC_PUBLIC_URL", "").strip().rstrip("/"),
    )