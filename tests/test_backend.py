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


class ApiTests(unittest.TestCase):
    def setUp(self):
        main._hits.clear()
        os.environ["AI_MODEL"] = ""
        os.environ["API_TOKEN"] = ""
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
