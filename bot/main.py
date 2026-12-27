"""Telegram-бот SmartLife BY — личный органайзер в мессенджере.

Запуск:  python main.py   (нужен BOT_TOKEN в bot/.env, см. .env.example)
Команды: /start /help /today /list /bought /spent /ate /report
Свободный текст -> ИИ/локальный разбор -> черновик с кнопками «Записать»/«Отмена».

Данные — в SQLite (bot/smartlife_bot.db). Бот персональный: доступ только у
ID из ALLOWED_USER_IDS; если список пуст, первым регистрируется через /start.
"""
from __future__ import annotations

import asyncio
import html
import logging
import math
import secrets
from datetime import datetime

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, Message

from ai_bridge import parse_phrase
from config import Config, get_config
from reminders import ReminderScheduler
from storage import Storage, fmt_byn, now_local_iso

log = logging.getLogger("smartlife.bot")
router = Router()

# Черновики в памяти процесса: token -> (user_id, draft). Живут до подтверждения/отмены.
_pending: dict[str, tuple[int, dict]] = {}
_MAX_PENDING = 200

TYPE_LABELS = {"task": "📌 Дело", "shopping": "🛒 Покупка", "food": "🍽 Питание", "expense": "💸 Расход"}


# --- доступ ---

async def _check_access(message: Message, storage: Storage, cfg: Config) -> bool:
    user_id = message.from_user.id if message.from_user else 0
    if await storage.is_allowed(user_id, cfg.allowed_user_ids):
        return True
    await message.answer("⛔️ Этот бот персональный. Попросите владельца добавить ваш ID в ALLOWED_USER_IDS (bot/.env).")
    return False


# --- /start, /help ---

@router.message(CommandStart())
async def cmd_start(message: Message, storage: Storage, cfg: Config) -> None:
    user_id = message.from_user.id if message.from_user else 0
    username = message.from_user.username if message.from_user else None
    is_new = await storage.add_user(user_id, username, now_local_iso(cfg.tz))
    if is_new and not cfg.allowed_user_ids:
        log.info("Зарегистрирован первый пользователь user_id=%s", user_id)
    await message.answer(
        "👋 <b>Умный день · SmartLife BY</b>\n\n"
        "Просто пишите фразы обычным языком — бот разложит их по разделам:\n"
        "• «Купил молоко в Евроопте за 2.50» → расход\n"
        "• «Съел 2 яйца и 200 г гречки» → питание и КБЖУ\n"
        "• «Напомни в 18:30 купить хлеб» → дело с напоминанием\n"
        "• «Добавь в покупки молоко 2 л» → список покупок\n\n"
        "Команды: /today — сегодня, /list — покупки, /bought &lt;название&gt; — куплено,\n"
        "/spent &lt;сумма&gt; — расход, /ate &lt;еда&gt;, /report — итог месяца, /help — справка.\n\n"
        "Каждая запись появляется только после вашего подтверждения (✅/❌)."
    )


@router.message(Command("help"))
async def cmd_help(message: Message, storage: Storage, cfg: Config) -> None:
    if not await _check_access(message, storage, cfg):
        return
    await message.answer(
        "ℹ️ <b>Как пользоваться</b>\n\n"
        "Просто отправляйте текст — бот покажет черновик и спросит подтверждение.\n"
        "Если задан BACKEND_URL, разбор делает ИИ; иначе — локальный парсер (проще).\n\n"
        "<b>Команды:</b>\n"
        "/today — дела, питание и расходы за сегодня\n"
        "/list — список покупок\n"
        "/bought &lt;название&gt; — отметить купленным (запомнит цену)\n"
        "/spent &lt;сумма&gt; [категория] — быстрый расход\n"
        "/ate &lt;фраза&gt; — записать приём пищи\n"
        "/report — итог месяца: расходы по категориям, калории\n\n"
        "Ваш ID: <code>" + str(message.from_user.id if message.from_user else 0) + "</code> — его можно вписать в ALLOWED_USER_IDS."
    )


# --- свободный текст: разбор -> черновик -> подтверждение ---

@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, storage: Storage, cfg: Config) -> None:
    if not await _check_access(message, storage, cfg):
        return
    now = datetime.now(cfg.tz)
    draft = await parse_phrase(message.text, now, cfg.backend_url, cfg.backend_token, cfg.parse_timeout)
    token = secrets.token_hex(6)
    _remember_pending(token, message.from_user.id if message.from_user else 0, draft)
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Записать", callback_data=f"sl:ok:{token}"),
        InlineKeyboardButton(text="❌ Отмена", callback_data=f"sl:no:{token}"),
    ]])
    src = f"ИИ: {draft.get('model')}" if draft.get("source") == "ai" else "Локальный разбор"
    await message.answer(_draft_preview(draft, now, src), reply_markup=kb)


def _positive_amount(value) -> float | None:
    """Сумма в BYN: положительное конечное число или None (мусор из ИИ/текста не роняет бота)."""
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(amount) or amount <= 0:
        return None
    return amount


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
        amt = _positive_amount(draft.get("amount_byn"))
        lines.append(f"Сумма: {fmt_byn(round(amt * 100)) if amt is not None else '— (впишите через /spent)'} BYN")
        if draft.get("category"):
            lines.append(f"Категория: {html.escape(str(draft['category']))}")
        if draft.get("store"):
            lines.append(f"Магазин: {html.escape(str(draft['store']))}")
    elif t == "shopping":
        items = draft.get("items") or []
        if items:
            lines.append("Позиции: " + ", ".join(html.escape(f"{i.get('name', '?')} {i.get('qty', 1)}{i.get('unit', 'шт')}") for i in items[:10]))
    elif t == "food":
        if draft.get("meal_type"):
            lines.append(f"Приём пищи: {html.escape(str(draft['meal_type']))}")
        if draft.get("calories") is not None:
            lines.append(f"≈ {draft['calories']} ккал, Б {draft.get('protein') or 0} / Ж {draft.get('fat') or 0} / У {draft.get('carbs') or 0}"
                         + (" (оценка ИИ)" if draft.get("source") == "ai" else ""))
        items = draft.get("items") or []
        if items:
            lines.append("Продукты: " + ", ".join(html.escape(f"{i.get('name', '?')} {i.get('grams', '?')} г") for i in items[:10]))
    elif t == "task" and draft.get("reminder_time"):
        rt = str(draft["reminder_time"]).replace("T", " ")
        lines.append(f"Напоминание: {html.escape(rt)}")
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
    entry = _pending.pop(token, None)
    if entry is None:
        await callback.answer("Черновик устарел — отправьте фразу ещё раз")
        return
    user_id, draft = entry
    if callback.from_user and callback.from_user.id != user_id:
        await callback.answer("Это чужой черновик")
        return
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


async def _save_draft(draft: dict, user_id: int, now: datetime, storage: Storage,
                      sched: ReminderScheduler, cfg: Config) -> str:
    t = draft.get("type", "task")
    now_iso = now.replace(microsecond=0).isoformat()
    title = str(draft.get("title") or "").strip()[:160] or "(без названия)"

    if t == "expense":
        amt = _positive_amount(draft.get("amount_byn"))
        if amt is None:
            return "⚠️ Сумма не указана — расход не записан. Отправьте фразу с суммой или используйте /spent."
        kopeks = round(amt * 100)
        await storage.add_expense(user_id, kopeks, draft.get("category") or "Другое",
                                  draft.get("store"), title, now_iso)
        if draft.get("store") or title:
            await storage.remember_price(user_id, title, kopeks, draft.get("store"), now_iso)
            # купленный товар убирается из списка покупок (как в веб-приложении)
            await storage.buy_item(user_id, title)
        return f"💸 Расход записан: {fmt_byn(kopeks)} BYN · {html.escape(draft.get('category') or 'Другое')}"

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
        await storage.add_meal(user_id, draft.get("meal_type") or "Перекус", title,
                               draft.get("weight_grams"), draft.get("calories"),
                               draft.get("protein"), draft.get("fat"), draft.get("carbs"),
                               draft.get("source") == "ai", now_iso)
        kcal = draft.get("calories")
        extra = f" ≈ {kcal} ккал" if kcal else ""
        return f"🍽 Приём пищи записан{extra}" + (" (оценка ИИ)" if draft.get("source") == "ai" else "")

    # task
    remind_at = draft.get("reminder_time")
    task_id = await storage.add_task(user_id, title, remind_at, now_iso)
    scheduled = False
    if remind_at and sched is not None:
        try:
            dt = datetime.fromisoformat(str(remind_at).replace(" ", "T"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=cfg.tz)
            scheduled = sched.schedule(user_id, task_id, title, dt)
        except ValueError:
            pass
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
            lines.append(f"• {mark}{html.escape(r['title'])}" + (f" — {r['remind_at'][11:16]}" if r["remind_at"] else ""))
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
    rows = await storage.buy_item(message.from_user.id, command.args.strip())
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
    parts = command.args.strip().split()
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
    draft = await parse_phrase(command.args.strip(), now, cfg.backend_url, cfg.backend_token, cfg.parse_timeout)
    note = await _save_draft(draft, message.from_user.id, now, storage, None, cfg)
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

async def _send_reminder(user_id: int, task_id: int, title: str, bot: Bot) -> None:
    try:
        await bot.send_message(user_id, f"🔔 <b>Напоминание</b>\n{html.escape(title)}")
    except Exception:
        log.exception("Не удалось отправить напоминание user_id=%s", user_id)
    await _storage_ref.mark_reminded(task_id)


_storage_ref: Storage | None = None


async def _catchup(bot: Bot, storage: Storage, sched: ReminderScheduler, cfg: Config) -> None:
    """При старте: догоняет пропущенные напоминания (не старше CATCHUP_HOURS)."""
    if cfg.allowed_user_ids:
        user_ids = list(cfg.allowed_user_ids)
    else:
        async with storage.db.execute("SELECT DISTINCT user_id FROM users") as cur:
            user_ids = [row[0] for row in await cur.fetchall()]
    now = datetime.now(cfg.tz)
    before = now.isoformat()
    for uid in user_ids:
        rows = await storage.due_reminders(uid, before)
        send, mark = sched.catchup(rows, now, cfg.catchup_hours)
        for row in send:
            await _send_reminder(uid, row["id"], row["title"], bot)
        for row in mark:
            await storage.mark_reminded(row["id"])
        if send:
            log.info("Догнано напоминаний: %s", len(send))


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

    dp = Dispatcher()
    dp["cfg"] = cfg
    dp["storage"] = storage
    dp["sched"] = sched

    async def on_reminder(user_id: int, task_id: int, title: str) -> None:
        await _send_reminder(user_id, task_id, title, bot)

    sched.start(on_reminder)
    dp.include_router(router)
    await _catchup(bot, storage, sched, cfg)
    log.info("Бот запущен. TZ=%s, ИИ-бэкенд: %s", cfg.tz_name, cfg.backend_url or "не задан (локальный разбор)")
    try:
        await dp.start_polling(bot)
    finally:
        sched.shutdown()
        await storage.close()


if __name__ == "__main__":
    asyncio.run(main())