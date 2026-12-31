"""Тесты Telegram-бота: хранилище, локальный парсер, мост к ИИ, догон напоминаний.

Запуск из корня проекта:  python tests/test_bot.py
Реальный Telegram и сеть не нужны: SQLite — во временном файле, ИИ-бэкенд не задан.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from storage import Storage, fmt_byn, now_local_iso  # noqa: E402
from local_parser import parse_local  # noqa: E402
from ai_bridge import parse_phrase, _merge  # noqa: E402
from reminders import ReminderScheduler  # noqa: E402
from shared.products import user_products_to_catalog  # noqa: E402

# bot/main.py загружается под уникальным именем «bot_main», чтобы не
# конфликтовать с backend/main.py (тоже модуль «main») при совместном
# запуске test_bot.py и test_backend.py в одном процессе pytest.
import importlib.util  # noqa: E402

_BOT_MAIN_PATH = os.path.join(os.path.dirname(__file__), "..", "bot", "main.py")
_spec = importlib.util.spec_from_file_location("bot_main", _BOT_MAIN_PATH)
bot_main = importlib.util.module_from_spec(_spec)
sys.modules["bot_main"] = bot_main
_spec.loader.exec_module(bot_main)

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
            self.assertFalse(await s.has_users())
            self.assertTrue(await s.add_user(111, "vasya", "2026-12-27T10:00:00"))
            self.assertFalse(await s.add_user(111, "vasya", "2026-12-27T10:00:00"))  # дубль
            self.assertTrue(await s.has_users())
            self.assertTrue(await s.is_allowed(111, ()))            # теперь разрешён
            # в bootstrap-режиме (ALLOWED_USER_IDS пуст) доступ только у первого зарегистрированного
            await s.add_user(333, "stranger", "2026-12-27T10:05:00")
            self.assertTrue(await s.is_allowed(111, ()))
            self.assertFalse(await s.is_allowed(333, ()))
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

    def test_web_task_upsert_and_sync_close(self):
        async def go():
            s = self.storage
            bot_tid = await s.add_task(1, "Дело из бота", "2026-12-28T10:00:00", "2026-12-27T10:00:00")
            r1 = await s.upsert_web_task(1, "w1", "Из веба", "2026-12-28T09:00:00", "2026-12-27T10:00:00")
            self.assertTrue(r1["created"] and r1["changed"])
            row = await s.get_task(1, r1["id"])
            self.assertEqual(row["source"], "web")
            self.assertEqual(row["web_id"], "w1")
            # повторная синхронизация без изменений не сбрасывает reminded
            await s.mark_reminded(r1["id"])
            r2 = await s.upsert_web_task(1, "w1", "Из веба", "2026-12-28T09:00:00", "2026-12-27T10:05:00")
            self.assertFalse(r2["changed"])
            self.assertEqual(r2["reminded"], 1)
            # смена времени снова открывает напоминание
            r3 = await s.upsert_web_task(1, "w1", "Из веба", "2026-12-28T11:00:00", "2026-12-27T10:10:00")
            self.assertTrue(r3["changed"])
            self.assertEqual(r3["reminded"], 0)
            self.assertEqual((await s.get_task(1, r1["id"]))["remind_at"], "2026-12-28T11:00:00")
            # чужой пользователь не видит и не закрывает дела
            self.assertEqual(await s.complete_web_tasks_except(2, []), [])
            # пустой снимок закрывает только web-дела, дело из бота остаётся активным
            closed = await s.complete_web_tasks_except(1, [])
            self.assertEqual([r["id"] for r in closed], [r1["id"]])
            active = await s.list_tasks(1, done=0)
            self.assertEqual([r["id"] for r in active], [bot_tid])
            self.assertEqual(await s.list_web_tasks(1, done=1), [r for r in [await s.get_task(1, r1["id"])]])
        run(go())

    def test_upcoming_reminders_and_get_task(self):
        async def go():
            s = self.storage
            tid = await s.add_task(1, "Позвонить врачу", "2026-12-28T09:00:00", "2026-12-27T10:00:00")
            await s.add_task(1, "Без времени", None, "2026-12-27T10:00:00")
            await s.add_task(1, "Просрочено", "2026-12-27T08:00:00", "2026-12-27T07:00:00")
            await s.add_task(2, "Чужое", "2026-12-28T09:30:00", "2026-12-27T10:00:00")
            upcoming = await s.upcoming_reminders(1, "2026-12-27T10:00:00")
            self.assertEqual([r["id"] for r in upcoming], [tid])
            row = await s.get_task(1, tid)
            self.assertEqual(row["title"], "Позвонить врачу")
            self.assertIsNone(await s.get_task(2, tid))  # чужое дело не видно
            await s.complete_task(1, tid)
            self.assertEqual(len(await s.upcoming_reminders(1, "2026-12-27T10:00:00")), 0)
            self.assertEqual((await s.get_task(1, tid))["done"], 1)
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

    def test_user_products_crud_and_isolation(self):
        async def go():
            s = self.storage
            pid = await s.save_user_product(1, "Мой творог", {"kcal": 150, "p": 12, "f": 5, "c": 8}, "2026-12-27T10:00:00")
            self.assertGreater(pid, 0)
            rows = await s.list_user_products(1)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["normalized_name"], "мой творог")
            # обновление по нормализованному имени (регистр/ё), без дубля
            pid2 = await s.save_user_product(1, "мой творог", {"kcal": 160, "p": 13, "f": 5, "c": 8}, "2026-12-27T10:05:00")
            self.assertEqual(pid2, pid)
            rows = await s.list_user_products(1)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["kcal"], 160)
            got = await s.get_user_product(1, "Мой творог")
            self.assertEqual(got["protein"], 13)
            # у другого пользователя свой набор продуктов
            self.assertIsNone(await s.get_user_product(2, "Мой творог"))
            await s.save_user_product(2, "Мой творог", {"kcal": 100}, "2026-12-27T10:10:00")
            self.assertEqual(len(await s.list_user_products(1)), 1)
            self.assertEqual(len(await s.list_user_products(2)), 1)
            self.assertEqual((await s.get_user_product(2, "мой творог"))["kcal"], 100)
            self.assertTrue(await s.delete_user_product(1, "Мой творог"))
            self.assertFalse(await s.delete_user_product(1, "Мой творог"))
            self.assertIsNone(await s.get_user_product(1, "Мой творог"))
            self.assertIsNotNone(await s.get_user_product(2, "Мой творог"))
        run(go())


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

    def test_food_catalog_matches_web_values(self):
        # те же цифры, что в веб-приложении и data/products_base.json
        d = parse_local("Съел 200 г гречки", self.NOW)
        self.assertEqual(d["items"][0]["name"], "Гречка варёная")
        self.assertEqual(d["items"][0]["source"], "base")
        self.assertEqual(d["calories"], 220)
        self.assertEqual(d["weight_grams"], 200)
        self.assertEqual(d["protein"], 8.4)  # как в справочнике: 4.2 г на 100 г (варёная, не сухая крупа)
        self.assertEqual(set(d["vitamins"].keys()), {"C", "D", "B12", "iron"})
        self.assertFalse(d["has_ai_estimate"])
        # сырое/сухое — только при явном маркере, по умолчанию готовое
        raw = parse_local("Съел 200 г сухой гречки", self.NOW)
        self.assertEqual(raw["items"][0]["name"], "Гречка сухая крупа")
        self.assertEqual(raw["calories"], 658)
        self.assertEqual(parse_local("Съел 200 г риса", self.NOW)["calories"], 260)
        self.assertEqual(parse_local("Съел 200 г сухого риса", self.NOW)["calories"], 688)
        self.assertEqual(parse_local("Съел 200 г куриной грудки", self.NOW)["calories"], 330)
        self.assertEqual(parse_local("Съел 200 г сырой куриной грудки", self.NOW)["calories"], 240)
        self.assertEqual(parse_local("Съел 200 г овсянки", self.NOW)["calories"], 176)
        self.assertEqual(parse_local("Съел 200 г сухой овсянки", self.NOW)["calories"], 704)
        mac = parse_local("Съел 200 г сухих макарон", self.NOW)
        self.assertEqual(mac["items"][0]["name"], "Макароны сухие")
        self.assertEqual(mac["calories"], 688)
        self.assertEqual(parse_local("Съел 200 г макарон", self.NOW)["calories"], 300)
        # несколько продуктов в одной фразе
        two = parse_local("Съел 2 яйца и 200 г гречки", self.NOW)
        self.assertEqual(len(two["items"]), 2)
        self.assertEqual(two["calories"], 173 + 220)
        # сложное блюдо, которого нет в справочнике, остаётся заготовкой для ИИ
        unknown = parse_local("Съел жареного осьминога", self.NOW)
        self.assertEqual(unknown["type"], "food")
        self.assertEqual(unknown["items"], [])
        self.assertNotIn("has_ai_estimate", unknown)

    def test_food_my_products_priority(self):
        my = [{
            "id": "u1", "name": "Гречка", "state": "any", "aliases": ["гречка"],
            "per100": {"kcal": 150, "p": 5, "f": 1, "c": 30}, "source": "my",
        }, {
            "id": "u2", "name": "Мой протеиновый батончик", "state": "any", "aliases": ["протеиновый батончик"],
            "per100": {"kcal": 380, "p": 30, "f": 12, "c": 35}, "source": "my",
        }]
        d = parse_local("Съел 200 г гречки", self.NOW, user_products=my)
        self.assertEqual(d["items"][0]["name"], "Гречка")
        self.assertEqual(d["items"][0]["source"], "my")
        self.assertEqual(d["calories"], 300)
        # без «Моих продуктов» — базовый справочник
        self.assertEqual(parse_local("Съел 200 г гречки", self.NOW)["items"][0]["name"], "Гречка варёная")
        # продукт, которого нет в базе, но есть у пользователя
        d2 = parse_local("Съел протеиновый батончик", self.NOW, user_products=my)
        self.assertEqual(d2["items"][0]["name"], "Мой протеиновый батончик")
        self.assertEqual(d2["items"][0]["source"], "my")
        self.assertGreater(d2["calories"], 0)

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

    def test_expense_amount_ignores_units(self):
        # «2 кг» / «2 л» — это количество, а не сумма
        d = parse_local("Купил 2 кг картошки", self.NOW)
        self.assertEqual(d["type"], "expense")
        self.assertIsNone(d["amount_byn"])
        d2 = parse_local("Купил молоко 2 л за 5 рублей", self.NOW)
        self.assertEqual(d2["type"], "expense")
        self.assertEqual(d2["amount_byn"], 5.0)
        d3 = parse_local("Купил хлеб в Копеечке за 2 руб 50 коп", self.NOW)
        self.assertEqual(d3["amount_byn"], 2.5)
        self.assertEqual(d3["store"], "Копеечка")

    def test_taxi_without_verb(self):
        d = parse_local("Такси 15 рублей", self.NOW)
        self.assertEqual(d["type"], "expense")
        self.assertEqual(d["amount_byn"], 15.0)
        self.assertEqual(d["category"], "Транспорт")

    def test_expense_date(self):
        d = parse_local("Вчера потратил 20 рублей на такси", self.NOW)
        self.assertEqual(d["type"], "expense")
        self.assertEqual(d["date"], "2026-12-26")
        self.assertEqual(parse_local("Позавчера купил билеты за 30 рублей", self.NOW)["date"], "2026-12-25")
        self.assertIsNone(parse_local("Купил хлеб за 2 рубля", self.NOW).get("date"))

    def test_shopping_decimal_comma(self):
        d = parse_local("Купить молоко 2,5%, хлеб и яйца", self.NOW)
        self.assertEqual(d["type"], "shopping")
        self.assertEqual(len(d["items"]), 3)
        self.assertEqual(d["items"][0]["name"], "Молоко 2,5%")
        d2 = parse_local("Добавь в покупки молоко 2,5% и хлеб", self.NOW)
        self.assertEqual(len(d2["items"]), 2)

    def test_reminder_weekday_relative_dayparts(self):
        d = parse_local("Напомни в пятницу в 10:00 позвонить маме", self.NOW)
        self.assertEqual(d["reminder_time"], "2027-01-01T10:00:00")
        w = parse_local("Напомни в среду купить торт", self.NOW)
        self.assertEqual(w["type"], "task")
        self.assertEqual(w["reminder_time"], "2026-12-30T09:00:00")
        r = parse_local("Напомни через неделю проверить отчёт", self.NOW)
        self.assertEqual(r["reminder_time"], "2027-01-03T12:00:00")
        h = parse_local("Напомни через полчаса позвонить", self.NOW)
        self.assertEqual(h["reminder_time"], "2026-12-27T12:30:00")
        m = parse_local("Напомни утром выпить таблетку", self.NOW)
        self.assertEqual(m["reminder_time"], "2026-12-28T09:00:00")  # 12:00 — утро уже прошло

    def test_reminder_without_time_warns(self):
        d = parse_local("Напомни позвонить маме", self.NOW)
        self.assertEqual(d["type"], "task")
        self.assertIsNone(d["reminder_time"])
        self.assertTrue(d.get("_reminderDefault"))
        self.assertNotIn("_reminderDefault", parse_local("Позвонить маме", self.NOW))


class ConfigTests(unittest.TestCase):
    def test_app_url_env(self):
        import config
        old = os.environ.get("APP_URL")
        try:
            os.environ["APP_URL"] = "https://example.github.io/app/"
            cfg = config.get_config()
        finally:
            if old is None:
                os.environ.pop("APP_URL", None)
            else:
                os.environ["APP_URL"] = old
        # хвостовой слэш срезан — ссылки в боте строятся предсказуемо
        self.assertEqual(cfg.app_url, "https://example.github.io/app")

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
        main = bot_main
        self.assertEqual(main._positive_amount("12.50"), 12.5)
        self.assertEqual(main._positive_amount(250), 250.0)
        for bad in (None, "", "abc", 0, -5, float("nan"), float("inf")):
            self.assertIsNone(main._positive_amount(bad))
        # main.py импортируется без ошибок, обработчики команд зарегистрированы
        self.assertGreaterEqual(len(main.router.message.handlers), 10)
        # callback-хендлеров два: подтверждение черновика и кнопка «Разрешить доступ»
        self.assertEqual(len(main.router.callback_query.handlers), 2)

    def test_schedule_row_restore_and_cancel(self):
        import config
        main = bot_main
        from reminders import ReminderScheduler

        async def go():
            async def cb(uid, tid, title):
                pass

            sched = ReminderScheduler("Europe/Minsk")
            sched.start(cb)
            try:
                cfg = config.Config(tz_name="Europe/Minsk", tz=TZ)
                future = datetime.now(TZ) + timedelta(hours=1)
                # будущее наивное время из SQLite -> ставится в планировщик
                self.assertTrue(main._schedule_row(sched, cfg, 1, {
                    "id": 7, "title": "Позвонить", "remind_at": future.replace(tzinfo=None).isoformat()}))
                self.assertTrue(sched.has_job(7))
                # закрытие дела снимает напоминание
                self.assertTrue(sched.cancel(7))
                self.assertFalse(sched.has_job(7))
                self.assertFalse(sched.cancel(7))  # повторно — не ошибка
                # прошлое и мусор не планируются
                self.assertFalse(main._schedule_row(sched, cfg, 1, {
                    "id": 8, "title": "Старое", "remind_at": (datetime.now(TZ) - timedelta(hours=1)).isoformat()}))
                self.assertFalse(main._schedule_row(sched, cfg, 1, {"id": 9, "title": "Битое", "remind_at": "не время"}))
                self.assertFalse(main._schedule_row(sched, cfg, 1, {"id": 10, "title": "Пустое", "remind_at": None}))
            finally:
                sched.shutdown()

        run(go())


class AppLinkTests(unittest.TestCase):
    def test_install_url_and_helpers(self):
        from config import Config
        main = bot_main

        # ?install=1 добавляется к ссылке на приложение
        self.assertEqual(main._install_url("https://x.github.io/app"), "https://x.github.io/app?install=1")
        self.assertEqual(main._install_url("https://x.github.io/app?a=1"), "https://x.github.io/app?a=1&install=1")

        # без APP_URL клавиатура и html пустые — бот не падает
        cfg_empty = Config(tz_name="Europe/Minsk", tz=TZ)
        self.assertIsNone(main._app_keyboard(cfg_empty))
        self.assertEqual(main._app_html(cfg_empty), "")

        cfg = Config(tz_name="Europe/Minsk", tz=TZ, app_url="https://x.github.io/app")
        kb = main._app_keyboard(cfg)
        # reply-клавиатура: только из KeyboardButton с web_app Telegram передаёт initData
        # и разрешает sendData — иначе кнопка «📤 В бот» в приложении не работает
        self.assertEqual(len(kb.keyboard[0]), 2)
        self.assertEqual(kb.keyboard[0][0].url, "https://x.github.io/app")
        self.assertEqual(kb.keyboard[0][1].url, "https://x.github.io/app?install=1")
        self.assertEqual(len(kb.keyboard[1]), 1)
        self.assertIsNotNone(kb.keyboard[1][0].web_app)
        self.assertEqual(kb.keyboard[1][0].web_app.url, "https://x.github.io/app")
        self.assertTrue(kb.resize_keyboard)
        html_text = main._app_html(cfg)
        self.assertIn("Умный день", html_text)
        self.assertIn("install=1", html_text)

    def test_app_command_access(self):
        from config import Config
        main = bot_main

        class FakeStorage:
            async def is_allowed(self, user_id, allowed):
                return bool(allowed) and user_id in allowed

        async def go():
            s = FakeStorage()
            cfg = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,),
                         app_url="https://x.github.io/app")
            # свой пользователь получает ссылку и клавиатуру
            m = FakeMessage(1)
            await main.cmd_app(m, s, cfg)
            self.assertEqual(len(m.answers), 1)
            self.assertIn("Умный день", m.answers[0])
            # постороннему — отказ
            m2 = FakeMessage(2)
            await main.cmd_app(m2, s, cfg)
            self.assertIn("персональный", m2.answers[0])
            # без APP_URL — понятная подсказка, а не пустой ответ
            cfg_empty = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,), app_url="")
            m3 = FakeMessage(1)
            await main.cmd_app(m3, s, cfg_empty)
            self.assertIn("APP_URL", m3.answers[0])

        run(go())


class WebAppBridgeTests(unittest.TestCase):
    """Мост из PWA в бот: нормализация данных Telegram.WebApp.sendData."""

    def test_webapp_meals_normalization(self):
        main = bot_main
        # корректный payload — нормализация полей и обрезка мусора
        payload = {"type": "sync", "day": "2026-12-29", "meals": [
            {"meal": "  Завтрак ", "title": "  овсянка   200 г ", "grams": 200, "kcal": 220, "p": 6, "f": 4, "c": 40},
            {"title": "хлебец"},  # meal по умолчанию — Перекус
            "мусор",  # не словарь — пропускается
            {"title": "   "},  # пустой title — пропускается
        ]}
        meals = main._webapp_meals(payload)
        self.assertEqual(len(meals), 2)
        self.assertEqual(meals[0]["meal"], "Завтрак")
        self.assertEqual(meals[0]["title"], "овсянка 200 г")
        self.assertEqual(meals[1]["meal"], "Перекус")
        # не-JSON и пустой payload — пустой список, без исключения
        self.assertEqual(main._webapp_meals(None), [])
        self.assertEqual(main._webapp_meals({"type": "sync"}), [])
        self.assertEqual(main._webapp_meals({"meals": "не список"}), [])

    def test_webapp_meals_caps_and_truncates(self):
        main = bot_main
        # не более 50 приёмов пищи; title обрезается до 160 символов
        meals = main._webapp_meals({"meals": [{"title": "я" * 300}] * 80})
        self.assertEqual(len(meals), 50)
        self.assertEqual(len(meals[0]["title"]), 160)

    def test_webapp_day_and_dedupe_signature(self):
        main = bot_main
        now = datetime(2026, 12, 27, 12, 0, tzinfo=TZ)
        self.assertEqual(main._webapp_day({"day": "2026-12-26"}, now), "2026-12-26")
        self.assertEqual(main._webapp_day({"day": "вчера"}, now), "2026-12-27")
        self.assertEqual(main._webapp_day({"day": "2026-02-31"}, now), "2026-12-27")
        self.assertEqual(main._webapp_day({}, now), "2026-12-27")
        sig = main._webapp_meal_sig("Завтрак", " овсянка   200 г ", 200, 220, 6, 4, 40)
        self.assertEqual(sig, main._webapp_meal_sig("Завтрак", "овсянка 200 г", 200.4, 220, 6.0, 4, 40))
        self.assertNotEqual(sig, main._webapp_meal_sig("Обед", "овсянка 200 г", 200, 220, 6, 4, 40))
        self.assertNotEqual(sig, main._webapp_meal_sig("Завтрак", "овсянка 200 г", 250, 220, 6, 4, 40))

    def test_webapp_tasks_normalization_and_timezone(self):
        main = bot_main
        now = datetime(2026, 12, 27, 12, 0, tzinfo=TZ)
        # ключа tasks нет или он битый — None (дела в боте не трогаем)
        self.assertIsNone(main._webapp_tasks({"type": "sync"}, now))
        self.assertIsNone(main._webapp_tasks({"tasks": "не список"}, now))
        # пустой список — это снимок «активных дел нет»
        self.assertEqual(main._webapp_tasks({"tasks": []}, now), [])
        payload = {"tasks": [
            {"id": " w1 ", "title": "  Позвонить   врачу ", "reminderAt": "2026-12-27T15:30:00.000Z"},
            {"id": "w2", "title": "Купить хлеб", "reminderAt": None},
            {"id": "w1", "title": "Дубль"},
            {"id": "", "title": "Без id"},
            {"id": "w3", "title": "   "},
            {"id": "w4", "title": "Готово", "done": True},
            {"id": "w5", "title": "Битое время", "reminderAt": "вчера"},
            "мусор",
        ]}
        tasks = main._webapp_tasks(payload, now)
        self.assertEqual([t["id"] for t in tasks], ["w1", "w2", "w5"])
        self.assertEqual(tasks[0]["title"], "Позвонить врачу")
        # UTC из браузера переводится в локальное время бота (Europe/Minsk, +3)
        self.assertEqual(tasks[0]["remind_at"], "2026-12-27T18:30:00")
        self.assertIsNone(tasks[1]["remind_at"])
        self.assertIsNone(tasks[2]["remind_at"])

    def test_draft_preview_warns_missing_reminder_time(self):
        main = bot_main
        now = datetime(2026, 12, 27, 12, 0, tzinfo=TZ)
        text = main._draft_preview({"type": "task", "title": "Позвонить маме", "reminder_time": None,
                                    "_reminderDefault": True}, now, "Локальный разбор")
        self.assertIn("Время напоминания не распознано", text)
        text2 = main._draft_preview({"type": "task", "title": "Позвонить маме", "reminder_time": None},
                                    now, "Локальный разбор")
        self.assertNotIn("не распознано", text2)
        text3 = main._draft_preview({"type": "expense", "title": "Такси", "amount_byn": 20.0,
                                     "category": "Транспорт", "date": "2026-12-26"}, now, "Локальный разбор")
        self.assertIn("Дата: 2026-12-26", text3)


class WebAppTasksSyncHandlerTests(unittest.TestCase):
    def test_sync_creates_updates_closes_and_schedules(self):
        import config
        main = bot_main

        async def go():
            tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
            tmp.close()
            s = Storage(tmp.name)
            await s.open()
            try:
                cfg = config.Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,))
                sched = FakeSched()

                def msg_with(payload):
                    m = FakeMessage(1)
                    m.web_app_data = SimpleNamespace(data=json.dumps(payload, ensure_ascii=False))
                    return m

                payload = {"type": "sync", "day": "2026-12-27", "meals": [], "tasks": [
                    {"id": "w1", "title": "Позвонить врачу", "reminderAt": "2026-12-28T06:30:00.000Z"},
                    {"id": "w2", "title": "Купить хлеб", "reminderAt": None},
                ]}
                m1 = msg_with(payload)
                await main.on_web_app_data(m1, s, cfg, sched)
                self.assertEqual(len(m1.answers), 1)
                self.assertIn("добавлено 2", m1.answers[0])
                self.assertIn("Напоминаний запланировано: 1", m1.answers[0])
                rows = await s.list_tasks(1, done=0)
                self.assertEqual(len(rows), 2)
                self.assertEqual(len(sched.scheduled), 1)
                self.assertEqual(sched.scheduled[0][3].strftime("%Y-%m-%d %H:%M"), "2026-12-28 09:30")

                # повтор без изменений — без дублей и без повторного планирования
                m2 = msg_with(payload)
                await main.on_web_app_data(m2, s, cfg, sched)
                self.assertIn("без изменений", m2.answers[0])
                self.assertEqual(len(await s.list_tasks(1, done=0)), 2)
                self.assertEqual(len(sched.scheduled), 1)

                # смена времени у w1 и удаление w2 из веба
                payload2 = {"type": "sync", "day": "2026-12-27", "meals": [], "tasks": [
                    {"id": "w1", "title": "Позвонить врачу", "reminderAt": "2026-12-28T08:00:00.000Z"},
                ]}
                m3 = msg_with(payload2)
                await main.on_web_app_data(m3, s, cfg, sched)
                self.assertIn("обновлено 1", m3.answers[0])
                self.assertIn("закрыто 1", m3.answers[0])
                active = await s.list_tasks(1, done=0)
                self.assertEqual([r["web_id"] for r in active], ["w1"])
                self.assertEqual(active[0]["remind_at"], "2026-12-28T11:00:00")
                self.assertEqual(len(sched.scheduled), 2)
                self.assertTrue(len(sched.cancelled) >= 2)  # старый job w1 и закрытый w2

                # пустой снимок закрывает оставшееся web-дело
                m4 = msg_with({"type": "sync", "tasks": []})
                await main.on_web_app_data(m4, s, cfg, sched)
                self.assertIn("закрыто 1", m4.answers[0])
                self.assertEqual(await s.list_tasks(1, done=0), [])
            finally:
                await s.close()
                os.unlink(tmp.name)

        run(go())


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
        self.assertIsNone(out2.get("source"))
        # метка источника и модели переносится из ИИ-ответа (нужна для «оценка ИИ» и ai_estimated)
        ai3 = {"type": "food", "title": "Гречка", "calories": 220, "source": "ai", "model": "qwen/qwen4-35b-a3b"}
        out3 = _merge(local, ai3)
        self.assertEqual(out3["source"], "ai")
        self.assertEqual(out3["model"], "qwen/qwen4-35b-a3b")
        # дата расхода («вчера») переносится из ответа ИИ
        local_e = parse_local("Потратил 20 рублей на такси", datetime(2026, 12, 27, 12, 0, tzinfo=TZ))
        out4 = _merge(local_e, {"type": "expense", "title": "Такси", "amount_byn": 20, "date": "2026-12-26"})
        self.assertEqual(out4["date"], "2026-12-26")

    def test_local_food_phrase_uses_catalog(self):
        import ai_bridge

        async def go():
            d = await parse_phrase("Съел 200 г сухих макарон", datetime(2026, 12, 27, 12, 0, tzinfo=TZ),
                                   backend_url="", backend_token="")
            self.assertEqual(d["source"], "local")
            self.assertEqual(d["type"], "food")
            self.assertEqual(d["items"][0]["name"], "Макароны сухие")
            self.assertEqual(d["calories"], 688)
            self.assertFalse(d["has_ai_estimate"])
            # «Мои продукты» передаются в локальный разбор и важнее базы
            my = [{"id": "u1", "name": "Гречка", "state": "any", "aliases": ["гречка"],
                   "per100": {"kcal": 150, "p": 5, "f": 1, "c": 30}, "source": "my"}]
            d2 = await parse_phrase("Съел 200 г гречки", datetime(2026, 12, 27, 12, 0, tzinfo=TZ),
                                    backend_url="", backend_token="", user_products=my)
            self.assertEqual(d2["items"][0]["source"], "my")
            self.assertEqual(d2["calories"], 300)
            # заготовка без продуктов не превращается в «оценку ИИ»
            d3 = await parse_phrase("Съел жареного осьминога", datetime(2026, 12, 27, 12, 0, tzinfo=TZ),
                                    backend_url="", backend_token="")
            self.assertEqual(d3["items"], [])
            self.assertFalse(d3.get("has_ai_estimate"))
            self.assertTrue(hasattr(ai_bridge, "_finalize"))

        run(go())

    def test_ai_food_resolved_by_hierarchy(self):
        import ai_bridge

        local = parse_local("Съел гречку и авторское блюдо шефа", datetime(2026, 12, 27, 12, 0, tzinfo=TZ))
        ai = {"type": "food", "title": "Гречка и блюдо шефа", "source": "ai", "model": "qwen/qwen4-35b-a3b",
              "meal_type": "Обед",
              "items": [
                  {"name": "Гречка", "grams": 200, "calories": 999, "protein": 99, "fat": 99, "carbs": 99},
                  {"name": "Авторское блюдо шефа", "grams": 250, "calories": 512, "protein": 25.5, "fat": 20.2, "carbs": 44.4},
              ]}
        out = ai_bridge._finalize(_merge(local, ai), None, None)
        self.assertEqual(out["source"], "ai")
        self.assertEqual(out["items"][0]["name"], "Гречка варёная")
        self.assertEqual(out["items"][0]["source"], "base")
        self.assertEqual(out["items"][0]["kcal"], 220)
        self.assertEqual(out["items"][1]["source"], "ai")
        self.assertEqual(out["items"][1]["kcal"], 512)
        self.assertEqual(out["calories"], 220 + 512)
        self.assertTrue(out["has_ai_estimate"])

        # «Мои продукты» строго важнее базы и ответа ИИ
        my = [{"id": "u1", "name": "Гречка", "state": "any", "aliases": ["гречка"],
               "per100": {"kcal": 150, "p": 5, "f": 1, "c": 30}, "source": "my"}]
        out2 = ai_bridge._finalize(_merge(local, ai), my, None)
        self.assertEqual(out2["items"][0]["name"], "Гречка")
        self.assertEqual(out2["items"][0]["source"], "my")
        self.assertEqual(out2["items"][0]["kcal"], 300)
        self.assertEqual(out2["calories"], 300 + 512)

        # только известные продукты — оценка ИИ не нужна
        ai_known = {"type": "food", "title": "Гречка", "source": "ai",
                    "items": [{"name": "Гречка", "grams": 200, "calories": 999}]}
        out3 = ai_bridge._finalize(_merge(local, ai_known), None, None)
        self.assertEqual(out3["items"][0]["source"], "base")
        self.assertFalse(out3["has_ai_estimate"])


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

    def test_naive_db_times_with_aware_now(self):
        # В SQLite remind_at хранится локальным ISO без пояса — не должно падать
        now = datetime(2026, 12, 30, 7, 50, tzinfo=TZ)
        sched = ReminderScheduler("Europe/Minsk")
        rows = [
            {"id": 1, "user_id": 1, "title": "свежее", "remind_at": "2026-12-29T10:00"},
            {"id": 2, "user_id": 1, "title": "старое", "remind_at": "2026-12-27T07:15"},
            {"id": 3, "user_id": 1, "title": "с поясом", "remind_at": "2026-12-29T11:00:00+03:00"},
        ]
        send, mark = sched.catchup(rows, now, 24.0)
        self.assertEqual([r["id"] for r in send], [1, 3])
        self.assertEqual([r["id"] for r in mark], [2])


class FakeUser:
    def __init__(self, uid: int, username: str | None = None, first_name: str | None = None):
        self.id = uid
        self.username = username
        self.first_name = first_name


class FakeMessage:
    """Минимальная заглушка сообщения Telegram для прямого вызова обработчиков."""

    def __init__(self, uid: int, text: str = "", username: str | None = None,
                 first_name: str | None = None):
        self.from_user = FakeUser(uid, username, first_name)
        self.text = text
        self.answers: list[str] = []
        self.edits: list[str] = []
        self.answer_markups: list = []
        self.edit_markups: list = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append(text)
        self.answer_markups.append(kwargs.get("reply_markup"))

    async def edit_text(self, text: str, **kwargs) -> None:
        self.edits.append(text)
        self.edit_markups.append(kwargs.get("reply_markup"))


class FakeBot:
    """Заглушка Bot: собирает отправленные сообщения (chat_id, текст) и клавиатуры."""

    def __init__(self):
        self.sent: list[tuple[int, str]] = []
        self.sent_markups: list = []

    async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
        self.sent.append((chat_id, text))
        self.sent_markups.append(kwargs.get("reply_markup"))


class FakeCallback:
    def __init__(self, uid: int, data: str, message: FakeMessage | None = None):
        self.from_user = FakeUser(uid)
        self.data = data
        self.message = message or FakeMessage(uid)
        self.bot = FakeBot()
        self.answers: list[str] = []

    async def answer(self, text: str = "", **kwargs) -> None:
        self.answers.append(text)


class FakeSched:
    def __init__(self):
        self.cancelled: list[int] = []
        self.scheduled: list[tuple] = []
        self.jobs: set[int] = set()

    def schedule(self, user_id: int, task_id: int, title: str, run_at) -> bool:
        self.scheduled.append((user_id, task_id, title, run_at))
        self.jobs.add(task_id)
        return True

    def has_job(self, task_id: int) -> bool:
        return task_id in self.jobs

    def cancel(self, task_id: int) -> bool:
        self.cancelled.append(task_id)
        self.jobs.discard(task_id)
        return True


def _food_draft(ai_items: bool = True) -> dict:
    items = [{"name": "Гречка", "grams": 200, "kcal": 220, "p": 6.8, "f": 1.8, "c": 44.4,
              "source": "base"}]
    if ai_items:
        items.append({"name": "Авторское блюдо шефа", "grams": 150, "kcal": 300, "p": 6, "f": 15, "c": 36, "source": "ai"})
    return {"type": "food", "title": "Гречка и авторское блюдо шефа", "meal_type": "Обед",
            "weight_grams": 350, "calories": 520, "protein": 12.8, "fat": 16.8, "carbs": 80.4,
            "vitamins": {"C": 0, "D": 0, "B12": 0, "iron": 2.5}, "items": items,
            "source": "ai", "model": "qwen/qwen4-35b-a3b", "has_ai_estimate": ai_items}


class FoodDraftHandlerTests(unittest.TestCase):
    def test_preview_tags_and_save_button_only_for_ai_items(self):
        main = bot_main

        now = datetime(2026, 12, 27, 12, 0, tzinfo=TZ)
        text = main._draft_preview(_food_draft(True), now, "ИИ: qwen/qwen4-35b-a3b")
        self.assertIn("[База]", text)
        self.assertIn("[ИИ ~]", text)
        self.assertIn("(оценка ИИ)", text)
        self.assertIn("💾 В мои продукты", text)
        kb = main._draft_keyboard(_food_draft(True), "tok")
        datas = [b.callback_data for row in kb.inline_keyboard for b in row]
        self.assertIn("sl:save:tok", datas)
        self.assertIn("sl:ok:tok", datas)
        self.assertIn("sl:no:tok", datas)
        # если все позиции из справочника — кнопки сохранения нет, и оценка ИИ не упоминается
        kb2 = main._draft_keyboard(_food_draft(False), "tok")
        datas2 = [b.callback_data for row in kb2.inline_keyboard for b in row]
        self.assertNotIn("sl:save:tok", datas2)
        text2 = main._draft_preview(_food_draft(False), now, "ИИ: qwen")
        self.assertNotIn("(оценка ИИ)", text2)
        self.assertIn("без оценки ИИ", text2)

    def test_on_text_shows_save_button_and_uses_user_catalog(self):
        import config
        main = bot_main

        async def go():
            tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
            tmp.close()
            s = Storage(tmp.name)
            await s.open()
            orig = main.parse_phrase
            seen = {}

            async def fake_parse(text, now, backend_url="", backend_token="", timeout=20.0,
                                 user_products=None, base_products=None):
                seen["user_products"] = user_products
                return _food_draft(True)

            try:
                cfg = config.Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,))
                await s.save_user_product(1, "Гречка", {"kcal": 150, "p": 5, "f": 1, "c": 30}, "2026-12-27T10:00:00")
                main.parse_phrase = fake_parse
                msg = FakeMessage(1, "Съел гречку и авторское блюдо шефа")
                await main.on_text(msg, s, cfg)
                self.assertEqual(len(msg.answers), 1)
                self.assertIn("[ИИ ~]", msg.answers[0])
                kb = msg.answer_markups[0]
                datas = [b.callback_data for row in kb.inline_keyboard for b in row]
                self.assertTrue(any(d.startswith("sl:save:") for d in datas))
                self.assertEqual(len(seen["user_products"]), 1)
                self.assertEqual(seen["user_products"][0]["name"], "Гречка")
                self.assertEqual(seen["user_products"][0]["source"], "my")
                main._pending.clear()
            finally:
                main.parse_phrase = orig
                await s.close()
                os.unlink(tmp.name)

        run(go())

    def test_save_callback_saves_ai_items_keeps_pending_and_next_query_is_my(self):
        import config
        main = bot_main

        async def go():
            tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
            tmp.close()
            s = Storage(tmp.name)
            await s.open()
            try:
                cfg = config.Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,))
                main._pending.clear()
                draft = _food_draft(True)
                main._remember_pending("tok1", 1, draft)

                # чужой пользователь не может сохранить себе чужой черновик
                foreign = FakeCallback(2, "sl:save:tok1")
                await main.on_confirm(foreign, s, FakeSched(), cfg)
                self.assertIn("чужой", foreign.answers[0])
                self.assertEqual(await s.list_user_products(2), [])
                self.assertIn("tok1", main._pending)

                cb = FakeCallback(1, "sl:save:tok1")
                await main.on_confirm(cb, s, FakeSched(), cfg)
                self.assertIn("Сохранено в мои продукты", cb.answers[0])
                self.assertIn("Сохранено в «Мои продукты»", cb.message.edits[0])
                self.assertIn("Авторское блюдо шефа", cb.message.edits[0])
                # черновик остался в _pending, кнопки «Записать/Отмена» на месте
                self.assertIn("tok1", main._pending)
                kb = cb.message.edit_markups[0]
                datas = [b.callback_data for row in kb.inline_keyboard for b in row]
                self.assertNotIn("sl:save:tok1", datas)
                self.assertIn("sl:ok:tok1", datas)
                self.assertIn("sl:no:tok1", datas)

                rows = await s.list_user_products(1)
                self.assertEqual([r["name"] for r in rows], ["Авторское блюдо шефа"])
                self.assertAlmostEqual(rows[0]["kcal"], 200.0, places=0)  # 300 ккал / 150 г * 100
                self.assertAlmostEqual(rows[0]["protein"], 4.0, places=1)
                # позиция в черновике стала «Моей», оценок ИИ больше нет
                self.assertEqual(draft["items"][1]["source"], "my")
                self.assertFalse(main._has_ai_items(draft))
                self.assertEqual(main._ai_food_items(draft), [])

                # повторный клик — сохранять нечего, но черновик жив
                cb2 = FakeCallback(1, "sl:save:tok1")
                await main.on_confirm(cb2, s, FakeSched(), cfg)
                self.assertIn("нечего", cb2.answers[0])
                self.assertIn("tok1", main._pending)

                # следующая фраза берёт значение из «Моих продуктов» без ИИ
                catalog = user_products_to_catalog(rows)
                nxt = parse_local("Съел 150 г авторского блюда шефа", datetime(2026, 12, 27, 12, 0, tzinfo=TZ),
                                  user_products=catalog)
                self.assertEqual(nxt["items"][0]["name"], "Авторское блюдо шефа")
                self.assertEqual(nxt["items"][0]["source"], "my")
                self.assertAlmostEqual(nxt["calories"], 300, delta=2)

                # ✅ по-прежнему записывает приём пищи, но уже без пометки «оценка ИИ»
                ok = FakeCallback(1, "sl:ok:tok1")
                await main.on_confirm(ok, s, FakeSched(), cfg)
                self.assertNotIn("tok1", main._pending)
                self.assertIn("Приём пищи записан", ok.message.edits[0])
                self.assertNotIn("оценка ИИ", ok.message.edits[0])
                meals = await s.meals_on(1, datetime.now(cfg.tz).date().isoformat())
                self.assertEqual(len(meals), 1)
                self.assertEqual(meals[0]["ai_estimated"], 0)
            finally:
                main._pending.clear()
                await s.close()
                os.unlink(tmp.name)

        run(go())


class TaskCommandsTests(unittest.TestCase):
    def test_start_bootstrap_only_first_user(self):
        from config import Config
        main = bot_main

        async def go():
            tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
            tmp.close()
            s = Storage(tmp.name)
            await s.open()
            try:
                cfg = Config(tz_name="Europe/Minsk", tz=TZ)  # ALLOWED_USER_IDS пуст
                first = FakeMessage(1)
                await main.cmd_start(first, s, cfg, FakeBot())
                self.assertIn("Умный день", first.answers[0])
                self.assertTrue(await s.is_allowed(1, ()))

                # второй человек в bootstrap-режиме получает отказ и не регистрируется
                second = FakeMessage(2)
                await main.cmd_start(second, s, cfg, FakeBot())
                self.assertIn("персональный", second.answers[0])
                self.assertIn("<code>2</code>", second.answers[0])
                self.assertFalse(await s.is_allowed(2, ()))

                # явный белый список пускает только перечисленных ID
                cfg2 = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(5,))
                allowed_user = FakeMessage(5)
                await main.cmd_start(allowed_user, s, cfg2, FakeBot())
                self.assertIn("Умный день", allowed_user.answers[0])
                self.assertTrue(await s.is_allowed(5, (5,)))
                stranger = FakeMessage(6)
                await main.cmd_start(stranger, s, cfg2, FakeBot())
                self.assertIn("персональный", stranger.answers[0])
                self.assertFalse(await s.is_allowed(6, (5,)))
            finally:
                await s.close()
                os.unlink(tmp.name)

        run(go())

    def test_tasks_and_done_handlers(self):
        from aiogram.filters import CommandObject
        from config import Config
        main = bot_main

        async def go():
            tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
            tmp.close()
            s = Storage(tmp.name)
            await s.open()
            try:
                cfg = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,))
                tid = await s.add_task(1, "Позвонить <врачу>", "2026-12-28T09:00:00", "2026-12-27T10:00:00")
                other = await s.add_task(2, "Чужое", None, "2026-12-27T10:00:00")
                sched = FakeSched()

                # /tasks: номер, экранированный заголовок, подсказка про /done
                m = FakeMessage(1)
                await main.cmd_tasks(m, s, cfg)
                self.assertIn(f"#{tid}", m.answers[0])
                self.assertIn("&lt;врачу&gt;", m.answers[0])
                self.assertIn("/done", m.answers[0])

                # /done без номера — подсказка, напоминания не трогаем
                m = FakeMessage(1)
                await main.cmd_done(m, s, sched, cfg, CommandObject(command="done", args=None))
                self.assertIn("Формат", m.answers[0])
                self.assertEqual(sched.cancelled, [])

                # чужое дело закрыть нельзя
                m = FakeMessage(1)
                await main.cmd_done(m, s, sched, cfg, CommandObject(command="done", args=str(other)))
                self.assertIn("не найдено", m.answers[0])
                self.assertEqual((await s.get_task(2, other))["done"], 0)

                # своё дело закрывается, напоминание снимается; видны «#id» и «,», и несуществующий номер
                m = FakeMessage(1)
                await main.cmd_done(m, s, sched, cfg, CommandObject(command="done", args=f"#{tid}, 999"))
                self.assertIn(f"✅ #{tid} выполнено", m.answers[0])
                self.assertIn("#999 — дело не найдено", m.answers[0])
                self.assertEqual(sched.cancelled, [tid])
                self.assertEqual((await s.get_task(1, tid))["done"], 1)

                # повторное закрытие
                m = FakeMessage(1)
                await main.cmd_done(m, s, sched, cfg, CommandObject(command="done", args=str(tid)))
                self.assertIn("уже выполнено", m.answers[0])

                # постороннему пользователю доступ закрыт
                m = FakeMessage(3)
                await main.cmd_tasks(m, s, cfg)
                self.assertIn("персональный", m.answers[0])
            finally:
                await s.close()
                os.unlink(tmp.name)

        run(go())


class AccessControlTests(unittest.TestCase):
    """Управление доступом без рестарта: /allow, /deny, кнопка «✅ Разрешить доступ»."""

    def _storage(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        s = Storage(tmp.name)
        return s, tmp.name

    def test_allow_and_deny_commands(self):
        from aiogram.filters import CommandObject
        from config import Config
        main = bot_main

        async def go():
            s, path = self._storage()
            await s.open()
            try:
                cfg = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,))

                # /allow от не-владельца — отказ
                m = FakeMessage(2)
                await main.cmd_allow(m, s, cfg, CommandObject(command="allow", args="777"))
                self.assertIn("только для владельца", m.answers[0])
                self.assertFalse(await s.is_allowed(777, (1,)))

                # /allow без аргументов — подсказка формата
                m = FakeMessage(1)
                await main.cmd_allow(m, s, cfg, CommandObject(command="allow", args=None))
                self.assertIn("Формат", m.answers[0])

                # /allow от владельца — доступ открыт, пользователь проходит проверку
                m = FakeMessage(1)
                await main.cmd_allow(m, s, cfg, CommandObject(command="allow", args="777"))
                self.assertIn("✅ Доступ для <code>777</code> открыт", m.answers[0])
                self.assertTrue(await s.is_allowed(777, (1,)))
                self.assertIn(777, await s.list_approved())

                # одобренный проходит /start и получает приветствие
                m = FakeMessage(777, username="tester")
                await main.cmd_start(m, s, cfg, FakeBot())
                self.assertIn("Умный день", m.answers[0])

                # /deny от не-владельца — отказ
                m = FakeMessage(2)
                await main.cmd_deny(m, s, cfg, CommandObject(command="deny", args="777"))
                self.assertIn("только для владельца", m.answers[0])
                self.assertTrue(await s.is_allowed(777, (1,)))

                # /deny от владельца — доступ закрыт
                m = FakeMessage(1)
                await main.cmd_deny(m, s, cfg, CommandObject(command="deny", args="777"))
                self.assertIn("🚫 Доступ для <code>777</code> закрыт", m.answers[0])
                self.assertFalse(await s.is_allowed(777, (1,)))
                self.assertNotIn(777, await s.list_approved())

                # /deny не закрывает доступ самому владельцу
                m = FakeMessage(1)
                await main.cmd_deny(m, s, cfg, CommandObject(command="deny", args="1"))
                self.assertIn("это владелец", m.answers[0])
                self.assertTrue(await s.is_allowed(1, (1,)))

                # /deny для неодобренного — мягкое сообщение
                m = FakeMessage(1)
                await main.cmd_deny(m, s, cfg, CommandObject(command="deny", args="888"))
                self.assertIn("не был одобрен", m.answers[0])
            finally:
                await s.close()
                os.unlink(path)

        run(go())

    def test_approval_inline_button(self):
        from config import Config
        main = bot_main

        async def go():
            s, path = self._storage()
            await s.open()
            try:
                cfg = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,))
                bot = FakeBot()

                # незнакомец пишет /start — получает отказ, владелец — запрос с кнопкой
                stranger = FakeMessage(777, username="tester", first_name="Тест")
                await main.cmd_start(stranger, s, cfg, bot)
                self.assertIn("персональный", stranger.answers[0])
                self.assertEqual(len(bot.sent), 1)
                chat_id, text = bot.sent[0]
                self.assertEqual(chat_id, 1)
                self.assertIn("Запрос доступа", text)
                self.assertIn("<code>777</code>", text)
                kb = bot.sent_markups[0]
                self.assertEqual(kb.inline_keyboard[0][0].callback_data, "allow_user:777")

                # не-владелец нажал кнопку — отказ, доступ не открыт
                cb = FakeCallback(2, "allow_user:777")
                await main.on_allow_user(cb, s, cfg)
                self.assertIn("Только владелец", cb.answers[0])
                self.assertFalse(await s.is_allowed(777, (1,)))

                # владелец нажал кнопку — доступ открыт, сообщение обновлено, приветствие отправлено
                cb = FakeCallback(1, "allow_user:777")
                await main.on_allow_user(cb, s, cfg)
                self.assertTrue(await s.is_allowed(777, (1,)))
                self.assertIn("✅ Доступ для <code>777</code> разрешён", cb.message.edits[0])
                # приветствие ушло одобренному пользователю (через cb.bot)
                self.assertTrue(any(cid == 777 and "Умный день" in t for cid, t in cb.bot.sent))

                # после /deny доступ снова закрыт — /start даёт отказ
                await s.revoke_user(777)
                self.assertFalse(await s.is_allowed(777, (1,)))
            finally:
                await s.close()
                os.unlink(path)

        run(go())

    def test_is_allowed_sqlite_and_env(self):
        async def go():
            s, path = self._storage()
            await s.open()
            try:
                # пустой список + пустая БД: bootstrap — первый получает доступ
                self.assertFalse(await s.is_allowed(10, ()))
                await s.add_user(10, "first", "2026-12-30T00:00:00")
                self.assertTrue(await s.is_allowed(10, ()))
                self.assertFalse(await s.is_allowed(11, ()))

                # явный список: ID из .env проходит, чужой — нет, одобренный через БД — проходит
                self.assertTrue(await s.is_allowed(5, (5,)))
                self.assertFalse(await s.is_allowed(6, (5,)))
                await s.approve_user(6, "guest", "2026-12-30T00:00:00")
                self.assertTrue(await s.is_allowed(6, (5,)))
                self.assertEqual(await s.list_approved(), [6])

                # повторное одобрение не дублирует запись
                self.assertFalse(await s.approve_user(6, "guest", "2026-12-30T00:00:00"))
                self.assertEqual(await s.list_approved(), [6])

                # отзыв
                self.assertTrue(await s.revoke_user(6))
                self.assertFalse(await s.revoke_user(6))
                self.assertFalse(await s.is_allowed(6, (5,)))
            finally:
                await s.close()
                os.unlink(path)

        run(go())


class RegressionTests(unittest.TestCase):
    """Регрессии из отчётов о ошибках: суммы с разделителями, /allow после рестарта,
    переоткрытие закрытых дел, «перекусил», категория «Связь и интернет»."""

    def test_catchup_accepts_naive_time_from_db(self):
        # время в SQLite — локальное ISO без пояса, now — с поясом (без фикса был бы TypeError)
        tz = ZoneInfo("Europe/Minsk")
        now = datetime(2026, 12, 30, 12, 0, tzinfo=tz)
        rows = [{"id": 1, "remind_at": "2026-12-30T10:00:00"}, {"id": 2, "remind_at": "2026-12-01T10:00:00"}]
        send, mark = ReminderScheduler("Europe/Minsk").catchup(rows, now, 24)
        self.assertEqual((send, mark), ([rows[0]], [rows[1]]))

    def test_catchup_restores_reminders_of_approved_users(self):
        # одобренный через /allow пользователь есть только в SQLite — догон и будущие
        # напоминания должны восстанавливаться и для него, а не только для ALLOWED_USER_IDS
        from config import Config

        async def go():
            tz = ZoneInfo("Europe/Minsk")
            now = datetime.now(tz)
            path = os.path.join(tempfile.mkdtemp(), "t.db")
            storage = Storage(path)
            await storage.open()
            sched = ReminderScheduler("Europe/Minsk")
            sched.start(lambda *args: asyncio.sleep(0))
            try:
                await storage.approve_user(2, "tester", now.isoformat())
                later = (now + timedelta(days=1)).replace(tzinfo=None, microsecond=0).isoformat()
                task_id = await storage.add_task(2, "тест", later, now.isoformat())
                await bot_main._catchup(None, storage, sched, Config(allowed_user_ids=(1,), tz=tz))
                return sched.has_job(task_id)
            finally:
                sched.shutdown()
                await storage.close()
                os.unlink(path)

        self.assertTrue(run(go()))

    def test_send_reminder_marks_only_on_success_and_bumps_rev(self):
        from config import Config

        async def go():
            tz = ZoneInfo("Europe/Minsk")
            path = os.path.join(tempfile.mkdtemp(), "t.db")
            storage = Storage(path)
            await storage.open()
            old_ref = bot_main._storage_ref
            bot_main._storage_ref = storage
            try:
                now = datetime.now(tz)
                past = (now - timedelta(minutes=5)).replace(tzinfo=None, microsecond=0).isoformat()
                tid = await storage.add_task(1, "Позвонить", past, now.isoformat())
                cfg = Config(allowed_user_ids=(1,), tz=tz)

                class BadBot:
                    async def send_message(self, *a, **k):
                        raise RuntimeError("telegram недоступен")

                class GoodBot:
                    sent = 0

                    async def send_message(self, *a, **k):
                        GoodBot.sent += 1

                with self.assertLogs(level="ERROR"):
                    ok = await bot_main._send_reminder(1, tid, "Позвонить", BadBot(), cfg)
                self.assertFalse(ok)
                row = await storage.get_task(1, tid)
                self.assertEqual(row["reminded"], 0, "при ошибке отправки reminded не ставится")

                rev0 = (await storage.get_sync_state(1))["rev"]
                t0 = now_local_iso(tz)
                ok = await bot_main._send_reminder(1, tid, "Позвонить", GoodBot(), cfg)
                t1 = now_local_iso(tz)
                self.assertTrue(ok)
                self.assertEqual(GoodBot.sent, 1)
                row = await storage.get_task(1, tid)
                self.assertEqual(row["reminded"], 1)
                st = await storage.get_sync_state(1)
                self.assertGreater(st["rev"], rev0, "mark_reminded должен увеличивать rev для дельты PWA")
                self.assertEqual(row["rev"], st["rev"])
                self.assertTrue(t0 <= row["updated_at"] <= t1)
                return True
            finally:
                bot_main._storage_ref = old_ref
                await storage.close()
                os.unlink(path)

        self.assertTrue(run(go()))

    def test_task_changed_from_app_does_not_reschedule_reminded_task(self):
        from config import Config

        class FakeSched:
            def __init__(self):
                self.cancelled = []
                self.scheduled = []

            def cancel(self, task_id):
                self.cancelled.append(task_id)
                return True

            def schedule(self, user_id, task_id, title, run_at):
                self.scheduled.append((user_id, task_id, title, run_at))
                return True

        async def go():
            tz = ZoneInfo("Europe/Minsk")
            cfg = Config(allowed_user_ids=(1,), tz=tz)
            path = os.path.join(tempfile.mkdtemp(), "t.db")
            storage = Storage(path)
            await storage.open()
            try:
                now = datetime.now(tz)
                later = (now + timedelta(hours=2)).replace(tzinfo=None, microsecond=0).isoformat()
                tid = await storage.add_task(1, "Позвонить", later, now.isoformat())
                sched = FakeSched()
                # Новое дело с будущим временем планируется
                await bot_main._on_task_changed(sched, storage, cfg, 1, tid, "Позвонить", later, False)
                self.assertEqual(len(sched.scheduled), 1)
                # Напоминание уже отправлено (reminded=1): push из PWA не планирует его заново
                await storage.mark_reminded(tid, now.isoformat())
                sched.scheduled.clear()
                sched.cancelled.clear()
                await bot_main._on_task_changed(sched, storage, cfg, 1, tid, "Позвонить", later, False)
                self.assertEqual(sched.scheduled, [])
                self.assertEqual(sched.cancelled, [tid])
                # Закрытое дело — только снятие
                await bot_main._on_task_changed(sched, storage, cfg, 1, tid, "Позвонить", later, True)
                self.assertEqual(sched.cancelled, [tid, tid])
                self.assertEqual(sched.scheduled, [])
                return True
            finally:
                await storage.close()
                os.unlink(path)

        self.assertTrue(run(go()))

    def test_amounts_with_thousand_separators(self):
        from local_parser import normalize_numbers
        cases = {
            "купил хлеб за 1 200 рублей": 1200, "заплатил 1 250,50 за квартиру": 1250.5,
            "заплатил 1,250.50 за ремонт": 1250.5, "заплатил 1.250,50 за ремонт": 1250.5,
            "купил диван за 1 200": 1200, "купил молоко за 2,5 и хлеб за 1,2": 3.7,
            "купил телефон 15 128 гб за 900 рублей": 900, "купил хлеб и молоко за 5 рублей": 5,
            "купил 2 билета за 30 рублей": 30,
        }
        for phrase, expected in cases.items():
            with self.subTest(phrase=phrase):
                self.assertEqual(parse_local(phrase)["amount_byn"], expected)
        self.assertEqual(normalize_numbers("за 1 200 Транспорт"), "за 1200 Транспорт")

    def test_snack_typo_and_telecom_category(self):
        # «перекусил» — еда (в отчёте была опечатка «перекусал», и фраза не распознавалась)
        self.assertEqual(parse_local("Перекусил яблоко")["type"], "food")
        # интернет/связь — категория «Связь и интернет», а не «Жильё и ЖКХ»
        d = parse_local("Заплатил 50 рублей за интернет")
        self.assertEqual(d["type"], "expense")
        self.assertEqual(d["category"], "Связь и интернет")

    def test_food_with_so_preposition(self):
        # «со сметаной» — предлог, а не часть названия: раньше терялась гречка
        d = parse_local("Съел гречку со сметаной 200 г")
        names = [i["name"] for i in d.get("items", [])]
        self.assertIn("Гречка варёная", names)
        self.assertIn("Сметана 15%", names)

    def test_closed_web_task_not_reopened_by_same_sync(self):
        async def go():
            path = os.path.join(tempfile.mkdtemp(), "t.db")
            s = Storage(path)
            await s.open()
            try:
                r = await s.upsert_web_task(1, "w1", "Из веба", "2026-12-28T09:00:00", "2026-12-27T10:00:00")
                await s.complete_task(1, r["id"])  # закрыли в боте
                r2 = await s.upsert_web_task(1, "w1", "Из веба", "2026-12-28T09:00:00", "2026-12-27T10:05:00")
                # без изменений — дело остаётся закрытым
                self.assertFalse(r2["changed"])
                self.assertEqual((await s.get_task(1, r["id"]))["done"], 1)
                # изменение времени — снова активное и с напоминанием
                r3 = await s.upsert_web_task(1, "w1", "Из веба", "2026-12-28T11:00:00", "2026-12-27T10:10:00")
                self.assertTrue(r3["changed"])
                self.assertEqual((await s.get_task(1, r["id"]))["done"], 0)
            finally:
                await s.close()
                os.unlink(path)

        run(go())

    def test_truncated_sync_does_not_close_missing_tasks(self):
        # веб-приложение не поместилось в лимит sendData (payload.truncated) —
        # бот не должен закрывать дела, которых нет в урезанном списке
        from config import Config

        async def go():
            path = os.path.join(tempfile.mkdtemp(), "t.db")
            s = Storage(path)
            await s.open()
            try:
                now = datetime.now(ZoneInfo("Europe/Minsk"))
                payload = {"type": "sync", "truncated": True,
                           "tasks": [{"id": "w-keep", "title": "Актуальное", "reminderAt": None}]}
                note = await bot_main._sync_web_tasks(payload, 1, s, Config(tz=now.tzinfo), None, now)
                active = await s.list_tasks(1, done=0)
                titles = [r["title"] for r in active]
                self.assertIn("Актуальное", titles)
                # старый веб-список без truncation — закрывается как прежде
                payload2 = {"type": "sync", "tasks": [{"id": "w-keep", "title": "Актуальное", "reminderAt": None}]}
                stale = await s.add_task(1, "Старое из веба", None, now.isoformat(), source="web", web_id="w-stale")
                await bot_main._sync_web_tasks(payload2, 1, s, Config(tz=now.tzinfo), None, now)
                self.assertEqual((await s.get_task(1, stale))["done"], 1)
                self.assertTrue(note)
            finally:
                await s.close()
                os.unlink(path)

        run(go())


class FakeChat:
    def __init__(self, cid: int):
        self.id = cid


class FakeDownloadable:
    def __init__(self, file_id: str = "file-1", duration: float | None = None, data: bytes = b"data"):
        self.file_id = file_id
        self.duration = duration
        self.data = data


class FakeMediaMessage(FakeMessage):
    """Сообщение с chat/voice/photo для проверки медиа-хэндлеров."""

    def __init__(self, uid: int, *, voice=None, photo=None):
        super().__init__(uid)
        self.chat = FakeChat(uid)
        self.voice = voice
        self.photo = photo


class FakeMediaBot(FakeBot):
    """Bot-заглушка с download и send_chat_action."""

    def __init__(self, files: dict[str, bytes] | None = None, fail_download: bool = False):
        super().__init__()
        self.files = files or {}
        self.fail_download = fail_download
        self.actions: list[tuple[int, str]] = []
        self.downloaded: list[str] = []

    async def send_chat_action(self, chat_id: int, action: str, **kwargs) -> None:
        self.actions.append((chat_id, action))

    async def download(self, file, destination=None, **kwargs):
        fid = getattr(file, "file_id", str(file))
        self.downloaded.append(fid)
        if self.fail_download:
            raise RuntimeError("telegram download failed")
        destination.write(self.files.get(fid, getattr(file, "data", b"data")))
        return destination


class MediaHandlersTests(unittest.TestCase):
    """Голосовые сообщения и фото чеков: черновик -> подтверждение -> БД."""

    def _storage(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        tmp.close()
        s = Storage(tmp.name)
        return s, tmp.name

    def test_voice_too_long_rejected_without_download(self):
        from config import Config
        main = bot_main

        async def go():
            s, path = self._storage()
            await s.open()
            orig = main.transcribe_voice
            called = []

            async def fake_transcribe(*a, **k):
                called.append(1)
                return "не должно вызываться"

            main.transcribe_voice = fake_transcribe
            try:
                cfg = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,))
                msg = FakeMediaMessage(1, voice=FakeDownloadable("v-long", 61.0, b"OggS"))
                bot = FakeMediaBot({"v-long": b"OggS"})
                main._pending.clear()
                await main.on_voice(msg, s, cfg, bot)
                self.assertEqual(len(msg.answers), 1)
                self.assertIn("длинн", msg.answers[0].lower())
                self.assertIn("60", msg.answers[0])
                self.assertEqual(bot.downloaded, [])
                self.assertEqual(bot.actions, [])
                self.assertEqual(called, [])
                self.assertEqual(main._pending, {})
                # ровно 60 секунд — допустимо (не отказ по длительности)
                msg60 = FakeMediaMessage(1, voice=FakeDownloadable("v60", 60.0, b"OggS"))
                main.transcribe_voice = fake_transcribe
                await main.on_voice(msg60, s, cfg, bot)
                self.assertTrue(called)
                self.assertIn("🎤", msg60.answers[0])
            finally:
                main.transcribe_voice = orig
                main._pending.clear()
                await s.close()
                os.unlink(path)

        run(go())

    def test_voice_transcribed_to_draft_and_confirmed(self):
        from config import Config
        main = bot_main

        async def go():
            s, path = self._storage()
            await s.open()
            orig_t, orig_p = main.transcribe_voice, main.parse_phrase
            seen = {}

            async def fake_transcribe(audio, filename="voice.ogg", **kwargs):
                seen["audio"] = audio
                seen["filename"] = filename
                seen["kw"] = kwargs
                return "Купил молоко в Евроопте за 2.50"

            async def fake_parse(text, now, backend_url="", backend_token="", timeout=20.0,
                                 user_products=None, base_products=None):
                seen["text"] = text
                return {"type": "expense", "title": "Молоко", "amount_byn": 2.5,
                        "store": "Евроопт", "category": "Продукты", "source": "ai", "model": "fake"}

            main.transcribe_voice = fake_transcribe
            main.parse_phrase = fake_parse
            try:
                cfg = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,),
                             backend_url="http://backend", backend_token="tok", parse_timeout=42.0)
                msg = FakeMediaMessage(1, voice=FakeDownloadable("v1", 7.0, b"OggS-data"))
                bot = FakeMediaBot({"v1": b"OggS-data"})
                main._pending.clear()
                await main.on_voice(msg, s, cfg, bot)

                self.assertEqual(bot.actions, [(1, "typing")])
                self.assertEqual(bot.downloaded, ["v1"])
                self.assertEqual(seen["audio"], b"OggS-data")
                self.assertEqual(seen["filename"], "voice.ogg")
                self.assertEqual(seen["kw"]["backend_url"], "http://backend")
                self.assertEqual(seen["kw"]["backend_token"], "tok")
                self.assertEqual(seen["text"], "Купил молоко в Евроопте за 2.50")
                self.assertEqual(msg.answers[0], "🎤 «Купил молоко в Евроопте за 2.50»")
                self.assertIn("Расход", msg.answers[1])
                self.assertIn("2,50", msg.answers[1])
                kb = msg.answer_markups[1]
                datas = [b.callback_data for row in kb.inline_keyboard for b in row]
                self.assertEqual(len(datas), 2)
                self.assertTrue(datas[0].startswith("sl:ok:"))
                self.assertTrue(datas[1].startswith("sl:no:"))
                token = datas[0].split(":")[2]
                self.assertIn(token, main._pending)
                self.assertEqual(main._pending[token][0], 1)

                # подтверждение записывает расход в SQLite и убирает черновик
                cb = FakeCallback(1, f"sl:ok:{token}", FakeMediaMessage(1))
                await main.on_confirm(cb, s, FakeSched(), cfg)
                self.assertNotIn(token, main._pending)
                self.assertIn("Расход записан", cb.message.edits[0])
                self.assertIn("2,50", cb.message.edits[0])
                rows = await s.expenses_between(1, "2000-01-01", "2100-01-01")
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["amount_kopeks"], 250)
                self.assertEqual(rows[0]["store"], "Евроопт")
            finally:
                main.transcribe_voice, main.parse_phrase = orig_t, orig_p
                main._pending.clear()
                await s.close()
                os.unlink(path)

        run(go())

    def test_voice_failures_do_not_create_draft(self):
        from config import Config
        main = bot_main

        async def go():
            s, path = self._storage()
            await s.open()
            orig_t, orig_p = main.transcribe_voice, main.parse_phrase
            parse_called = []

            async def fake_parse(*a, **k):
                parse_called.append(1)
                return {"type": "task", "title": "x"}

            main.parse_phrase = fake_parse
            try:
                cfg = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,))
                main._pending.clear()
                # бэкенд вернул None
                async def none_transcribe(*a, **k):
                    return None

                main.transcribe_voice = none_transcribe
                msg = FakeMediaMessage(1, voice=FakeDownloadable("v2", 5.0, b"x"))
                await main.on_voice(msg, s, cfg, FakeMediaBot())
                self.assertEqual(len(msg.answers), 1)
                self.assertIn("Не удалось распознать", msg.answers[0])
                self.assertEqual(parse_called, [])
                self.assertEqual(main._pending, {})

                # не удалось скачать файл
                async def boom_transcribe(*a, **k):
                    raise AssertionError("не должно вызываться")

                main.transcribe_voice = boom_transcribe
                msg2 = FakeMediaMessage(1, voice=FakeDownloadable("v3", 5.0, b"x"))
                bot2 = FakeMediaBot(fail_download=True)
                await main.on_voice(msg2, s, cfg, bot2)
                self.assertIn("Не удалось скачать", msg2.answers[0])
                self.assertEqual(main._pending, {})

                # посторонний пользователь не получает доступ к загрузке
                stranger = FakeMediaMessage(2, voice=FakeDownloadable("v4", 5.0, b"x"))
                bot3 = FakeMediaBot()
                await main.on_voice(stranger, s, cfg, bot3)
                self.assertIn("персональный", stranger.answers[0])
                self.assertEqual(bot3.downloaded, [])
                self.assertEqual(main._pending, {})
            finally:
                main.transcribe_voice, main.parse_phrase = orig_t, orig_p
                main._pending.clear()
                await s.close()
                os.unlink(path)

        run(go())

    def test_photo_receipt_draft_confirm_saves_prices_and_checks_shopping(self):
        from config import Config
        main = bot_main

        async def go():
            s, path = self._storage()
            await s.open()
            orig = main.parse_receipt_photo
            seen = {}
            draft = {
                "type": "expense", "title": "Евроопт", "amount": 7.79, "amount_byn": 7.79,
                "shop": "Евроопт", "store": "Евроопт", "category": "Продукты",
                "date": "2026-12-30", "time": "19:10", "unp": "191234567", "confidence": 0.92,
                "items": [
                    {"name": "Молоко 1 л", "qty": 2, "unit": "шт", "price": 2.15},
                    {"name": "Гречка 800 г", "qty": 1, "unit": "упак", "price": 3.49},
                    {"name": "Хлеб", "qty": 1, "unit": "шт", "price": None},
                ],
                "model": "fake-model",
            }

            async def fake_receipt(photo_bytes, now_iso, **kwargs):
                seen["bytes"] = photo_bytes
                seen["now"] = now_iso
                seen["kw"] = kwargs
                return dict(draft)

            main.parse_receipt_photo = fake_receipt
            try:
                cfg = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,),
                             backend_url="http://backend", backend_token="tok", parse_timeout=42.0)
                # список покупок: «Молоко» должно совпасть с «Молоко 1 л» из чека
                await s.add_shopping(1, "Молоко", 2, "л", "2026-12-29T10:00:00")
                await s.add_shopping(1, "Хлеб", 1, "шт", "2026-12-29T10:00:00")
                await s.add_shopping(1, "Сахар", 1, "кг", "2026-12-29T10:00:00")

                msg = FakeMediaMessage(1, photo=[FakeDownloadable("p-small", data=b"small"),
                                                 FakeDownloadable("p-big", data=b"\xff\xd8\xff-jpeg")])
                bot = FakeMediaBot({"p-big": b"\xff\xd8\xff-jpeg"})
                main._pending.clear()
                await main.on_photo(msg, s, cfg, bot)

                self.assertEqual(bot.actions, [(1, "typing")])
                self.assertEqual(bot.downloaded, ["p-big"])  # берём самый большой размер
                self.assertEqual(seen["bytes"], b"\xff\xd8\xff-jpeg")
                self.assertTrue(seen["now"].startswith(str(datetime.now(TZ).year)))
                self.assertEqual(seen["kw"]["backend_url"], "http://backend")
                self.assertEqual(seen["kw"]["backend_token"], "tok")

                self.assertEqual(len(msg.answers), 1)
                text = msg.answers[0]
                for part in ("Расход", "Сумма: 7,79 BYN", "Категория: Продукты",
                             "Магазин: Евроопт", "Дата: 2026-12-30", "Позиции:",
                             "Молоко 1 л 2шт — 2,15 BYN", "Гречка 800 г", "Хлеб", "ИИ: fake-model"):
                    self.assertIn(part, text)
                self.assertNotIn("Вычеркнуто", text)
                kb = msg.answer_markups[0]
                datas = [b.callback_data for row in kb.inline_keyboard for b in row]
                self.assertTrue(datas[0].startswith("sl:ok:"))
                self.assertTrue(datas[1].startswith("sl:no:"))
                token = datas[0].split(":")[2]
                self.assertIn(token, main._pending)

                # подтверждение «Записать»
                cb = FakeCallback(1, f"sl:ok:{token}", FakeMediaMessage(1))
                await main.on_confirm(cb, s, FakeSched(), cfg)
                self.assertNotIn(token, main._pending)
                note = cb.message.edits[0]
                self.assertIn("Расход записан", note)
                self.assertIn("7,79 BYN", note)
                self.assertIn("Цены сохранены по позициям: 2", note)
                self.assertIn("Вычеркнуто из покупок", note)
                self.assertIn("Молоко", note)
                self.assertIn("Хлеб", note)
                self.assertNotIn("Гречка", note)  # её не было в списке покупок

                # расход в БД
                rows = await s.expenses_between(1, "2000-01-01", "2100-01-01")
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["amount_kopeks"], 779)
                self.assertEqual(rows[0]["category"], "Продукты")
                self.assertEqual(rows[0]["store"], "Евроопт")
                self.assertEqual(rows[0]["title"], "Евроопт")
                self.assertEqual(rows[0]["spent_at"][:10], "2026-12-30")

                # цены по каждой позиции с ценой (Хлеб без цены не пишется)
                self.assertEqual(await s.last_price(1, "Молоко 1 л"), 215)
                self.assertEqual(await s.last_price(1, "Гречка 800 г"), 349)
                self.assertIsNone(await s.last_price(1, "Хлеб"))
                self.assertIsNone(await s.last_price(1, "Евроопт"))  # итог не пишется как цена магазина

                # список покупок: «Молоко» и «Хлеб» вычеркнуты, «Сахар» остался
                active = await s.list_shopping(1, bought=0)
                self.assertEqual([r["name"] for r in active], ["Сахар"])
                bought = await s.list_shopping(1, bought=1)
                self.assertEqual(sorted(r["name"] for r in bought), ["Молоко", "Хлеб"])
            finally:
                main.parse_receipt_photo = orig
                main._pending.clear()
                await s.close()
                os.unlink(path)

        run(go())

    def test_photo_failures_and_minimal_draft(self):
        from config import Config
        main = bot_main

        async def go():
            s, path = self._storage()
            await s.open()
            orig = main.parse_receipt_photo
            try:
                cfg = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(1,))
                main._pending.clear()

                async def none_receipt(*a, **k):
                    return None

                main.parse_receipt_photo = none_receipt
                msg = FakeMediaMessage(1, photo=[FakeDownloadable("p1", data=b"img")])
                await main.on_photo(msg, s, cfg, FakeMediaBot())
                self.assertEqual(len(msg.answers), 1)
                self.assertIn("Не удалось распознать чек", msg.answers[0])
                self.assertEqual(main._pending, {})

                # посторонний — отказ до скачивания
                stranger = FakeMediaMessage(5, photo=[FakeDownloadable("p2", data=b"img")])
                bot_s = FakeMediaBot()
                await main.on_photo(stranger, s, cfg, bot_s)
                self.assertIn("персональный", stranger.answers[0])
                self.assertEqual(bot_s.downloaded, [])

                # черновик без title/type/source — дополняем и показываем кнопки
                async def simple_receipt(*a, **k):
                    return {"amount": 3.0, "shop": "Санта", "category": "Продукты",
                            "date": "2026-12-30", "items": []}

                main.parse_receipt_photo = simple_receipt
                msg2 = FakeMediaMessage(1, photo=[FakeDownloadable("p3", data=b"img")])
                await main.on_photo(msg2, s, cfg, FakeMediaBot())
                self.assertIn("Расход", msg2.answers[0])
                self.assertIn("Название: Санта", msg2.answers[0])
                self.assertIn("3,00", msg2.answers[0])
                kb = msg2.answer_markups[0]
                self.assertIsNotNone(kb)
                token = [b.callback_data for row in kb.inline_keyboard for b in row][0].split(":")[2]
                draft = main._pending[token][1]
                self.assertEqual(draft["type"], "expense")
                self.assertEqual(draft["source"], "receipt")
                self.assertEqual(draft["title"], "Санта")
            finally:
                main.parse_receipt_photo = orig
                main._pending.clear()
                await s.close()
                os.unlink(path)

        run(go())

    def test_buy_item_matches_receipt_item_to_shorter_shopping_name(self):
        async def go():
            s, path = self._storage()
            await s.open()
            try:
                await s.add_shopping(1, "Молоко", 1, "л", "2026-12-29T10:00:00")
                await s.add_shopping(1, "Соль", 1, "кг", "2026-12-29T10:00:00")
                # «Молоко 1 л» вычёркивает «Молоко», но «Фасоль» не должна вычёркивать «Соль»
                got = await s.buy_item(1, "Молоко 1 л", "2026-12-30T10:00:00")
                self.assertEqual([r["name"] for r in got], ["Молоко"])
                got2 = await s.buy_item(1, "Фасоль", "2026-12-30T10:00:00")
                self.assertEqual(got2, [])
                self.assertEqual([r["name"] for r in await s.list_shopping(1, bought=0)], ["Соль"])
                self.assertEqual(await s.buy_item(1, "   "), [])
            finally:
                await s.close()
                os.unlink(path)

        run(go())


class AiBridgeMediaTests(unittest.TestCase):
    """Клиенты transcribe_voice / parse_receipt_photo: multipart, Bearer, таймаут, ошибки."""

    class _Resp:
        def __init__(self, status=200, payload=None, bad_json=False):
            self.status_code = status
            self._payload = payload
            self._bad_json = bad_json

        def json(self):
            if self._bad_json:
                raise ValueError("bad json")
            return self._payload

    def test_transcribe_voice_posts_multipart_with_bearer(self):
        import ai_bridge
        from unittest.mock import patch

        calls = []
        state = {"resp": self._Resp(200, {"ok": True, "text": "  купил   хлеб "})}

        class FakeClient:
            def __init__(self, timeout=None):
                self.timeout = timeout

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, **kwargs):
                calls.append((url, kwargs, self.timeout))
                if isinstance(state["resp"], Exception):
                    raise state["resp"]
                return state["resp"]

        with patch.object(ai_bridge.httpx, "AsyncClient", FakeClient):
            text = run(ai_bridge.transcribe_voice(b"OggS-data", "voice.ogg",
                                                  backend_url="http://backend/",
                                                  backend_token="secret", timeout=33.0))
            self.assertEqual(text, "купил хлеб")
            url, kwargs, timeout = calls[-1]
            self.assertEqual(url, "http://backend/transcribe")
            self.assertEqual(timeout, 33.0)
            self.assertEqual(kwargs["headers"], {"Authorization": "Bearer secret"})
            self.assertEqual(kwargs["files"]["file"], ("voice.ogg", b"OggS-data", "audio/ogg"))

            # не-200 / битый JSON / исключение / пустой текст -> None
            for resp in (self._Resp(503, {"ok": False}), self._Resp(200, None, bad_json=True),
                         self._Resp(200, {"ok": True, "text": "   "}), RuntimeError("сеть")):
                state["resp"] = resp
                self.assertIsNone(run(ai_bridge.transcribe_voice(b"x", "voice.ogg",
                                                                 backend_url="http://backend", backend_token="")))
            # без backend_url — None, запрос не отправляется
            before = len(calls)
            self.assertIsNone(run(ai_bridge.transcribe_voice(b"x", "voice.ogg", backend_url="", backend_token="")))
            self.assertEqual(len(calls), before)

    def test_parse_receipt_photo_posts_file_and_now(self):
        import ai_bridge
        from unittest.mock import patch

        calls = []
        state = {"resp": self._Resp(200, {"ok": True, "model": "m1",
                                          "data": {"type": "expense", "amount": 2.5, "items": []}})}

        class FakeClient:
            def __init__(self, timeout=None):
                self.timeout = timeout

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, **kwargs):
                calls.append((url, kwargs, self.timeout))
                if isinstance(state["resp"], Exception):
                    raise state["resp"]
                return state["resp"]

        with patch.object(ai_bridge.httpx, "AsyncClient", FakeClient):
            draft = run(ai_bridge.parse_receipt_photo(
                b"\xff\xd8\xff-jpeg", "2026-12-30T20:00:00+03:00",
                backend_url="http://backend", backend_token="tok", timeout=40.0))
            self.assertIsNotNone(draft)
            self.assertEqual(draft["amount"], 2.5)
            self.assertEqual(draft["source"], "receipt")
            self.assertEqual(draft["model"], "m1")
            url, kwargs, timeout = calls[-1]
            self.assertEqual(url, "http://backend/parse-receipt")
            self.assertEqual(timeout, 40.0)
            self.assertEqual(kwargs["headers"], {"Authorization": "Bearer tok"})
            self.assertEqual(kwargs["data"], {"now": "2026-12-30T20:00:00+03:00"})
            fname, fbytes, fmime = kwargs["files"]["file"]
            self.assertEqual(fname, "receipt.jpg")
            self.assertEqual(fbytes, b"\xff\xd8\xff-jpeg")
            self.assertEqual(fmime, "image/jpeg")

            # PNG определяется по сигнатуре
            state["resp"] = self._Resp(200, {"ok": True, "data": {"type": "expense"}})
            d2 = run(ai_bridge.parse_receipt_photo(b"\x89PNG\r\n\x1a\nrest", "now",
                                                   backend_url="http://backend", backend_token=""))
            self.assertEqual(d2["source"], "receipt")
            self.assertEqual(calls[-1][1]["files"]["file"][2], "image/png")
            self.assertNotIn("Authorization", calls[-1][1]["headers"])

            for resp in (self._Resp(502, {"ok": False}), self._Resp(200, {"ok": True, "data": "x"}),
                         self._Resp(200, None, bad_json=True), RuntimeError("сеть")):
                state["resp"] = resp
                self.assertIsNone(run(ai_bridge.parse_receipt_photo(b"img", "now",
                                                                    backend_url="http://backend", backend_token="")))
            self.assertIsNone(run(ai_bridge.parse_receipt_photo(b"img", "now", backend_url="", backend_token="")))

    def test_env_fallback_for_backend_params(self):
        import ai_bridge
        from unittest.mock import patch

        with patch.dict(os.environ, {"BACKEND_URL": "http://env-backend/", "BACKEND_TOKEN": "envtok",
                                     "PARSE_TIMEOUT_SECONDS": "77"}, clear=False):
            url, token, timeout = ai_bridge._backend_params(None, None, None)
            self.assertEqual(url, "http://env-backend")
            self.assertEqual(token, "envtok")
            self.assertEqual(timeout, 77.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)