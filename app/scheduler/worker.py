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
from app.database.models import CollectionLog, LogStatus, NewsSource, SystemSetting
from app.database.session import SessionFactory, engine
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
            inline_keyboard=[[InlineKeyboardButton(text="Читать оригинал", url=url)]]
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

    async def sync_jobs(self) -> None:
        async with SessionFactory() as session:
            sources = (await session.scalars(select(NewsSource).where(NewsSource.is_active))).all()
            intervals = dict(
                (await session.execute(select(SystemSetting.key, SystemSetting.value))).all()
            )
        tasks = [
            (1, "news-processing", "processing_interval_minutes", 2, self.processor.run_batch),
            (2, "cleanup", "cleanup_interval_minutes", 60, self.maintenance.cleanup),
        ]
        if self.delivery:
            tasks += [
                (3, "schedule-delivery", "delivery_interval_minutes", 1, self.delivery.enqueue),
                (4, "send-delivery", "delivery_poll_minutes", 1, self.delivery.drain),
            ]
        for key, name, setting, default, action in tasks:
            interval = intervals.get(setting)
            if type(interval) is not int or not 1 <= interval <= 1440:
                interval = default
            job = self.scheduler.get_job(name)
            if not job or job.trigger.interval.total_seconds() != interval * 60:
                self.scheduler.add_job(
                    self.maintenance.run,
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
        if not manual or manual.trigger.interval.total_seconds() != manual_seconds:
            self.scheduler.add_job(
                self.process_manual_jobs,
                "interval",
                seconds=manual_seconds,
                id="manual-collection",
                max_instances=1,
                replace_existing=True,
                coalesce=True,
                next_run_time=datetime.now(UTC),
            )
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
                self.scheduler.add_job(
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
            await self.periodic_sync()
        finally:
            self.scheduler.shutdown(wait=False)
            if self.bot:
                await self.bot.session.close()
            await engine.dispose()


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    asyncio.run(CollectorWorker().run())


if __name__ == "__main__":
    main()
