"""Тесты бэкенда без обращения к реальной LLM.
Запуск из папки backend:  python -m pytest ../tests/test_backend.py -q
или:                      python ../tests/test_backend.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent / "backend"
sys.path.insert(0, str(BACKEND))

os.environ["AI_MODEL"] = ""
os.environ["API_TOKEN"] = ""
os.environ["RATE_LIMIT_PER_MINUTE"] = "50"
os.environ["TRUSTED_PROXIES"] = ""

from fastapi.testclient import TestClient  # noqa: E402

import ai_parser  # noqa: E402
import main  # noqa: E402


class ParserUnitTests(unittest.TestCase):
    def test_extract_json_plain_and_fenced(self):
        self.assertEqual(ai_parser.extract_json('{"type":"task","title":"X"}')["title"], "X")
        self.assertEqual(ai_parser.extract_json('```json\n{"type":"expense","amount_byn":2.5}\n```')["amount_byn"], 2.5)
        self.assertEqual(ai_parser.extract_json('Вот результат: {"type":"task"} — готово')["type"], "task")
        with self.assertRaises(ai_parser.AIUpstreamError):
            ai_parser.extract_json("никакого json тут нет")

    def test_sanitize_food(self):
        raw = {
            "type": "meal", "title": "Гречка", "weight_grams": "200", "calories": 220, "protein": "25,2",
            "vitamins": {"c": 1, "iron": 2.6},
            "items": [{"name": "Гречка варёная", "grams": 200, "calories": 220, "iron": 2.6}],
        }
        out = ai_parser.sanitize_payload(raw)
        self.assertEqual(out["type"], "food")
        self.assertEqual(out["weight_grams"], 200.0)
        self.assertEqual(out["protein"], 25.2)
        self.assertEqual(out["vitamins"]["C"], 1.0)
        self.assertEqual(out["vitamins"]["iron"], 2.6)
        self.assertEqual(out["items"][0]["name"], "Гречка варёная")

    def test_sanitize_expense_clamps_and_rejects(self):
        out = ai_parser.sanitize_payload({"type": "expense", "amount_byn": -5, "store": "Евроопт", "title": "Молоко"})
        self.assertEqual(out["amount_byn"], 0.0)
        self.assertEqual(out["store"], "Евроопт")
        with self.assertRaises(ai_parser.AIUpstreamError):
            ai_parser.sanitize_payload({"type": "hack", "title": "x"})

    def test_sanitize_shopping_items(self):
        out = ai_parser.sanitize_payload({"type": "shopping", "items": ["не объект", {"name": "Молоко", "qty": 2, "unit": "л"}, {"name": ""}]})
        self.assertEqual(len(out["items"]), 1)
        self.assertEqual(out["items"][0]["qty"], 2.0)

    def test_reminder_time_normalized(self):
        out = ai_parser.sanitize_payload({"type": "task", "title": "X", "reminder_time": "2026-12-27 18:30:00"})
        self.assertEqual(out["reminder_time"], "2026-12-27T18:30")
        out2 = ai_parser.sanitize_payload({"type": "task", "title": "X", "reminder_time": "мусор"})
        self.assertIsNone(out2["reminder_time"])


class ProxyIpTests(unittest.TestCase):
    """Определение IP клиента для rate limit за reverse-proxy."""

    def test_untrusted_peer_ignores_forwarded_headers(self):
        # Без TRUSTED_PROXIES заголовки игнорируются: ключ — адрес непосредственного соединения
        self.assertEqual(main.resolve_client_ip("198.51.100.5", "203.0.113.7", "203.0.113.7", ""), "198.51.100.5")
        # Пир не входит в список доверенных — тоже игнорируем
        self.assertEqual(main.resolve_client_ip("198.51.100.5", "203.0.113.7", None, "127.0.0.1,10.0.0.0/8"), "198.51.100.5")

    def test_trusted_proxy_takes_rightmost_untrusted(self):
        trusted = "127.0.0.1,10.0.0.0/8"
        # Клиент -> прокси 10.0.0.5 -> наш nginx 127.0.0.1
        self.assertEqual(main.resolve_client_ip("127.0.0.1", "203.0.113.7, 10.0.0.5", None, trusted), "203.0.113.7")
        # Клиент подделал левую часть X-Forwarded-For — берём адрес, дописанный доверенным прокси
        self.assertEqual(main.resolve_client_ip("127.0.0.1", "1.2.3.4, 203.0.113.7, 10.0.0.5", None, trusted), "203.0.113.7")
        # X-Real-IP используется, только если цепочка X-Forwarded-For пуста/непригодна
        self.assertEqual(main.resolve_client_ip("127.0.0.1", None, "203.0.113.9", trusted), "203.0.113.9")
        self.assertEqual(main.resolve_client_ip("127.0.0.1", "мусор", "203.0.113.9", trusted), "203.0.113.9")

    def test_trusted_proxy_edge_cases(self):
        trusted = "127.0.0.1,10.0.0.0/8"
        # Вся цепочка из доверенных прокси — берём самый левый адрес
        self.assertEqual(main.resolve_client_ip("127.0.0.1", "10.0.0.5, 10.0.0.6", None, trusted), "10.0.0.5")
        # Нет заголовков — остаётся адрес пира
        self.assertEqual(main.resolve_client_ip("127.0.0.1", None, None, trusted), "127.0.0.1")
        # Некорректные записи в TRUSTED_PROXIES не ломают разбор
        self.assertEqual(main.resolve_client_ip("127.0.0.1", "203.0.113.7", None, "не-ip, 127.0.0.1, 300.1.1.1/99"), "203.0.113.7")
        # IPv6
        self.assertEqual(main.resolve_client_ip("::1", "2001:db8::1, ::1", None, "::1"), "2001:db8::1")


class ApiTests(unittest.TestCase):
    def setUp(self):
        main._hits.clear()
        os.environ["AI_MODEL"] = ""
        os.environ["API_TOKEN"] = ""
        os.environ["TRUSTED_PROXIES"] = ""
        main._RATE_LIMIT = 50
        self.client = TestClient(main.app)

    def test_health(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertFalse(body["ai_configured"])

    def test_parse_without_ai_returns_503_fallback(self):
        r = self.client.post("/parse", json={"text": "Съел 200 г гречки"})
        self.assertEqual(r.status_code, 503)
        body = r.json()
        self.assertFalse(body["ok"])
        self.assertTrue(body["fallback"])
        self.assertEqual(body["error"], "ai_not_configured")

    def test_parse_validation(self):
        self.assertEqual(self.client.post("/parse", json={"text": ""}).status_code, 422)
        self.assertEqual(self.client.post("/parse", json={"text": "x" * 2000}).status_code, 422)

    def test_parse_with_mocked_ai(self):
        async def fake(text, now=None, context=None):
            return {"data": {"type": "expense", "title": "Молоко", "amount_byn": 2.5, "store": "Евроопт"}, "model": "fake-model"}

        original = main.parse_with_ai
        main.parse_with_ai = fake
        try:
            r = self.client.post("/parse", json={"text": "Купил молоко в Евроопте за 2.50", "now": "2026-12-27T14:00:00"})
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["source"], "ai")
            self.assertEqual(body["model"], "fake-model")
            self.assertEqual(body["data"]["amount_byn"], 2.5)
        finally:
            main.parse_with_ai = original

    def test_upstream_error_returns_502_fallback(self):
        async def broken(text, now=None, context=None):
            raise ai_parser.AIUpstreamError("timeout")

        original = main.parse_with_ai
        main.parse_with_ai = broken
        try:
            r = self.client.post("/parse", json={"text": "Съел банан"})
            self.assertEqual(r.status_code, 502)
            self.assertTrue(r.json()["fallback"])
        finally:
            main.parse_with_ai = original

    def test_api_token(self):
        os.environ["API_TOKEN"] = "secret123"
        try:
            self.assertEqual(self.client.post("/parse", json={"text": "тест"}).status_code, 401)
            async def fake(text, now=None, context=None):
                return {"data": {"type": "task", "title": "Тест"}, "model": "m"}

            original = main.parse_with_ai
            main.parse_with_ai = fake
            try:
                r = self.client.post("/parse", json={"text": "тест"}, headers={"Authorization": "Bearer secret123"})
                self.assertEqual(r.status_code, 200)
            finally:
                main.parse_with_ai = original
        finally:
            os.environ["API_TOKEN"] = ""

    def test_rate_limit(self):
        main._RATE_LIMIT = 2
        codes = [self.client.post("/parse", json={"text": "тест"}).status_code for _ in range(3)]
        self.assertEqual(codes[:2], [503, 503])
        self.assertEqual(codes[2], 429)

    def test_rate_limit_spoofed_xff_does_not_bypass(self):
        # Недоверенный клиент подставляет разные X-Forwarded-For — лимит всё равно общий по его IP
        main._RATE_LIMIT = 1
        r1 = self.client.post("/parse", json={"text": "тест"}, headers={"X-Forwarded-For": "203.0.113.1"})
        r2 = self.client.post("/parse", json={"text": "тест"}, headers={"X-Forwarded-For": "203.0.113.2"})
        self.assertEqual([r1.status_code, r2.status_code], [503, 429])
        self.assertEqual(r2.json()["error"], "rate_limited")
        self.assertTrue(r2.json()["fallback"])
        self.assertEqual(r2.headers.get("Retry-After"), "60")

    def test_rate_limit_behind_trusted_proxy_uses_client_ip(self):
        os.environ["TRUSTED_PROXIES"] = "127.0.0.1"
        main._RATE_LIMIT = 1
        proxy_client = TestClient(main.app, client=("127.0.0.1", 50123))
        a1 = proxy_client.post("/parse", json={"text": "тест"}, headers={"X-Forwarded-For": "203.0.113.7"})
        a2 = proxy_client.post("/parse", json={"text": "тест"}, headers={"X-Forwarded-For": "203.0.113.7"})
        b1 = proxy_client.post("/parse", json={"text": "тест"}, headers={"X-Forwarded-For": "203.0.113.8"})
        self.assertEqual([a1.status_code, a2.status_code, b1.status_code], [503, 429, 503])


if __name__ == "__main__":
    unittest.main(verbosity=2)
