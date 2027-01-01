"""Хранилище бота: SQLite (aiosqlite).

Деньги — в целых копейках (как и в веб-приложении), чтобы не было ошибок округления.
Время — локальные ISO-строки в часовом поясе пользователя (по умолчанию Europe/Minsk).
"""
from __future__ import annotations

import re
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import aiosqlite

# Корень проекта — чтобы импортировать общий модуль shared.products (единый справочник).
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from shared.products import norm as norm_name  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id    INTEGER PRIMARY KEY,
    username   TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    title      TEXT NOT NULL,
    done       INTEGER NOT NULL DEFAULT 0,
    remind_at  TEXT,
    reminded   INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    source     TEXT NOT NULL DEFAULT 'bot',
    web_id     TEXT,
    uid        TEXT,
    updated_at TEXT,
    deleted_at TEXT,
    rev        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tasks_user ON tasks(user_id, done);
CREATE TABLE IF NOT EXISTS shopping (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    name         TEXT NOT NULL,
    qty          REAL NOT NULL DEFAULT 1,
    unit         TEXT NOT NULL DEFAULT 'шт',
    bought       INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    store        TEXT,
    price_kopeks INTEGER,
    uid          TEXT,
    updated_at   TEXT,
    deleted_at   TEXT,
    rev          INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_shopping_user ON shopping(user_id, bought);
CREATE TABLE IF NOT EXISTS meals (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    meal_type    TEXT NOT NULL DEFAULT 'Перекус',
    title        TEXT NOT NULL,
    grams        REAL,
    calories     REAL,
    protein      REAL,
    fat          REAL,
    carbs        REAL,
    ai_estimated INTEGER NOT NULL DEFAULT 0,
    eaten_at     TEXT NOT NULL,
    payload      TEXT,
    uid          TEXT,
    updated_at   TEXT,
    deleted_at   TEXT,
    rev          INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_meals_user ON meals(user_id, eaten_at);
CREATE TABLE IF NOT EXISTS expenses (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    amount_kopeks INTEGER NOT NULL,
    category      TEXT NOT NULL DEFAULT 'Другое',
    store         TEXT,
    title         TEXT,
    spent_at      TEXT NOT NULL,
    uid           TEXT,
    updated_at    TEXT,
    deleted_at    TEXT,
    rev           INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_expenses_user ON expenses(user_id, spent_at);
CREATE TABLE IF NOT EXISTS price_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    name        TEXT NOT NULL,
    price_kopeks INTEGER NOT NULL,
    store       TEXT,
    at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prices_user ON price_history(user_id, name);
CREATE TABLE IF NOT EXISTS user_products (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL,
    name            TEXT NOT NULL,
    normalized_name TEXT NOT NULL,
    aliases         TEXT NOT NULL DEFAULT '',
    kcal            REAL NOT NULL DEFAULT 0,
    protein         REAL NOT NULL DEFAULT 0,
    fat             REAL NOT NULL DEFAULT 0,
    carbs           REAL NOT NULL DEFAULT 0,
    fiber           REAL NOT NULL DEFAULT 0,
    vit_c           REAL NOT NULL DEFAULT 0,
    vit_d           REAL NOT NULL DEFAULT 0,
    vit_b12         REAL NOT NULL DEFAULT 0,
    iron            REAL NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    uid             TEXT,
    deleted_at      TEXT,
    rev             INTEGER NOT NULL DEFAULT 0,
    UNIQUE(user_id, normalized_name)
);
CREATE INDEX IF NOT EXISTS idx_user_products_user ON user_products(user_id);
CREATE TABLE IF NOT EXISTS allowed_users (
    user_id    INTEGER PRIMARY KEY,
    username   TEXT,
    created_at TEXT NOT NULL
);
-- --- синхронизация с PWA (бот = источник правды) ---
CREATE TABLE IF NOT EXISTS sync_state (
    user_id        INTEGER PRIMARY KEY,
    rev            INTEGER NOT NULL DEFAULT 0,   -- монотонный счётчик изменений пользователя
    profile_rev    INTEGER NOT NULL DEFAULT 0,   -- ревизия последней принятой версии профиля
    gc_watermark   INTEGER NOT NULL DEFAULT 0    -- ниже этого rev дельта уже недостоверна
);
CREATE TABLE IF NOT EXISTS sync_sessions (
    token_hash TEXT PRIMARY KEY,                 -- SHA-256 от bearer-токена (сам токен не храним)
    user_id    INTEGER NOT NULL,
    device     TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sync_sessions_user ON sync_sessions(user_id);
CREATE TABLE IF NOT EXISTS pair_codes (
    code       TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used       INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS user_profile (
    user_id      INTEGER PRIMARY KEY,
    data_json    TEXT NOT NULL,
    content_hash TEXT NOT NULL DEFAULT '',
    rev          INTEGER NOT NULL DEFAULT 0,
    updated_at   TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, path: str):
        self._path = path
        self._db: aiosqlite.Connection | None = None

    async def open(self) -> None:
        self._db = await aiosqlite.connect(self._path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.executescript(SCHEMA)
        await self._migrate()
        await self._db.commit()

    # Таблицы, которые участвуют в синхронизации с PWA: колонки, добавляемые мягко.
    SYNC_TABLES = {
        "tasks": ("uid TEXT", "updated_at TEXT", "deleted_at TEXT", "rev INTEGER NOT NULL DEFAULT 0"),
        "shopping": ("store TEXT", "price_kopeks INTEGER", "uid TEXT", "updated_at TEXT",
                     "deleted_at TEXT", "rev INTEGER NOT NULL DEFAULT 0"),
        "meals": ("payload TEXT", "uid TEXT", "updated_at TEXT", "deleted_at TEXT",
                  "rev INTEGER NOT NULL DEFAULT 0"),
        "expenses": ("uid TEXT", "updated_at TEXT", "deleted_at TEXT", "rev INTEGER NOT NULL DEFAULT 0"),
        "user_products": ("uid TEXT", "deleted_at TEXT", "rev INTEGER NOT NULL DEFAULT 0"),
    }

    async def _migrate(self) -> None:
        """Мягкие миграции для уже существующих баз SQLite."""
        async with self.db.execute("PRAGMA table_info(tasks)") as cur:
            cols = {row[1] for row in await cur.fetchall()}
        if "source" not in cols:
            await self.db.execute("ALTER TABLE tasks ADD COLUMN source TEXT NOT NULL DEFAULT 'bot'")
        if "web_id" not in cols:
            await self.db.execute("ALTER TABLE tasks ADD COLUMN web_id TEXT")
        await self.db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_user_web ON tasks(user_id, web_id)"
            " WHERE web_id IS NOT NULL"
        )
        # Синхронизация: колонки uid/updated_at/deleted_at/rev во всех синхронизируемых таблицах.
        for table, adds in self.SYNC_TABLES.items():
            async with self.db.execute(f"PRAGMA table_info({table})") as cur:
                have = {row[1] for row in await cur.fetchall()}
            for spec in adds:
                col = spec.split()[0]
                if col not in have:
                    await self.db.execute(f"ALTER TABLE {table} ADD COLUMN {spec}")
            if "uid" in have or "uid TEXT" in adds:
                # Backfill: существующим записям нужен стабильный глобальный id.
                # У legacy-дел из sendData uid совпадает с web_id (как у upsert_web_task).
                if table == "tasks":  # колонка web_id добавлена выше, если её не было
                    await self.db.execute(
                        "UPDATE tasks SET uid = web_id"
                        " WHERE (uid IS NULL OR uid='') AND web_id IS NOT NULL AND web_id<>''"
                    )
                await self.db.execute(
                    f"UPDATE {table} SET uid = lower(hex(randomblob(16))) WHERE uid IS NULL OR uid=''"
                )
                await self.db.execute(
                    f"CREATE UNIQUE INDEX IF NOT EXISTS ux_{table}_uid ON {table}(user_id, uid)"
                )
        # updated_at старых записей = время создания (колонка называется по-разному).
        for table, created_col in (("tasks", "created_at"), ("shopping", "created_at"),
                                   ("meals", "eaten_at"), ("expenses", "spent_at")):
            async with self.db.execute(f"PRAGMA table_info({table})") as cur:
                have = {row[1] for row in await cur.fetchall()}
            if created_col in have:
                await self.db.execute(
                    f"UPDATE {table} SET updated_at = {created_col} WHERE updated_at IS NULL"
                )

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("Хранилище не открыто")
        return self._db

    # --- пользователи ---

    async def add_user(self, user_id: int, username: str | None, now_iso: str) -> bool:
        """Регистрирует пользователя. Возвращает True, если это новая запись."""
        cur = await self.db.execute(
            "INSERT OR IGNORE INTO users(user_id, username, created_at) VALUES(?,?,?)",
            (user_id, username or "", now_iso),
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def has_users(self) -> bool:
        async with self.db.execute("SELECT 1 FROM users LIMIT 1") as cur:
            return await cur.fetchone() is not None

    async def is_allowed(self, user_id: int, allowed: tuple[int, ...]) -> bool:
        """Доступ есть, если ID в ALLOWED_USER_IDS (.env) ИЛИ одобрен через /allow (SQLite).

        Если ALLOWED_USER_IDS пуст (bootstrap): доступ только у самого первого
        зарегистрированного пользователя.
        """
        if user_id in allowed:
            return True
        async with self.db.execute("SELECT 1 FROM allowed_users WHERE user_id=?", (user_id,)) as cur:
            if await cur.fetchone() is not None:
                return True
        if allowed:
            return False
        async with self.db.execute("SELECT user_id FROM users ORDER BY created_at, rowid LIMIT 1") as cur:
            row = await cur.fetchone()
        return row is not None and row[0] == user_id

    async def approve_user(self, user_id: int, username: str | None, now_iso: str) -> bool:
        """Одобряет доступ (кнопка «Разрешить» или /allow). True — если это новая запись."""
        cur = await self.db.execute(
            "INSERT OR IGNORE INTO allowed_users(user_id, username, created_at) VALUES(?,?,?)",
            (user_id, username or "", now_iso),
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def revoke_user(self, user_id: int) -> bool:
        """Закрывает доступ (только /deny). True — если запись была."""
        cur = await self.db.execute("DELETE FROM allowed_users WHERE user_id=?", (user_id,))
        await self.db.commit()
        return cur.rowcount > 0

    async def list_approved(self) -> list[int]:
        async with self.db.execute("SELECT user_id FROM allowed_users ORDER BY created_at, rowid") as cur:
            rows = await cur.fetchall()
        return [int(r[0]) for r in rows]

    # --- дела и напоминания ---

    async def add_task(self, user_id: int, title: str, remind_at: str | None, now_iso: str,
                       source: str = "bot", web_id: str | None = None) -> int:
        uid = web_id or uuid.uuid4().hex
        rev = await self.bump_rev(user_id)
        cur = await self.db.execute(
            "INSERT INTO tasks(user_id, title, remind_at, created_at, source, web_id, uid, updated_at, rev)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (user_id, title, remind_at, now_iso, source, web_id, uid, now_iso, rev),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def upsert_web_task(self, user_id: int, web_id: str, title: str,
                              remind_at: str | None, now_iso: str) -> dict[str, Any]:
        """Создаёт или обновляет дело, пришедшее из веб-приложения (ключ — web_id)."""
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND web_id=?", (user_id, web_id)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            rev = await self.bump_rev(user_id)
            cur = await self.db.execute(
                "INSERT INTO tasks(user_id, title, remind_at, created_at, source, web_id, uid, updated_at, rev)"
                " VALUES(?,?,?,?, 'web', ?, ?, ?, ?)",
                (user_id, title, remind_at, now_iso, web_id, web_id, now_iso, rev),
            )
            await self.db.commit()
            return {
                "id": int(cur.lastrowid), "created": True, "changed": True,
                "old_remind_at": None, "reminded": 0,
            }
        # Закрытое в боте дело НЕ переоткрываем, если из веб-приложения пришло то же
        # самое дело без изменений — переоткрытие нужно только при реальном изменении.
        changed = (
            row["title"] != title
            or (row["remind_at"] or None) != (remind_at or None)
        )
        if changed:
            await self.db.execute(
                "UPDATE tasks SET title=?, remind_at=?, done=0, reminded=0 WHERE id=?",
                (title, remind_at, row["id"]),
            )
            rev = await self.bump_rev(user_id)
            await self.db.execute("UPDATE tasks SET updated_at=?, rev=? WHERE id=?", (now_iso, rev, row["id"]))
            await self.db.commit()
        return {
            "id": int(row["id"]), "created": False, "changed": changed,
            "old_remind_at": row["remind_at"], "reminded": 0 if changed else int(row["reminded"] or 0),
        }

    async def list_web_tasks(self, user_id: int, done: int = 0) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND source='web' AND done=? ORDER BY id",
            (user_id, done),
        ) as cur:
            return await cur.fetchall()

    async def complete_web_tasks_except(self, user_id: int, keep_web_ids: list[str],
                                        now_iso: str | None = None) -> list[aiosqlite.Row]:
        """Закрывает дела из веба, которых больше нет в актуальном списке приложения."""
        keep = set(keep_web_ids)
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND source='web' AND done=0 AND web_id IS NOT NULL ORDER BY id",
            (user_id,),
        ) as cur:
            rows = await cur.fetchall()
        closed = [r for r in rows if r["web_id"] not in keep]
        if closed:
            ts = now_iso or datetime.now().replace(microsecond=0).isoformat()
            rev = await self.bump_rev(user_id)
            for r in closed:
                await self.db.execute(
                    "UPDATE tasks SET done=1, updated_at=?, rev=? WHERE id=?", (ts, rev, r["id"])
                )
            await self.db.commit()
        return closed

    async def list_tasks(self, user_id: int, done: int = 0, limit: int = 50) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND done=? AND deleted_at IS NULL"
            " ORDER BY COALESCE(remind_at, created_at) LIMIT ?",
            (user_id, done, limit),
        ) as cur:
            return await cur.fetchall()

    async def get_task(self, user_id: int, task_id: int) -> aiosqlite.Row | None:
        async with self.db.execute("SELECT * FROM tasks WHERE id=? AND user_id=?", (task_id, user_id)) as cur:
            return await cur.fetchone()

    async def complete_task(self, user_id: int, task_id: int, now_iso: str | None = None) -> bool:
        async with self.db.execute(
            "SELECT id FROM tasks WHERE id=? AND user_id=?", (task_id, user_id)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return False
        ts = now_iso or datetime.now().replace(microsecond=0).isoformat()
        rev = await self.bump_rev(user_id)
        await self.db.execute(
            "UPDATE tasks SET done=1, updated_at=?, rev=? WHERE id=? AND user_id=?",
            (ts, rev, task_id, user_id),
        )
        await self.db.commit()
        return True

    async def due_reminders(self, user_id: int, before_iso: str) -> list[aiosqlite.Row]:
        """Несделанные дела с напоминанием не позже before_iso и ещё не отправленные."""
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND done=0 AND reminded=0 AND remind_at IS NOT NULL"
            " AND remind_at<=? AND deleted_at IS NULL",
            (user_id, before_iso),
        ) as cur:
            return await cur.fetchall()

    async def upcoming_reminders(self, user_id: int, after_iso: str) -> list[aiosqlite.Row]:
        """Несделанные дела с напоминанием позже after_iso и ещё не отправленные.

        Нужны при старте бота: задачи APScheduler живут в памяти, и после рестарта
        будущие напоминания нужно поставить заново по данным из SQLite.
        """
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND done=0 AND reminded=0 AND remind_at IS NOT NULL"
            " AND remind_at>? AND deleted_at IS NULL",
            (user_id, after_iso),
        ) as cur:
            return await cur.fetchall()

    async def mark_reminded(self, task_id: int, now_iso: str | None = None) -> None:
        """Помечает напоминание отправленным и сообщает об этом PWA (rev + updated_at)."""
        async with self.db.execute("SELECT user_id, reminded FROM tasks WHERE id=?", (task_id,)) as cur:
            row = await cur.fetchone()
        if row is None or int(row["reminded"] or 0) == 1:
            return
        ts = now_iso or datetime.now().replace(microsecond=0).isoformat()
        rev = await self.bump_rev(int(row["user_id"]))
        await self.db.execute(
            "UPDATE tasks SET reminded=1, updated_at=?, rev=? WHERE id=?", (ts, rev, task_id)
        )
        await self.db.commit()

    # --- покупки ---

    async def add_shopping(self, user_id: int, name: str, qty: float, unit: str, now_iso: str) -> int:
        rev = await self.bump_rev(user_id)
        cur = await self.db.execute(
            "INSERT INTO shopping(user_id, name, qty, unit, created_at, uid, updated_at, rev)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (user_id, name, qty, unit, now_iso, uuid.uuid4().hex, now_iso, rev),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def list_shopping(self, user_id: int, bought: int = 0) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM shopping WHERE user_id=? AND bought=? AND deleted_at IS NULL ORDER BY id",
            (user_id, bought),
        ) as cur:
            return await cur.fetchall()

    async def buy_item(self, user_id: int, name_part: str, now_iso: str | None = None) -> list[aiosqlite.Row]:
        """Отмечает купленными все подходящие по подстроке позиции (регистронезависимо).

        SQLite lower()/LIKE работают только с ASCII, поэтому кириллицу фильтруем в Python.
        """
        async with self.db.execute(
            "SELECT * FROM shopping WHERE user_id=? AND bought=0", (user_id,)
        ) as cur:
            all_rows = await cur.fetchall()
        needle = str(name_part or "").strip().lower()
        if not needle:
            return []
        rows = []
        for r in all_rows:
            row_name = str(r["name"] or "").lower()
            if not row_name:
                continue
            # Прямое вхождение («молок» -> «Молоко 1 л») или название из списка
            # целиком входит в название из чека («Молоко» в «Молоко 1 л»), но
            # только по границе слова, чтобы «соль» не совпадала с «фасоль».
            if needle in row_name or re.search(
                r"(?<!\w)" + re.escape(row_name) + r"(?!\w)", needle
            ):
                rows.append(r)
        if rows:
            ts = now_iso or datetime.now().replace(microsecond=0).isoformat()
            rev = await self.bump_rev(user_id)
            for r in rows:
                await self.db.execute(
                    "UPDATE shopping SET bought=1, updated_at=?, rev=? WHERE id=?",
                    (ts, rev, r["id"]),
                )
            await self.db.commit()
        return rows

    # --- питание ---

    async def add_meal(self, user_id: int, meal_type: str, title: str, grams: float | None,
                       calories: float | None, protein: float | None, fat: float | None,
                       carbs: float | None, ai_estimated: bool, eaten_at: str) -> int:
        rev = await self.bump_rev(user_id)
        cur = await self.db.execute(
            "INSERT INTO meals(user_id, meal_type, title, grams, calories, protein, fat, carbs, ai_estimated,"
            " eaten_at, uid, updated_at, rev) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, meal_type, title, grams, calories, protein, fat, carbs, 1 if ai_estimated else 0,
             eaten_at, uuid.uuid4().hex, eaten_at, rev),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def meals_on(self, user_id: int, day_iso: str) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM meals WHERE user_id=? AND substr(eaten_at,1,10)=substr(?,1,10)"
            " AND deleted_at IS NULL ORDER BY eaten_at",
            (user_id, day_iso),
        ) as cur:
            return await cur.fetchall()

    # --- «Мои продукты» (личный справочник КБЖУ, приоритетнее базового) ---

    async def save_user_product(self, user_id: int, name: str, per100: dict[str, Any],
                                now_iso: str, aliases: list[str] | None = None) -> int:
        """Сохраняет или обновляет продукт пользователя. per100 — КБЖУ на 100 г."""
        clean_name = " ".join(str(name or "").split())[:120]
        nn = norm_name(clean_name)
        if not nn:
            raise ValueError("Пустое название продукта")
        alias_list: list[str] = []
        for a in (aliases or []):
            na = norm_name(a)
            if na and na != nn and na not in alias_list:
                alias_list.append(na)

        def pos(key: str) -> float:
            try:
                v = float((per100 or {}).get(key) or 0)
            except (TypeError, ValueError):
                return 0.0
            return v if v > 0 else 0.0

        values = (
            clean_name, "|".join(alias_list),
            pos("kcal"), pos("p"), pos("f"), pos("c"), pos("fib"),
            pos("C"), pos("D"), pos("B12"), pos("Fe"),
            now_iso, now_iso,
        )
        rev = await self.bump_rev(user_id)
        await self.db.execute(
            "INSERT INTO user_products(user_id, name, normalized_name, aliases, kcal, protein, fat, carbs,"
            " fiber, vit_c, vit_d, vit_b12, iron, created_at, updated_at, uid, rev)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(user_id, normalized_name) DO UPDATE SET"
            " name=excluded.name,"
            " aliases=CASE WHEN excluded.aliases<>'' THEN excluded.aliases ELSE user_products.aliases END,"
            " kcal=excluded.kcal, protein=excluded.protein, fat=excluded.fat, carbs=excluded.carbs,"
            " fiber=excluded.fiber, vit_c=excluded.vit_c, vit_d=excluded.vit_d, vit_b12=excluded.vit_b12,"
            " iron=excluded.iron, updated_at=excluded.updated_at, deleted_at=NULL,"
            " uid=COALESCE(NULLIF(user_products.uid,''), excluded.uid), rev=excluded.rev",
            (user_id, values[0], nn) + values[1:] + (uuid.uuid4().hex, rev),
        )
        await self.db.commit()
        async with self.db.execute(
            "SELECT id FROM user_products WHERE user_id=? AND normalized_name=?", (user_id, nn)
        ) as cur:
            row = await cur.fetchone()
        return int(row["id"]) if row else 0

    async def list_user_products(self, user_id: int) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM user_products WHERE user_id=? AND deleted_at IS NULL ORDER BY name COLLATE NOCASE",
            (user_id,),
        ) as cur:
            return await cur.fetchall()

    async def get_user_product(self, user_id: int, name: str) -> aiosqlite.Row | None:
        nn = norm_name(name)
        async with self.db.execute(
            "SELECT * FROM user_products WHERE user_id=? AND normalized_name=? AND deleted_at IS NULL",
            (user_id, nn),
        ) as cur:
            return await cur.fetchone()

    async def delete_user_product(self, user_id: int, name: str, now_iso: str | None = None) -> bool:
        # Мягкое удаление (tombstone): иначе продукт «восстанет» при синхронизации с PWA.
        # Удаляем по нормализованному имени (SQLite lower() не работает с кириллицей)
        nn = norm_name(name)
        ts = now_iso or datetime.now().replace(microsecond=0).isoformat()
        async with self.db.execute(
            "SELECT id FROM user_products WHERE user_id=? AND normalized_name=? AND deleted_at IS NULL",
            (user_id, nn),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return False
        rev = await self.bump_rev(user_id)
        await self.db.execute(
            "UPDATE user_products SET deleted_at=?, updated_at=?, rev=? WHERE id=?", (ts, ts, rev, row["id"])
        )
        await self.db.commit()
        return True

    # --- расходы ---

    async def add_expense(self, user_id: int, amount_kopeks: int, category: str, store: str | None,
                          title: str | None, spent_at: str) -> int:
        rev = await self.bump_rev(user_id)
        cur = await self.db.execute(
            "INSERT INTO expenses(user_id, amount_kopeks, category, store, title, spent_at, uid, updated_at, rev)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (user_id, amount_kopeks, category, store, title, spent_at, uuid.uuid4().hex, spent_at, rev),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def expenses_between(self, user_id: int, from_iso: str, to_iso: str) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM expenses WHERE user_id=? AND spent_at>=? AND spent_at<? AND deleted_at IS NULL"
            " ORDER BY spent_at",
            (user_id, from_iso, to_iso),
        ) as cur:
            return await cur.fetchall()

    async def remember_price(self, user_id: int, name: str, price_kopeks: int, store: str | None, at: str) -> None:
        await self.db.execute(
            "INSERT INTO price_history(user_id, name, price_kopeks, store, at) VALUES(?,?,?,?,?)",
            (user_id, name, price_kopeks, store, at),
        )
        await self.db.commit()

    async def last_price(self, user_id: int, name: str) -> int | None:
        """Последняя известная цена по названию (регистронезависимо).

        SQLite lower() работает только с ASCII, поэтому сравнение имён — в Python.
        """
        async with self.db.execute(
            "SELECT name, price_kopeks FROM price_history WHERE user_id=? ORDER BY id DESC LIMIT 500",
            (user_id,),
        ) as cur:
            rows = await cur.fetchall()
        needle = name.lower()
        for r in rows:
            if r["name"].lower() == needle:
                return r["price_kopeks"]
        return None


    # --- синхронизация с PWA ---

    async def bump_rev(self, user_id: int) -> int:
        """Увеличивает и возвращает монотонный счётчик изменений пользователя.

        UPDATE ... RETURNING одним запросом: раньше UPDATE и SELECT были разными
        await-точками, и две корутины (бот + sync) могли получить одинаковый rev.
        """
        await self.db.execute(
            "INSERT INTO sync_state(user_id, rev) VALUES(?, 0) ON CONFLICT(user_id) DO NOTHING",
            (user_id,),
        )
        async with self.db.execute(
            "UPDATE sync_state SET rev = rev + 1 WHERE user_id=? RETURNING rev", (user_id,)
        ) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 1

    async def sync_stamp(self, user_id: int, table: str, row_id: int, now_iso: str) -> int:
        """Помечает запись изменённой: updated_at + новая ревизия (увидится в дельте PWA)."""
        if table not in self.SYNC_TABLES:
            raise ValueError(f"Таблица не синхронизируется: {table}")
        rev = await self.bump_rev(user_id)
        await self.db.execute(
            f"UPDATE {table} SET updated_at=?, rev=? WHERE id=?", (now_iso, rev, row_id)
        )
        await self.db.commit()
        return rev

    async def get_sync_state(self, user_id: int) -> dict[str, int]:
        async with self.db.execute(
            "SELECT rev, profile_rev, gc_watermark FROM sync_state WHERE user_id=?", (user_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return {"rev": 0, "profile_rev": 0, "gc_watermark": 0}
        return {"rev": int(row[0]), "profile_rev": int(row[1]), "gc_watermark": int(row[2])}

    # --- сессии и коды привязки устройств (Sync API) ---

    async def create_session(self, user_id: int, token: str, device: str,
                             now_iso: str, ttl_days: int = 90) -> None:
        import hashlib
        from datetime import timedelta
        expires = (datetime.fromisoformat(now_iso) + timedelta(days=ttl_days)).isoformat()
        await self.db.execute(
            "INSERT OR REPLACE INTO sync_sessions(token_hash, user_id, device, created_at, expires_at)"
            " VALUES(?,?,?,?,?)",
            (hashlib.sha256(token.encode()).hexdigest(), user_id, device[:80], now_iso, expires),
        )
        await self.db.commit()

    async def session_user(self, token: str, now_iso: str) -> int | None:
        """user_id по bearer-токену; просроченные сессии удаляет. None — если токен невалиден."""
        import hashlib
        th = hashlib.sha256(token.encode()).hexdigest()
        async with self.db.execute(
            "SELECT user_id, expires_at FROM sync_sessions WHERE token_hash=?", (th,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        if row["expires_at"] and row["expires_at"] < now_iso:
            await self.db.execute("DELETE FROM sync_sessions WHERE token_hash=?", (th,))
            await self.db.commit()
            return None
        return int(row["user_id"])

    async def drop_session(self, token: str) -> bool:
        import hashlib
        cur = await self.db.execute(
            "DELETE FROM sync_sessions WHERE token_hash=?",
            (hashlib.sha256(token.encode()).hexdigest(),),
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def create_pair_code(self, user_id: int, code: str, now_iso: str, ttl_min: int = 10) -> None:
        from datetime import timedelta
        expires = (datetime.fromisoformat(now_iso) + timedelta(minutes=ttl_min)).isoformat()
        await self.db.execute(
            "INSERT OR REPLACE INTO pair_codes(code, user_id, created_at, expires_at, used)"
            " VALUES(?,?,?,?,0)",
            (code, user_id, now_iso, expires),
        )
        await self.db.commit()

    async def claim_pair_code(self, code: str, now_iso: str) -> int | None:
        """Одноразовый код привязки -> user_id. Недействительный/просроченный/повторный -> None.

        Атомарно: один UPDATE с условием used=0 и сроком действия; из двух одновременных
        запросов код получит только один (rowcount == 1), остальные увидят None.
        """
        cur = await self.db.execute(
            "UPDATE pair_codes SET used=1 WHERE code=? AND used=0"
            " AND (expires_at IS NULL OR expires_at>=?)",
            (code, now_iso),
        )
        await self.db.commit()
        if cur.rowcount <= 0:
            return None
        async with self.db.execute("SELECT user_id FROM pair_codes WHERE code=?", (code,)) as cur2:
            row = await cur2.fetchone()
        return int(row["user_id"]) if row else None

    async def save_profile(self, user_id: int, data_json: str, content_hash: str,
                           now_iso: str, rev: int) -> None:
        await self.db.execute(
            "INSERT INTO user_profile(user_id, data_json, content_hash, rev, updated_at) VALUES(?,?,?,?,?)"
            " ON CONFLICT(user_id) DO UPDATE SET data_json=excluded.data_json,"
            " content_hash=excluded.content_hash, rev=excluded.rev, updated_at=excluded.updated_at",
            (user_id, data_json, content_hash, rev, now_iso),
        )
        await self.db.execute("UPDATE sync_state SET profile_rev=? WHERE user_id=?", (rev, user_id))
        await self.db.commit()

    async def get_profile(self, user_id: int) -> dict[str, Any] | None:
        async with self.db.execute(
            "SELECT data_json, content_hash, rev FROM user_profile WHERE user_id=?", (user_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        import json as _json
        try:
            return {"data": _json.loads(row["data_json"]), "hash": row["content_hash"], "rev": int(row["rev"])}
        except ValueError:
            return None


def fmt_byn(kopeks: int) -> str:
    """Целые копейки -> '12,50' (запятая, как в веб-приложении)."""
    sign = "-" if kopeks < 0 else ""
    kopeks = abs(kopeks)
    return f"{sign}{kopeks // 100},{kopeks % 100:02d}"


def now_local_iso(tz) -> str:
    return datetime.now(tz).replace(microsecond=0).isoformat()