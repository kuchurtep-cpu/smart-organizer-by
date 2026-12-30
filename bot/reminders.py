"""Планировщик напоминаний (APScheduler, часовой пояс пользователя).

- Активные напоминания ставятся в AsyncIOScheduler как разовые job ('date').
- При старте бота догоняются пропущенные напоминания не старше CATCHUP_HOURS
  (по умолчанию 24 ч); более старые просто помечаются отправленными, без «взрыва».
- Счётчики и job'ы живут в памяти процесса: при рестарте восстанавливаются из SQLite.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Awaitable, Callable

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger

log = logging.getLogger("smartlife.reminders")

# callback(user_id, task_id, title) -> Awaitable[None]
ReminderCallback = Callable[[int, int, str], Awaitable[None]]


class ReminderScheduler:
    def __init__(self, tz_name: str):
        self._scheduler = AsyncIOScheduler(timezone=tz_name)
        self._callback: ReminderCallback | None = None
        self._started = False

    def start(self, callback: ReminderCallback) -> None:
        self._callback = callback
        if not self._started:
            self._scheduler.start()
            self._started = True

    def shutdown(self) -> None:
        if self._started:
            self._scheduler.shutdown(wait=False)
            self._started = False

    def schedule(self, user_id: int, task_id: int, title: str, run_at: datetime) -> bool:
        """Ставит разовое напоминание. False, если время уже в прошлом."""
        if self._callback is None:
            raise RuntimeError("Планировщик не запущен")
        if run_at <= datetime.now(run_at.tzinfo):
            return False
        self._scheduler.add_job(
            self._fire, DateTrigger(run_date=run_at),
            args=[user_id, task_id, title], id=f"task-{task_id}",
            replace_existing=True, misfire_grace_time=300,
        )
        return True

    def has_job(self, task_id: int) -> bool:
        return self._started and self._scheduler.get_job(f"task-{task_id}") is not None

    def cancel(self, task_id: int) -> bool:
        """Снимает запланированное напоминание (например, дело закрыли раньше срока)."""
        if not self._started:
            return False
        try:
            self._scheduler.remove_job(f"task-{task_id}")
        except JobLookupError:
            return False
        return True

    async def _fire(self, user_id: int, task_id: int, title: str) -> None:
        try:
            await self._callback(user_id, task_id, title)
        except Exception:
            log.exception("Не удалось отправить напоминание task_id=%s", task_id)

    def catchup(self, due_rows, now: datetime, catchup_hours: float) -> tuple[list, list]:
        """Делит строки напоминаний из SQLite на (слать_сейчас, просто_пометить).

        due_rows — строки с полями id, user_id, title, remind_at.
        """
        send, mark = [], []
        cutoff = now - timedelta(hours=catchup_hours)
        for row in due_rows:
            try:
                remind_at = datetime.fromisoformat(row["remind_at"])
            except (TypeError, ValueError):
                remind_at = None
            if remind_at is not None:
                # В SQLite время хранится локальным ISO без пояса, а now может быть
                # с поясом (Europe/Minsk). Приводим к одному виду, иначе TypeError.
                if remind_at.tzinfo is None and cutoff.tzinfo is not None:
                    remind_at = remind_at.replace(tzinfo=cutoff.tzinfo)
                elif remind_at.tzinfo is not None and cutoff.tzinfo is None:
                    remind_at = remind_at.astimezone().replace(tzinfo=None)
            if remind_at is None:
                mark.append(row)
            elif remind_at >= cutoff:
                send.append(row)
            else:
                mark.append(row)
        return send, mark