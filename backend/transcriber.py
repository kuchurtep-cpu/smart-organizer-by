"""Локальная транскрибация голосовых сообщений через faster-whisper.

Модель загружается лениво (при первом запросе), чтобы не задерживать старт FastAPI.
Само распознавание выполняется в отдельном потоке через asyncio.to_thread — event loop
HTTP-сервера не блокируется на время загрузки модели и инференса.

Настройки (backend/.env):
  WHISPER_MODEL=small        # пусто -> голосовой ввод отключён (503 whisper_not_configured)
  WHISPER_DEVICE=cpu
  WHISPER_COMPUTE_TYPE=int8
"""
from __future__ import annotations

import asyncio
import os
import tempfile
import threading
from pathlib import Path

LANGUAGE = "ru"
INITIAL_PROMPT = (
    "Евроопт, Копеечка, Доброном, Санта, Хит, Корона, BYN, рублей, копеек, "
    "гречка, овсянка, КБЖУ."
)
MAX_AUDIO_BYTES = 10 * 1024 * 1024
ALLOWED_AUDIO_EXTENSIONS = {".ogg", ".oga", ".mp3", ".wav"}


class WhisperNotConfigured(RuntimeError):
    """Голосовой ввод отключён или не установлен faster-whisper."""


class TranscriptionError(RuntimeError):
    """Не удалось декодировать/распознать аудио."""


_model = None
_model_key: tuple[str, str, str] | None = None
_model_lock = threading.Lock()


def get_whisper_settings() -> dict[str, str]:
    return {
        # Важно: отсутствие переменной -> "small", а явно пустая строка -> отключено.
        "model": os.getenv("WHISPER_MODEL", "small").strip(),
        "device": os.getenv("WHISPER_DEVICE", "cpu").strip() or "cpu",
        "compute_type": os.getenv("WHISPER_COMPUTE_TYPE", "int8").strip() or "int8",
    }


def is_configured() -> bool:
    return bool(get_whisper_settings()["model"])


def _load_model(model_name: str, device: str, compute_type: str):
    """Импорт и создание WhisperModel. Выполняется только при первом запросе."""
    try:
        from faster_whisper import WhisperModel  # ленивый импорт: не тянем ctranslate2 на старте
    except Exception as exc:  # ImportError или ошибка нативной библиотеки
        raise WhisperNotConfigured(
            "faster-whisper не установлен или недоступен в этом окружении "
            "(установите зависимости backend/requirements.txt)"
        ) from exc
    try:
        return WhisperModel(model_name, device=device, compute_type=compute_type)
    except Exception as exc:
        raise TranscriptionError(
            f"Не удалось загрузить модель Whisper «{model_name}» ({device}/{compute_type}): {exc}"
        ) from exc


def _get_model():
    """Потокобезопасная ленивая загрузка модели (double-checked locking)."""
    settings = get_whisper_settings()
    if not settings["model"]:
        raise WhisperNotConfigured("WHISPER_MODEL не задан — голосовой ввод отключён")
    key = (settings["model"], settings["device"], settings["compute_type"])
    global _model, _model_key
    if _model is None or _model_key != key:
        with _model_lock:
            if _model is None or _model_key != key:
                _model = _load_model(*key)
                _model_key = key
    return _model


def _transcribe_sync(audio_bytes: bytes, filename: str) -> str:
    ext = Path(filename or "voice.ogg").suffix.lower() or ".ogg"
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise TranscriptionError(f"Неподдерживаемый формат аудио: {ext}")
    model = _get_model()
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            tmp.write(audio_bytes)
            tmp_path = tmp.name
        try:
            segments, _info = model.transcribe(
                tmp_path,
                language=LANGUAGE,
                initial_prompt=INITIAL_PROMPT,
            )
            text = " ".join(
                str(getattr(seg, "text", "") or "").strip() for seg in segments
            )
        except TranscriptionError:
            raise
        except Exception as exc:
            raise TranscriptionError(f"Ошибка распознавания речи: {exc}") from exc
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return " ".join(text.split())


async def transcribe_audio(audio_bytes: bytes, filename: str = "voice.ogg") -> str:
    """Распознаёт аудио в фоне (не блокирует event loop). Возвращает текст на русском."""
    if not is_configured():
        raise WhisperNotConfigured("WHISPER_MODEL не задан — голосовой ввод отключён")
    if not audio_bytes:
        raise TranscriptionError("Пустой аудиофайл")
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise TranscriptionError("Аудиофайл больше 10 МБ")
    return await asyncio.to_thread(_transcribe_sync, audio_bytes, filename)


__all__ = [
    "ALLOWED_AUDIO_EXTENSIONS",
    "INITIAL_PROMPT",
    "LANGUAGE",
    "MAX_AUDIO_BYTES",
    "TranscriptionError",
    "WhisperNotConfigured",
    "get_whisper_settings",
    "is_configured",
    "transcribe_audio",
]
