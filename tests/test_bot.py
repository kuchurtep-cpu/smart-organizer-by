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
        import main
        self.assertEqual(main._positive_amount("12.50"), 12.5)
        self.assertEqual(main._positive_amount(250), 250.0)
        for bad in (None, "", "abc", 0, -5, float("nan"), float("inf")):
            self.assertIsNone(main._positive_amount(bad))
        # main.py импортируется без ошибок, обработчики команд зарегистрированы
        self.assertGreaterEqual(len(main.router.message.handlers), 10)
        self.assertEqual(len(main.router.callback_query.handlers), 1)

    def test_schedule_row_restore_and_cancel(self):
        import config
        import main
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
        import main

        # ?install=1 добавляется к ссылке на приложение
        self.assertEqual(main._install_url("https://x.github.io/app"), "https://x.github.io/app?install=1")
        self.assertEqual(main._install_url("https://x.github.io/app?a=1"), "https://x.github.io/app?a=1&install=1")

        # без APP_URL клавиатура и html пустые — бот не падает
        cfg_empty = Config(tz_name="Europe/Minsk", tz=TZ)
        self.assertIsNone(main._app_keyboard(cfg_empty))
        self.assertEqual(main._app_html(cfg_empty), "")

        cfg = Config(tz_name="Europe/Minsk", tz=TZ, app_url="https://x.github.io/app")
        kb = main._app_keyboard(cfg)
        self.assertEqual(len(kb.inline_keyboard[0]), 2)
        self.assertEqual(kb.inline_keyboard[0][0].url, "https://x.github.io/app")
        self.assertEqual(kb.inline_keyboard[0][1].url, "https://x.github.io/app?install=1")
        html_text = main._app_html(cfg)
        self.assertIn("Умный день", html_text)
        self.assertIn("install=1", html_text)

    def test_app_command_access(self):
        from config import Config
        import main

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


class FakeUser:
    def __init__(self, uid: int):
        self.id = uid
        self.username = None


class FakeMessage:
    """Минимальная заглушка сообщения Telegram для прямого вызова обработчиков."""

    def __init__(self, uid: int, text: str = ""):
        self.from_user = FakeUser(uid)
        self.text = text
        self.answers: list[str] = []

    async def answer(self, text: str, **kwargs) -> None:
        self.answers.append(text)


class FakeSched:
    def __init__(self):
        self.cancelled: list[int] = []

    def cancel(self, task_id: int) -> bool:
        self.cancelled.append(task_id)
        return True


class TaskCommandsTests(unittest.TestCase):
    def test_start_bootstrap_only_first_user(self):
        from config import Config
        import main

        async def go():
            tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
            tmp.close()
            s = Storage(tmp.name)
            await s.open()
            try:
                cfg = Config(tz_name="Europe/Minsk", tz=TZ)  # ALLOWED_USER_IDS пуст
                first = FakeMessage(1)
                await main.cmd_start(first, s, cfg)
                self.assertIn("Умный день", first.answers[0])
                self.assertTrue(await s.is_allowed(1, ()))

                # второй человек в bootstrap-режиме получает отказ и не регистрируется
                second = FakeMessage(2)
                await main.cmd_start(second, s, cfg)
                self.assertIn("персональный", second.answers[0])
                self.assertIn("<code>2</code>", second.answers[0])
                self.assertFalse(await s.is_allowed(2, ()))

                # явный белый список пускает только перечисленных ID
                cfg2 = Config(tz_name="Europe/Minsk", tz=TZ, allowed_user_ids=(5,))
                allowed_user = FakeMessage(5)
                await main.cmd_start(allowed_user, s, cfg2)
                self.assertIn("Умный день", allowed_user.answers[0])
                self.assertTrue(await s.is_allowed(5, (5,)))
                stranger = FakeMessage(6)
                await main.cmd_start(stranger, s, cfg2)
                self.assertIn("персональный", stranger.answers[0])
                self.assertFalse(await s.is_allowed(6, (5,)))
            finally:
                await s.close()
                os.unlink(tmp.name)

        run(go())

    def test_tasks_and_done_handlers(self):
        from aiogram.filters import CommandObject
        from config import Config
        import main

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


if __name__ == "__main__":
    unittest.main(verbosity=2)