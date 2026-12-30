#!/usr/bin/env python3
"""Паритет локального парсера бота с фикстурами tests/parity/cases.json.
Запуск из корня: python tests/test_parity.py (сеть и токен бота не нужны).
known.bot = задокументированное расхождение → KNOWN; исчезло — FAIL с просьбой убрать флаг.
"""
from __future__ import annotations
import json, sys, unittest
from datetime import datetime
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "bot"))
import local_parser  # noqa: E402
from shared.products import load_base_products  # noqa: E402
CASES = json.loads((ROOT / "tests" / "parity" / "cases.json").read_text(encoding="utf-8"))
BASE = load_base_products()


def norm_store(v, type_):
    s = "" if v is None else str(v)
    return "Другой" if (s == "" and type_ == "expense") else s


def actual_of(text, now):
    r = local_parser.parse_local(text, now=now, user_products=[], base_products=BASE)
    if not r:
        return {"type": None}
    rem = r.get("reminder_time")
    return {
        "type": r.get("type"), "amount_byn": r.get("amount_byn"),
        "store": norm_store(r.get("store"), r.get("type")), "category": r.get("category"),
        "date": r.get("date"), "meal_type": r.get("meal_type"),
        "reminder_local": str(rem)[:16] if rem else None,
        "items": [{"name": i.get("name") or i.get("title"), "qty": i.get("qty"),
                   "unit": i.get("unit"), "grams": i.get("grams")} for i in (r.get("items") or [])],
    }


def mismatches(expect, actual):
    out = []
    for k, ev in expect.items():
        if k == "items":
            av = actual.get("items") or []
            if len(ev) != len(av):
                out.append(f"items: ожидалось {len(ev)}, получено {len(av)}")
                continue
            for idx, ei in enumerate(ev):
                for f, want in ei.items():
                    got = av[idx].get(f)
                    if f == "name":
                        same = str(got or "").lower() == str(want).lower()
                    elif f in ("qty", "grams"):
                        same = got is not None and abs(float(got) - float(want)) < 1e-9
                    else:
                        same = got == want
                    if not same:
                        out.append(f"items[{idx}].{f}: ожидалось {want!r}, получено {got!r}")
        else:
            av = actual.get(k)
            same = abs(float(av) - float(ev)) < 1e-9 if (k == "amount_byn" and ev is not None and av is not None) else av == ev
            if not same:
                out.append(f"{k}: ожидалось {ev!r}, получено {av!r}")
    return out


class ParityBot(unittest.TestCase):
    def test_cases(self):
        ok = known = 0
        for c in CASES:
            with self.subTest(case=c["id"]):
                diffs = mismatches(c["expect"], actual_of(c["text"], datetime.fromisoformat(c["now"])))
                flag = (c.get("known") or {}).get("bot")
                if diffs and flag:
                    known += 1
                    print(f"  KNOWN {c['id']} — {flag}")
                elif not diffs and flag:
                    self.fail(f"{c['id']}: расхождение исправлено, уберите known.bot из кейса")
                elif diffs:
                    self.fail(f"{c['id']} «{c['text']}»:\n  " + "\n  ".join(diffs))
                else:
                    ok += 1
        print(f"\nbot-паритет: ok={ok}, известных расхождений={known}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
