"""Синхронизация бота и PWA: дельта-протокол с монотонной ревизией (rev).

Модель (см. план «бот = сервер синхронизации»):
- SQLite бота — единственный источник правды; PWA — офлайн-клиент с кэшем в localStorage.
- Один вызов POST /sync = push грязных записей + pull дельты «всё, что изменилось после base_rev».
- Конфликты: «побеждает последняя запись, доехавшая до сервера» (для персонального
  органайзера этого достаточно; CRDT/векторные часы избыточны).
- Идемпотентность: запись принимается только если её содержимое отличается от хранимого,
  поэтому повторный push с тем же содержимым не создаёт новых ревизий (защита от обрывов связи).
- Удаления — мягкие (deleted_at, «надгробия»); физически записи удаляются через TOMBSTONE_TTL_DAYS,
  а gc_watermark сообщает клиентам, что дельта ниже этого порога недостоверна (нужен full-снимок).

Формат времени:
- В API (PWA <-> сервер) — всегда UTC ISO с суффиксом «Z» (часы телефона могут ошибаться,
  поэтому сравнение между устройствами не используется вообще: arbiter — rev сервера).
- В таблицах бота — локальные ISO-строки без смещения (как заведено в боте);
  конвертация выполняется на границе мапперов через часовой пояс пользователя.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable

# Корень проекта — чтобы импортировать shared.products (нормализация имён продуктов).
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from shared.products import norm as norm_name  # noqa: E402

log = logging.getLogger("smartlife.sync")

# Сущности протокола: имя в JSON (как в localStorage PWA) -> таблица SQLite.
ENTITIES: dict[str, str] = {
    "tasks": "tasks",
    "shopping": "shopping",
    "meals": "meals",
    "expenses": "expenses",
    "userProducts": "user_products",
}

TOMBSTONE_TTL_DAYS = 90

# on_task_changed(user_id, task_id, title, remind_at_local|None, done) — перепланирование напоминаний.
TaskChangeCallback = Callable[[int, int, str, str | None, bool], Awaitable[None]]


# --- время ---

def _parse_dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    txt = raw.strip()
    if txt.endswith(("Z", "z")):
        txt = txt[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(txt.replace(" ", "T"))
    except ValueError:
        return None


def local_col_to_utc(raw: Any, tz) -> str | None:
    """Локальная колонка SQLite (naive или с поясом) -> UTC ISO «...Z» для API."""
    dt = _parse_dt(raw)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_to_local_col(raw: Any, tz) -> str | None:
    """UTC ISO из API -> локальная naive-строка для колонок бота."""
    dt = _parse_dt(raw)
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_UTC)
    return dt.astimezone(tz).replace(microsecond=0, tzinfo=None).isoformat()


from datetime import timezone as _timezone  # noqa: E402

_UTC = _timezone.utc


def now_utc_iso() -> str:
    return datetime.now(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json(obj: Any) -> str:
    """Канонличный JSON: ключи отсортированы, без пробелов — для хэшей и сравнений."""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def content_hash(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


# --- нормализация входящих записей (единая для сравнения «принято/отклонено») ---

def _s(raw: Any, limit: int) -> str:
    return " ".join(str(raw or "").split())[:limit]


def _num(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def _int(raw: Any) -> int | None:
    v = _num(raw)
    return int(v) if v is not None else None


def _bool(raw: Any) -> bool:
    return raw is True or raw == 1 or (isinstance(raw, str) and raw.lower() in ("1", "true"))


def sanitize_record(entity: str, rec: Any) -> dict[str, Any] | None:
    """JSON-запись из PWA -> нормализованный словарь бизнес-полей (или None, если мусорная).

    Результат сравнивается с dict, построенным из строки SQLite тем же набором полей,
    поэтому сравнение словарей эквивалентно сравнению содержимого.
    """
    if not isinstance(rec, dict):
        return None
    rid = " ".join(str(rec.get("id") or "").split())[:64]
    if not rid:
        return None
    out: dict[str, Any] = {"uid": rid}
    if entity == "tasks":
        title = _s(rec.get("title"), 500)
        if not title:
            return None
        out.update({
            "title": title,
            "done": 1 if _bool(rec.get("done")) else 0,
            "reminded": 1 if _bool(rec.get("reminded")) else 0,
            "reminder_utc": rec.get("reminderAt") if isinstance(rec.get("reminderAt"), str) else None,
            "created_utc": rec.get("createdAt") if isinstance(rec.get("createdAt"), str) else None,
        })
    elif entity == "shopping":
        title = _s(rec.get("title") or rec.get("name"), 300)
        if not title:
            return None
        qty = _num(rec.get("qty"))
        out.update({
            "title": title,
            "qty": qty if qty is not None and qty > 0 else 1.0,
            "unit": _s(rec.get("unit"), 16) or "шт",
            "store": _s(rec.get("store"), 80) or None,
            "price_kopeks": max(0, _int(rec.get("estKop")) or 0),
            "bought": 1 if _bool(rec.get("bought")) else 0,
            "created_utc": rec.get("createdAt") if isinstance(rec.get("createdAt"), str) else None,
        })
    elif entity == "meals":
        title = _s(rec.get("title"), 300)
        at = rec.get("at") if isinstance(rec.get("at"), str) else None
        if not title and not at:
            return None
        items = rec.get("items")
        if not isinstance(items, list):
            items = []
        items = [it for it in items[:50] if isinstance(it, dict)]
        out.update({
            "meal_type": _s(rec.get("mealType") or rec.get("meal"), 40) or "Перекус",
            "title": title or "Приём пищи",
            "items": items,
            "estimate": 1 if _bool(rec.get("estimate")) else 0,
            "at_utc": at,
        })
    elif entity == "expenses":
        kop = _int(rec.get("amountKop"))
        if kop is None or kop <= 0:
            return None
        out.update({
            "amount_kopeks": kop,
            "category": _s(rec.get("category"), 60) or "Другое",
            "store": _s(rec.get("store"), 80) or None,
            "note": _s(rec.get("note") or rec.get("title"), 200) or None,
            "at_utc": rec.get("at") if isinstance(rec.get("at"), str) else None,
        })
    elif entity == "userProducts":
        name = _s(rec.get("name"), 120)
        if not name:
            return None
        per = rec.get("per100") if isinstance(rec.get("per100"), dict) else {}
        aliases = rec.get("aliases") if isinstance(rec.get("aliases"), list) else []
        aliases = [" ".join(str(a or "").split())[:60] for a in aliases[:20] if _s(a, 60)]
        out.update({"name": name, "per100": {k: (_num(v) or 0) for k, v in per.items() if _num(v) is not None},
                    "aliases": aliases})
    else:
        return None
    return out


PER100_KEYS = {  # ключ веб-per100 -> (колонка, обязательность)
    "kcal": "kcal", "p": "protein", "f": "fat", "c": "carbs", "fib": "fiber",
    "C": "vit_c", "D": "vit_d", "B12": "vit_b12", "Fe": "iron",
}


class SyncService:
    """Серверная логика синхронизации. HTTP-слой (sync_api.py) только аутентифицирует и вызывает sync()."""

    def __init__(self, storage, tz, on_task_changed: TaskChangeCallback | None = None):
        self.storage = storage
        self.tz = tz
        self._on_task_changed = on_task_changed
        self._locks: dict[int, asyncio.Lock] = {}

    def _lock(self, user_id: int) -> asyncio.Lock:
        if user_id not in self._locks:
            self._locks[user_id] = asyncio.Lock()
        return self._locks[user_id]

    # --- строка SQLite -> веб-запись ---

    def row_to_web(self, entity: str, row) -> dict[str, Any]:
        tz = self.tz
        base: dict[str, Any] = {"id": row["uid"] or str(row["id"]), "updatedAt": local_col_to_utc(row["updated_at"], tz)}
        if entity == "tasks":
            base.update({
                "title": row["title"], "done": bool(row["done"]), "reminded": bool(row["reminded"]),
                "reminderAt": local_col_to_utc(row["remind_at"], tz),
                "createdAt": local_col_to_utc(row["created_at"], tz),
            })
        elif entity == "shopping":
            base.update({
                "title": row["name"], "qty": row["qty"], "unit": row["unit"],
                "store": row["store"], "estKop": row["price_kopeks"],
                "bought": bool(row["bought"]),
                "createdAt": local_col_to_utc(row["created_at"], tz),
            })
        elif entity == "meals":
            payload = None
            if row["payload"]:
                try:
                    parsed = json.loads(row["payload"])
                    if isinstance(parsed, dict):
                        payload = parsed
                except ValueError:
                    payload = None
            if payload is None:
                items = [{
                    "name": row["title"], "grams": row["grams"], "kcal": row["calories"],
                    "p": row["protein"], "f": row["fat"], "c": row["carbs"],
                }]
                payload = {"mealType": row["meal_type"], "title": row["title"], "items": items,
                           "estimate": bool(row["ai_estimated"]),
                           "at": local_col_to_utc(row["eaten_at"], tz)}
            payload = dict(payload)
            payload["id"] = base["id"]
            payload["updatedAt"] = base["updatedAt"]
            return payload
        elif entity == "expenses":
            base.update({
                "amountKop": row["amount_kopeks"], "category": row["category"],
                "store": row["store"], "note": row["title"],
                "at": local_col_to_utc(row["spent_at"], tz),
            })
        elif entity == "userProducts":
            per = {}
            for web_key, col in PER100_KEYS.items():
                v = row[col]
                if v:
                    per[web_key] = v
            try:
                aliases = [a for a in (row["aliases"] or "").split("|") if a]
            except Exception:
                aliases = []
            base.update({"name": row["name"], "per100": per, "aliases": aliases})
        return base

    def _stored_content(self, entity: str, row) -> dict[str, Any]:
        """Бизнес-содержимое строки в том же виде, что и sanitize_record (для сравнения)."""
        web = self.row_to_web(entity, row)
        clean = {k: v for k, v in web.items() if k not in ("id", "updatedAt")}
        if entity == "meals":
            items = clean.get("items") if isinstance(clean.get("items"), list) else []
            clean = {
                "meal_type": _s(clean.get("mealType"), 40) or "Перекус",
                "title": _s(clean.get("title"), 300) or "Приём пищи",
                "items": [it for it in items[:50] if isinstance(it, dict)],
                "estimate": 1 if _bool(clean.get("estimate")) else 0,
                "at_utc": clean.get("at") if isinstance(clean.get("at"), str) else None,
            }
        elif entity == "tasks":
            clean = {
                "title": _s(clean.get("title"), 500), "done": 1 if _bool(clean.get("done")) else 0,
                "reminded": 1 if _bool(clean.get("reminded")) else 0,
                "reminder_utc": clean.get("reminderAt"), "created_utc": clean.get("createdAt"),
            }
        elif entity == "shopping":
            clean = {
                "title": _s(clean.get("title"), 300), "qty": _num(clean.get("qty")) or 1.0,
                "unit": _s(clean.get("unit"), 16) or "шт", "store": _s(clean.get("store"), 80) or None,
                "price_kopeks": max(0, _int(clean.get("estKop")) or 0),
                "bought": 1 if _bool(clean.get("bought")) else 0,
                "created_utc": clean.get("createdAt"),
            }
        elif entity == "expenses":
            clean = {
                "amount_kopeks": _int(clean.get("amountKop")), "category": _s(clean.get("category"), 60) or "Другое",
                "store": _s(clean.get("store"), 80) or None, "note": _s(clean.get("note"), 200) or None,
                "at_utc": clean.get("at") if isinstance(clean.get("at"), str) else None,
            }
        elif entity == "userProducts":
            clean = {"name": _s(clean.get("name"), 120),
                     "per100": {k: (_num(v) or 0) for k, v in (clean.get("per100") or {}).items() if _num(v) is not None},
                     "aliases": [_s(a, 60) for a in (clean.get("aliases") or []) if _s(a, 60)][:20]}
        return clean

    # --- приём записей (push) ---

    async def _apply_records(self, user_id: int, entity: str, records: list, now_local: str,
                             base_rev: int | None = None) -> int:
        table = ENTITIES[entity]
        db = self.storage.db
        changed = 0
        for rec in records:
            clean = sanitize_record(entity, rec)
            if clean is None:
                continue
            uid = clean["uid"]
            if entity == "tasks":
                async with db.execute(
                    "SELECT * FROM tasks WHERE user_id=? AND (uid=? OR web_id=?)"
                    " ORDER BY (uid=?) DESC LIMIT 1", (user_id, uid, uid, uid)
                ) as cur:
                    row = await cur.fetchone()
            elif entity == "userProducts":
                nn = norm_name(clean["name"])
                if not nn:
                    continue
                # Ищем и по uid, и по нормализованному имени (оно уникально в таблице):
                # так правка продукта, созданного ботом или старым клиентом, обновляет ту же строку.
                async with db.execute(
                    "SELECT * FROM user_products WHERE user_id=? AND (uid=? OR normalized_name=?)"
                    " ORDER BY (uid=?) DESC LIMIT 1", (user_id, uid, nn, uid)
                ) as cur:
                    row = await cur.fetchone()
            else:
                async with db.execute(
                    f"SELECT * FROM {table} WHERE user_id=? AND uid=?", (user_id, uid)
                ) as cur:
                    row = await cur.fetchone()
            # Надгробие новее курсора клиента: запись удалена (возможно, с другого устройства),
            # а клиент прислал устаревшую правку — не воскрешаем, он получит надгробие в дельте.
            if (row is not None and row["deleted_at"] is not None
                    and (base_rev or 0) < int(row["rev"] or 0)):
                continue
            same_content = (row is not None
                            and self._stored_content(entity, row) == self._content_from_clean(entity, clean))
            # Для userProducts строка с тем же именем, но другим/пустым uid — это ещё не
            # «та же запись» для клиента: её нужно обновить и усыновить uid клиента.
            if same_content and not (entity == "userProducts" and (row["uid"] or "") != uid):
                continue  # содержимое не изменилось — идемпотентный повтор, ревизию не плодим
            rev = await self.storage.bump_rev(user_id)
            if row is None:
                row_id = await self._insert_row(entity, user_id, clean, rev, now_local)
            else:
                row_id = int(row["id"])
                await self._update_row(entity, user_id, row, clean, rev, now_local)
            changed += 1
            if entity == "tasks" and self._on_task_changed is not None:
                try:
                    await self._on_task_changed(
                        user_id, row_id, clean["title"],
                        utc_to_local_col(clean["reminder_utc"], self.tz), bool(clean["done"]),
                    )
                except Exception:
                    log.exception("Не удалось перепланировать напоминание после синхронизации (task_id=%s)", row_id)
        return changed

    def _content_from_clean(self, entity: str, clean: dict[str, Any]) -> dict[str, Any]:
        """sanitize_record-словарь -> тот же формат, что и _stored_content (приведение времени)."""
        if entity == "tasks":
            return {
                "title": clean["title"], "done": clean["done"], "reminded": clean["reminded"],
                "reminder_utc": utc_to_local_col(clean["reminder_utc"], self.tz) and
                                  local_col_to_utc(utc_to_local_col(clean["reminder_utc"], self.tz), self.tz),
                "created_utc": clean["created_utc"] and local_col_to_utc(
                    utc_to_local_col(clean["created_utc"], self.tz), self.tz),
            }
        if entity == "shopping":
            return {
                "title": clean["title"], "qty": clean["qty"], "unit": clean["unit"],
                "store": clean["store"], "price_kopeks": clean["price_kopeks"], "bought": clean["bought"],
                "created_utc": clean["created_utc"] and local_col_to_utc(
                    utc_to_local_col(clean["created_utc"], self.tz), self.tz),
            }
        if entity == "expenses":
            return {
                "amount_kopeks": clean["amount_kopeks"], "category": clean["category"],
                "store": clean["store"], "note": clean["note"],
                "at_utc": clean["at_utc"] and local_col_to_utc(utc_to_local_col(clean["at_utc"], self.tz), self.tz),
            }
        if entity == "userProducts":
            return {k: v for k, v in clean.items() if k != "uid"}
        # meals: at_utc сравниваем как есть (payload хранит исходную строку клиента)
        return {
            "meal_type": clean["meal_type"], "title": clean["title"], "items": clean["items"],
            "estimate": clean["estimate"], "at_utc": clean["at_utc"],
        }

    async def _insert_row(self, entity: str, user_id: int, clean: dict, rev: int, now_local: str) -> int:
        db = self.storage.db
        if entity == "tasks":
            remind_local = utc_to_local_col(clean["reminder_utc"], self.tz)
            created_local = utc_to_local_col(clean["created_utc"], self.tz) or now_local
            cur = await db.execute(
                "INSERT INTO tasks(user_id, title, done, remind_at, reminded, created_at, source, web_id, uid,"
                " updated_at, rev) VALUES(?,?,?,?,?,?,'web',?,?,?,?)",
                (user_id, clean["title"], clean["done"], remind_local, clean["reminded"], created_local,
                 clean["uid"], clean["uid"], now_local, rev),
            )
        elif entity == "shopping":
            created_local = utc_to_local_col(clean["created_utc"], self.tz) or now_local
            cur = await db.execute(
                "INSERT INTO shopping(user_id, name, qty, unit, bought, created_at, store, price_kopeks,"
                " uid, updated_at, rev) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (user_id, clean["title"], clean["qty"], clean["unit"], clean["bought"], created_local,
                 clean["store"], clean["price_kopeks"], clean["uid"], now_local, rev),
            )
        elif entity == "meals":
            eaten_local = utc_to_local_col(clean["at_utc"], self.tz) or now_local
            items = clean["items"]
            grams = sum(_num(it.get("grams")) or 0 for it in items) or None
            kcal = sum(_num(it.get("kcal")) or 0 for it in items) or None
            protein = sum(_num(it.get("p")) or 0 for it in items) or None
            fat = sum(_num(it.get("f")) or 0 for it in items) or None
            carbs = sum(_num(it.get("c")) or 0 for it in items) or None
            payload = {"mealType": clean["meal_type"], "title": clean["title"], "items": items,
                       "estimate": bool(clean["estimate"]), "at": clean["at_utc"]}
            cur = await db.execute(
                "INSERT INTO meals(user_id, meal_type, title, grams, calories, protein, fat, carbs,"
                " ai_estimated, eaten_at, payload, uid, updated_at, rev) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (user_id, clean["meal_type"], clean["title"], grams, kcal, protein, fat, carbs,
                 clean["estimate"], eaten_local, json.dumps(payload, ensure_ascii=False),
                 clean["uid"], now_local, rev),
            )
        elif entity == "expenses":
            spent_local = utc_to_local_col(clean["at_utc"], self.tz) or now_local
            cur = await db.execute(
                "INSERT INTO expenses(user_id, amount_kopeks, category, store, title, spent_at, uid,"
                " updated_at, rev) VALUES(?,?,?,?,?,?,?,?,?)",
                (user_id, clean["amount_kopeks"], clean["category"], clean["store"], clean["note"],
                 spent_local, clean["uid"], now_local, rev),
            )
        elif entity == "userProducts":
            nn = norm_name(clean["name"])
            if not nn:
                return 0
            per = clean["per100"]
            created_local = now_local
            await db.execute(
                "INSERT INTO user_products(user_id, name, normalized_name, aliases, kcal, protein, fat, carbs,"
                " fiber, vit_c, vit_d, vit_b12, iron, created_at, updated_at, uid, rev)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(user_id, normalized_name) DO UPDATE SET"
                " name=excluded.name, aliases=excluded.aliases, kcal=excluded.kcal, protein=excluded.protein,"
                " fat=excluded.fat, carbs=excluded.carbs, fiber=excluded.fiber, vit_c=excluded.vit_c,"
                " vit_d=excluded.vit_d, vit_b12=excluded.vit_b12, iron=excluded.iron,"
                " updated_at=excluded.updated_at, deleted_at=NULL, uid=excluded.uid, rev=excluded.rev",
                (user_id, clean["name"], nn, "|".join(clean["aliases"]),
                 per.get("kcal", 0), per.get("p", 0), per.get("f", 0), per.get("c", 0),
                 per.get("fib", 0), per.get("C", 0), per.get("D", 0), per.get("B12", 0), per.get("Fe", 0),
                 created_local, now_local, clean["uid"], rev),
            )
            await db.commit()
            async with db.execute(
                "SELECT id FROM user_products WHERE user_id=? AND normalized_name=?", (user_id, nn)
            ) as cur2:
                found = await cur2.fetchone()
            return int(found["id"]) if found else 0
        else:
            return 0
        await db.commit()
        return int(cur.lastrowid) if cur.lastrowid else 0

    async def _update_row(self, entity: str, user_id: int, row, clean: dict, rev: int, now_local: str) -> None:
        db = self.storage.db
        row_id = int(row["id"])
        if entity == "tasks":
            remind_local = utc_to_local_col(clean["reminder_utc"], self.tz)
            reminded = clean["reminded"]
            if (row["remind_at"] or None) != (remind_local or None):
                reminded = 0  # время напоминания изменилось — напоминание снова активно
            await db.execute(
                "UPDATE tasks SET title=?, done=?, reminded=?, remind_at=?, updated_at=?, rev=?,"
                " deleted_at=NULL, web_id=COALESCE(web_id, ?) WHERE id=?",
                (clean["title"], clean["done"], reminded, remind_local, now_local, rev, clean["uid"], row_id),
            )
        elif entity == "shopping":
            await db.execute(
                "UPDATE shopping SET name=?, qty=?, unit=?, bought=?, store=?, price_kopeks=?,"
                " updated_at=?, rev=?, deleted_at=NULL WHERE id=?",
                (clean["title"], clean["qty"], clean["unit"], clean["bought"], clean["store"],
                 clean["price_kopeks"], now_local, rev, row_id),
            )
        elif entity == "meals":
            items = clean["items"]
            grams = sum(_num(it.get("grams")) or 0 for it in items) or None
            kcal = sum(_num(it.get("kcal")) or 0 for it in items) or None
            protein = sum(_num(it.get("p")) or 0 for it in items) or None
            fat = sum(_num(it.get("f")) or 0 for it in items) or None
            carbs = sum(_num(it.get("c")) or 0 for it in items) or None
            eaten_local = utc_to_local_col(clean["at_utc"], self.tz) or row["eaten_at"]
            payload = {"mealType": clean["meal_type"], "title": clean["title"], "items": items,
                       "estimate": bool(clean["estimate"]), "at": clean["at_utc"]}
            await db.execute(
                "UPDATE meals SET meal_type=?, title=?, grams=?, calories=?, protein=?, fat=?, carbs=?,"
                " ai_estimated=?, eaten_at=?, payload=?, updated_at=?, rev=?, deleted_at=NULL WHERE id=?",
                (clean["meal_type"], clean["title"], grams, kcal, protein, fat, carbs, clean["estimate"],
                 eaten_local, json.dumps(payload, ensure_ascii=False), now_local, rev, row_id),
            )
        elif entity == "expenses":
            spent_local = utc_to_local_col(clean["at_utc"], self.tz) or row["spent_at"]
            await db.execute(
                "UPDATE expenses SET amount_kopeks=?, category=?, store=?, title=?, spent_at=?,"
                " updated_at=?, rev=?, deleted_at=NULL WHERE id=?",
                (clean["amount_kopeks"], clean["category"], clean["store"], clean["note"], spent_local,
                 now_local, rev, row_id),
            )
        elif entity == "userProducts":
            per = clean["per100"]
            nn = norm_name(clean["name"])
            await db.execute(
                "UPDATE user_products SET name=?, normalized_name=?, uid=?, aliases=?, kcal=?, protein=?,"
                " fat=?, carbs=?, fiber=?, vit_c=?, vit_d=?, vit_b12=?, iron=?, updated_at=?, rev=?,"
                " deleted_at=NULL WHERE user_id=? AND id=?",
                (clean["name"], nn, clean["uid"], "|".join(clean["aliases"]), per.get("kcal", 0),
                 per.get("p", 0), per.get("f", 0), per.get("c", 0), per.get("fib", 0), per.get("C", 0),
                 per.get("D", 0), per.get("B12", 0), per.get("Fe", 0), now_local, rev, user_id, row_id),
            )
        await db.commit()

    # --- надгробия от клиента ---

    async def _apply_tombstones(self, user_id: int, tombstones: dict, now_local: str) -> int:
        db = self.storage.db
        changed = 0
        if not isinstance(tombstones, dict):
            return 0
        for entity, items in tombstones.items():
            if entity not in ENTITIES or not isinstance(items, dict):
                continue
            table = ENTITIES[entity]
            for uid, _at in items.items():
                uid = " ".join(str(uid or "").split())[:64]
                if not uid:
                    continue
                if entity == "tasks":
                    async with db.execute(
                        f"SELECT id FROM {table} WHERE user_id=? AND (uid=? OR web_id=?) AND deleted_at IS NULL",
                        (user_id, uid, uid),
                    ) as cur:
                        row = await cur.fetchone()
                else:
                    async with db.execute(
                        f"SELECT id FROM {table} WHERE user_id=? AND uid=? AND deleted_at IS NULL",
                        (user_id, uid),
                    ) as cur:
                        row = await cur.fetchone()
                if row is None:
                    continue
                rev = await self.storage.bump_rev(user_id)
                await db.execute(
                    f"UPDATE {table} SET deleted_at=?, updated_at=?, rev=? WHERE id=?",
                    (now_local, now_local, rev, row["id"]),
                )
                await db.commit()
                changed += 1
                if entity == "tasks" and self._on_task_changed is not None:
                    try:
                        await self._on_task_changed(user_id, int(row["id"]), "", None, True)
                    except Exception:
                        log.exception("Отмена напоминания после tombstone не удалась (task_id=%s)", row["id"])
        return changed

    # --- GC надгробий ---

    async def _gc(self, user_id: int) -> None:
        db = self.storage.db
        cutoff = (datetime.now(self.tz) - timedelta(days=TOMBSTONE_TTL_DAYS)).replace(microsecond=0).isoformat()
        max_rev = 0
        for table in ENTITIES.values():
            async with db.execute(
                f"SELECT MAX(rev) AS m FROM {table} WHERE user_id=? AND deleted_at IS NOT NULL AND deleted_at<?",
                (user_id, cutoff),
            ) as cur:
                row = await cur.fetchone()
            m = int(row["m"] or 0) if row else 0
            if m > max_rev:
                max_rev = m
            await db.execute(
                f"DELETE FROM {table} WHERE user_id=? AND deleted_at IS NOT NULL AND deleted_at<?",
                (user_id, cutoff),
            )
        if max_rev:
            await db.execute(
                "INSERT INTO sync_state(user_id, rev, gc_watermark) VALUES(?,?,?)"
                " ON CONFLICT(user_id) DO UPDATE SET gc_watermark=MAX(gc_watermark, excluded.gc_watermark)",
                (user_id, 0, max_rev),
            )
        await db.commit()

    # --- дельта / полный снимок ---

    async def _delta(self, user_id: int, base_rev: int) -> dict[str, Any]:
        db = self.storage.db
        changes: dict[str, list] = {}
        tombstones: dict[str, dict] = {}
        for entity, table in ENTITIES.items():
            async with db.execute(
                f"SELECT * FROM {table} WHERE user_id=? AND rev>? ORDER BY id", (user_id, base_rev)
            ) as cur:
                rows = await cur.fetchall()
            live = [self.row_to_web(entity, r) for r in rows if r["deleted_at"] is None]
            if live:
                changes[entity] = live
            for r in rows:
                if r["deleted_at"] is not None:
                    uid = r["uid"] or str(r["id"])
                    prev = tombstones.get(entity, {})
                    prev[uid] = local_col_to_utc(r["updated_at"], self.tz) or now_utc_iso()
                    tombstones[entity] = prev
        profile = await self.storage.get_profile(user_id)
        return {"changes": changes, "tombstones": tombstones, "profile": profile}

    async def full_snapshot(self, user_id: int) -> dict[str, Any]:
        db = self.storage.db
        changes: dict[str, list] = {}
        for entity, table in ENTITIES.items():
            async with db.execute(
                f"SELECT * FROM {table} WHERE user_id=? AND deleted_at IS NULL ORDER BY id", (user_id,)
            ) as cur:
                rows = await cur.fetchall()
            if rows:
                changes[entity] = [self.row_to_web(entity, r) for r in rows]
        profile = await self.storage.get_profile(user_id)
        return {"changes": changes, "tombstones": {}, "profile": profile}

    # --- главный вход ---

    async def sync(self, user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Обработка POST /sync. Возвращает готовый JSON-ответ (или raises SyncError)."""
        if not isinstance(payload, dict):
            raise SyncError("payload должен быть объектом", 400)
        async with self._lock(user_id):
            state = await self.storage.get_sync_state(user_id)
            await self._gc(user_id)
            state = await self.storage.get_sync_state(user_id)  # после GC watermark мог вырасти

            base_raw = payload.get("base_rev")
            base_rev = int(base_raw) if isinstance(base_raw, (int, float)) else None
            now_local = datetime.now(self.tz).replace(microsecond=0).isoformat()

            full = False
            if base_rev is None or base_rev < state["gc_watermark"]:
                full = True
            elif base_rev > state["rev"]:
                # Курсор клиента «из будущего» (например, БД сервера пересоздана):
                # дельта по такому base_rev была бы пустой и клиент застрял бы со старыми данными.
                full = True

            changes_in = payload.get("changes") if isinstance(payload.get("changes"), dict) else {}
            for entity in ENTITIES:
                recs = changes_in.get(entity)
                if isinstance(recs, list) and recs:
                    await self._apply_records(user_id, entity, recs, now_local, base_rev)
            await self._apply_tombstones(user_id, payload.get("tombstones"), now_local)

            # профиль: клиент всегда присылает текущий; сервер принимает, если содержимое отличается
            profile_out = None
            incoming_profile = payload.get("profile")
            if isinstance(incoming_profile, dict) and incoming_profile:
                stored = await self.storage.get_profile(user_id)
                incoming_hash = content_hash(incoming_profile)
                base_prof = payload.get("base_profile_rev")
                base_prof = int(base_prof) if isinstance(base_prof, (int, float)) else 0
                # Устаревший или новый клиент (не видел текущий профиль) не затирает его.
                if stored is None or (stored["hash"] != incoming_hash and base_prof >= stored["rev"]):
                    rev = await self.storage.bump_rev(user_id)
                    await self.storage.save_profile(user_id, canonical_json(incoming_profile),
                                                    incoming_hash, now_local, rev)

            state = await self.storage.get_sync_state(user_id)
            base_profile_rev = payload.get("base_profile_rev")
            base_profile_rev = int(base_profile_rev) if isinstance(base_profile_rev, (int, float)) else None
            if full:
                snap = await self.full_snapshot(user_id)
                prof = snap["profile"]
                if prof is not None:
                    profile_out = {"data": prof["data"], "rev": prof["rev"]}
                return {"rev": state["rev"], "profile_rev": state["profile_rev"], "full": True,
                        "changes": snap["changes"], "tombstones": {}, "profile": profile_out}

            delta = await self._delta(user_id, base_rev if base_rev is not None else 0)
            prof = delta["profile"]
            if prof is not None and (base_profile_rev is None or prof["rev"] > base_profile_rev):
                profile_out = {"data": prof["data"], "rev": prof["rev"]}
            return {"rev": state["rev"], "profile_rev": state["profile_rev"], "full": False,
                    "changes": delta["changes"], "tombstones": delta["tombstones"], "profile": profile_out}


class SyncError(Exception):
    """Ошибка синхронизации с HTTP-кодом для слоя sync_api."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status
        self.message = message


def new_uid() -> str:
    return uuid.uuid4().hex