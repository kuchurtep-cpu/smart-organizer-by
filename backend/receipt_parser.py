"""Разбор кассовых чеков Беларуси: QR-код СКНО + OCR кассовой ленты.

QR-код чека СКНО (receipt.nalog.gov.by и т.п.) содержит реквизиты проверки
(УНП, дата/время, сумма). Они используются как приоритетные метаданные:
даже если OCR прочитал ленту с ошибками, сумма и дата из QR важнее.

Модуль не импортирует тяжёлые cv2 / rapidocr / numpy на уровне модуля — они
подгружаются лениво при первом вызове (старт FastAPI и тесты без зависимостей
остаются быстрыми). OCR-движок создаётся один раз (лениво и потокобезопасно).
"""
from __future__ import annotations

import re
import threading
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlsplit

MAX_IMAGE_BYTES = 10 * 1024 * 1024
ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

# Домены/маркеры СКНО Беларуси
SKNO_MARKERS = ("receipt.nalog.gov.by", "nalog.gov.by", "skno", "скано")
_DATE_KEYS = {"date", "dt", "datetime", "sale_date", "saledate", "receipt_date",
              "receiptdate", "operation_date", "operationdate", "time", "t"}
_AMOUNT_KEYS = {"sum", "total", "amount", "total_sum", "totalsum", "summa",
                "itogo", "pay", "totalamount", "total_amount", "s", "cost"}
_UNP_KEYS = {"unp", "payer_unp", "unppayer", "unp_payer", "user", "inn", "payer"}
_SHOP_KEYS = {"shop", "store", "name", "organization", "org", "retail",
              "trade_object", "tradeobject", "object", "company"}

_DT_RE = re.compile(
    r"(?P<y>\d{4})[-./](?P<m>\d{1,2})[-./](?P<d>\d{1,2})"
    r"(?:[T\s]+(?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?)?"
)
_DT_COMPACT_RE = re.compile(
    r"(?<!\d)(?P<y>\d{4})(?P<m>\d{2})(?P<d>\d{2})(?:[T\s]?(?P<H>\d{2})(?P<M>\d{2})(?P<S>\d{2})?)?(?!\d)"
)
_DT_DMY_RE = re.compile(
    r"(?<!\d)(?P<d>\d{1,2})\.(?P<m>\d{1,2})\.(?P<y>\d{4})"
    r"(?:\s+(?P<H>\d{1,2}):(?P<M>\d{2})(?::(?P<S>\d{2}))?)?"
)
_TIME_RE = re.compile(r"(?<!\d)(?P<H>\d{1,2}):(?P<M>\d{2})(?::\d{2})?(?!\d)")
_UNP_RE = re.compile(r"(?:УНП|UNP|INN)\s*[:№#]?\s*(\d{9})\b", re.IGNORECASE)
_AMOUNT_TEXT_RE = re.compile(
    r"(?:ИТОГО|ИТОГ|К\s+ОПЛАТЕ|ВСЕГО|СУММА)\s*[:№#]?\s*"
    r"(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d{2})|\d+[.,]\d{2})",
    re.IGNORECASE,
)


class ReceiptOCRNotConfigured(RuntimeError):
    """Не установлен rapidocr-onnxruntime / onnxruntime."""


class ReceiptOCRError(RuntimeError):
    """Не удалось выполнить OCR изображения."""


# --- QR ---


def _valid_date(y: int, m: int, d: int):
    try:
        return datetime(y, m, d).date().isoformat()
    except ValueError:
        return None


def _valid_time(h: int, m: int, s: int = 0) -> str | None:
    try:
        return datetime(2000, 1, 1, h, m, s).strftime("%H:%M")
    except ValueError:
        return None


def _parse_datetime(raw) -> tuple[str | None, str | None]:
    """Возвращает (YYYY-MM-DD, HH:MM) из строки даты/времени любого типового формата."""
    if raw is None:
        return None, None
    text = str(raw).strip()
    if not text:
        return None, None
    # Unix timestamp (секунды/миллисекунды) — переводим в UTC
    if re.fullmatch(r"\d{10}|\d{13}", text):
        try:
            ts = int(text)
            if len(text) == 13:
                ts //= 1000
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
            return dt.date().isoformat(), dt.strftime("%H:%M")
        except (OverflowError, OSError, ValueError):
            return None, None
    text_compact = text.replace("Z", "")
    for rx in (_DT_RE, _DT_COMPACT_RE, _DT_DMY_RE):
        m = rx.search(text_compact)
        if not m:
            continue
        g = m.groupdict()
        date = _valid_date(int(g["y"]), int(g["m"]), int(g["d"]))
        if not date:
            continue
        t = None
        if g.get("H") is not None and g.get("M") is not None:
            t = _valid_time(int(g["H"]), int(g["M"]), int(g.get("S") or 0))
        if t is None:
            tm = _TIME_RE.search(text)
            if tm:
                t = _valid_time(int(tm.group("H")), int(tm.group("M")))
        return date, t
    # Только время (без даты)
    tm = _TIME_RE.search(text)
    if tm:
        return None, _valid_time(int(tm.group("H")), int(tm.group("M")))
    return None, None


def _parse_amount(raw) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    s = str(raw).replace("\u00a0", "").replace(" ", "").replace(",", ".")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return None
    try:
        val = float(m.group())
    except ValueError:
        return None
    if not (val >= 0) or val > 10_000_000:
        return None
    return round(val, 2)


def _clean_unp(raw) -> str | None:
    if raw is None:
        return None
    digits = re.sub(r"\D", "", str(raw))
    # УНП в Беларуси — 9 цифр (у физлиц тоже 9-значный учетный номер)
    return digits if len(digits) == 9 else None


def parse_qr_text(raw: str) -> dict:
    """Разбирает строку QR-кода: ссылку СКНО или произвольный текст чека.

    Возвращает словарь с ключами skno, raw, date, time, datetime, amount, unp, shop,
    params (сырые query-параметры строки). Если строка пустая — {}.
    """
    text = str(raw or "").strip()
    if not text:
        return {}
    low = text.lower()
    is_skno = any(marker in low for marker in SKNO_MARKERS)
    params: dict[str, str] = {}
    try:
        parts = urlsplit(text if "://" in text else ("https://" + text if "?" in text else ""))
        query = parts.query
        if not query and "&" in text and "=" in text:
            query = text
        for k, v in parse_qsl(query, keep_blank_values=False):
            params.setdefault(k.strip().lower(), v.strip())
    except Exception:
        params = {}

    def pick(keys: set[str]) -> str | None:
        for k in keys:
            if k in params and str(params[k]).strip():
                return str(params[k]).strip()
        return None

    raw_date = pick(_DATE_KEYS)
    date, time = _parse_datetime(raw_date)
    if date is None and time is None:
        # дата/время могут быть в пути URL (например /check/2026-12-30/12:34)
        date, time = _parse_datetime(text)
    if time is None and raw_date:
        _, time = _parse_datetime(raw_date)

    amount = _parse_amount(pick(_AMOUNT_KEYS))
    if amount is None:
        m = _AMOUNT_TEXT_RE.search(text)
        if m:
            amount = _parse_amount(m.group(1))

    unp = _clean_unp(pick(_UNP_KEYS)) or None
    if unp is None:
        m = _UNP_RE.search(text)
        if m:
            unp = m.group(1)

    shop = pick(_SHOP_KEYS)
    if shop:
        shop = " ".join(shop.split())[:120]

    return {
        "skno": is_skno,
        "raw": text[:1000],
        "date": date,
        "time": time,
        "datetime": f"{date}T{time}" if date and time else None,
        "amount": amount,
        "unp": unp,
        "shop": shop,
        "params": params,
    }


def _detect_qr_texts(image_bytes: bytes) -> list[str]:
    """Находит все QR-коды на изображении через cv2.QRCodeDetector."""
    import cv2  # ленивый импорт
    import numpy as np  # ленивый импорт (зависимость opencv)

    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        return []
    detector = cv2.QRCodeDetector()
    texts: list[str] = []
    try:
        ok, decoded, _points, _straight = detector.detectAndDecodeMulti(img)
        if ok and decoded:
            texts.extend([str(t).strip() for t in decoded if t and str(t).strip()])
    except Exception:
        pass
    if not texts:
        try:
            data, _points, _straight = detector.detectAndDecode(img)
            if data and str(data).strip():
                texts.append(str(data).strip())
        except Exception:
            pass
    return texts


def extract_qr_data(image_bytes: bytes) -> dict:
    """Декодирует изображение и возвращает разобранные данные QR-кода (или {})."""
    if not image_bytes:
        return {}
    try:
        texts = _detect_qr_texts(image_bytes)
    except Exception:
        # cv2/numpy не установлены или картинка битая — чек всё равно попробуем через OCR
        return {}
    if not texts:
        return {}
    metas = [parse_qr_text(t) for t in texts]
    for meta in metas:
        if meta.get("skno"):
            return meta
    return metas[0]


# --- OCR ---

_ocr_engine = None
_ocr_lock = threading.Lock()


def _get_ocr_engine():
    """Ленивая потокобезопасная инициализация RapidOCR."""
    global _ocr_engine
    if _ocr_engine is None:
        with _ocr_lock:
            if _ocr_engine is None:
                try:
                    from rapidocr_onnxruntime import RapidOCR
                except Exception as exc:
                    raise ReceiptOCRNotConfigured(
                        "rapidocr-onnxruntime не установлен или недоступен в этом окружении "
                        "(установите зависимости backend/requirements.txt)"
                    ) from exc
                try:
                    _ocr_engine = RapidOCR()
                except Exception as exc:
                    raise ReceiptOCRError(f"Не удалось инициализировать RapidOCR: {exc}") from exc
    return _ocr_engine


def _ocr_result_to_lines(raw_result) -> list[tuple[tuple[float, float], str]]:
    """Приводит ответ RapidOCR к списку (координата_верх_лево, текст)."""
    result = raw_result
    if isinstance(result, tuple) and len(result) == 2 and not isinstance(result[0], str):
        result = result[0]
    if result is None:
        return []
    # RapidOCR v2 может вернуть объект с .txts/.boxes (или словарь)
    txts = getattr(result, "txts", None)
    boxes = getattr(result, "boxes", None)
    if txts is not None:
        items = []
        for i, text in enumerate(txts):
            box = boxes[i] if boxes is not None and i < len(boxes) else None
            items.append((box, text))
    elif isinstance(result, dict):
        items = list(zip(result.get("boxes") or [], result.get("txts") or []))
    elif isinstance(result, (list, tuple)):
        items = []
        for entry in result:
            if isinstance(entry, str):
                items.append((None, entry))
            elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
                box, text = entry[0], entry[1]
                if isinstance(text, str):
                    items.append((box, text))
    else:
        items = []
    lines: list[tuple[tuple[float, float], str]] = []
    for box, text in items:
        text = str(text or "").strip()
        if not text:
            continue
        pos = (0.0, 0.0)
        try:
            if box is not None:
                xs = [float(p[0]) for p in box]
                ys = [float(p[1]) for p in box]
                pos = (min(ys), min(xs))
        except Exception:
            pos = (0.0, 0.0)
        lines.append((pos, text))
    return lines


def _join_ocr_lines(lines: list[tuple[tuple[float, float], str]]) -> str:
    if not lines:
        return ""
    # Сортировка сверху вниз; близкие по высоте строки — слева направо.
    ordered = sorted(lines, key=lambda item: (round(item[0][0] / 8.0), item[0][1]))
    return "\n".join(text for _pos, text in ordered)


def extract_text_ocr(image_bytes: bytes) -> str:
    """Распознаёт текст с кассовой ленты (ленивый RapidOCR). Пустой текст, если ничего не найдено."""
    if not image_bytes:
        raise ReceiptOCRError("Пустое изображение")
    engine = _get_ocr_engine()
    try:
        raw_result = engine(image_bytes)
    except Exception as exc:
        raise ReceiptOCRError(f"Ошибка OCR: {exc}") from exc
    return _join_ocr_lines(_ocr_result_to_lines(raw_result))


__all__ = [
    "ALLOWED_IMAGE_EXTENSIONS",
    "MAX_IMAGE_BYTES",
    "ReceiptOCRError",
    "ReceiptOCRNotConfigured",
    "extract_qr_data",
    "extract_text_ocr",
    "parse_qr_text",
]
