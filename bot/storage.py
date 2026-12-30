"""Хранилище бота: SQLite (aiosqlite).

Деньги — в целых копейках (как и в веб-приложении), чтобы не было ошибок округления.
Время — локальные ISO-строки в часовом поясе пользователя (по умолчанию Europe/Minsk).
"""
from __future__ import annotations

import sys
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
    web_id     TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_user ON tasks(user_id, done);
CREATE TABLE IF NOT EXISTS shopping (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    name       TEXT NOT NULL,
    qty        REAL NOT NULL DEFAULT 1,
    unit       TEXT NOT NULL DEFAULT 'шт',
    bought     INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shopping_user ON shopping(user_id, bought);
CREATE TABLE IF NOT EXISTS meals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    meal_type  TEXT NOT NULL DEFAULT 'Перекус',
    title      TEXT NOT NULL,
    grams      REAL,
    calories   REAL,
    protein    REAL,
    fat        REAL,
    carbs      REAL,
    ai_estimated INTEGER NOT NULL DEFAULT 0,
    eaten_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_meals_user ON meals(user_id, eaten_at);
CREATE TABLE IF NOT EXISTS expenses (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    amount_kopeks INTEGER NOT NULL,
    category   TEXT NOT NULL DEFAULT 'Другое',
    store      TEXT,
    title      TEXT,
    spent_at   TEXT NOT NULL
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
    UNIQUE(user_id, normalized_name)
);
CREATE INDEX IF NOT EXISTS idx_user_products_user ON user_products(user_id);
CREATE TABLE IF NOT EXISTS allowed_users (
    user_id    INTEGER PRIMARY KEY,
    username   TEXT,
    created_at TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, path: str):
        self._path = path
        self._db: aiosqlite.Connection | None = None

    async def open(self) -> None:
        self._db = await aiosqlite.connect(self._path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA)
        await self._migrate()
        await self._db.commit()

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
        cur = await self.db.execute(
            "INSERT INTO tasks(user_id, title, remind_at, created_at, source, web_id) VALUES(?,?,?,?,?,?)",
            (user_id, title, remind_at, now_iso, source, web_id),
        )
        await self.db.commit()
        return cur.lastrowid

    async def upsert_web_task(self, user_id: int, web_id: str, title: str,
                              remind_at: str | None, now_iso: str) -> dict[str, Any]:
        """Создаёт или обновляет дело, пришедшее из веб-приложения (ключ — web_id)."""
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND web_id=?", (user_id, web_id)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            cur = await self.db.execute(
                "INSERT INTO tasks(user_id, title, remind_at, created_at, source, web_id)"
                " VALUES(?,?,?,?, 'web', ?)",
                (user_id, title, remind_at, now_iso, web_id),
            )
            await self.db.commit()
            return {
                "id": int(cur.lastrowid), "created": True, "changed": True,
                "old_remind_at": None, "reminded": 0,
            }
        changed = (
            row["title"] != title
            or (row["remind_at"] or None) != (remind_at or None)
            or bool(row["done"])
        )
        if changed:
            await self.db.execute(
                "UPDATE tasks SET title=?, remind_at=?, done=0, reminded=0 WHERE id=?",
                (title, remind_at, row["id"]),
            )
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

    async def complete_web_tasks_except(self, user_id: int, keep_web_ids: list[str]) -> list[aiosqlite.Row]:
        """Закрывает дела из веба, которых больше нет в актуальном списке приложения."""
        keep = set(keep_web_ids)
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND source='web' AND done=0 AND web_id IS NOT NULL ORDER BY id",
            (user_id,),
        ) as cur:
            rows = await cur.fetchall()
        closed = [r for r in rows if r["web_id"] not in keep]
        for r in closed:
            await self.db.execute("UPDATE tasks SET done=1 WHERE id=?", (r["id"],))
        if closed:
            await self.db.commit()
        return closed

    async def list_tasks(self, user_id: int, done: int = 0, limit: int = 50) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND done=? ORDER BY COALESCE(remind_at, created_at) LIMIT ?",
            (user_id, done, limit),
        ) as cur:
            return await cur.fetchall()

    async def get_task(self, user_id: int, task_id: int) -> aiosqlite.Row | None:
        async with self.db.execute("SELECT * FROM tasks WHERE id=? AND user_id=?", (task_id, user_id)) as cur:
            return await cur.fetchone()

    async def complete_task(self, user_id: int, task_id: int) -> bool:
        cur = await self.db.execute("UPDATE tasks SET done=1 WHERE id=? AND user_id=?", (task_id, user_id))
        await self.db.commit()
        return cur.rowcount > 0

    async def due_reminders(self, user_id: int, before_iso: str) -> list[aiosqlite.Row]:
        """Несделанные дела с напоминанием не позже before_iso и ещё не отправленные."""
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND done=0 AND reminded=0 AND remind_at IS NOT NULL AND remind_at<=?",
            (user_id, before_iso),
        ) as cur:
            return await cur.fetchall()

    async def upcoming_reminders(self, user_id: int, after_iso: str) -> list[aiosqlite.Row]:
        """Несделанные дела с напоминанием позже after_iso и ещё не отправленные.

        Нужны при старте бота: задачи APScheduler живут в памяти, и после рестарта
        будущие напоминания нужно поставить заново по данным из SQLite.
        """
        async with self.db.execute(
            "SELECT * FROM tasks WHERE user_id=? AND done=0 AND reminded=0 AND remind_at IS NOT NULL AND remind_at>?",
            (user_id, after_iso),
        ) as cur:
            return await cur.fetchall()

    async def mark_reminded(self, task_id: int) -> None:
        await self.db.execute("UPDATE tasks SET reminded=1 WHERE id=?", (task_id,))
        await self.db.commit()

    # --- покупки ---

    async def add_shopping(self, user_id: int, name: str, qty: float, unit: str, now_iso: str) -> int:
        cur = await self.db.execute(
            "INSERT INTO shopping(user_id, name, qty, unit, created_at) VALUES(?,?,?,?,?)",
            (user_id, name, qty, unit, now_iso),
        )
        await self.db.commit()
        return cur.lastrowid

    async def list_shopping(self, user_id: int, bought: int = 0) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM shopping WHERE user_id=? AND bought=? ORDER BY id", (user_id, bought)
        ) as cur:
            return await cur.fetchall()

    async def buy_item(self, user_id: int, name_part: str) -> list[aiosqlite.Row]:
        """Отмечает купленными все подходящие по подстроке позиции (регистронезависимо).

        SQLite lower()/LIKE работают только с ASCII, поэтому кириллицу фильтруем в Python.
        """
        async with self.db.execute(
            "SELECT * FROM shopping WHERE user_id=? AND bought=0", (user_id,)
        ) as cur:
            rows = await cur.fetchall()
        needle = name_part.lower()
        rows = [r for r in rows if needle in r["name"].lower()]
        for r in rows:
            await self.db.execute("UPDATE shopping SET bought=1 WHERE id=?", (r["id"],))
        await self.db.commit()
        return rows

    # --- питание ---

    async def add_meal(self, user_id: int, meal_type: str, title: str, grams: float | None,
                       calories: float | None, protein: float | None, fat: float | None,
                       carbs: float | None, ai_estimated: bool, eaten_at: str) -> int:
        cur = await self.db.execute(
            "INSERT INTO meals(user_id, meal_type, title, grams, calories, protein, fat, carbs, ai_estimated, eaten_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (user_id, meal_type, title, grams, calories, protein, fat, carbs, 1 if ai_estimated else 0, eaten_at),
        )
        await self.db.commit()
        return cur.lastrowid

    async def meals_on(self, user_id: int, day_iso: str) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM meals WHERE user_id=? AND substr(eaten_at,1,10)=substr(?,1,10) ORDER BY eaten_at",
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
        await self.db.execute(
            "INSERT INTO user_products(user_id, name, normalized_name, aliases, kcal, protein, fat, carbs,"
            " fiber, vit_c, vit_d, vit_b12, iron, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(user_id, normalized_name) DO UPDATE SET"
            " name=excluded.name,"
            " aliases=CASE WHEN excluded.aliases<>'' THEN excluded.aliases ELSE user_products.aliases END,"
            " kcal=excluded.kcal, protein=excluded.protein, fat=excluded.fat, carbs=excluded.carbs,"
            " fiber=excluded.fiber, vit_c=excluded.vit_c, vit_d=excluded.vit_d, vit_b12=excluded.vit_b12,"
            " iron=excluded.iron, updated_at=excluded.updated_at",
            (user_id, values[0], nn) + values[1:],
        )
        await self.db.commit()
        async with self.db.execute(
            "SELECT id FROM user_products WHERE user_id=? AND normalized_name=?", (user_id, nn)
        ) as cur:
            row = await cur.fetchone()
        return int(row["id"]) if row else 0

    async def list_user_products(self, user_id: int) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM user_products WHERE user_id=? ORDER BY name COLLATE NOCASE", (user_id,)
        ) as cur:
            return await cur.fetchall()

    async def get_user_product(self, user_id: int, name: str) -> aiosqlite.Row | None:
        nn = norm_name(name)
        async with self.db.execute(
            "SELECT * FROM user_products WHERE user_id=? AND normalized_name=?", (user_id, nn)
        ) as cur:
            return await cur.fetchone()

    async def delete_user_product(self, user_id: int, name: str) -> bool:
        # удаляем по нормализованному имени (SQLite lower() не работает с кириллицей)
        nn = norm_name(name)
        cur = await self.db.execute(
            "DELETE FROM user_products WHERE user_id=? AND normalized_name=?", (user_id, nn)
        )
        await self.db.commit()
        return cur.rowcount > 0

    # --- расходы ---

    async def add_expense(self, user_id: int, amount_kopeks: int, category: str, store: str | None,
                          title: str | None, spent_at: str) -> int:
        cur = await self.db.execute(
            "INSERT INTO expenses(user_id, amount_kopeks, category, store, title, spent_at) VALUES(?,?,?,?,?,?)",
            (user_id, amount_kopeks, category, store, title, spent_at),
        )
        await self.db.commit()
        return cur.lastrowid

    async def expenses_between(self, user_id: int, from_iso: str, to_iso: str) -> list[aiosqlite.Row]:
        async with self.db.execute(
            "SELECT * FROM expenses WHERE user_id=? AND spent_at>=? AND spent_at<? ORDER BY spent_at",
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


def fmt_byn(kopeks: int) -> str:
    """Целые копейки -> '12,50' (запятая, как в веб-приложении)."""
    sign = "-" if kopeks < 0 else ""
    kopeks = abs(kopeks)
    return f"{sign}{kopeks // 100},{kopeks % 100:02d}"


def now_local_iso(tz) -> str:
    return datetime.now(tz).replace(microsecond=0).isoformat()