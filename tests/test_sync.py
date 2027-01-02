"""Тесты двусторонней синхронизации бот <-> PWA (bot/sync.py, bot/sync_api.py).

Запуск из корня проекта:  python tests/test_sync.py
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
from sync_api import verify_init_data, make_pair_code, resolve_client_ip  # noqa: E402
from shared.products import norm as norm_name  # noqa: E402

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

    def test_init_data_keeps_blank_fields_in_signature(self):
        # Telegram может присылать пустые поля (start_param=) — они входят в check_string.
        fields = {
            "auth_date": str(int(time.time())),
            "query_id": "AAH_blank",
            "start_param": "",
            "user": json.dumps({"id": 42}, ensure_ascii=False),
        }
        items = sorted(fields.items())
        check = "\n".join(f"{k}={v}" for k, v in items)
        secret = hmac.new(b"WebAppInitData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        digest = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        data = "&".join([f"{k}={quote(v, safe='')}" for k, v in items] + [f"hash={digest}"])
        self.assertEqual(verify_init_data(data, BOT_TOKEN), 42)

    def test_resolve_client_ip_respects_trusted_proxies(self):
        # Без доверенных прокси заголовки игнорируются.
        self.assertEqual(resolve_client_ip("203.0.113.5", "1.2.3.4", "1.2.3.4", ""), "203.0.113.5")
        # Пир не входит в доверенные сети — заголовки игнорируются.
        self.assertEqual(resolve_client_ip("203.0.113.5", "1.2.3.4", None, "127.0.0.1,10.0.0.0/8"), "203.0.113.5")
        # Пир — доверенный прокси: берём первый недоверенный адрес справа.
        trusted = "127.0.0.1,10.0.0.0/8"
        self.assertEqual(resolve_client_ip("127.0.0.1", "1.2.3.4, 198.51.100.7, 10.0.0.5", None, trusted), "198.51.100.7")
        self.assertEqual(resolve_client_ip("127.0.0.1", "10.0.0.5, 10.0.0.6", None, trusted), "10.0.0.5")
        self.assertEqual(resolve_client_ip("127.0.0.1", None, "198.51.100.9", trusted), "198.51.100.9")
        self.assertEqual(resolve_client_ip("127.0.0.1", "мусор", None, "не-ip, 127.0.0.1"), "127.0.0.1")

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

    def test_pair_code_concurrent_claim_only_once(self):
        # Два одновременных запроса по одному коду: токен получает ровно один.
        async def go():
            code = make_pair_code()
            await self.storage.create_pair_code(self.USER, code, now_local(), ttl_min=10)
            a, b = await asyncio.gather(
                self.storage.claim_pair_code(code, now_local()),
                self.storage.claim_pair_code(code, now_local()),
            )
            self.assertEqual(sorted([x for x in (a, b) if x is not None]), [self.USER])
            self.assertEqual(sum(1 for x in (a, b) if x == self.USER), 1)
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


class TestBotCreatedRecordsSync(SyncBase):
    """Регрессии: записи, созданные ботом, должны иметь uid/updated_at/rev,
    совпадающий с id в синхронизации, иначе правка/удаление из PWA плодят дубли."""
    USER = 404

    def test_bot_created_records_have_uid_and_match_sync_ids(self):
        U = self.USER
        ts = "2026-12-30T10:00:00"

        async def create():
            tid = await self.storage.add_task(U, "Позвонить врачу", "2026-12-30T15:30:00", ts)
            sid = await self.storage.add_shopping(U, "Молоко", 2, "л", ts)
            mid = await self.storage.add_meal(U, "Завтрак", "Овсянка", 200, 700, 25, 8, 120, False, ts)
            eid = await self.storage.add_expense(U, 1250, "Продукты", "Евроопт", "Хлеб", ts)
            pid = await self.storage.save_user_product(U, "Творог", {"kcal": 120, "p": 16, "f": 5, "c": 3}, ts)
            out = {}
            for ent, table, rid in (("tasks", "tasks", tid), ("shopping", "shopping", sid),
                                    ("meals", "meals", mid), ("expenses", "expenses", eid),
                                    ("userProducts", "user_products", pid)):
                async with self.storage.db.execute(f"SELECT * FROM {table} WHERE id=?", (rid,)) as cur:
                    row = await cur.fetchone()
                self.assertTrue(row["uid"], f"{table}: uid должен быть заполнен при вставке")
                self.assertTrue(row["updated_at"], f"{table}: updated_at должен быть заполнен")
                self.assertGreaterEqual(row["rev"], 1, f"{table}: rev должен быть проставлен")
                out[ent] = row["uid"]
            return out

        uids = run(create())
        res = self.sync(U, base_rev=None)
        self.assertTrue(res["full"])
        for ent, uid in uids.items():
            recs = res["changes"].get(ent, [])
            self.assertEqual(len(recs), 1, ent)
            self.assertEqual(recs[0]["id"], uid, f"{ent}: id записи в синке должен совпадать с uid строки")

        # Правка дела из PWA обновляет ту же строку (без дубля)
        task_rec_now = res["changes"]["tasks"][0]
        res2 = self.sync(U, base_rev=res["rev"], changes={"tasks": [{
            "id": uids["tasks"], "title": "Позвонить врачу в 16:00", "done": False, "reminded": False,
            "reminderAt": task_rec_now["reminderAt"], "createdAt": task_rec_now["createdAt"],
        }]})
        self.assertEqual(res2["changes"]["tasks"][0]["id"], uids["tasks"])
        self.assertEqual(res2["changes"]["tasks"][0]["title"], "Позвонить врачу в 16:00")

        async def rows(table: str):
            async with self.storage.db.execute(
                f"SELECT * FROM {table} WHERE user_id=?", (U,)
            ) as cur:
                return await cur.fetchall()

        tasks = run(rows("tasks"))
        self.assertEqual(len(tasks), 1, "правка дела из PWA не должна создавать дубль")
        self.assertEqual(tasks[0]["title"], "Позвонить врачу в 16:00")

        # Надгробие покупки из PWA удаляет ту же строку
        res3 = self.sync(U, base_rev=res2["rev"],
                         tombstones={"shopping": {uids["shopping"]: "2026-12-30T12:00:00.000Z"}})
        self.assertIn(uids["shopping"], res3["tombstones"].get("shopping", {}))
        shop = run(rows("shopping"))
        self.assertEqual(len(shop), 1)
        self.assertIsNotNone(shop[0]["deleted_at"], "удаление из PWA должно помечать строку бота")

        # Правка «Моего продукта» из PWA (тот же uid) обновляет строку и приходит в дельте
        res4 = self.sync(U, base_rev=res3["rev"], changes={"userProducts": [{
            "id": uids["userProducts"], "name": "Творог",
            "per100": {"kcal": 150, "p": 16, "f": 5, "c": 3}, "aliases": ["творог"],
        }]})
        prods = res4["changes"].get("userProducts", [])
        self.assertEqual(len(prods), 1)
        self.assertEqual(prods[0]["id"], uids["userProducts"])
        self.assertEqual(prods[0]["per100"]["kcal"], 150)
        prows = run(rows("user_products"))
        self.assertEqual(len(prows), 1)
        self.assertEqual(prows[0]["uid"], uids["userProducts"])
        self.assertEqual(prows[0]["kcal"], 150)
        self.assertEqual(prows[0]["rev"], res4["rev"])

    def test_save_user_product_keeps_uid_and_bumps_rev(self):
        U = self.USER
        ts = "2026-12-30T10:00:00"

        async def go():
            p1 = await self.storage.save_user_product(U, "Творог", {"kcal": 120}, ts)
            async with self.storage.db.execute("SELECT * FROM user_products WHERE id=?", (p1,)) as cur:
                r1 = await cur.fetchone()
            rev1 = (await self.storage.get_sync_state(U))["rev"]
            await self.storage.save_user_product(U, "Творог", {"kcal": 150}, "2026-12-30T10:05:00")
            async with self.storage.db.execute("SELECT * FROM user_products WHERE id=?", (p1,)) as cur:
                r2 = await cur.fetchone()
            rev2 = (await self.storage.get_sync_state(U))["rev"]
            async with self.storage.db.execute(
                "SELECT COUNT(*) AS n FROM user_products WHERE user_id=?", (U,)
            ) as cur:
                cnt = (await cur.fetchone())["n"]
            return r1, r2, rev1, rev2, cnt

        r1, r2, rev1, rev2, cnt = run(go())
        self.assertEqual(cnt, 1)
        self.assertTrue(r1["uid"])
        self.assertEqual(r2["uid"], r1["uid"], "uid продукта не должен меняться при обновлении")
        self.assertEqual(r2["kcal"], 150)
        self.assertGreater(rev2, rev1)
        self.assertEqual(r2["rev"], rev2)

    def test_bot_complete_buy_emit_delta_with_local_time(self):
        U = self.USER

        async def go():
            ts = "2026-12-30T10:00:00"
            tid = await self.storage.add_task(U, "Дело", None, ts)
            await self.storage.add_shopping(U, "Молоко", 1, "л", ts)
            rev0 = (await self.storage.get_sync_state(U))["rev"]
            await self.storage.complete_task(U, tid, "2026-12-30T11:00:00")
            await self.storage.buy_item(U, "молок", "2026-12-30T11:00:00")
            rev1 = (await self.storage.get_sync_state(U))["rev"]
            return rev0, rev1

        rev0, rev1 = run(go())
        self.assertGreater(rev1, rev0)
        delta = self.sync(U, base_rev=rev0)
        self.assertEqual(delta["rev"], rev1)
        task = delta["changes"]["tasks"][0]
        self.assertTrue(task["done"])
        self.assertEqual(task["updatedAt"], "2026-12-30T08:00:00Z")  # 11:00 Минск = 08:00 UTC
        shop = delta["changes"]["shopping"][0]
        self.assertTrue(shop["bought"])
        self.assertEqual(shop["updatedAt"], "2026-12-30T08:00:00Z")


class TestUserProductSync(SyncBase):
    """Регрессии: legacy-продукт с uid=NULL усыновляется клиентом, правка обновляет
    строку и ревизию, повторный push идемпотентен."""
    USER = 505

    def test_legacy_product_adopts_client_uid_and_edit_reaches_delta(self):
        U = self.USER

        async def insert_legacy():
            await self.storage.db.execute(
                "INSERT INTO user_products(user_id, name, normalized_name, aliases, kcal, protein, fat, carbs,"
                " fiber, vit_c, vit_d, vit_b12, iron, created_at, updated_at, uid, rev)"
                " VALUES(?,?,?,?,?,0,0,0,0,0,0,0,0,?,?,NULL,0)",
                (U, "Творог", norm_name("Творог"), "", 120.0,
                 "2026-12-30T10:00:00", "2026-12-30T10:00:00"),
            )
            await self.storage.bump_rev(U)  # rev = 1
            await self.storage.db.commit()

        run(insert_legacy())
        rec = {"id": "p-client", "name": "творог", "per100": {"kcal": 120}, "aliases": []}
        res = self.sync(U, base_rev=None, changes={"userProducts": [rec]})
        self.assertTrue(res["full"])
        prods = res["changes"].get("userProducts", [])
        self.assertEqual(len(prods), 1)
        self.assertEqual(prods[0]["id"], "p-client")
        self.assertEqual(prods[0]["name"], "творог")

        async def rows():
            async with self.storage.db.execute(
                "SELECT * FROM user_products WHERE user_id=?", (U,)
            ) as cur:
                return await cur.fetchall()

        db_rows = run(rows())
        self.assertEqual(len(db_rows), 1, "legacy-строка не должна дублироваться")
        self.assertEqual(db_rows[0]["uid"], "p-client")
        self.assertEqual(db_rows[0]["rev"], res["rev"])

        # Повторный push без изменений: rev не растёт, дельта пуста
        res2 = self.sync(U, base_rev=res["rev"], changes={"userProducts": [rec]})
        self.assertEqual(res2["rev"], res["rev"])
        self.assertEqual(res2["changes"], {})

        # Правка из PWA: та же строка, rev растёт, дельта содержит запись
        rec2 = {"id": "p-client", "name": "Творог", "per100": {"kcal": 150}, "aliases": []}
        res3 = self.sync(U, base_rev=res["rev"], changes={"userProducts": [rec2]})
        self.assertGreater(res3["rev"], res["rev"])
        upd = res3["changes"].get("userProducts", [])
        self.assertEqual(len(upd), 1)
        self.assertEqual(upd[0]["id"], "p-client")
        self.assertEqual(upd[0]["per100"]["kcal"], 150)
        db_rows = run(rows())
        self.assertEqual(len(db_rows), 1)
        self.assertEqual(db_rows[0]["kcal"], 150)
        self.assertEqual(db_rows[0]["uid"], "p-client")
        self.assertEqual(db_rows[0]["rev"], res3["rev"])

        # Другой клиент со старым курсором видит обновлённый продукт
        other = self.sync(U, base_rev=res["rev"])
        self.assertEqual(other["changes"]["userProducts"][0]["id"], "p-client")
        self.assertEqual(other["changes"]["userProducts"][0]["per100"]["kcal"], 150)


class TestTaskReminded(SyncBase):
    """Регрессии: reminded из PWA сохраняется, смена времени сбрасывает reminded,
    mark_reminded из бота двигает rev/updated_at и попадает в дельту."""
    USER = 606

    def test_reminded_roundtrip_reset_on_new_time_and_mark_reminded_delta(self):
        U = self.USER
        res1 = self.sync(U, base_rev=None, changes={"tasks": [task_rec("t1")]})
        self.assertFalse(res1["changes"]["tasks"][0]["reminded"])
        res2 = self.sync(U, base_rev=res1["rev"], changes={"tasks": [task_rec("t1", reminded=True)]})
        self.assertGreater(res2["rev"], res1["rev"])
        self.assertTrue(res2["changes"]["tasks"][0]["reminded"],
                        "reminded=true из PWA должен сохраняться и возвращаться сервером")

        async def task_row():
            async with self.storage.db.execute(
                "SELECT * FROM tasks WHERE user_id=? AND uid='t1'", (U,)
            ) as cur:
                return await cur.fetchone()

        self.assertEqual(run(task_row())["reminded"], 1)

        # Смена времени напоминания сбрасывает reminded (напоминание снова активно)
        res3 = self.sync(U, base_rev=res2["rev"], changes={"tasks": [
            task_rec("t1", reminded=True, reminderAt="2026-12-31T09:00:00.000Z")]})
        self.assertGreater(res3["rev"], res2["rev"])
        self.assertFalse(res3["changes"]["tasks"][0]["reminded"])
        self.assertEqual(run(task_row())["reminded"], 0)

        # mark_reminded из бота: reminded=1, updated_at, rev -> запись видна в дельте PWA
        ts = now_local()
        row = run(task_row())
        run(self.storage.mark_reminded(row["id"], ts))
        marked = run(task_row())
        self.assertEqual(marked["reminded"], 1)
        self.assertEqual(marked["updated_at"], ts)
        self.assertGreater(marked["rev"], res3["rev"])
        delta = self.sync(U, base_rev=res3["rev"])
        self.assertEqual(delta["rev"], marked["rev"])
        task = [t for t in delta["changes"].get("tasks", []) if t["id"] == "t1"]
        self.assertEqual(len(task), 1)
        self.assertTrue(task[0]["reminded"])

        # Повторный mark_reminded не плодит ревизии
        run(self.storage.mark_reminded(row["id"], ts))
        self.assertEqual(run(self.storage.get_sync_state(U))["rev"], marked["rev"])


class TestSyncLimitsAndDeletes(SyncBase):
    USER = 707

    def test_more_than_500_records_and_tombstones_are_not_truncated(self):
        U = self.USER
        n = 505
        recs = [{"id": f"s{i:04d}", "title": f"Товар {i}", "qty": 1, "unit": "шт",
                 "bought": False, "createdAt": "2026-12-30T10:00:00.000Z"} for i in range(n)]
        res = self.sync(U, base_rev=None, changes={"shopping": recs})
        self.assertTrue(res["full"])
        self.assertEqual(len(res["changes"].get("shopping", [])), n, "снимок не должен обрезаться до 500")

        async def db_count(only_deleted: bool = False):
            sql = "SELECT COUNT(*) AS n FROM shopping WHERE user_id=?"
            if only_deleted:
                sql += " AND deleted_at IS NOT NULL"
            async with self.storage.db.execute(sql, (U,)) as cur:
                return (await cur.fetchone())["n"]

        self.assertEqual(run(db_count()), n)
        tomb = {f"s{i:04d}": "2026-12-30T12:00:00.000Z" for i in range(n)}
        res2 = self.sync(U, base_rev=res["rev"], tombstones={"shopping": tomb})
        self.assertEqual(len(res2["tombstones"].get("shopping", {})), n, "все надгробия должны примениться")
        self.assertEqual(run(db_count(only_deleted=True)), n)

        snap = self.sync(U, base_rev=None)
        self.assertEqual(snap["changes"].get("shopping", []), [])

    def test_tombstoned_record_not_resurrected_by_repeated_push(self):
        U = self.USER
        res1 = self.sync(U, base_rev=None, changes={"tasks": [task_rec("t9")]})
        res2 = self.sync(U, base_rev=res1["rev"],
                         tombstones={"tasks": {"t9": "2026-12-30T12:00:00.000Z"}})
        self.assertGreater(res2["rev"], res1["rev"])
        # Клиент не получил ответ и повторяет push с тем же (неизменённым) содержимым
        res3 = self.sync(U, base_rev=res2["rev"], changes={"tasks": [task_rec("t9")]})
        self.assertEqual(res3["rev"], res2["rev"], "повторный push удалённой записи не должен плодить ревизии")
        self.assertNotIn("tasks", res3["changes"])
        snap = self.sync(U, base_rev=None)
        self.assertNotIn("tasks", snap["changes"])

        async def deleted_at():
            async with self.storage.db.execute(
                "SELECT deleted_at FROM tasks WHERE user_id=? AND uid='t9'", (U,)
            ) as cur:
                return (await cur.fetchone())["deleted_at"]

        self.assertIsNotNone(run(deleted_at()))

    def test_base_rev_ahead_of_server_returns_full_snapshot(self):
        U = self.USER
        res1 = self.sync(U, base_rev=None, changes={"tasks": [task_rec("t1")]})
        res2 = self.sync(U, base_rev=res1["rev"] + 50)
        self.assertTrue(res2["full"], "курсор из будущего (пересозданная БД сервера) -> полный снимок")
        self.assertEqual([t["id"] for t in res2["changes"].get("tasks", [])], ["t1"])

    def test_stale_offline_edit_does_not_resurrect_deleted_record(self):
        U = self.USER
        res1 = self.sync(U, base_rev=None, changes={"tasks": [task_rec("t10", "Старое имя")]})
        # Пока устройство A было офлайн, устройство B удалило дело (rev вырос).
        res2 = self.sync(U, base_rev=res1["rev"],
                         tombstones={"tasks": {"t10": "2026-12-30T12:00:00.000Z"}})
        self.assertGreater(res2["rev"], res1["rev"])
        # A выходит в сеть со своим устаревшим base_rev и изменённым содержимым записи.
        # Сервер видел удаление позже, поэтому запись не воскрешается.
        res3 = self.sync(U, base_rev=res1["rev"],
                         changes={"tasks": [task_rec("t10", "Новое имя с офлайна")]})
        self.assertEqual(res3["rev"], res2["rev"], "устаревшая правка не должна менять ревизию")
        self.assertNotIn("tasks", res3["changes"])
        snap = self.sync(U, base_rev=None)
        self.assertNotIn("tasks", snap["changes"])

        async def deleted_at():
            async with self.storage.db.execute(
                "SELECT deleted_at FROM tasks WHERE user_id=? AND uid='t10'", (U,)
            ) as cur:
                return (await cur.fetchone())["deleted_at"]

        self.assertIsNotNone(run(deleted_at()), "надгробие должно сохраниться")

    def test_fresh_edit_after_delete_with_current_base_rev_is_applied(self):
        # А если клиент уже видел удаление (base_rev >= rev удаления) и осознанно
        # присылает запись заново — это новое создание, его принимаем.
        U = self.USER
        res1 = self.sync(U, base_rev=None, changes={"tasks": [task_rec("t11")]})
        res2 = self.sync(U, base_rev=res1["rev"],
                         tombstones={"tasks": {"t11": "2026-12-30T12:00:00.000Z"}})
        res3 = self.sync(U, base_rev=res2["rev"], changes={"tasks": [task_rec("t11", "Заново")]})
        self.assertGreater(res3["rev"], res2["rev"])
        snap = self.sync(U, base_rev=None)
        self.assertEqual([t["title"] for t in snap["changes"].get("tasks", [])], ["Заново"])


class TestSyncApiHttp(SyncBase):
    """HTTP-слой Sync API (aiohttp): 413 не превращается в 500, перебор кодов ограничен."""

    USER = 808

    def _app(self, **limits):
        from sync_api import create_app, _RateLimiter
        from config import Config
        cfg = Config(bot_token=BOT_TOKEN, allowed_user_ids=(self.USER,))
        app = create_app(self.storage, cfg, self.svc)
        for name, val in limits.items():
            app[name] = _RateLimiter(limit=val) if isinstance(val, int) else val
        return app

    def test_large_body_returns_413_not_500(self):
        from aiohttp.test_utils import TestClient, TestServer

        async def go():
            app = self._app()
            token = "http-test-token-large-body"
            await self.storage.create_session(self.USER, token, "test", now_local())
            async with TestClient(TestServer(app)) as client:
                headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                           "Origin": "https://example.test"}
                # Больше 5 МБ: aiohttp отвечает 413, errors_mw не должен подменять его на 500
                r = await client.post("/sync", data=b"x" * (5 * 1024 * 1024 + 1024), headers=headers)
                self.assertEqual(r.status, 413)
                self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), "https://example.test")
                # Большой, но допустимый снимок (~4 МБ) обрабатывается штатно
                body = b'{"base_rev": null, "pad": "' + b"x" * (4 * 1024 * 1024) + b'"}'
                r2 = await client.post("/sync", data=body, headers=headers)
                self.assertEqual(r2.status, 200)
                self.assertTrue((await r2.json())["ok"])
        run(go())

    def test_pair_fail_limit_per_ip(self):
        from aiohttp.test_utils import TestClient, TestServer

        async def go():
            app = self._app(limiter=1000, pair_fail_ip=3, pair_fail_global=1000)
            async with TestClient(TestServer(app)) as client:
                codes = []
                for _ in range(4):
                    r = await client.post("/auth/pair", json={"code": "ZZZZZZ"})
                    codes.append(r.status)
                self.assertEqual(codes, [400, 400, 400, 429])
                r = await client.post("/auth/pair", json={"code": "ZZZZZZ"})
                self.assertEqual(r.status, 429)
                self.assertIn("неудачных", (await r.json())["error"])
        run(go())

    def test_pair_code_with_spaces(self):
        from aiohttp.test_utils import TestClient, TestServer

        async def go():
            app = self._app(limiter=1000, pair_fail_ip=1000, pair_fail_global=1000)
            await self.storage.create_pair_code(self.USER, "ABCDEF", now_local(), ttl_min=10)
            async with TestClient(TestServer(app)) as client:
                r = await client.post("/auth/pair", json={"code": "abc def"})
                self.assertEqual(r.status, 200)
                body = await r.json()
                self.assertTrue(body["ok"])
                self.assertEqual(body["user_id"], self.USER)
        run(go())

    def test_pair_fail_limit_global(self):
        from aiohttp.test_utils import TestClient, TestServer

        async def go():
            # По IP лимит большой, но общий на процесс — маленький: перебор всё равно упирается в 429
            app = self._app(limiter=1000, pair_fail_ip=1000, pair_fail_global=2)
            async with TestClient(TestServer(app)) as client:
                codes = []
                for _ in range(3):
                    r = await client.post("/auth/pair", json={"code": "YYYYYY"})
                    codes.append(r.status)
                self.assertEqual(codes, [400, 400, 429])
        run(go())


class TestRateLimiter(unittest.TestCase):
    def test_allow_limits_and_prunes_stale_keys(self):
        from sync_api import _RateLimiter
        lim = _RateLimiter(limit=3)
        for _ in range(3):
            self.assertTrue(lim.allow("1.1.1.1"))
        self.assertFalse(lim.allow("1.1.1.1"), "4-я попытка за минуту отклоняется")
        self.assertTrue(lim.allow("2.2.2.2"), "другой IP не блокируется")
        # blocked() проверяет лимит, не записывая новое событие
        self.assertFalse(lim.blocked("3.3.3.3"))
        for _ in range(3):
            lim.allow("3.3.3.3")
        self.assertTrue(lim.blocked("3.3.3.3"))
        self.assertTrue(lim.blocked("3.3.3.3"))
        # Истёкшие ключи не копятся бесконечно: при переполнении они вычищаются
        lim = _RateLimiter(limit=1)
        lim.hits["old-ip"] = [time.monotonic() - 120]
        for i in range(4105):
            self.assertTrue(lim.allow(f"10.0.{i // 250}.{i % 250}"))
        self.assertNotIn("old-ip", lim.hits)
        self.assertLessEqual(len(lim.hits), 4096)


class TestProfileNotOverwritten(SyncBase):
    def test_new_device_does_not_overwrite_profile(self):
        run(self.svc.sync(111, {"base_rev": None, "base_profile_rev": 0, "profile": {"goal": "lose_5"}}))
        res = run(self.svc.sync(111, {"base_rev": None, "base_profile_rev": 0, "profile": {"goal": "maintain"}}))
        self.assertEqual(res["profile"]["data"]["goal"], "lose_5")

    def test_edit_from_device_with_current_profile_rev_is_applied(self):
        r1 = run(self.svc.sync(111, {"base_rev": None, "base_profile_rev": 0, "profile": {"goal": "lose_5"}}))
        rev = r1["profile"]["rev"]
        run(self.svc.sync(111, {"base_rev": r1["rev"], "base_profile_rev": rev, "profile": {"goal": "maintain"}}))
        snap = run(self.svc.sync(111, {"base_rev": None}))
        self.assertEqual(snap["profile"]["data"]["goal"], "maintain")

    def test_stale_profile_edit_is_rejected_but_newer_wins(self):
        r1 = run(self.svc.sync(111, {"base_rev": None, "base_profile_rev": 0, "profile": {"goal": "lose_5"}}))
        rev1 = r1["profile"]["rev"]
        # Устройство B уже получило профиль rev1 и правит его — правка принимается.
        r2 = run(self.svc.sync(111, {"base_rev": r1["rev"], "base_profile_rev": rev1,
                                     "profile": {"goal": "maintain"}}))
        rev2 = r2["profile_rev"]
        self.assertGreater(rev2, rev1)
        # Устройство A со старым base_profile_rev=rev1 не может затереть более свежую правку B.
        r3 = run(self.svc.sync(111, {"base_rev": r2["rev"], "base_profile_rev": rev1,
                                     "profile": {"goal": "gain"}}))
        self.assertEqual(r3["profile"]["data"]["goal"], "maintain")
        self.assertEqual(r3["profile"]["rev"], rev2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
