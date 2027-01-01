"""Telegram-бот SmartLife BY — личный органайзер в мессенджере.

Запуск:  python main.py   (нужен BOT_TOKEN в bot/.env, см. .env.example)
Команды: /start /help /app /today /tasks /done /list /bought /spent /ate /report
Свободный текст -> ИИ/локальный разбор -> черновик с кнопками «Записать»/«Отмена».

Данные — в SQLite (bot/smartlife_bot.db). Бот персональный: доступ есть у ID из
ALLOWED_USER_IDS (первый ID — владелец/админ) и у пользователей, одобренных
владельцем через /allow или кнопку «✅ Разрешить доступ». Если список пуст,
доступ получает только самый первый пользователь, написавший /start (bootstrap).
"""
from __future__ import annotations

import asyncio
import html
import io
import json
import logging
import math
import re
import secrets
import sys
from datetime import datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiohttp import web
from aiogram.types import (
    CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, KeyboardButton, Message,
    ReplyKeyboardMarkup, WebAppInfo,
)

from ai_bridge import parse_phrase, parse_receipt_photo, transcribe_voice
from config import Config, get_config
from local_parser import normalize_numbers
from reminders import ReminderScheduler
from storage import Storage, fmt_byn, now_local_iso
from sync import SyncService
from sync_api import create_app, make_pair_code

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
from shared.products import item_per100, user_products_to_catalog  # noqa: E402

log = logging.getLogger("smartlife.bot")
router = Router()

# Черновики в памяти процесса: token -> (user_id, draft). Живут до подтверждения/отмены.
_pending: dict[str, tuple[int, dict]] = {}
_MAX_PENDING = 200

TYPE_LABELS = {"task": "📌 Дело", "shopping": "🛒 Покупка", "food": "🍽 Питание", "expense": "💸 Расход"}


# --- доступ ---

def _admin_id(cfg: Config) -> int | None:
    """Владелец бота — первый ID из ALLOWED_USER_IDS (None, если список пуст)."""
    return cfg.allowed_user_ids[0] if cfg.allowed_user_ids else None


def _is_admin(user_id: int, cfg: Config) -> bool:
    admin = _admin_id(cfg)
    return admin is not None and user_id == admin


async def _check_access(message: Message, storage: Storage, cfg: Config) -> bool:
    user_id = message.from_user.id if message.from_user else 0
    if await storage.is_allowed(user_id, cfg.allowed_user_ids):
        return True
    await message.answer(
        "⛔️ Этот бот персональный.\n"
        f"Ваш ID: <code>{user_id}</code> — отправьте его владельцу, он откроет доступ."
    )
    return False


def _welcome_text() -> str:
    return (
        "👋 <b>Умный день · SmartLife BY</b>\n\n"
        "Просто пишите фразы обычным языком — бот разложит их по разделам:\n"
        "• «Купил молоко в Евроопте за 2.50» → расход\n"
        "• «Съел 2 яйца и 200 г гречки» → питание и КБЖУ\n"
        "• «Напомни в 18:30 купить хлеб» → дело с напоминанием\n"
        "• «Добавь в покупки молоко 2 л» → список покупок\n\n"
        "Команды: /today — сегодня, /tasks — все дела, /done &lt;номер&gt; — закрыть дело,\n"
        "/list — покупки, /bought &lt;название&gt; — куплено, /spent &lt;сумма&gt; — расход,\n"
        "/ate &lt;еда&gt;, /report — итог месяца, /app — веб-приложение, /help — справка.\n\n"
        "Каждая запись появляется только после вашего подтверждения (✅/❌)."
    )


# --- ссылка на веб-приложение (PWA) и установка на телефон ---

def _install_url(app_url: str) -> str:
    """Ссылка на приложение с ?install=1: внутри сразу открывается карточка установки."""
    sep = "&" if "?" in app_url else "?"
    return f"{app_url}{sep}install=1"


def _app_keyboard(cfg: Config) -> ReplyKeyboardMarkup | None:
    """Кнопки приложения внизу чата.

    web_app-кнопка должна быть именно в reply-клавиатуре (KeyboardButton), а не в
    inline: только тогда Telegram передаёт приложению initData и разрешает
    Telegram.WebApp.sendData — кнопку «📤 В бот» в приложении.
    """
    if not cfg.app_url:
        return None
    rows: list[list[KeyboardButton]] = [[
        KeyboardButton(text="📱 Открыть приложение", url=cfg.app_url),
        KeyboardButton(text="⬇️ Установить на телефон", url=_install_url(cfg.app_url)),
    ]]
    try:
        rows.append([KeyboardButton(text="📲 Открыть в Telegram", web_app=WebAppInfo(url=cfg.app_url))])
    except Exception:
        log.debug("WebAppInfo недоступен в этой версии aiogram", exc_info=True)
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, is_persistent=False)


def _app_html(cfg: Config) -> str:
    if not cfg.app_url:
        return ""
    url = html.escape(cfg.app_url, quote=True)
    inst = html.escape(_install_url(cfg.app_url), quote=True)
    return (
        "📱 <b>Приложение «Умный день»:</b> "
        f'<a href="{url}">открыть</a> · <a href="{inst}">установить на телефон</a>\n'
        "Работает офлайн с иконки на экране; данные хранятся только в вашем браузере."
    )


# --- /start, /help ---

@router.message(CommandStart())
async def cmd_start(message: Message, storage: Storage, cfg: Config, bot: Bot) -> None:
    user_id = message.from_user.id if message.from_user else 0
    username = message.from_user.username if message.from_user else None
    # Единая проверка доступа: ID в ALLOWED_USER_IDS (.env) ИЛИ одобрен через /allow (SQLite).
    # Если ALLOWED_USER_IDS пуст — bootstrap: доступ только у самого первого пользователя.
    if cfg.allowed_user_ids:
        allowed = await storage.is_allowed(user_id, cfg.allowed_user_ids)
    else:
        allowed = await storage.is_allowed(user_id, ()) or not await storage.has_users()
    if not allowed:
        # Чужих не регистрируем и не раскрываем данные — только подсказка с их ID.
        # Владелец получает запрос доступа с кнопкой «Разрешить» (без рестарта бота).
        await message.answer(
            "⛔️ Этот бот персональный и уже настроен на другого владельца.\n"
            f"Ваш ID: <code>{user_id}</code> — отправьте его владельцу, он откроет доступ."
        )
        admin = _admin_id(cfg)
        if admin is not None and admin != user_id:
            await _notify_admin_access_request(bot, admin, user_id, username,
                                              message.from_user.first_name if message.from_user else None)
        return
    is_new = await storage.add_user(user_id, username, now_local_iso(cfg.tz))
    if is_new:
        log.info("Зарегистрирован пользователь user_id=%s", user_id)
    await message.answer(_welcome_text())
    app_html = _app_html(cfg)
    if app_html:
        await message.answer(app_html, reply_markup=_app_keyboard(cfg))


async def _notify_admin_access_request(bot: Bot, admin_id: int, user_id: int,
                                       username: str | None, first_name: str | None) -> None:
    """Уведомляет владельца о запросе доступа от незнакомца + кнопка «✅ Разрешить доступ»."""
    who = html.escape(str(username or first_name or "без имени"))
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Разрешить доступ", callback_data=f"allow_user:{user_id}"),
    ]])
    try:
        await bot.send_message(
            admin_id,
            f"🔔 Запрос доступа от <code>{user_id}</code> (@{who})",
            reply_markup=kb,
        )
    except Exception:
        log.exception("Не удалось уведомить владельца (%s) о запросе доступа user_id=%s", admin_id, user_id)


@router.message(Command("help"))
async def cmd_help(message: Message, storage: Storage, cfg: Config) -> None:
    if not await _check_access(message, storage, cfg):
        return
    await message.answer(
        "ℹ️ <b>Как пользоваться</b>\n\n"
        "Просто отправляйте текст — бот покажет черновик и спросит подтверждение.\n"
        "Если задан BACKEND_URL, разбор делает ИИ; иначе — локальный парсер (проще).\n"
        "КБЖУ считаются по справочнику: сначала «Мои продукты», потом базовый справочник, "
        "и только для незнакомых блюд — оценка ИИ.\n"
        "После оценки ИИ нажмите «💾 В мои продукты» в черновике — бот запомнит КБЖУ на 100 г "
        "и в следующий раз возьмёт их без ИИ.\n\n"
        "<b>Команды:</b>\n"
        "/today — дела, питание и расходы за сегодня\n"
        "/tasks — все активные дела с номерами\n"
        "/done &lt;номер&gt; — закрыть дело (и снять его напоминание)\n"
        "/list — список покупок\n"
        "/bought &lt;название&gt; — отметить купленным (запомнит цену)\n"
        "/spent &lt;сумма&gt; [категория] — быстрый расход\n"
        "/ate &lt;фраза&gt; — записать приём пищи\n"
        "/report — итог месяца: расходы по категориям, калории\n"
        "/app — ссылка на веб-приложение и установка на телефон\n\n"
        "Ваш ID: <code>" + str(message.from_user.id if message.from_user else 0) + "</code> — отправьте его владельцу, он откроет доступ (/allow)."
    )
    app_html = _app_html(cfg)
    if app_html:
        await message.answer(app_html, reply_markup=_app_keyboard(cfg))


@router.message(Command("app"))
async def cmd_app(message: Message, storage: Storage, cfg: Config) -> None:
    if not await _check_access(message, storage, cfg):
        return
    if not cfg.app_url:
        await message.answer("⚠️ APP_URL не задан в bot/.env — ссылка на приложение недоступна.")
        return
    await message.answer(_app_html(cfg), reply_markup=_app_keyboard(cfg))


# --- привязка устройства веб-приложения к синхронизации ---

@router.message(Command("link"))
async def cmd_link(message: Message, storage: Storage, cfg: Config) -> None:
    """Код одноразовой привязки: PWA (Настройки → Синхронизация) обменивает его на токен сессии."""
    if not await _check_access(message, storage, cfg):
        return
    code = make_pair_code()
    await storage.create_pair_code(message.from_user.id, code, now_local_iso(cfg.tz), ttl_min=10)
    sync_url = cfg.sync_public_url or f"http://127.0.0.1:{cfg.sync_port}"
    await message.answer(
        "🔗 <b>Код привязки устройства</b>\n\n"
        f"Код: <code>{code}</code> (действует 10 минут, одноразовый).\n"
        f"URL сервера: <code>{sync_url}</code>\n\n"
        "Откройте приложение «Умный день» → Настройки → «Синхронизация с Telegram» → "
        "введите URL сервера (не адрес самого приложения!) и код, затем нажмите «Подключить». "
        "После этого дела, покупки, питание, расходы и «Мои продукты» будут автоматически "
        "синхронизироваться между ботом и приложением."
    )


# --- управление доступом (только для владельца; работает без рестарта) ---

def _parse_id_args(args: str | None) -> list[int]:
    """Целые положительные ID из аргументов команды (без дублей, максимум 20)."""
    ids: list[int] = []
    for part in (args or "").replace(",", " ").split():
        try:
            uid = int(part)
        except ValueError:
            continue
        if uid > 0 and uid not in ids:
            ids.append(uid)
    return ids[:20]


@router.message(Command("allow"))
async def cmd_allow(message: Message, storage: Storage, cfg: Config, command: CommandObject) -> None:
    if not _is_admin(message.from_user.id if message.from_user else 0, cfg):
        await message.answer("⛔️ Эта команда только для владельца бота.")
        return
    ids = _parse_id_args(command.args)
    if not ids:
        await message.answer("Формат: /allow &lt;user_id&gt; [user_id ...] — открыть доступ пользователю.")
        return
    lines = []
    for uid in ids:
        await storage.approve_user(uid, None, now_local_iso(cfg.tz))
        lines.append(f"✅ Доступ для <code>{uid}</code> открыт")
    await message.answer("\n".join(lines))


@router.message(Command("deny"))
async def cmd_deny(message: Message, storage: Storage, cfg: Config, command: CommandObject) -> None:
    if not _is_admin(message.from_user.id if message.from_user else 0, cfg):
        await message.answer("⛔️ Эта команда только для владельца бота.")
        return
    ids = _parse_id_args(command.args)
    if not ids:
        await message.answer("Формат: /deny &lt;user_id&gt; [user_id ...] — закрыть доступ пользователю.")
        return
    admin = _admin_id(cfg)
    lines = []
    for uid in ids:
        if admin is not None and uid == admin:
            lines.append(f"⚠️ <code>{uid}</code> — это владелец, его доступ закрыть нельзя.")
            continue
        if await storage.revoke_user(uid):
            lines.append(f"🚫 Доступ для <code>{uid}</code> закрыт")
        else:
            lines.append(f"ℹ️ <code>{uid}</code> не был одобрен через бота (доступ закрыт, если он есть в ALLOWED_USER_IDS .env).")
    await message.answer("\n".join(lines))


@router.callback_query(F.data.startswith("allow_user:"))
async def on_allow_user(callback: CallbackQuery, storage: Storage, cfg: Config) -> None:
    """Кнопка «✅ Разрешить доступ» в уведомлении владельца: открывает доступ без рестарта."""
    try:
        target_id = int(callback.data.split(":", 1)[1])
    except ValueError:
        await callback.answer("Не понял кнопку")
        return
    if not _is_admin(callback.from_user.id if callback.from_user else 0, cfg):
        await callback.answer("⛔️ Только владелец может открывать доступ")
        return
    await storage.approve_user(target_id, None, now_local_iso(cfg.tz))
    try:
        await callback.message.edit_text(f"✅ Доступ для <code>{target_id}</code> разрешён.")
    except Exception:
        log.debug("Не удалось обновить сообщение запроса доступа", exc_info=True)
    await callback.answer("Доступ открыт")
    # Приветствие пользователю — чтобы он сразу мог нажать /app и начать пользоваться
    try:
        await callback.bot.send_message(target_id, _welcome_text())
        app_html = _app_html(cfg)
        if app_html:
            await callback.bot.send_message(target_id, app_html, reply_markup=_app_keyboard(cfg))
    except Exception:
        log.exception("Не удалось отправить приветствие одобренному пользователю %s", target_id)


# --- данные из веб-приложения (Telegram.WebApp.sendData) ---

def _webapp_day(payload: dict, now: datetime) -> str:
    """День синхронизации YYYY-MM-DD из payload веб-приложения (по умолчанию — сегодня)."""
    raw = payload.get("day") if isinstance(payload, dict) else None
    if isinstance(raw, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw.strip()):
        try:
            datetime.strptime(raw.strip(), "%Y-%m-%d")
            return raw.strip()
        except ValueError:
            pass
    return now.strftime("%Y-%m-%d")


def _webapp_meal_sig(meal: str, title: str, grams, kcal, p, f, c) -> tuple:
    """Подпись приёма пищи для защиты от дублей при повторной синхронизации."""
    def num(v, digits=1):
        try:
            return round(float(v), digits) if v is not None else 0.0
        except (TypeError, ValueError):
            return 0.0
    return (" ".join(str(meal or "").split())[:40], " ".join(str(title or "").split())[:160],
            num(grams, 0), num(kcal, 0), num(p), num(f), num(c))


def _webapp_meals(payload: dict) -> list[dict]:
    """Нормализует список приёмов пищи из веб-приложения: [{meal, title, grams, kcal, p, f, c}]."""
    if not isinstance(payload, dict):
        return []
    raw = payload.get("meals")
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for it in raw[:50]:
        if not isinstance(it, dict):
            continue
        title = " ".join(str(it.get("title") or "").split())[:160]
        if not title:
            continue
        out.append({
            "meal": " ".join(str(it.get("meal") or "Перекус").split())[:40] or "Перекус",
            "title": title,
            "grams": it.get("grams"),
            "kcal": it.get("kcal"),
            "p": it.get("p"),
            "f": it.get("f"),
            "c": it.get("c"),
        })
    return out


def _webapp_iso_local(raw, tz) -> str | None:
    """ISO-время из веба -> локальная строка без смещения (формат задач бота)."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    txt = raw.strip()
    if txt.endswith(("Z", "z")):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt.replace(" ", "T"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    else:
        dt = dt.astimezone(tz)
    return dt.replace(microsecond=0, tzinfo=None).isoformat()


def _webapp_tasks(payload: dict, now: datetime) -> list[dict] | None:
    """Нормализует активные дела из веб-приложения.

    None — ключа «tasks» нет или он битый (дела в боте не трогаем).
    [] — приложение прислало пустой список (закрываем ранее синхронизированные).
    """
    if not isinstance(payload, dict) or "tasks" not in payload:
        return None
    raw = payload.get("tasks")
    if not isinstance(raw, list):
        return None
    tz = now.tzinfo
    out: list[dict] = []
    seen: set[str] = set()
    for it in raw[:100]:
        if not isinstance(it, dict) or it.get("done") is True:
            continue
        web_id = " ".join(str(it.get("id") or "").split())[:64]
        title = " ".join(str(it.get("title") or "").split())[:160]
        if not web_id or not title or web_id in seen:
            continue
        seen.add(web_id)
        remind_raw = it.get("reminderAt") or it.get("reminder_time") or it.get("remind_at")
        out.append({
            "id": web_id,
            "title": title,
            "remind_at": _webapp_iso_local(remind_raw, tz),
            "created_at": _webapp_iso_local(it.get("createdAt"), tz),
        })
    return out


async def _sync_web_tasks(payload: dict, user_id: int, storage: Storage, cfg: Config,
                          sched: ReminderScheduler | None, now: datetime) -> str | None:
    """Синхронизирует дела и напоминания из веба: добавляет/обновляет/закрывает."""
    tasks = _webapp_tasks(payload, now)
    if tasks is None:
        return None
    now_iso = now.replace(microsecond=0).isoformat()
    added = updated = closed = scheduled = 0

    def can_sched() -> bool:
        return sched is not None and hasattr(sched, "schedule") and hasattr(sched, "cancel")

    for t in tasks:
        res = await storage.upsert_web_task(user_id, t["id"], t["title"], t["remind_at"], now_iso)
        task_id = res["id"]
        if res["created"]:
            added += 1
        elif res["changed"]:
            updated += 1
        if not can_sched():
            continue
        if res["changed"]:
            if res.get("old_remind_at"):
                sched.cancel(task_id)
            if t["remind_at"] and _schedule_row(
                sched, cfg, user_id, {"id": task_id, "title": t["title"], "remind_at": t["remind_at"]}
            ):
                scheduled += 1
        elif t["remind_at"] and not res.get("reminded") and hasattr(sched, "has_job") \
                and not sched.has_job(task_id):
            # задача не менялась, но job потерян (например, после сбоя) — ставим заново
            if _schedule_row(sched, cfg, user_id,
                             {"id": task_id, "title": t["title"], "remind_at": t["remind_at"]}):
                scheduled += 1

    # Если веб-приложение урезало список из-за лимита sendData — не закрываем ничего:
    # «дело не пришло» в этом случае не значит «дело удалено».
    if not payload.get("truncated"):
        closed_rows = await storage.complete_web_tasks_except(user_id, [t["id"] for t in tasks], now_iso)
        for row in closed_rows:
            if sched is not None and hasattr(sched, "cancel"):
                sched.cancel(row["id"])
            closed += 1

    if not (added or updated or closed):
        note = f"✅ Дела из приложения синхронизированы (без изменений), активных: {len(tasks)}."
        if scheduled:
            note += f" Напоминаний запланировано: {scheduled}."
        return note
    note = (f"📌 Дела из приложения: добавлено {added}, обновлено {updated}, закрыто {closed}"
            f" · активных {len(tasks)}.")
    if scheduled:
        note += f" Напоминаний запланировано: {scheduled}."
    return note


@router.message(F.web_app_data)
async def on_web_app_data(message: Message, storage: Storage, cfg: Config,
                          sched: ReminderScheduler | None = None) -> None:
    """Мост из PWA в бот: кнопка «📤 В бот» в приложении шлёт JSON через sendData.

    Поддерживаемые типы: «meal» (один приём пищи), «sync» (питание за сегодня и
    активные дела/напоминания) и «ping» (проверка связи).
    """
    if not await _check_access(message, storage, cfg):
        return
    user_id = message.from_user.id if message.from_user else 0
    raw = message.web_app_data.data if message.web_app_data else ""
    try:
        payload = json.loads(raw or "")
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        await message.answer("⚠️ Не понял данные из приложения — отправлено не JSON.")
        return

    kind = str(payload.get("type") or "")
    now = datetime.now(cfg.tz)
    now_iso = now.replace(microsecond=0).isoformat()

    if kind == "ping":
        meals = await storage.meals_on(user_id, now_iso)
        kcal = round(sum(r["calories"] or 0 for r in meals))
        await message.answer(
            "✅ Связь с приложением есть.\n"
            f"Сегодня в боте: приёмов пищи — {len(meals)}" + (f", ≈ {kcal} ккал" if meals else "") + "."
        )
        return

    task_note = None
    if kind == "sync":
        task_note = await _sync_web_tasks(payload, user_id, storage, cfg, sched, now)

    if kind in ("meal", "sync"):
        meals = _webapp_meals(payload)
        if not meals:
            if task_note is not None:
                await message.answer(task_note)
            else:
                await message.answer("⚠️ В данных приложения нет приёмов пищи для записи.")
            return
        # Дата из приложения (например, «вчера»): сохраняем приёмы пищи на этот день,
        # время берём текущее, чтобы не потерять порядок.
        day = _webapp_day(payload, now)
        tz_iso = now_iso[10:]  # «T12:00:00+03:00»
        eaten_at = f"{day}{tz_iso}"
        existing = await storage.meals_on(user_id, day + "T00:00:00")
        seen: dict[tuple, int] = {}
        for r in existing:
            key = _webapp_meal_sig(r["meal_type"], r["title"], r["grams"], r["calories"],
                                   r["protein"], r["fat"], r["carbs"])
            seen[key] = seen.get(key, 0) + 1
        total_kcal = 0.0
        added = 0
        skipped = 0
        for m in meals:
            try:
                kcal = float(m["kcal"]) if m["kcal"] is not None else None
            except (TypeError, ValueError):
                kcal = None
            sig = _webapp_meal_sig(m["meal"], m["title"], m["grams"], kcal, m["p"], m["f"], m["c"])
            if seen.get(sig, 0) > 0:
                # такой приём пищи уже есть в боте за этот день — не плодим дубль
                seen[sig] -= 1
                skipped += 1
                continue
            if kcal:
                total_kcal += kcal
            await storage.add_meal(user_id, m["meal"], m["title"], m["grams"], kcal,
                                   m["p"], m["f"], m["c"], False, eaten_at)
            added += 1
        if not added:
            meal_note = (
                f"✅ Все приёмы пищи из приложения ({skipped}) уже есть в боте за {day} — дубли не добавлены."
            )
        else:
            meal_note = f"🍽 Из приложения записано приёмов пищи: {added} (за {day})"
            if total_kcal:
                meal_note += f" ≈ {round(total_kcal)} ккал"
            if skipped:
                meal_note += f" · уже были в боте: {skipped}"
        await message.answer((task_note + "\n" + meal_note) if task_note is not None else meal_note)
        return

    await message.answer("⚠️ Неизвестный тип данных из приложения: " + html.escape(kind[:40] or "(пусто)"))


# --- свободный текст: разбор -> черновик -> подтверждение ---

SOURCE_TAGS = {"my": "Мой", "base": "База", "ai": "ИИ ~"}


async def _user_catalog(storage: Storage, user_id: int) -> list[dict]:
    """«Мои продукты» пользователя в формате каталога (source='my')."""
    try:
        rows = await storage.list_user_products(user_id)
    except Exception:
        log.exception("Не удалось прочитать «Мои продукты» user_id=%s", user_id)
        return []
    return user_products_to_catalog(rows)


def _ai_food_items(draft: dict) -> list[dict]:
    if not isinstance(draft, dict) or draft.get("type") != "food":
        return []
    return [it for it in (draft.get("items") or [])
            if isinstance(it, dict) and it.get("source") == "ai" and it.get("name")]


def _has_ai_items(draft: dict) -> bool:
    """Есть ли в food-черновике позиции, оценённые ИИ (а не взятые из каталога)."""
    if not isinstance(draft, dict) or draft.get("type") != "food":
        return False
    items = draft.get("items") or []
    if items:
        return bool(_ai_food_items(draft))
    return draft.get("source") == "ai"


def _draft_keyboard(draft: dict, token: str) -> InlineKeyboardMarkup:
    rows = [[
        InlineKeyboardButton(text="✅ Записать", callback_data=f"sl:ok:{token}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data=f"sl:no:{token}"),
    ]]
    if _ai_food_items(draft):
        rows.insert(0, [InlineKeyboardButton(text="💾 В мои продукты", callback_data=f"sl:save:{token}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _save_ai_products(draft: dict, user_id: int, storage: Storage, now_iso: str) -> list[str]:
    """Сохраняет позиции с оценкой ИИ в «Мои продукты» пользователя (per100 из порции)."""
    saved: list[str] = []
    for it in _ai_food_items(draft):
        name = str(it.get("name") or "").strip()[:120]
        if not name:
            continue
        per100 = item_per100(it)
        try:
            pid = await storage.save_user_product(user_id, name, per100, now_iso)
        except Exception:
            log.exception("Не удалось сохранить продукт «%s» user_id=%s", name, user_id)
            continue
        it["source"] = "my"
        if pid:
            it["productId"] = f"u{pid}"
        saved.append(name)
    if saved:
        draft["has_ai_estimate"] = _has_ai_items(draft)
    return saved


async def _present_draft(message: Message, draft: dict, now: datetime, user_id: int, src: str) -> None:
    """Кладёт черновик в _pending и отправляет превью с кнопками «Записать»/«Отмена»."""
    token = secrets.token_hex(6)
    _remember_pending(token, user_id, draft)
    await message.answer(_draft_preview(draft, now, src), reply_markup=_draft_keyboard(draft, token))


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, storage: Storage, cfg: Config) -> None:
    if not await _check_access(message, storage, cfg):
        return
    now = datetime.now(cfg.tz)
    user_id = message.from_user.id if message.from_user else 0
    my_products = await _user_catalog(storage, user_id)
    draft = await parse_phrase(message.text, now, cfg.backend_url, cfg.backend_token, cfg.parse_timeout,
                               user_products=my_products)
    src = f"ИИ: {draft.get('model')}" if draft.get("source") == "ai" else "Локальный разбор"
    await _present_draft(message, draft, now, user_id, src)


# --- голосовые сообщения и фото чеков ---

async def _typing(bot, message: Message) -> None:
    """Показывает «печатает…»; любые проблемы с Telegram/заглушками не срывают обработку."""
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    if chat_id is None:
        return
    target = bot if bot is not None else getattr(message, "bot", None)
    if target is None:
        return
    try:
        await target.send_chat_action(chat_id, "typing")
    except Exception:
        log.debug("Не удалось отправить chat action typing", exc_info=True)


async def _download_bytes(bot, message: Message, file_obj) -> bytes:
    """Скачивает файл Telegram в память (BytesIO)."""
    target = bot if bot is not None else getattr(message, "bot", None)
    if target is None:
        raise RuntimeError("Недоступен клиент Telegram для скачивания файла")
    buf = io.BytesIO()
    result = None
    try:
        result = await target.download(file_obj, destination=buf)
    except TypeError:
        try:
            result = await target.download(file_obj.file_id, destination=buf)
        except TypeError:
            result = await target.download(file_obj.file_id)
    data = buf.getvalue()
    if not data and isinstance(result, (bytes, bytearray)):
        data = bytes(result)
    return data


@router.message(F.voice)
async def on_voice(message: Message, storage: Storage, cfg: Config, bot: Bot) -> None:
    if not await _check_access(message, storage, cfg):
        return
    voice = getattr(message, "voice", None)
    if voice is None:
        return
    try:
        duration = float(getattr(voice, "duration", 0) or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration > 60:
        await message.answer(
            "⚠️ Голосовое сообщение слишком длинное (больше 60 секунд). "
            "Запишите покороче или отправьте текст."
        )
        return
    user_id = message.from_user.id if message.from_user else 0
    await _typing(bot, message)
    try:
        audio_bytes = await _download_bytes(bot, message, voice)
    except Exception:
        log.exception("Не удалось скачать голосовое сообщение user_id=%s", user_id)
        await message.answer("⚠️ Не удалось скачать голосовое сообщение. Попробуйте ещё раз.")
        return
    try:
        text = await transcribe_voice(audio_bytes, "voice.ogg", backend_url=cfg.backend_url,
                                      backend_token=cfg.backend_token, timeout=cfg.parse_timeout)
    except Exception:
        log.exception("Ошибка распознавания голосового user_id=%s", user_id)
        text = None
    text = (text or "").strip()
    if not text:
        await message.answer(
            "⚠️ Не удалось распознать голосовое. Проверьте связь с бэкендом (WHISPER_MODEL) "
            "или напишите сообщение текстом."
        )
        return
    await message.answer(f"🎤 «{html.escape(text)}»")
    now = datetime.now(cfg.tz)
    my_products = await _user_catalog(storage, user_id)
    draft = await parse_phrase(text, now, cfg.backend_url, cfg.backend_token, cfg.parse_timeout,
                               user_products=my_products)
    src = f"ИИ: {draft.get('model')}" if draft.get("source") == "ai" else "Локальный разбор"
    await _present_draft(message, draft, now, user_id, src)


@router.message(F.photo)
async def on_photo(message: Message, storage: Storage, cfg: Config, bot: Bot) -> None:
    if not await _check_access(message, storage, cfg):
        return
    photos = getattr(message, "photo", None) or []
    if not photos:
        await message.answer("⚠️ Не удалось получить фото. Отправьте чек ещё раз.")
        return
    user_id = message.from_user.id if message.from_user else 0
    now = datetime.now(cfg.tz)
    await _typing(bot, message)
    try:
        photo_bytes = await _download_bytes(bot, message, photos[-1])
    except Exception:
        log.exception("Не удалось скачать фото чека user_id=%s", user_id)
        await message.answer("⚠️ Не удалось скачать фото. Попробуйте ещё раз.")
        return
    try:
        draft = await parse_receipt_photo(
            photo_bytes, now.replace(microsecond=0).isoformat(),
            backend_url=cfg.backend_url, backend_token=cfg.backend_token, timeout=cfg.parse_timeout,
        )
    except Exception:
        log.exception("Ошибка разбора фото чека user_id=%s", user_id)
        draft = None
    if not isinstance(draft, dict) or not draft:
        await message.answer(
            "⚠️ Не удалось распознать чек. Сфотографируйте чек целиком (с QR-кодом и итогом) "
            "или запишите расход текстом, например: «Евроопт 25.40»."
        )
        return
    draft = dict(draft)
    draft["type"] = "expense"
    draft.setdefault("source", "receipt")
    if not draft.get("title"):
        draft["title"] = draft.get("shop") or "Чек"
    src = f"ИИ: {draft.get('model')}" if draft.get("model") else "Чек: QR/OCR"
    await _present_draft(message, draft, now, user_id, src)


def _positive_amount(value) -> float | None:
    """Сумма в BYN: положительное конечное число или None (мусор из ИИ/текста не роняет бота)."""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(amount) or amount <= 0:
        return None
    return amount


def _draft_amount(draft: dict) -> float | None:
    """Сумма расхода: amount_byn (канон) или amount (ответ чека/ИИ)."""
    for key in ("amount_byn", "amount"):
        amt = _positive_amount(draft.get(key))
        if amt is not None:
            return amt
    return None


def _draft_store(draft: dict) -> str | None:
    """Магазин расхода: store (канон) или shop (ответ чека)."""
    raw = draft.get("store") or draft.get("shop")
    if raw is None:
        return None
    text = " ".join(str(raw).split()).strip()
    return text[:120] or None


def _remember_pending(token: str, user_id: int, draft: dict) -> None:
    if len(_pending) >= _MAX_PENDING:
        # вытесняем самые старые — память не должна расти бесконечно
        for old in list(_pending)[:50]:
            _pending.pop(old, None)
    _pending[token] = (user_id, draft)


def _draft_preview(draft: dict, now: datetime, src: str) -> str:
    t = draft.get("type", "task")
    lines = [f"<b>{TYPE_LABELS.get(t, t)}</b> · <i>{html.escape(src)}</i>"]
    title = draft.get("title") or "(без названия)"
    lines.append(f"Название: {html.escape(str(title))}")
    if t == "expense":
        amt = _draft_amount(draft)
        lines.append(f"Сумма: {fmt_byn(round(amt * 100)) if amt is not None else '— (впишите через /spent)'} BYN")
        if draft.get("category"):
            lines.append(f"Категория: {html.escape(str(draft['category']))}")
        store = _draft_store(draft)
        if store:
            lines.append(f"Магазин: {html.escape(store)}")
        if draft.get("date"):
            lines.append(f"Дата: {html.escape(str(draft['date']))}")
        items = draft.get("items") or []
        if items:
            parts = []
            for it in items[:15]:
                if not isinstance(it, dict):
                    continue
                name = str(it.get("name") or "?").strip()
                qty = it.get("qty")
                unit = str(it.get("unit") or "шт").strip()
                price = _positive_amount(it.get("price") if it.get("price") is not None else it.get("price_byn"))
                part = name
                if qty not in (None, ""):
                    try:
                        qty_f = float(qty)
                    except (TypeError, ValueError):
                        qty_f = None
                    if qty_f is not None and qty_f != 1:
                        part += f" {qty_f:g}{unit}"
                    elif qty_f == 1 and unit and unit != "шт":
                        part += f" 1{unit}"
                if price is not None:
                    part += f" — {fmt_byn(round(price * 100))} BYN"
                parts.append(html.escape(part))
            if parts:
                lines.append("Позиции: " + "; ".join(parts))
            if len(items) > 15:
                lines.append(f"… и ещё {len(items) - 15} поз.")
    elif t == "shopping":
        items = draft.get("items") or []
        if items:
            lines.append("Позиции: " + ", ".join(html.escape(f"{i.get('name', '?')} {i.get('qty', 1)}{i.get('unit', 'шт')}") for i in items[:10]))
    elif t == "food":
        if draft.get("meal_type"):
            lines.append(f"Приём пищи: {html.escape(str(draft['meal_type']))}")
        ai_est = _has_ai_items(draft)
        if draft.get("calories") is not None:
            lines.append(f"≈ {draft['calories']} ккал, Б {draft.get('protein') or 0} / Ж {draft.get('fat') or 0} / У {draft.get('carbs') or 0}"
                         + (" (оценка ИИ)" if ai_est else ""))
        items = draft.get("items") or []
        if items:
            parts = []
            for i in items[:10]:
                tag = SOURCE_TAGS.get(str(i.get("source") or ""), "")
                parts.append(html.escape(f"{i.get('name', '?')} {i.get('grams', '?')} г") + (f" [{tag}]" if tag else ""))
            lines.append("Продукты: " + ", ".join(parts))
        if _ai_food_items(draft):
            lines.append("<i>Продукты с меткой «ИИ ~» оценены ИИ. Нажмите «💾 В мои продукты», чтобы запомнить их КБЖУ — в следующий раз бот возьмёт эти значения без ИИ.</i>")
        elif draft.get("calories") is not None:
            lines.append("<i>Значения взяты из справочника (Мой / База) — точные, без оценки ИИ.</i>")
    elif t == "task" and draft.get("reminder_time"):
        rt = str(draft["reminder_time"]).replace("T", " ")
        lines.append(f"Напоминание: {html.escape(rt)}")
    elif t == "task" and draft.get("_reminderDefault"):
        lines.append("⚠️ Время напоминания не распознано — дело запишется без напоминания. Укажите время, например: «напомни завтра в 10:00 …».")
    conf = draft.get("confidence")
    if isinstance(conf, (int, float)):
        lines.append(f"<i>Уверенность разбора: {conf:.0%}</i>")
    return "\n".join(lines)


@router.callback_query(F.data.startswith("sl:"))
async def on_confirm(callback: CallbackQuery, storage: Storage, sched: ReminderScheduler, cfg: Config) -> None:
    try:
        _, action, token = callback.data.split(":", 2)
    except ValueError:
        await callback.answer("Не понял кнопку")
        return
    entry = _pending.get(token)
    if entry is None:
        await callback.answer("Черновик устарел — отправьте фразу ещё раз")
        return
    user_id, draft = entry
    if callback.from_user and callback.from_user.id != user_id:
        await callback.answer("Это чужой черновик")
        return
    if action == "save":
        # Черновик НЕ удаляем: после сохранения в «Мои продукты» его всё ещё можно записать или отменить.
        now = datetime.now(cfg.tz)
        saved = await _save_ai_products(draft, user_id, storage, now.replace(microsecond=0).isoformat())
        if not saved:
            await callback.answer("Нет продуктов с оценкой ИИ — сохранять нечего")
            return
        src = f"ИИ: {draft.get('model')}" if draft.get("source") == "ai" else "Локальный разбор"
        text = (_draft_preview(draft, now, src)
                + "\n\n💾 Сохранено в «Мои продукты»: " + html.escape(", ".join(saved))
                + ". В следующий раз бот возьмёт эти значения без ИИ.")
        try:
            await callback.message.edit_text(text, reply_markup=_draft_keyboard(draft, token))
        except Exception:
            log.debug("Не удалось обновить сообщение после сохранения продукта", exc_info=True)
        await callback.answer("Сохранено в мои продукты")
        return
    _pending.pop(token, None)
    if action == "no":
        await callback.message.edit_text("Отменено.")
        await callback.answer()
        return
    if action != "ok":
        await callback.answer("Не понял кнопку")
        return
    now = datetime.now(cfg.tz)
    note = await _save_draft(draft, user_id, now, storage, sched, cfg)
    await callback.message.edit_text(note)
    await callback.answer("Записано")


def _schedule_row(sched: ReminderScheduler, cfg: Config, user_id: int, row) -> bool:
    """Ставит напоминание по строке задачи (id, title, remind_at). False — если время в прошлом/битое."""
    try:
        dt = datetime.fromisoformat(str(row["remind_at"]).replace(" ", "T"))
    except (TypeError, ValueError):
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=cfg.tz)
    return sched.schedule(user_id, row["id"], row["title"], dt)


async def _save_draft(draft: dict, user_id: int, now: datetime, storage: Storage,
                      sched: ReminderScheduler, cfg: Config) -> str:
    t = draft.get("type", "task")
    now_iso = now.replace(microsecond=0).isoformat()
    title = str(draft.get("title") or "").strip()[:160] or "(без названия)"

    if t == "expense":
        amt = _draft_amount(draft)
        if amt is None:
            return "⚠️ Сумма не указана — расход не записан. Отправьте фразу с суммой или используйте /spent."
        kopeks = round(amt * 100)
        store = _draft_store(draft)
        spent_at = now_iso
        draft_date = str(draft.get("date") or "").strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", draft_date):
            try:
                datetime.strptime(draft_date, "%Y-%m-%d")
                spent_at = draft_date + now_iso[10:]  # «вчера» и т.п. из фразы
            except ValueError:
                pass
        await storage.add_expense(user_id, kopeks, draft.get("category") or "Другое",
                                  store, title, spent_at)
        receipt_items = [
            it for it in (draft.get("items") or [])
            if isinstance(it, dict) and str(it.get("name") or "").strip()
        ]
        bought_names: list[str] = []
        prices_saved = 0
        if receipt_items:
            # Чек: сохраняем цену каждой позиции и вычёркиваем совпавшие покупки.
            for it in receipt_items:
                name = str(it.get("name") or "").strip()[:120]
                if not name:
                    continue
                raw_price = it.get("price") if it.get("price") is not None else it.get("price_byn")
                price = _positive_amount(raw_price)
                if price is not None:
                    p_kopeks = round(price * 100)
                    if p_kopeks > 0:
                        await storage.remember_price(user_id, name, p_kopeks, store, now_iso)
                        prices_saved += 1
                matched = await storage.buy_item(user_id, name, now_iso) or []
                for row in matched:
                    try:
                        row_name = str(row["name"])
                    except (KeyError, IndexError, TypeError):
                        row_name = ""
                    if row_name and row_name not in bought_names:
                        bought_names.append(row_name)
        elif store or title:
            await storage.remember_price(user_id, title, kopeks, store, now_iso)
            # купленный товар убирается из списка покупок (как в веб-приложении)
            await storage.buy_item(user_id, title, now_iso)
        note = f"💸 Расход записан: {fmt_byn(kopeks)} BYN · {html.escape(draft.get('category') or 'Другое')}"
        if prices_saved:
            note += f"\n🏷 Цены сохранены по позициям: {prices_saved}"
        if bought_names:
            note += "\n🛒 Вычеркнуто из покупок: " + html.escape(", ".join(bought_names))
        return note

    if t == "shopping":
        items = draft.get("items") or []
        if not items:
            await storage.add_shopping(user_id, title, 1, "шт", now_iso)
            return f"🛒 В список покупок добавлено: {html.escape(title)}"
        for it in items:
            await storage.add_shopping(user_id, str(it.get("name", "?"))[:120],
                                       float(it.get("qty") or 1), str(it.get("unit") or "шт"), now_iso)
        return f"🛒 В список добавлено позиций: {len(items)}"

    if t == "food":
        ai_est = _has_ai_items(draft)
        await storage.add_meal(user_id, draft.get("meal_type") or "Перекус", title,
                               draft.get("weight_grams"), draft.get("calories"),
                               draft.get("protein"), draft.get("fat"), draft.get("carbs"),
                               ai_est, now_iso)
        kcal = draft.get("calories")
        extra = f" ≈ {kcal} ккал" if kcal else ""
        return f"🍽 Приём пищи записан{extra}" + (" (есть оценка ИИ)" if ai_est else "")

    # task
    remind_at = draft.get("reminder_time")
    task_id = await storage.add_task(user_id, title, remind_at, now_iso)
    scheduled = False
    if remind_at and sched is not None:
        scheduled = _schedule_row(sched, cfg, user_id,
                                 {"id": task_id, "title": title, "remind_at": remind_at})
    if scheduled:
        return f"📌 Дело записано, напомню: {html.escape(str(remind_at).replace('T', ' '))}"
    return "📌 Дело записано (без напоминания)"


# --- команды просмотра ---

@router.message(Command("today"))
async def cmd_today(message: Message, storage: Storage, cfg: Config) -> None:
    if not await _check_access(message, storage, cfg):
        return
    user_id = message.from_user.id
    now_iso = now_local_iso(cfg.tz)
    day = now_iso[:10]
    tasks = [r for r in await storage.list_tasks(user_id, done=0) if (r["remind_at"] or "")[:10] >= day or not r["remind_at"]]
    meals = await storage.meals_on(user_id, now_iso)
    expenses = await storage.expenses_between(user_id, day + "T00:00:00", day + "T99:99:99")

    lines = [f"📅 <b>Сегодня ({day})</b>", ""]
    if tasks:
        lines.append("<b>Дела:</b>")
        for r in tasks[:20]:
            mark = "🔔 " if r["remind_at"] else ""
            lines.append(f"• #{r['id']} {mark}{html.escape(r['title'])}" + (f" — {r['remind_at'][11:16]}" if r["remind_at"] else ""))
        lines.append("Закрыть дело: /done &lt;номер&gt;")
    else:
        lines.append("<b>Дела:</b> нет активных")
    if meals:
        kcal = sum(r["calories"] or 0 for r in meals)
        lines.append(f"\n<b>Питание:</b> {len(meals)} записей, ≈ {round(kcal)} ккал")
        for r in meals[:10]:
            lines.append(f"• {r['eaten_at'][11:16]} {html.escape(r['meal_type'])}: {html.escape(r['title'])}")
    else:
        lines.append("\n<b>Питание:</b> записей нет")
    if expenses:
        total = sum(r["amount_kopeks"] for r in expenses)
        lines.append(f"\n<b>Расходы:</b> {fmt_byn(total)} BYN за сегодня")
        for r in expenses[:10]:
            lines.append(f"• {fmt_byn(r['amount_kopeks'])} — {html.escape(r['title'] or r['category'])}")
    else:
        lines.append("\n<b>Расходы:</b> сегодня трат не было")
    await message.answer("\n".join(lines))


@router.message(Command("tasks"))
async def cmd_tasks(message: Message, storage: Storage, cfg: Config) -> None:
    if not await _check_access(message, storage, cfg):
        return
    user_id = message.from_user.id
    rows = await storage.list_tasks(user_id, done=0)
    if not rows:
        await message.answer("📌 Активных дел нет.")
        return
    now = datetime.now(cfg.tz)
    lines = ["📌 <b>Активные дела</b>", ""]
    for r in rows:
        when = ""
        overdue = False
        if r["remind_at"]:
            try:
                dt = datetime.fromisoformat(str(r["remind_at"]).replace(" ", "T"))
            except (TypeError, ValueError):
                dt = None
            if dt is not None:
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=cfg.tz)
                overdue = dt < now
                when = f" — {dt.strftime('%d.%m %H:%M')}"
        mark = "⚠️ " if overdue else ""
        lines.append(f"• #{r['id']} {mark}{html.escape(r['title'])}{when}")
    lines.append("\nЗакрыть дело: /done &lt;номер&gt; (можно несколько: /done 3 5)")
    await message.answer("\n".join(lines))


@router.message(Command("done"))
async def cmd_done(message: Message, storage: Storage, sched: ReminderScheduler, cfg: Config,
                   command: CommandObject) -> None:
    if not await _check_access(message, storage, cfg):
        return
    ids: list[int] = []
    for part in (command.args or "").replace(",", " ").split():
        try:
            task_id = int(part.lstrip("#"))
        except ValueError:
            continue
        if task_id > 0 and task_id not in ids:
            ids.append(task_id)
    if not ids:
        await message.answer("Формат: /done &lt;номер&gt;, например /done 3. Номера дел — в /tasks или /today.")
        return
    user_id = message.from_user.id
    now_iso = now_local_iso(cfg.tz)
    lines = []
    for task_id in ids[:20]:
        row = await storage.get_task(user_id, task_id)
        if row is None:
            lines.append(f"• #{task_id} — дело не найдено")
        elif row["done"]:
            lines.append(f"• #{task_id} — уже выполнено")
        else:
            await storage.complete_task(user_id, task_id, now_iso)
            sched.cancel(task_id)
            lines.append(f"✅ #{task_id} выполнено: {html.escape(row['title'])}")
    if len(ids) > 20:
        lines.append(f"…и ещё {len(ids) - 20} номеров — обработаны только первые 20.")
    await message.answer("\n".join(lines))


@router.message(Command("list"))
async def cmd_list(message: Message, storage: Storage, cfg: Config) -> None:
    if not await _check_access(message, storage, cfg):
        return
    rows = await storage.list_shopping(message.from_user.id, bought=0)
    if not rows:
        await message.answer("🛒 Список покупок пуст.")
        return
    lines = ["🛒 <b>Список покупок</b>", ""]
    for r in rows:
        lines.append(f"• {html.escape(r['name'])} — {r['qty']:g} {html.escape(r['unit'])}")
    lines.append("\nОтметить купленным: /bought &lt;название&gt;")
    await message.answer("\n".join(lines))


@router.message(Command("bought"))
async def cmd_bought(message: Message, storage: Storage, cfg: Config, command: CommandObject) -> None:
    if not await _check_access(message, storage, cfg):
        return
    if not command.args:
        await message.answer("Формат: /bought &lt;название&gt;, например /bought молоко")
        return
    rows = await storage.buy_item(message.from_user.id, command.args.strip(), now_local_iso(cfg.tz))
    if not rows:
        await message.answer("Не нашёл такой позиции в списке (см. /list).")
        return
    for r in rows:
        price = await storage.last_price(message.from_user.id, r["name"])
        note = f" (последняя цена: {fmt_byn(price)} BYN)" if price else ""
        await message.answer(f"✅ Куплено: {html.escape(r['name'])}{note}")


@router.message(Command("spent"))
async def cmd_spent(message: Message, storage: Storage, cfg: Config, command: CommandObject) -> None:
    if not await _check_access(message, storage, cfg):
        return
    if not command.args:
        await message.answer("Формат: /spent &lt;сумма&gt; [категория], например /spent 12,50 Транспорт")
        return
    # «за» подсказывает разбору, что число с пробелом («1 200») — это сумма
    parts = normalize_numbers("за " + command.args.strip()).split()[1:]
    amount = _positive_amount(parts[0].replace(",", "."))
    if amount is None:
        await message.answer("Не понял сумму — нужно положительное число. Пример: /spent 12,50 Транспорт")
        return
    category = parts[1] if len(parts) > 1 else "Другое"
    now_iso = now_local_iso(cfg.tz)
    await storage.add_expense(message.from_user.id, round(amount * 100), category, None, None, now_iso)
    await message.answer(f"💸 Расход записан: {fmt_byn(round(amount * 100))} BYN · {html.escape(category)}")


@router.message(Command("ate"))
async def cmd_ate(message: Message, storage: Storage, cfg: Config, command: CommandObject) -> None:
    if not await _check_access(message, storage, cfg):
        return
    if not command.args:
        await message.answer("Формат: /ate съел 2 яйца и 200 г гречки")
        return
    now = datetime.now(cfg.tz)
    user_id = message.from_user.id
    my_products = await _user_catalog(storage, user_id)
    draft = await parse_phrase(command.args.strip(), now, cfg.backend_url, cfg.backend_token, cfg.parse_timeout,
                               user_products=my_products)
    note = await _save_draft(draft, user_id, now, storage, None, cfg)
    await message.answer(note)


@router.message(Command("report"))
async def cmd_report(message: Message, storage: Storage, cfg: Config) -> None:
    if not await _check_access(message, storage, cfg):
        return
    user_id = message.from_user.id
    now = datetime.now(cfg.tz)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
    if now.month == 12:
        next_month = now.replace(year=now.year + 1, month=1, day=1)
    else:
        next_month = now.replace(month=now.month + 1, day=1)
    month_end = next_month.isoformat()
    expenses = await storage.expenses_between(user_id, month_start, month_end)
    total = sum(r["amount_kopeks"] for r in expenses)
    by_cat: dict[str, int] = {}
    for r in expenses:
        by_cat[r["category"]] = by_cat.get(r["category"], 0) + r["amount_kopeks"]
    lines = [f"📊 <b>Итог месяца ({now.strftime('%m.%Y')})</b>", "",
             f"Расходы: <b>{fmt_byn(total)} BYN</b> ({len(expenses)} записей)"]
    for cat, kopeks in sorted(by_cat.items(), key=lambda kv: -kv[1]):
        lines.append(f"• {html.escape(cat)}: {fmt_byn(kopeks)}")
    meals = await storage.meals_on(user_id, now.isoformat())
    if meals:
        kcal = sum(r["calories"] or 0 for r in meals)
        lines.append(f"\nПитание за сегодня: {len(meals)} записей, ≈ {round(kcal)} ккал")
    await message.answer("\n".join(lines))


# --- отправка напоминаний и догон пропущенного ---

async def _on_task_changed(sched, storage: Storage, cfg: Config, user_id: int, task_id: int,
                           title: str, remind_at: str | None, done: bool) -> None:
    """Дело изменилось в приложении: перепланировать/снять напоминание в Telegram."""
    if sched is None:
        return
    if done or not remind_at:
        sched.cancel(task_id)
        return
    row = await storage.get_task(user_id, task_id)
    if row is None or row["done"] or row["reminded"]:
        sched.cancel(task_id)  # уже отправленное/закрытое дело повторно не планируем
        return
    try:
        dt = datetime.fromisoformat(remind_at)
    except (TypeError, ValueError):
        return
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=cfg.tz)
    sched.schedule(user_id, task_id, title, dt)


async def _send_reminder(user_id: int, task_id: int, title: str, bot: Bot, cfg: Config | None = None) -> bool:
    """Отправляет напоминание. True — если сообщение реально ушло (тогда помечаем reminded=1)."""
    try:
        await bot.send_message(user_id, f"🔔 <b>Напоминание</b>\n{html.escape(title)}")
    except Exception:
        # Не помечаем reminded: при следующем запуске /catchup попытка повторится.
        log.exception("Не удалось отправить напоминание user_id=%s", user_id)
        return False
    await _storage_ref.mark_reminded(task_id, now_local_iso(cfg.tz) if cfg is not None else None)
    return True


_storage_ref: Storage | None = None


async def _catchup(bot: Bot, storage: Storage, sched: ReminderScheduler, cfg: Config) -> None:
    """При старте: догоняет пропущенные напоминания (не старше CATCHUP_HOURS)
    и заново ставит будущие (APScheduler-задачи после рестарта в памяти пусты)."""
    if cfg.allowed_user_ids:
        # ID из .env плюс одобренные через /allow (они есть только в SQLite)
        user_ids = list(dict.fromkeys([*cfg.allowed_user_ids, *await storage.list_approved()]))
    else:
        async with storage.db.execute("SELECT DISTINCT user_id FROM users") as cur:
            user_ids = [row[0] for row in await cur.fetchall()]
    now = datetime.now(cfg.tz)
    before = now.isoformat()
    for uid in user_ids:
        rows = await storage.due_reminders(uid, before)
        send, mark = sched.catchup(rows, now, cfg.catchup_hours)
        for row in send:
            await _send_reminder(uid, row["id"], row["title"], bot, cfg)
        for row in mark:
            await storage.mark_reminded(row["id"], now_local_iso(cfg.tz))
        if send:
            log.info("Догнано напоминаний: %s", len(send))
    # Будущие напоминания после рестарта: задачи APScheduler живут в памяти, ставим их заново
    restored = 0
    for uid in user_ids:
        for row in await storage.upcoming_reminders(uid, before):
            if _schedule_row(sched, cfg, uid, row):
                restored += 1
    if restored:
        log.info("Восстановлено будущих напоминаний: %s", restored)


async def main() -> None:
    global _storage_ref
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = get_config()
    if not cfg.bot_token:
        raise SystemExit("BOT_TOKEN не задан. Скопируйте bot/.env.example в bot/.env и заполните (токен у @BotFather).")

    storage = Storage(cfg.db_path)
    await storage.open()
    _storage_ref = storage
    sched = ReminderScheduler(cfg.tz_name)
    bot = Bot(cfg.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))

    async def on_task_changed(user_id: int, task_id: int, title: str,
                              remind_at: str | None, done: bool) -> None:
        await _on_task_changed(sched, storage, cfg, user_id, task_id, title, remind_at, done)

    sync_service = SyncService(storage, cfg.tz, on_task_changed=on_task_changed)
    sync_app = create_app(storage, cfg, sync_service)
    runner = web.AppRunner(sync_app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", cfg.sync_port)
    await site.start()
    log.info("Sync API запущен на порту %s (CORS: %s)", cfg.sync_port, cfg.sync_cors)

    dp = Dispatcher()
    dp["cfg"] = cfg
    dp["storage"] = storage
    dp["sched"] = sched

    async def on_reminder(user_id: int, task_id: int, title: str) -> None:
        await _send_reminder(user_id, task_id, title, bot, cfg)

    sched.start(on_reminder)
    dp.include_router(router)
    await _catchup(bot, storage, sched, cfg)
    log.info("Бот запущен. TZ=%s, ИИ-бэкенд: %s", cfg.tz_name, cfg.backend_url or "не задан (локальный разбор)")
    try:
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        sched.shutdown()
        await storage.close()


if __name__ == "__main__":
    asyncio.run(main())