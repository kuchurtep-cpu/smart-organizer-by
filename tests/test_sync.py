"""Тесты двусторонней синхронизации бот <-> PWA (bot/sync.py, bot/sync_api.py).

Запуск из корня проекта:  python -m pytest tests/test_sync.py -q
Реальный Telegram и сеть не нужны: SQLite во временном файле, HTTP-слой проверяется
на уровне функций (verify_init_data) и хранилища (коды привязки, сессии).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from storage import Storage  # noqa: E402
from sync import SyncService, SyncError, content_hash  # noqa: E402
from sync_api import verify_init_data, make_pair_code  # noqa: E402

TZ = ZoneInfo("Europe/Minsk")
BOT_TOKEN = "123456:TEST-token"


def run(coro):
    return asyncio.run(coro)


def now_local() -> str:
    return datetime.now(TZ).replace(microsecond=0).isoformat()


def make_init_data(user_id: int, auth_date: int | None = None, tamper: bool = False) -> str:
    """Собирает корректно подписанный Telegram.WebApp.initData (или подделанный)."""
    user = {"id": user_id, "first_name": "Тест", "allow_write_to_pm": True}
    fields = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "query_id": "AAHd_placeholder",
        "user": json.dumps(user, ensure_ascii=False),
    }
    items = sorted(fields.items())
    check = "\n".join(f"{k}={v}" for k, v in items)
    secret = hmac.new(b"WebAppInitData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if tamper:
        digest = ("0" if digest[0] != "0" else "1") + digest[1:]
    parts = [f"{k}={quote(v, safe='')}" for k, v in items]
    parts.append(f"hash={digest}")
    return "&".join(parts)


def task_rec(uid: str = "t1", title: str = "Купить хлеб", **over) -> dict:
    rec = {
        "id": uid, "title": title, "done": False, "reminded": False,
        "reminderAt": "2026-12-30T15:30:00.000Z",
        "createdAt": "2026-12-30T10:00:00.000Z",
    }
    rec.update(over)
    return rec


class SyncBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.storage = Storage(self.tmp.name)
        run(self.storage.open())
        self.callbacks: list[tuple] = []

        async def on_task_changed(user_id, task_id, title, remind_at, done):
            self.callbacks.append((user_id, task_id, title, remind_at, done))

        self.svc = SyncService(self.storage, TZ, on_task_changed=on_task_changed)

    def tearDown(self):
        run(self.storage.close())
        os.unlink(self.tmp.name)

    def sync(self, user_id: int, base_rev=None, changes=None, tombstones=None,
             profile=None, base_profile_rev=None) -> dict:
        return run(self.svc.sync(user_id, {
            "base_rev": base_rev,
            "base_profile_rev": base_profile_rev,
            "changes": changes or {},
            "tombstones": tombstones or {},
            "profile": profile,
        }))


class TestSyncFlow(SyncBase):
    USER = 101

    def test_first_sync_returns_full_snapshot(self):
        res = self.sync(self.USER, base_rev=None, changes={"tasks": [task_rec()]})
        self.assertTrue(res["full"])
        tasks = res["changes"]["tasks"]
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["id"], "t1")
        self.assertEqual(tasks[0]["title"], "Купить хлеб")
        self.assertTrue(tasks[0]["reminderAt"].startswith("2026-12-30T15:30"))
        self.assertGreaterEqual(res["rev"], 1)

    def test_two_clients_converge(self):
        # Клиент A записывает дело и покупку.
        res_a = self.sync(self.USER, base_rev=None, changes={
            "tasks": [task_rec()],
            "shopping": [{"id": "s1", "title": "Молоко", "qty": 2, "unit": "л",
                          "estKop": 250, "bought": False, "createdAt": "2026-12-30T09:00:00.000Z"}],
        })
        rev = res_a["rev"]
        # Клиент B подтягивает дельту с нуля.
        res_b = self.sync(self.USER, base_rev=0)
        self.assertFalse(res_b["full"])
        self.assertEqual(len(res_b["changes"]["tasks"]), 1)
        self.assertEqual(len(res_b["changes"]["shopping"]), 1)
        self.assertEqual(res_b["changes"]["shopping"][0]["estKop"], 250)
        # B подтверждает, что всё получил: повтор с тем же rev ничего не меняет.
        res_b2 = self.sync(self.USER, base_rev=rev)
        self.assertEqual(res_b2["changes"], {})
        self.assertEqual(res_b2["rev"], rev)

    def test_idempotent_repeat_does_not_bump_rev(self):
        res1 = self.sync(self.USER, base_rev=None, changes={"tasks": [task_rec()]})
        rev1 = res1["rev"]
        # Тот же самый push ещё раз (клиент не получил ответ/повторный запуск).
        res2 = self.sync(self.USER, base_rev=rev1, changes={"tasks": [task_rec()]})
        self.assertEqual(res2["rev"], rev1, "повтор не должен плодить ревизии")
        self.assertEqual(res2["changes"], {})
        # Изменение содержимого — новая ревизия.
        res3 = self.sync(self.USER, base_rev=rev1,
                         changes={"tasks": [task_rec(done=True)]})
        self.assertGreater(res3["rev"], rev1)
        self.assertEqual(res3["changes"]["tasks"][0]["done"], True)

    def test_tombstone_propagates_and_record_stays_deleted(self):
        res1 = self.sync(self.USER, base_rev=None, changes={"tasks": [task_rec()]})
        rev1 = res1["rev"]
        res2 = self.sync(self.USER, base_rev=rev1,
                         tombstones={"tasks": {"t1": "2026-12-30T12:00:00.000Z"}})
        self.assertIn("t1", res2["tombstones"].get("tasks", {}))
        # Другой клиент, отставший до удаления, увидит надгробие, а не запись.
        res3 = self.sync(self.USER, base_rev=0)
        self.assertNotIn("tasks", res3["changes"])
        self.assertIn("t1", res3["tombstones"].get("tasks", {}))

    def test_full_snapshot_when_base_below_gc_watermark(self):
        res1 = self.sync(self.USER, base_rev=None, changes={"tasks": [task_rec()]})
        rev1 = res1["rev"]
        # Имитация GC: watermark выше нашей базы -> сервер обязан отдать полный снимок.
        async def raise_watermark():
            await self.storage.db.execute(
                "UPDATE sync_state SET gc_watermark=? WHERE user_id=?", (rev1 + 10, self.USER))
            await self.storage.db.commit()
        run(raise_watermark())
        res2 = self.sync(self.USER, base_rev=rev1)
        self.assertTrue(res2["full"])
        self.assertEqual(len(res2["changes"]["tasks"]), 1)

    def test_user_isolation(self):
        self.sync(self.USER, base_rev=None, changes={"tasks": [task_rec("t1", "Моё дело")]})
        other = self.sync(self.USER + 1, base_rev=None, changes={"tasks": [task_rec("t2", "Чужое дело")]})
        self.assertEqual([t["id"] for t in other["changes"]["tasks"]], ["t2"])
        mine = self.sync(self.USER, base_rev=0)
        self.assertEqual([t["id"] for t in mine["changes"]["tasks"]], ["t1"])

    def test_profile_sync(self):
        profile = {"name": "Аня", "monthly": 1500}
        res1 = self.sync(self.USER, base_rev=None, profile=profile)
        self.assertIsNotNone(res1["profile"])
        self.assertEqual(res1["profile"]["data"]["name"], "Аня")
        rev1 = res1["rev"]
        # Повторный push того же профиля — без новой ревизии.
        res2 = self.sync(self.USER, base_rev=rev1, profile=profile)
        self.assertEqual(res2["rev"], rev1)
        # Другой клиент получает профиль.
        res3 = self.sync(self.USER, base_rev=0, base_profile_rev=0)
        self.assertEqual(res3["profile"]["data"]["monthly"], 1500)

    def test_meals_roundtrip_with_payload(self):
        meal = {"id": "m1", "mealType": "Завтрак", "at": "2026-12-30T06:00:00.000Z",
                "title": "Овсянка", "estimate": False,
                "items": [{"name": "Овсянка", "grams": 200, "kcal": 700, "p": 25, "f": 8, "c": 120}]}
        res1 = self.sync(self.USER, base_rev=None, changes={"meals": [meal]})
        out = res1["changes"]["meals"][0]
        self.assertEqual(out["id"], "m1")
        self.assertEqual(out["mealType"], "Завтрак")
        self.assertEqual(out["items"][0]["grams"], 200)
        # flattened-колонки заполнены суммой (видны через row_to_web не напрямую — проверим БД)
        async def check():
            async with self.storage.db.execute("SELECT calories, protein FROM meals WHERE uid='m1'") as cur:
                row = await cur.fetchone()
            self.assertEqual(row["calories"], 700)
            self.assertEqual(row["protein"], 25)
        run(check())

    def test_on_task_changed_callback(self):
        # Создание дела с напоминанием -> callback с будущим remind_at.
        self.sync(self.USER, base_rev=None, changes={"tasks": [task_rec()]})
        self.assertEqual(len(self.callbacks), 1)
        user_id, task_id, title, remind_at, done = self.callbacks[0]
        self.assertEqual(user_id, self.USER)
        self.assertEqual(title, "Купить хлеб")
        self.assertFalse(done)
        self.assertTrue(remind_at)
        # Закрытие дела -> callback с done=True (напоминание снимается).
        self.sync(self.USER, base_rev=1, changes={"tasks": [task_rec(done=True)]})
        self.assertEqual(self.callbacks[-1][4], True)

    def test_expenses_and_user_products(self):
        res = self.sync(self.USER, base_rev=None, changes={
            "expenses": [{"id": "e1", "amountKop": 1250, "store": "Евроопт",
                          "category": "Продукты", "note": "Хлеб", "at": "2026-12-30T10:00:00.000Z"}],
            "userProducts": [{"id": "up1", "name": "Гречка", "per100": {"kcal": 340, "p": 12},
                              "aliases": ["греча"]}],
        })
        self.assertEqual(res["changes"]["expenses"][0]["amountKop"], 1250)
        prod = res["changes"]["userProducts"][0]
        self.assertEqual(prod["name"], "Гречка")
        self.assertEqual(prod["per100"]["kcal"], 340)


class TestAuthLayer(SyncBase):
    USER = 303

    def test_init_data_valid(self):
        data = make_init_data(42)
        self.assertEqual(verify_init_data(data, BOT_TOKEN), 42)

    def test_init_data_tampered(self):
        self.assertIsNone(verify_init_data(make_init_data(42, tamper=True), BOT_TOKEN))

    def test_init_data_wrong_token(self):
        data = make_init_data(42)
        self.assertIsNone(verify_init_data(data, "other:token"))

    def test_init_data_expired(self):
        old = int(time.time()) - 7200
        self.assertIsNone(verify_init_data(make_init_data(42, auth_date=old), BOT_TOKEN))

    def test_init_data_empty(self):
        self.assertIsNone(verify_init_data("", BOT_TOKEN))
        self.assertIsNone(verify_init_data("user=%7B%7D", BOT_TOKEN))

    def test_pair_code_one_time(self):
        async def go():
            code = make_pair_code()
            await self.storage.create_pair_code(self.USER, code, now_local(), ttl_min=10)
            self.assertEqual(await self.storage.claim_pair_code(code, now_local()), self.USER)
            self.assertIsNone(await self.storage.claim_pair_code(code, now_local()), "повторный код — отказ")
            self.assertIsNone(await self.storage.claim_pair_code("NOPE99", now_local()))
        run(go())

    def test_pair_code_expired(self):
        async def go():
            code = make_pair_code()
            created = (datetime.now(TZ) - timedelta(minutes=11)).replace(microsecond=0).isoformat()
            await self.storage.create_pair_code(self.USER, code, created, ttl_min=10)
            self.assertIsNone(await self.storage.claim_pair_code(code, now_local()))
        run(go())

    def test_session_lifecycle(self):
        async def go():
            token = "secret-token-xyz"
            await self.storage.create_session(self.USER, token, "test", now_local())
            self.assertEqual(await self.storage.session_user(token, now_local()), self.USER)
            self.assertIsNone(await self.storage.session_user("wrong-token", now_local()))
            # Просроченная сессия отклоняется и вычищается автоматически.
            future = (datetime.now(TZ) + timedelta(days=91)).isoformat()
            self.assertIsNone(await self.storage.session_user(token, future))
            self.assertFalse(await self.storage.drop_session(token))  # строка уже удалена
            # Обычный отзыв живой сессии.
            await self.storage.create_session(self.USER, token, "test", now_local())
            self.assertTrue(await self.storage.drop_session(token))
            self.assertFalse(await self.storage.drop_session(token))
        run(go())


class TestLegacyConvergence(SyncBase):
    USER = 202

    def test_web_task_from_senddata_matches_sync_uid(self):
        """Дело, пришедшее legacy-путём (sendData -> upsert_web_task с web_id),
        синхронизация находит по web_id и не создаёт дубль."""
        async def go():
            now = now_local()
            await self.storage.upsert_web_task(self.USER, "web-uid-1", "Молоко", None, now)            # Синхронизация «нащупывает» существующую строку по uid==web_id.
            res = await self.svc.sync(self.USER, {
                "base_rev": None, "base_profile_rev": None,
                "changes": {"tasks": [
                    {"id": "web-uid-1", "title": "Молоко", "done": True, "reminded": False,
                     "reminderAt": None, "createdAt": None},
                ]},
                "tombstones": {}, "profile": None,
            })
            tasks = [t for t in res["changes"].get("tasks", [])]
            self.assertEqual(len(tasks), 1, "дубль не должен появляться")
            self.assertEqual(tasks[0]["done"], True)
            async with self.storage.db.execute(
                "SELECT COUNT(*) AS n FROM tasks WHERE user_id=?", (self.USER,)) as cur:
                row = await cur.fetchone()
            self.assertEqual(row["n"], 1, "в базе осталась одна строка")
        run(go())


if __name__ == "__main__":
    unittest.main(verbosity=2)
