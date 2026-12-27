"""Тесты Telegram-бота: хранилище, локальный парсер, мост к ИИ, догон напоминаний.

Запуск из корня проекта:  python tests/test_bot.py
Реальный Telegram и сеть не нужны: SQLite — во временном файле, ИИ-бэкенд не задан.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))

from storage import Storage, fmt_byn  # noqa: E402
from local_parser import parse_local  # noqa: E402
from ai_bridge import parse_phrase, _merge  # noqa: E402
from reminders import ReminderScheduler  # noqa: E402

TZ = ZoneInfo("Europe/Minsk")


def run(coro):
    return asyncio.run(coro)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.storage = Storage(self.tmp.name)
        run(self.storage.open())

    def tearDown(self):
        run(self.storage.close())
        os.unlink(self.tmp.name)

    def test_user_bootstrap_and_access(self):
        async def go():
            s = self.storage
            self.assertFalse(await s.is_allowed(111, ()))          # пустой список — доступа нет
            self.assertTrue(await s.add_user(111, "vasya", "2026-12-27T10:00:00"))
            self.assertFalse(await s.add_user(111, "vasya", "2026-12-27T10:00:00"))  # дубль
            self.assertTrue(await s.is_allowed(111, ()))            # теперь разрешён
            self.assertFalse(await s.is_allowed(222, ()))
            self.assertTrue(await s.is_allowed(222, (222, 333)))   # явный белый список
            self.assertFalse(await s.is_allowed(111, (222,)))
        run(go())

    def test_tasks_and_reminders(self):
        async def go():
            s = self.storage
            tid = await s.add_task(1, "Позвонить врачу", "2026-12-28T09:00:00", "2026-12-27T10:00:00")
            await s.add_task(1, "Без времени", None, "2026-12-27T10:00:00")
            rows = await s.list_tasks(1, done=0)
            self.assertEqual(len(rows), 2)
            due = await s.due_reminders(1, "2026-12-28T10:00:00")
            self.assertEqual(len(due), 1)
            self.assertEqual(due[0]["id"], tid)
            await s.mark_reminded(tid)
            self.assertEqual(len(await s.due_reminders(1, "2026-12-28T10:00:00")), 0)
            self.assertTrue(await s.complete_task(1, tid))
            self.assertFalse(await s.complete_task(2, tid))  # чужое дело
            self.assertEqual(len(await s.list_tasks(1, done=0)), 1)
        run(go())

    def test_shopping_buy_and_price(self):
        async def go():
            s = self.storage
            await s.add_shopping(1, "Молоко", 2, "л", "2026-12-27T10:00:00")
            await s.add_shopping(1, "Хлеб", 1, "шт", "2026-12-27T10:00:00")
            self.assertEqual(len(await s.list_shopping(1, bought=0)), 2)
            bought = await s.buy_item(1, "молок")  # регистр и часть слова
            self.assertEqual(len(bought), 1)
            self.assertEqual(len(await s.list_shopping(1, bought=0)), 1)
            await s.remember_price(1, "Молоко", 250, "Евроопт", "2026-12-27T10:00:00")
            self.assertEqual(await s.last_price(1, "молоко"), 250)
            self.assertIsNone(await s.last_price(1, "Нет такого"))
        run(go())

    def test_meals_and_expenses(self):
        async def go():
            s = self.storage
            await s.add_meal(1, "Завтрак", "Овсянка", 250, 220, 8, 4, 40, False, "2026-12-27T08:00:00")
            await s.add_meal(1, "Обед", "Гречка", 200, 220, 8, 2, 44, True, "2026-12-27T13:00:00")
            meals = await s.meals_on(1, "2026-12-27T15:00:00")
            self.assertEqual(len(meals), 2)
            self.assertEqual(sum(m["calories"] for m in meals), 440)
            self.assertEqual(meals[1]["ai_estimated"], 1)
            await s.add_expense(1, 250, "Продукты", "Евроопт", "Молоко", "2026-12-27T10:00:00")
            await s.add_expense(1, 1500, "Транспорт", None, None, "2026-12-28T10:00:00")
            month = await s.expenses_between(1, "2026-12-01T00:00:00", "2027-01-01T00:00:00")
            self.assertEqual(sum(e["amount_kopeks"] for e in month), 1750)
            day = await s.expenses_between(1, "2026-12-27T00:00:00", "2026-12-27T99:99:99")
            self.assertEqual(len(day), 1)
        run(go())

    def test_fmt_byn(self):
        self.assertEqual(fmt_byn(0), "0,00")
        self.assertEqual(fmt_byn(250), "2,50")
        self.assertEqual(fmt_byn(1005), "10,05")
        self.assertEqual(fmt_byn(-250), "-2,50")


class LocalParserTests(unittest.TestCase):
    NOW = datetime(2026, 12, 27, 12, 0, 0, tzinfo=TZ)

    def test_expense(self):
        d = parse_local("Купил молоко в Евроопте за 2.50", self.NOW)
        self.assertEqual(d["type"], "expense")
        self.assertEqual(d["amount_byn"], 2.5)
        self.assertEqual(d["store"], "Евроопт")
        self.assertEqual(d["category"], "Продукты")

    def test_expense_comma_amount(self):
        d = parse_local("Потратил 15 рублей на такси", self.NOW)
        self.assertEqual(d["type"], "expense")
        self.assertEqual(d["amount_byn"], 15.0)
        self.assertEqual(d["category"], "Транспорт")

    def test_shopping(self):
        d = parse_local("Добавь в покупки молоко 2 л, хлеб и яйца", self.NOW)
        self.assertEqual(d["type"], "shopping")
        self.assertGreaterEqual(len(d["items"]), 2)
        names = [i["name"].lower() for i in d["items"]]
        self.assertTrue(any("молоко" in n for n in names))

    def test_food_meal_type(self):
        d = parse_local("Съел 2 яйца и 200 г гречки", self.NOW)
        self.assertEqual(d["type"], "food")
        self.assertEqual(d["meal_type"], "Обед")  # 12:00 -> обед
        d2 = parse_local("На завтрак съел овсянку", datetime(2026, 12, 27, 8, 0, tzinfo=TZ))
        self.assertEqual(d2["meal_type"], "Завтрак")

    def test_task_reminder_time(self):
        d = parse_local("Напомни в 18:30 купить хлеб", self.NOW)
        self.assertEqual(d["type"], "task")
        self.assertEqual(d["reminder_time"], "2026-12-27T18:30:00")
        d2 = parse_local("Напомни завтра в 9 позвонить врачу", self.NOW)
        self.assertEqual(d2["reminder_time"], "2026-12-28T09:00:00")
        d3 = parse_local("Напомни через 30 минут", self.NOW)
        self.assertEqual(d3["reminder_time"], "2026-12-27T12:30:00")

    def test_task_without_time(self):
        d = parse_local("Позвонить врачу", self.NOW)
        self.assertEqual(d["type"], "task")
        self.assertIsNone(d["reminder_time"])

    def test_amount_with_dot_is_not_reminder_time(self):
        # «12.50» — сумма, а не время 12:50
        d = parse_local("Напомни оплатить 12.50 за интернет", self.NOW)
        self.assertEqual(d["type"], "task")
        self.assertIsNone(d["reminder_time"])
        # явное «в 18.30» и время с двоеточием по-прежнему работают
        d2 = parse_local("Напомни в 18.30 позвонить маме", self.NOW)
        self.assertEqual(d2["reminder_time"], "2026-12-27T18:30:00")
        d3 = parse_local("Позвонить врачу 9:05", self.NOW)
        self.assertEqual(d3["reminder_time"], "2026-12-28T09:05:00")


class ConfigTests(unittest.TestCase):
    def test_bad_env_falls_back(self):
        import config
        keys = ("TZ", "PARSE_TIMEOUT_SECONDS", "CATCHUP_HOURS", "DB_PATH")
        old = {k: os.environ.get(k) for k in keys}
        try:
            os.environ["TZ"] = "Неизвестный/Пояс"
            os.environ["PARSE_TIMEOUT_SECONDS"] = "abc"
            os.environ["CATCHUP_HOURS"] = "-5"
            os.environ["DB_PATH"] = "test_rel.db"
            cfg = config.get_config()
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertEqual(cfg.tz_name, "Europe/Minsk")
        self.assertEqual(str(cfg.tz), "Europe/Minsk")
        self.assertEqual(cfg.parse_timeout, 20.0)
        self.assertEqual(cfg.catchup_hours, 24.0)
        # относительный путь к БД считается от каталога bot/, а не от текущего cwd
        self.assertTrue(os.path.isabs(cfg.db_path))
        self.assertEqual(os.path.dirname(cfg.db_path), str(config.BASE_DIR))
        self.assertEqual(os.path.basename(cfg.db_path), "test_rel.db")


class MainHelpersTests(unittest.TestCase):
    def test_positive_amount_and_router(self):
        import main
        self.assertEqual(main._positive_amount("12.50"), 12.5)
        self.assertEqual(main._positive_amount(250), 250.0)
        for bad in (None, "", "abc", 0, -5, float("nan"), float("inf")):
            self.assertIsNone(main._positive_amount(bad))
        # main.py импортируется без ошибок, обработчики команд зарегистрированы
        self.assertGreaterEqual(len(main.router.message.handlers), 8)
        self.assertEqual(len(main.router.callback_query.handlers), 1)


class AIBridgeTests(unittest.TestCase):
    def test_no_backend_falls_back_to_local(self):
        async def go():
            d = await parse_phrase("Купил молоко за 2.50", datetime(2026, 12, 27, 12, 0, tzinfo=TZ),
                                   backend_url="", backend_token="")
            self.assertEqual(d["source"], "local")
            self.assertEqual(d["type"], "expense")
        run(go())

    def test_merge_prefers_ai_fills_gaps(self):
        local = parse_local("что-то", datetime(2026, 12, 27, 12, 0, tzinfo=TZ))
        ai = {"type": "expense", "title": "Молоко", "amount_byn": 2.5, "store": "Евроопт",
              "category": "Продукты", "items": [], "confidence": 0.9}
        out = _merge(local, ai)
        self.assertEqual(out["type"], "expense")
        self.assertEqual(out["amount_byn"], 2.5)
        self.assertEqual(out["store"], "Евроопт")
        self.assertEqual(out["confidence"], 0.9)
        # пустые поля ИИ не затирают локальные
        ai2 = {"type": "task", "title": "", "reminder_time": None}
        out2 = _merge(local, ai2)
        self.assertEqual(out2["title"], local["title"])


class ReminderCatchupTests(unittest.TestCase):
    def test_split_send_vs_mark(self):
        class Row(dict):
            pass

        now = datetime(2026, 12, 27, 12, 0, tzinfo=TZ)
        sched = ReminderScheduler("Europe/Minsk")
        rows = [
            {"id": 1, "user_id": 1, "title": "свежее", "remind_at": (now - timedelta(hours=2)).isoformat()},
            {"id": 2, "user_id": 1, "title": "старое", "remind_at": (now - timedelta(hours=48)).isoformat()},
            {"id": 3, "user_id": 1, "title": "мусор", "remind_at": None},
            {"id": 4, "user_id": 1, "title": "битое", "remind_at": "не время"},
        ]
        send, mark = sched.catchup(rows, now, 24.0)
        self.assertEqual([r["id"] for r in send], [1])
        self.assertEqual(sorted(r["id"] for r in mark), [2, 3, 4])


if __name__ == "__main__":
    unittest.main(verbosity=2)