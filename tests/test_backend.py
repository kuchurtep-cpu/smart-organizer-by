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

# backend/main.py загружается под уникальным именем «backend_main», чтобы не
# конфликтовать с bot/main.py (тоже модуль «main») при совместном запуске
# test_backend.py и test_bot.py в одном процессе pytest.
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("backend_main", BACKEND / "main.py")
main = importlib.util.module_from_spec(_spec)
sys.modules["backend_main"] = main
_spec.loader.exec_module(main)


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

    def test_food_prompt_rules(self):
        p = ai_parser.SYSTEM_PROMPT
        # вес по умолчанию — готовый продукт; сырой/сухой только при явном указании
        self.assertIn("ГОТОВОГО", p)
        self.assertIn("сухой", p)
        self.assertIn("Считай сухой/сырой вес", p)
        # округление и запрет случайного разброса
        self.assertIn("Округляй значения", p)
        self.assertIn("Не добавляй случайный разброс", p)
        # известные продукты не выдумываются — их подставит справочник
        self.assertIn("из справочника", p)

    def test_food_resolution_hierarchy_and_raw_cooked(self):
        import shared.products as sp
        base = sp.load_base_products()
        draft = {"type": "food", "title": "Гречка и блюдо шефа", "calories": 9999, "items": [
            {"name": "Гречка", "grams": 200, "calories": 999, "protein": 99, "fat": 99, "carbs": 99},
            {"name": "Авторское блюдо шефа", "grams": 250, "calories": 512, "protein": 25.5, "fat": 20.2, "carbs": 44.4},
        ]}
        out = sp.resolve_food_draft(draft, my_products=[], base_products=base)
        self.assertEqual(out["items"][0]["name"], "Гречка варёная")
        self.assertEqual(out["items"][0]["source"], "base")
        self.assertEqual(out["items"][0]["kcal"], 220)
        self.assertEqual(out["items"][1]["source"], "ai")
        self.assertEqual(out["items"][1]["kcal"], 512)
        self.assertEqual(out["calories"], 220 + 512)
        self.assertTrue(out["has_ai_estimate"])

        # «Мои продукты» строго важнее базового справочника
        my = [{"id": "u1", "name": "Гречка", "state": "any", "per100": {"kcal": 150, "p": 5, "f": 1, "c": 30},
               "aliases": ["гречка"], "source": "my"}]
        out2 = sp.resolve_food_draft(draft, my_products=my, base_products=base)
        self.assertEqual(out2["items"][0]["name"], "Гречка")
        self.assertEqual(out2["items"][0]["source"], "my")
        self.assertEqual(out2["items"][0]["kcal"], 300)
        self.assertEqual(out2["calories"], 300 + 512)

        # сырое/готовое разделение одинаково в Python и JS
        cases = [
            ("200 г гречки", "Гречка варёная"), ("200 г сухой гречки", "Гречка сухая крупа"),
            ("200 г риса", "Рис варёный"), ("200 г сухого риса", "Рис сухой"),
            ("200 г куриной грудки", "Куриная грудка (готовая)"), ("200 г сырой куриной грудки", "Куриная грудка (сырая)"),
            ("200 г овсянки", "Овсянка на воде"), ("200 г сухой овсянки", "Овсяные хлопья (сухие)"),
            ("200 г макарон", "Макароны варёные"), ("200 г сухих макарон", "Макароны сухие"),
        ]
        for phrase, expected in cases:
            self.assertEqual(sp.match_product(phrase, base)["name"], expected, phrase)

        # Маркер в скобках — как в названиях позиций от ИИ: «Куриная грудка (сырая)».
        self.assertEqual(sp.match_product("Куриная грудка (сырая)", base)["name"], "Куриная грудка (сырая)")
        self.assertEqual(sp.match_product("Макароны (сухие)", base)["name"], "Макароны сухие")
        # «с сыром» — это не маркер сырого продукта, выбирается готовая грудка.
        self.assertEqual(sp.match_product("Куриная грудка с сыром", base)["name"], "Куриная грудка (готовая)")
        ai_raw = {"type": "food", "title": "Сырая куриная грудка", "calories": 220, "items": [
            {"name": "Куриная грудка (сырая)", "grams": 200, "calories": 220, "protein": 46.2, "fat": 3.8, "carbs": 0},
        ]}
        resolved = sp.resolve_food_draft(ai_raw, my_products=[], base_products=base)
        self.assertEqual(resolved["items"][0]["name"], "Куриная грудка (сырая)")
        self.assertEqual(resolved["items"][0]["source"], "base")
        self.assertEqual(resolved["items"][0]["kcal"], 240)
        self.assertFalse(resolved["has_ai_estimate"])

    def test_hlebetz_separate_product_and_gram_override(self):
        # «Хлебец» — отдельный продукт (piece=10 г), не смешивается с «Хлеб ржаной» (30 г)
        import shared.products as sp
        base = sp.load_base_products()
        self.assertEqual(sp.match_product("хлебец", base)["name"], "Хлебец")
        self.assertEqual(sp.match_product("хлебцев", base)["name"], "Хлебец")
        self.assertEqual(sp.match_product("2 хлебца", base)["name"], "Хлебец")
        self.assertEqual(sp.match_product("45 г хлеба", base)["name"], "Хлеб ржаной")
        p = sp.match_product("хлебцев", base)
        self.assertEqual(p["piece"], 10)
        # явные граммы перебивают вес штуки: «18 г хлебцев» — это 18 г, а не 10/20 г
        self.assertEqual(sp.extract_quantity("18 г", p)["grams"], 18)
        # «2 хлебца» без граммов — 2 × 10 г
        self.assertEqual(sp.extract_quantity("2 хлебца", p)["grams"], 20)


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

    def test_parse_body_too_large_early_413(self):
        # Огромный JSON отсекается по Content-Length ещё до чтения тела и валидации.
        big = b'{"text":"' + b"x" * (70 * 1024) + b'"}'
        r = self.client.post("/parse", content=big, headers={"Content-Type": "application/json"})
        self.assertEqual(r.status_code, 413)
        self.assertEqual(r.json()["error"], "payload_too_large")

    def test_token_checked_before_reading_huge_body(self):
        # Без токена большой multipart отклоняется 401 ещё до разбора тела (_GuardPost).
        os.environ["API_TOKEN"] = "secret123"
        try:
            big = b"x" * (11 * 1024 * 1024)
            r = self.client.post("/transcribe", files={"file": ("voice.ogg", big, "audio/ogg")})
            self.assertEqual(r.status_code, 401)
            r2 = self.client.post("/transcribe", files={"file": ("voice.ogg", big, "audio/ogg")},
                                  headers={"Authorization": "Bearer secret123"})
            self.assertEqual(r2.status_code, 413)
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


class TranscribeTests(unittest.TestCase):
    """POST /transcribe и модуль transcriber (Whisper) — без скачивания весов и сети."""

    def setUp(self):
        main._hits.clear()
        os.environ["API_TOKEN"] = ""
        os.environ["TRUSTED_PROXIES"] = ""
        os.environ["WHISPER_MODEL"] = "small"
        main._RATE_LIMIT = 50
        self.client = TestClient(main.app)
        self._orig_transcribe = main.transcribe_audio

    def tearDown(self):
        main.transcribe_audio = self._orig_transcribe
        os.environ["WHISPER_MODEL"] = ""

    def test_transcribe_mocked_returns_text(self):
        seen = {}

        async def fake(data, filename="voice.ogg"):
            seen["data"] = data
            seen["filename"] = filename
            return "купил молоко в евроопте"

        main.transcribe_audio = fake
        r = self.client.post("/transcribe", files={"file": ("voice.ogg", b"OggS-audio", "audio/ogg")})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"ok": True, "text": "купил молоко в евроопте"})
        self.assertEqual(seen, {"data": b"OggS-audio", "filename": "voice.ogg"})

    def test_transcribe_busy_when_queue_full_503(self):
        class Busy:
            def locked(self):
                return True

        orig = main._HEAVY
        main._HEAVY = Busy()
        try:
            r = self.client.post("/transcribe", files={"file": ("voice.ogg", b"OggS-audio", "audio/ogg")})
            self.assertEqual(r.status_code, 503)
            body = r.json()
            self.assertEqual(body["error"], "busy")
            self.assertTrue(body["fallback"])
            self.assertEqual(r.headers.get("Retry-After"), "10")
        finally:
            main._HEAVY = orig

    def test_transcribe_not_configured_503(self):
        os.environ["WHISPER_MODEL"] = ""
        called = []

        async def fake(data, filename="voice.ogg"):
            called.append(1)
            return "x"

        main.transcribe_audio = fake
        r = self.client.post("/transcribe", files={"file": ("voice.ogg", b"OggS-audio", "audio/ogg")})
        self.assertEqual(r.status_code, 503)
        body = r.json()
        self.assertFalse(body["ok"])
        self.assertEqual(body["error"], "whisper_not_configured")
        self.assertTrue(body["fallback"])
        self.assertEqual(called, [])

    def test_transcribe_auth_and_validation(self):
        os.environ["API_TOKEN"] = "secret123"
        try:
            r = self.client.post("/transcribe", files={"file": ("voice.ogg", b"OggS-audio", "audio/ogg")})
            self.assertEqual(r.status_code, 401)

            async def fake(data, filename="voice.ogg"):
                return "ок"

            main.transcribe_audio = fake
            headers = {"Authorization": "Bearer secret123"}
            # пустой файл
            r = self.client.post("/transcribe", headers=headers,
                                 files={"file": ("voice.ogg", b"", "audio/ogg")})
            self.assertEqual(r.status_code, 422)
            # неподдерживаемое расширение
            r = self.client.post("/transcribe", headers=headers,
                                 files={"file": ("voice.txt", b"abc", "text/plain")})
            self.assertEqual(r.status_code, 422)
            # больше 10 МБ
            big = b"x" * (10 * 1024 * 1024 + 1)
            r = self.client.post("/transcribe", headers=headers,
                                 files={"file": ("voice.wav", big, "audio/wav")})
            self.assertEqual(r.status_code, 413)
            # корректный mp3/wav с токеном (валидные сигнатуры файлов)
            for ext, ctype, payload in (
                ("voice.mp3", "audio/mpeg", b"ID3-audio"),
                ("voice.wav", "audio/wav", b"RIFF\x00\x00\x00\x00WAVEfmt "),
            ):
                r = self.client.post("/transcribe", headers=headers,
                                     files={"file": (ext, payload, ctype)})
                self.assertEqual(r.status_code, 200)
        finally:
            os.environ["API_TOKEN"] = ""

    def test_transcribe_rejects_wrong_signature(self):
        called = []

        async def fake(data, filename="voice.ogg"):
            called.append(1)
            return "x"

        main.transcribe_audio = fake
        # Расширение допустимо, но содержимое не является аудио нужного формата
        for name, payload, ctype in (
            ("voice.ogg", b"not-an-ogg", "audio/ogg"),
            ("voice.mp3", b"abc", "audio/mpeg"),
            ("voice.wav", b"ID3-not-wav", "audio/wav"),
            ("voice.ogg", b"\xff\xd8\xff-jpeg", "audio/ogg"),
        ):
            r = self.client.post("/transcribe", files={"file": (name, payload, ctype)})
            self.assertEqual(r.status_code, 422, name)
            self.assertIn("не соответствует формату", r.json()["detail"])
        self.assertEqual(called, [])  # до тяжёлого распознавания дело не дошло

    def test_transcribe_upstream_error_502(self):
        async def broken(data, filename="voice.ogg"):
            raise main.TranscriptionError("битый файл")

        main.transcribe_audio = broken
        r = self.client.post("/transcribe", files={"file": ("voice.ogg", b"OggS-audio", "audio/ogg")})
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["error"], "transcription_failed")

    def test_transcriber_settings_and_lazy_model(self):
        import transcriber
        from io import BytesIO

        os.environ["WHISPER_MODEL"] = "tiny"
        os.environ["WHISPER_DEVICE"] = "cpu"
        os.environ["WHISPER_COMPUTE_TYPE"] = "int8"
        cfg = transcriber.get_whisper_settings()
        self.assertEqual(cfg, {"model": "tiny", "device": "cpu", "compute_type": "int8"})
        self.assertTrue(transcriber.is_configured())
        os.environ["WHISPER_MODEL"] = ""
        self.assertFalse(transcriber.is_configured())
        os.environ["WHISPER_MODEL"] = "tiny"
        self.assertIn("Евроопт", transcriber.INITIAL_PROMPT)
        self.assertIn("КБЖУ", transcriber.INITIAL_PROMPT)

        seen = {}

        class FakeSeg:
            def __init__(self, text):
                self.text = text

        class FakeModel:
            def transcribe(self, path, **kwargs):
                seen["path"] = path
                seen["kwargs"] = kwargs
                with open(path, "rb") as fh:
                    seen["data"] = fh.read()
                return iter([FakeSeg(" купил "), FakeSeg("молоко ")]), None

        orig_get = transcriber._get_model
        transcriber._get_model = lambda: FakeModel()
        try:
            async def go():
                return await transcriber.transcribe_audio(b"audio-bytes", "voice.ogg")

            text = asyncio.run(go())
        finally:
            transcriber._get_model = orig_get
        self.assertEqual(text, "купил молоко")
        self.assertEqual(seen["data"], b"audio-bytes")
        self.assertEqual(seen["kwargs"]["language"], "ru")
        self.assertEqual(seen["kwargs"]["initial_prompt"], transcriber.INITIAL_PROMPT)
        self.assertTrue(os.path.basename(seen["path"]).endswith(".ogg"))

    def test_transcriber_missing_dependency_is_not_configured(self):
        import transcriber

        orig_import = __import__

        def fake_import(name, *args, **kwargs):
            if name == "faster_whisper":
                raise ImportError("no faster_whisper")
            return orig_import(name, *args, **kwargs)

        import builtins
        builtins.__import__ = fake_import
        try:
            with self.assertRaises(transcriber.WhisperNotConfigured):
                transcriber._load_model("small", "cpu", "int8")
        finally:
            builtins.__import__ = orig_import


class ReceiptParserUnitTests(unittest.TestCase):
    """QR/OCR парсер чека без реальных cv2/rapidocr/сети."""

    def test_parse_qr_skno_url(self):
        import receipt_parser as rp
        meta = rp.parse_qr_text(
            "https://receipt.nalog.gov.by/check?unp=191234567&sum=25.40&date=2026-12-30T12:34"
        )
        self.assertTrue(meta["skno"])
        self.assertEqual(meta["unp"], "191234567")
        self.assertEqual(meta["amount"], 25.4)
        self.assertEqual(meta["date"], "2026-12-30")
        self.assertEqual(meta["time"], "12:34")
        self.assertEqual(meta["datetime"], "2026-12-30T12:34")

        # альтернативные имена параметров СКНО
        meta2 = rp.parse_qr_text(
            "https://receipt.nalog.gov.by/r/abc?total=12,50&dt=30.12.2026%2018:45&inn=200123456"
        )
        self.assertEqual(meta2["amount"], 12.5)
        self.assertEqual(meta2["date"], "2026-12-30")
        self.assertEqual(meta2["time"], "18:45")
        self.assertEqual(meta2["unp"], "200123456")

    def test_parse_qr_plain_receipt_text(self):
        import receipt_parser as rp
        meta = rp.parse_qr_text("УНП 191234567\nИТОГО 12,50\n30.12.2026 18:45")
        self.assertFalse(meta["skno"])
        self.assertEqual(meta["unp"], "191234567")
        self.assertEqual(meta["amount"], 12.5)
        self.assertEqual(meta["date"], "2026-12-30")
        self.assertEqual(meta["time"], "18:45")
        self.assertEqual(rp.parse_qr_text(""), {})
        self.assertEqual(rp.parse_qr_text("просто текст без реквизитов")["amount"], None)

    def test_extract_qr_data_prefers_skno(self):
        import receipt_parser as rp
        orig = rp._detect_qr_texts
        rp._detect_qr_texts = lambda b: [
            "https://example.com/receipt?sum=1.00",
            "https://receipt.nalog.gov.by/check?sum=9.99&date=2026-12-30&unp=191234567",
        ]
        try:
            meta = rp.extract_qr_data(b"img")
        finally:
            rp._detect_qr_texts = orig
        self.assertTrue(meta["skno"])
        self.assertEqual(meta["amount"], 9.99)
        self.assertEqual(meta["unp"], "191234567")

    def test_extract_qr_data_via_fake_cv2(self):
        import types
        import receipt_parser as rp

        class FakeDetector:
            def detectAndDecodeMulti(self, img):
                return True, ["https://receipt.nalog.gov.by/check?sum=7.70&date=2026-12-29", ""], None, None

            def detectAndDecode(self, img):
                return "fallback", None, None

        class FakeCv2(types.ModuleType):
            IMREAD_COLOR = 1

            @staticmethod
            def imdecode(arr, flag):
                return object()

            @staticmethod
            def QRCodeDetector():
                return FakeDetector()

        class FakeNp(types.ModuleType):
            uint8 = "uint8"

            @staticmethod
            def frombuffer(data, dtype=None):
                return data

        fake_cv2 = FakeCv2("cv2")
        fake_np = FakeNp("numpy")
        saved = {k: sys.modules.get(k) for k in ("cv2", "numpy")}
        sys.modules["cv2"] = fake_cv2
        sys.modules["numpy"] = fake_np
        try:
            meta = rp.extract_qr_data(b"fake-image")
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
        self.assertTrue(meta["skno"])
        self.assertEqual(meta["amount"], 7.7)
        self.assertEqual(meta["date"], "2026-12-29")

    def test_extract_qr_data_no_cv2_returns_empty(self):
        import receipt_parser as rp
        orig = rp._detect_qr_texts
        rp._detect_qr_texts = lambda b: (_ for _ in ()).throw(ImportError("no cv2"))
        try:
            self.assertEqual(rp.extract_qr_data(b"img"), {})
        finally:
            rp._detect_qr_texts = orig
        self.assertEqual(rp.extract_qr_data(b""), {})

    def test_extract_text_ocr_with_fake_engine_and_line_order(self):
        import receipt_parser as rp

        # RapidOCR: (list[[box, text, score]], elapse); строки сортируются сверху вниз
        result = [
            [[[10, 90], [100, 90], [100, 110], [10, 110]], "ИТОГО 25.40", 0.99],
            [[[10, 10], [200, 10], [200, 30], [10, 30]], "ООО Евроопт", 0.98],
            [[[10, 50], [150, 50], [150, 70], [10, 70]], "Молоко 1 л", 0.97],
        ]
        calls = []

        def fake_engine(image_bytes):
            calls.append(image_bytes)
            return result, [0.1]

        orig = rp._ocr_engine
        rp._ocr_engine = fake_engine
        try:
            text = rp.extract_text_ocr(b"img")
        finally:
            rp._ocr_engine = orig
        self.assertEqual(text, "ООО Евроопт\nМолоко 1 л\nИТОГО 25.40")
        self.assertEqual(calls, [b"img"])
        # dict-формат ответа RapidOCR v2
        lines = rp._ocr_result_to_lines({"boxes": [[[0, 0]]], "txts": ["Хлеб"]})
        self.assertEqual(rp._join_ocr_lines(lines), "Хлеб")

    def test_extract_text_ocr_errors(self):
        import receipt_parser as rp
        orig = rp._ocr_engine

        def bad_engine(image_bytes):
            raise RuntimeError("ocr сломался")

        rp._ocr_engine = bad_engine
        try:
            with self.assertRaises(rp.ReceiptOCRError):
                rp.extract_text_ocr(b"img")
        finally:
            rp._ocr_engine = orig
        with self.assertRaises(rp.ReceiptOCRError):
            rp.extract_text_ocr(b"")


class ReceiptAiTests(unittest.TestCase):
    """Нормализация чека и LLM-обёртка (без сети)."""

    def test_normalize_shop_networks(self):
        cases = {
            "ООО «Евроопт»": "Евроопт", "Евро Опт торг": "Евроопт", "Evroopt": "Евроопт",
            "Копеечка": "Копеечка", "Копейка": "Копеечка",
            "Хит": "Хит!", "ХИТ!": "Хит!", "Hit": "Хит!",
            "Доброном": "Доброном", "Dobronom": "Доброном",
            "Санта": "Санта", "Santa": "Санта",
            "Соседи": "Соседи", "Корона": "Корона",
            "Green": "Green", "Грин": "Green",
            "Мила": "Мила",
            "Белмаркет": "Белмаркет", "": None, None: None,
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(ai_parser.normalize_shop(raw), expected)

    def test_sanitize_receipt_qr_priority_and_items(self):
        raw = {
            "type": "expense", "amount": 999, "shop": "Evroopt", "category": "Продукты",
            "date": "2020-01-01", "confidence": 0.85,
            "items": [
                {"name": "Молоко 1 л", "qty": 2, "unit": "шт", "price": "2,15"},
                {"name": "Гречка 800 г", "qty": 1, "unit": "упак", "price": 3.49},
                {"name": "", "price": 1},
            ],
        }
        qr = {"amount": 7.79, "date": "2026-12-30", "time": "19:10", "unp": "191234567"}
        out = ai_parser.sanitize_receipt(raw, qr, "2026-12-30T20:00:00+03:00")
        self.assertEqual(out["type"], "expense")
        self.assertEqual(out["amount"], 7.79)
        self.assertEqual(out["amount_byn"], 7.79)
        self.assertEqual(out["date"], "2026-12-30")
        self.assertEqual(out["time"], "19:10")
        self.assertEqual(out["shop"], "Евроопт")
        self.assertEqual(out["store"], "Евроопт")
        self.assertEqual(out["unp"], "191234567")
        self.assertEqual(len(out["items"]), 2)
        self.assertEqual(out["items"][0], {"name": "Молоко 1 л", "qty": 2.0, "unit": "шт", "price": 2.15})
        self.assertEqual(out["items"][1]["price"], 3.49)
        self.assertEqual(out["confidence"], 0.85)

    def test_sanitize_receipt_amount_fallback_and_date_from_now(self):
        raw = {"shop": "Санта", "category": "Продукты",
               "items": [{"name": "Хлеб", "qty": 2, "unit": "шт", "price": 1.25},
                         {"name": "Кефир", "qty": 1, "unit": "шт", "price": 2.0}]}
        out = ai_parser.sanitize_receipt(raw, {}, "2026-12-30T12:00:00+03:00")
        self.assertEqual(out["amount"], 4.5)
        self.assertEqual(out["date"], "2026-12-30")
        self.assertIsNone(out["unp"])
        # сумма не выдумывается, если позиций нет
        out2 = ai_parser.sanitize_receipt({"shop": "Хит", "category": "Продукты"}, {}, "")
        self.assertIsNone(out2["amount"])
        self.assertEqual(out2["shop"], "Хит!")

    def test_parse_receipt_text_calls_llm_and_sanitizes(self):
        seen = {}

        async def fake_chat_json(system_prompt, user_message, max_tokens=3000):
            seen["system"] = system_prompt
            seen["user"] = user_message
            seen["max_tokens"] = max_tokens
            content = (
                '{"type":"expense","amount":10.0,"shop":"Kopechka","category":"Продукты",'
                '"date":"2026-12-29","items":[{"name":"Молоко","qty":1,"unit":"шт","price":2.3}],'
                '"confidence":0.9}'
            )
            return content, "fake-receipt-model"

        orig = ai_parser._chat_json
        ai_parser._chat_json = fake_chat_json
        try:
            qr = {"skno": True, "amount": 12.5, "date": "2026-12-30", "unp": "191234567"}
            res = asyncio.run(ai_parser.parse_receipt_text("ООО Евроопт\nМолоко 2.30\nИТОГО 12.50", qr,
                                                           "2026-12-30T20:00:00+03:00"))
        finally:
            ai_parser._chat_json = orig
        self.assertEqual(res["model"], "fake-receipt-model")
        data = res["data"]
        self.assertEqual(data["amount"], 12.5)
        self.assertEqual(data["date"], "2026-12-30")
        self.assertEqual(data["shop"], "Копеечка")
        self.assertEqual(data["items"][0]["name"], "Молоко")
        self.assertIn("JSON", seen["system"])
        self.assertIn("BYN", seen["system"])
        self.assertIn("Молоко 2.30", seen["user"])
        self.assertIn("12.5", seen["user"].replace(",", "."))
        self.assertIn("2026-12-30T20:00:00+03:00", seen["user"])
        # при отсутствии QR-суммы берётся сумма из ответа LLM
        async def fake_chat2(system_prompt, user_message, max_tokens=3000):
            return '{"type":"expense","amount":"10,0","shop":"Санта","category":"Продукты","date":"2026-12-29","items":[]}', "m"

        ai_parser._chat_json = fake_chat2
        try:
            res2 = asyncio.run(ai_parser.parse_receipt_text("Санта\nИТОГО 10.00", {}, ""))
        finally:
            ai_parser._chat_json = orig
        self.assertEqual(res2["data"]["amount"], 10.0)
        self.assertEqual(res2["data"]["shop"], "Санта")


class ReceiptApiTests(unittest.TestCase):
    """POST /parse-receipt с замоканными QR/OCR/LLM."""

    def setUp(self):
        main._hits.clear()
        os.environ["API_TOKEN"] = ""
        os.environ["TRUSTED_PROXIES"] = ""
        main._RATE_LIMIT = 50
        self.client = TestClient(main.app)
        self._orig = (main.extract_qr_data, main.extract_text_ocr, main.parse_receipt_text)

    def tearDown(self):
        main.extract_qr_data, main.extract_text_ocr, main.parse_receipt_text = self._orig

    def _mock(self, qr=None, ocr="ООО Евроопт\nМолоко 2.30\nИТОГО 2.30", result=None):
        main.extract_qr_data = lambda data: dict(qr or {})
        main.extract_text_ocr = lambda data: ocr
        seen = {}

        async def fake_parse(text, qr_meta, now):
            seen["text"] = text
            seen["qr"] = qr_meta
            seen["now"] = now
            return result or {
                "model": "fake-model",
                "data": {
                    "type": "expense", "title": "Евроопт", "amount": 2.3, "amount_byn": 2.3,
                    "shop": "Евроопт", "store": "Евроопт", "category": "Продукты",
                    "date": "2026-12-30", "items": [{"name": "Молоко", "qty": 1, "unit": "шт", "price": 2.3}],
                    "confidence": 0.9,
                },
            }

        main.parse_receipt_text = fake_parse
        return seen

    def test_parse_receipt_success(self):
        qr = {"skno": True, "amount": 2.3, "date": "2026-12-30", "unp": "191234567"}
        seen = self._mock(qr=qr)
        r = self.client.post(
            "/parse-receipt",
            files={"file": ("receipt.jpg", b"\xff\xd8\xff-jpeg", "image/jpeg")},
            data={"now": "2026-12-30T20:00:00+03:00"},
        )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["source"], "ai")
        self.assertEqual(body["model"], "fake-model")
        self.assertEqual(body["data"]["amount"], 2.3)
        self.assertEqual(body["data"]["items"][0]["name"], "Молоко")
        self.assertEqual(seen["now"], "2026-12-30T20:00:00+03:00")
        self.assertEqual(seen["qr"]["unp"], "191234567")
        self.assertIn("Молоко", seen["text"])

    def test_parse_receipt_qr_only_without_ocr(self):
        seen = self._mock(qr={"raw": "https://receipt.nalog.gov.by/x?sum=5", "amount": 5.0}, ocr="")
        r = self.client.post("/parse-receipt", files={"file": ("receipt.png", b"\x89PNG\r\n\x1a\npng", "image/png")})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(seen["qr"]["amount"], 5.0)
        self.assertTrue(seen["now"])  # now не передан — подставлено текущее время

    def test_parse_receipt_422_when_nothing_recognized(self):
        self._mock(qr={}, ocr="   ")
        r = self.client.post("/parse-receipt", files={"file": ("receipt.jpg", b"\xff\xd8\xff\xe0jpeg", "image/jpeg")})
        self.assertEqual(r.status_code, 422)
        # пустой файл и неверное расширение
        r = self.client.post("/parse-receipt", files={"file": ("receipt.jpg", b"", "image/jpeg")})
        self.assertEqual(r.status_code, 422)
        r = self.client.post("/parse-receipt", files={"file": ("receipt.txt", b"hi", "text/plain")})
        self.assertEqual(r.status_code, 422)
        # слишком большой файл
        big = b"x" * (10 * 1024 * 1024 + 1)
        r = self.client.post("/parse-receipt", files={"file": ("receipt.jpg", big, "image/jpeg")})
        self.assertEqual(r.status_code, 413)

    def test_parse_receipt_busy_when_queue_full_503(self):
        class Busy:
            def locked(self):
                return True

        self._mock()
        orig = main._HEAVY
        main._HEAVY = Busy()
        try:
            r = self.client.post("/parse-receipt", files={"file": ("receipt.jpg", b"\xff\xd8\xff\xe0jpeg", "image/jpeg")})
            self.assertEqual(r.status_code, 503)
            body = r.json()
            self.assertEqual(body["error"], "busy")
            self.assertTrue(body["fallback"])
            self.assertEqual(r.headers.get("Retry-After"), "10")
        finally:
            main._HEAVY = orig

    def test_parse_receipt_rejects_pixel_bomb_413(self):
        import struct
        import zlib

        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

        # Валидный заголовок PNG 8000×8000 (64 Мп > лимита 50 Мп), без тяжёлых пиксельных данных.
        png = (b"\x89PNG\r\n\x1a\n"
               + chunk(b"IHDR", struct.pack(">IIBBBBB", 8000, 8000, 8, 2, 0, 0, 0))
               + chunk(b"IEND", b""))
        self._mock()
        r = self.client.post("/parse-receipt", files={"file": ("bomb.png", png, "image/png")})
        self.assertEqual(r.status_code, 413)
        self.assertIn("разрешение", r.json()["detail"])

    def test_parse_receipt_rejects_wrong_signature(self):
        called = []
        self._mock()
        orig_qr = main.extract_qr_data
        main.extract_qr_data = lambda data: called.append(1) or {}
        try:
            for name, payload in (
                ("receipt.jpg", b"not-an-image"),
                ("receipt.png", b"\xff\xd8\xff-jpeg"),   # JPEG под видом PNG
                ("receipt.jpg", b"GIF89a"),              # GIF не поддерживается
            ):
                r = self.client.post("/parse-receipt", files={"file": (name, payload, "image/jpeg")})
                self.assertEqual(r.status_code, 422, name)
                self.assertIn("не соответствует формату", r.json()["detail"])
            self.assertEqual(called, [])  # QR/OCR не запускались
        finally:
            main.extract_qr_data = orig_qr

    def test_parse_receipt_auth(self):
        os.environ["API_TOKEN"] = "secret123"
        try:
            self._mock()
            files = {"file": ("receipt.jpg", b"\xff\xd8\xff\xe0jpeg", "image/jpeg")}
            self.assertEqual(self.client.post("/parse-receipt", files=files).status_code, 401)
            r = self.client.post("/parse-receipt", files=files, headers={"Authorization": "Bearer wrong"})
            self.assertEqual(r.status_code, 401)
            r = self.client.post("/parse-receipt", files=files, headers={"Authorization": "Bearer secret123"})
            self.assertEqual(r.status_code, 200)
        finally:
            os.environ["API_TOKEN"] = ""

    def test_parse_receipt_ocr_and_ai_errors(self):
        files = {"file": ("receipt.jpg", b"\xff\xd8\xff\xe0jpeg", "image/jpeg")}
        main.extract_qr_data = lambda data: {}

        def ocr_not_configured(data):
            raise main.ReceiptOCRNotConfigured("нет rapidocr")

        main.extract_text_ocr = ocr_not_configured
        r = self.client.post("/parse-receipt", files=files)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["error"], "ocr_not_configured")

        def ocr_failed(data):
            raise main.ReceiptOCRError("сбой ocr")

        main.extract_text_ocr = ocr_failed
        r = self.client.post("/parse-receipt", files=files)
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["error"], "ocr_failed")

        main.extract_text_ocr = lambda data: "ИТОГО 5.00"

        async def ai_not_configured(text, qr_meta, now):
            raise ai_parser.AIConfigError("нет AI_MODEL")

        main.parse_receipt_text = ai_not_configured
        r = self.client.post("/parse-receipt", files=files)
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["error"], "ai_not_configured")

        async def ai_down(text, qr_meta, now):
            raise ai_parser.AIUpstreamError("timeout")

        main.parse_receipt_text = ai_down
        r = self.client.post("/parse-receipt", files=files)
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.json()["error"], "ai_unavailable")

    def test_parse_receipt_rate_limit(self):
        main._RATE_LIMIT = 1
        self._mock()
        files = {"file": ("receipt.jpg", b"\xff\xd8\xff\xe0jpeg", "image/jpeg")}
        r1 = self.client.post("/parse-receipt", files=files)
        r2 = self.client.post("/parse-receipt", files=files)
        self.assertEqual([r1.status_code, r2.status_code], [200, 429])
        self.assertEqual(r2.headers.get("Retry-After"), "60")

    def test_health_and_root_list_new_endpoints(self):
        self.assertEqual(self.client.get("/").json()["endpoints"],
                         ["/health", "/parse", "/transcribe", "/parse-receipt"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
