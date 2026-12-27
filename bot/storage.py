"""Хранилище бота: SQLite (aiosqlite).

Деньги — в целых копейках (как и в веб-приложении), чтобы не было ошибок округления.
Время — локальные ISO-строки в часовом поясе пользователя (по умолчанию Europe/Minsk).
"""
from __future__ import annotations

import aiosqlite
from datetime import datetime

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
    created_at TEXT NOT NULL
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
"""


class Storage:
    def __init__(self, path: str):
        self._path = path
        self._db: aiosqlite.Connection | None = None

    async def open(self) -> None:
        self._db = await aiosqlite.connect(self._path)
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA)
        await self._db.commit()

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
        if allowed:
            return user_id in allowed
        # Белый список пуст (bootstrap): доступ только у самого первого зарегистрированного.
        # Остальные пользователи, даже если оказались в таблице users, доступа не получают.
        async with self.db.execute("SELECT user_id FROM users ORDER BY created_at, rowid LIMIT 1") as cur:
            row = await cur.fetchone()
        return row is not None and row[0] == user_id

    # --- дела и напоминания ---

    async def add_task(self, user_id: int, title: str, remind_at: str | None, now_iso: str) -> int:
        cur = await self.db.execute(
            "INSERT INTO tasks(user_id, title, remind_at, created_at) VALUES(?,?,?,?)",
            (user_id, title, remind_at, now_iso),
        )
        await self.db.commit()
        return cur.lastrowid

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