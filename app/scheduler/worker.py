import asyncio
import logging
import signal
from datetime import UTC, datetime, timedelta

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select, update

from app.ai.client import AIClient
from app.ai.storage import AIStore
from app.config import get_settings
from app.database.models import CollectionLog, LogStatus, NewsSource, SystemSetting, TaskLog
from app.database.session import SessionFactory, engine
from app.logging_setup import configure_logging
from app.runtime_health import heartbeat
from app.scheduler.maintenance import Maintenance
from app.services.automatic_delivery import AutomaticDelivery
from app.services.collector_service import CollectorService
from app.services.news_processor import NewsProcessor

logger = logging.getLogger(__name__)


class TelegramMessenger:
    def __init__(self, bot: Bot):
        self.bot = bot

    async def send(self, telegram_id: int, content: str, url: str) -> int:
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Р§РёС‚Р°С‚СЊ РѕСЂРёРіРёРЅР°Р»", url=url)]]
        )
        message = await self.bot.send_message(
            telegram_id, content, parse_mode="HTML", reply_markup=keyboard
        )
        return message.message_id


class CollectorWorker:
    def __init__(self):
        self.settings = get_settings()
        self.service = CollectorService(SessionFactory, self.settings)
        self.processor = NewsProcessor(SessionFactory, AIClient(AIStore(SessionFactory)))
        self.maintenance = Maintenance(SessionFactory)
        token = self.settings.telegram_bot_token
        self.bot = Bot(token.get_secret_value()) if token else None
        self.delivery = (
            AutomaticDelivery(SessionFactory, TelegramMessenger(self.bot)) if self.bot else None
        )
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        self.stop_event = asyncio.Event()
        self.active_tasks = set()

    async def tracked(self, callback, *args, **kwargs):
        task = asyncio.current_task()
        self.active_tasks.add(task)
        try:
            return await callback(*args, **kwargs)
        finally:
            self.active_tasks.discard(task)

    def schedule(self, callback, trigger, **options):
        args = options.pop("args", [])
        kwargs = options.pop("kwargs", {})
        return self.scheduler.add_job(
            self.tracked, trigger, args=[callback, *args], kwargs=kwargs, **options
        )

    async def sync_jobs(self) -> None:
        async with SessionFactory() as session:
            sources = (await session.scalars(select(NewsSource).where(NewsSource.is_active))).all()
            intervals = dict(
                (await session.execute(select(SystemSetting.key, SystemSetting.value))).all()
            )
        enabled = intervals.get("scheduler_enabled", {})
        await self.service.refresh_settings()
        tasks = [
            (1, "news-processing", "processing_interval_minutes", 2, self.processor.run_batch),
            (2, "cleanup", "cleanup_interval_minutes", 60, self.maintenance.cleanup),
        ]
        if self.delivery:
            tasks += [
                (3, "schedule-delivery", "delivery_interval_minutes", 1, self.delivery.enqueue),
                (4, "send-delivery", "delivery_poll_minutes", 1, self.delivery.drain),
            ]
        self.actions = {name: (key, action) for key, name, _, _, action in tasks}
        self.actions.update(
            {
                "manual-collection": (5, self.process_manual_jobs),
                "rss-collection": (7, self.service.collect_all),
            }
        )
        for key, name, setting, default, action in tasks:
            if enabled.get(name, True) is False:
                if self.scheduler.get_job(name):
                    self.scheduler.remove_job(name)
                continue
            interval = intervals.get(setting)
            if type(interval) is not int or not 1 <= interval <= 1440:
                interval = default
            job = self.scheduler.get_job(name)
            if not job or job.trigger.interval.total_seconds() != interval * 60:
                self.schedule(
                    self.run_enabled,
                    "interval",
                    minutes=interval,
                    id=name,
                    args=[key, name, action],
                    max_instances=1,
                    replace_existing=True,
                    coalesce=True,
                    next_run_time=datetime.now(UTC),
                )
        manual_seconds = intervals.get("manual_collection_poll_seconds")
        if type(manual_seconds) is not int or not 1 <= manual_seconds <= 3600:
            manual_seconds = self.settings.manual_poll_seconds
        manual = self.scheduler.get_job("manual-collection")
        if enabled.get("manual-collection", True) is not False and (
            not manual or manual.trigger.interval.total_seconds() != manual_seconds
        ):
            self.schedule(
                self.process_manual_jobs,
                "interval",
                seconds=manual_seconds,
                id="manual-collection",
                max_instances=1,
                replace_existing=True,
                coalesce=True,
                next_run_time=datetime.now(UTC),
            )
        if enabled.get("manual-collection", True) is False and self.scheduler.get_job(
            "manual-collection"
        ):
            self.scheduler.remove_job("manual-collection")
        if enabled.get("rss-collection", True) is False:
            sources = []
        desired = {f"source-{source.id}" for source in sources}
        for job in self.scheduler.get_jobs():
            if job.id.startswith("source-") and job.id not in desired:
                self.scheduler.remove_job(job.id)
        for source in sources:
            job_id = f"source-{source.id}"
            existing = self.scheduler.get_job(job_id)
            seconds = source.check_interval_minutes * 60
            current_seconds = existing.trigger.interval.total_seconds() if existing else None
            if current_seconds != seconds:
                self.schedule(
                    self.service.collect_source,
                    "interval",
                    minutes=source.check_interval_minutes,
                    args=[source.id],
                    kwargs={"scheduled": True},
                    next_run_time=max(
                        datetime.now(UTC), source.last_checked_at + timedelta(seconds=seconds)
                    )
                    if source.last_checked_at
                    else datetime.now(UTC),
                    id=job_id,
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                    misfire_grace_time=60,
                )

    async def run_enabled(self, key, name, action):
        async with SessionFactory() as session:
            enabled = (
                await session.scalar(
                    select(SystemSetting.value).where(SystemSetting.key == "scheduler_enabled")
                )
                or {}
            )
        if enabled.get(name, True) is not False:
            await self.maintenance.run(key, name, action)

    async def process_commands(self):
        async with SessionFactory.begin() as session:
            commands = list(
                await session.scalars(
                    select(TaskLog)
                    .where(
                        TaskLog.task_type.startswith("manual:"),
                        TaskLog.status.in_(["queued", "running"]),
                    )
                    .order_by(TaskLog.created_at)
                    .limit(10)
                    .with_for_update(skip_locked=True)
                )
            )
            claimed = []
            for command in commands:
                if command.attempts >= 5:
                    command.status, command.error_code = "failed", "attempts_exhausted"
                    command.finished_at = datetime.now(UTC)
                    continue
                command.status, command.attempts = "running", command.attempts + 1
                claimed.append((command.id, command.task_type.removeprefix("manual:")))
        for identity, name in claimed:
            result = False
            if name in self.actions:
                key, action = self.actions[name]
                result = await self.maintenance.run(key, name, action)
            async with SessionFactory.begin() as session:
                command = await session.get(TaskLog, identity)
                command.status = "queued" if result is None else "success" if result else "failed"
                if result is None:
                    command.attempts -= 1
                else:
                    command.finished_at = datetime.now(UTC)
                    command.error_code = None if result else "task_failed"

    async def process_manual_jobs(self) -> None:
        async with SessionFactory() as session:
            await session.execute(
                update(CollectionLog)
                .where(
                    CollectionLog.status == LogStatus.running,
                    CollectionLog.started_at < datetime.now(UTC) - timedelta(hours=1),
                )
                .values(
                    status=LogStatus.failed,
                    finished_at=datetime.now(UTC),
                    error_message="interrupted",
                )
            )
            # SKIP LOCKED lets multiple workers claim different jobs safely.
            query = (
                select(CollectionLog)
                .where(CollectionLog.status == LogStatus.queued)
                .order_by(CollectionLog.created_at)
                .with_for_update(skip_locked=True)
                .limit(20)
            )
            jobs = (await session.scalars(query)).all()
            claimed = [(job.id, job.source_id) for job in jobs]
            for job in jobs:
                job.status = LogStatus.running
                job.started_at = datetime.now(UTC)
            await session.commit()
        await asyncio.gather(
            *(
                self.service.collect_source(source_id, operation_id)
                for operation_id, source_id in claimed
            )
        )

    async def periodic_sync(self) -> None:
        while not self.stop_event.is_set():
            try:
                await self.sync_jobs()
                await self.maintenance.run(6, "admin-commands", self.process_commands)
            except Exception:
                logger.exception("Worker synchronization failed")
            try:
                await asyncio.wait_for(
                    self.stop_event.wait(),
                    timeout=self.settings.scheduler_sync_seconds,
                )
            except TimeoutError:
                pass

    async def run(self) -> None:
        await self.sync_jobs()
        self.scheduler.start()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self.stop_event.set)
            except NotImplementedError:
                signal.signal(sig, lambda *_: loop.call_soon_threadsafe(self.stop_event.set))
        try:
            async with heartbeat():
                await self.periodic_sync()
        finally:
            self.scheduler.pause()
            if self.active_tasks:
                _, pending = await asyncio.wait(self.active_tasks, timeout=45)
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            self.scheduler.shutdown(wait=False)
            if self.bot:
                await self.bot.session.close()
            await engine.dispose()


def main() -> None:
    configure_logging(get_settings().log_level)
    asyncio.run(CollectorWorker().run())


if __name__ == "__main__":
    main()
