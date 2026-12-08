import asyncio
import logging
import signal

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import select

from app.ai.client import AIClient
from app.ai.storage import AIStore
from app.config import get_settings
from app.database.models import CollectionLog, LogStatus, NewsSource, SystemSetting
from app.database.session import SessionFactory, engine
from app.services.collector_service import CollectorService
from app.services.news_processor import NewsProcessor

logger = logging.getLogger(__name__)


class CollectorWorker:
    def __init__(self):
        self.settings = get_settings()
        self.service = CollectorService(SessionFactory, self.settings)
        self.processor = NewsProcessor(SessionFactory, AIClient(AIStore(SessionFactory)))
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        self.stop_event = asyncio.Event()

    async def sync_jobs(self) -> None:
        async with SessionFactory() as session:
            sources = (await session.scalars(select(NewsSource).where(NewsSource.is_active))).all()
            interval = await session.scalar(
                select(SystemSetting.value).where(
                    SystemSetting.key == "processing_interval_minutes"
                )
            )
        interval = interval if type(interval) is int and interval > 0 else 2
        job = self.scheduler.get_job("news-processing")
        if not job or job.trigger.interval.total_seconds() != interval * 60:
            self.scheduler.add_job(
                self.processor.run_batch,
                "interval",
                minutes=interval,
                id="news-processing",
                replace_existing=True,
                max_instances=1,
                coalesce=True,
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
                    id=job_id,
                    replace_existing=True,
                    max_instances=1,
                    coalesce=True,
                    misfire_grace_time=60,
                )

    async def process_manual_jobs(self) -> None:
        async with SessionFactory() as session:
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
                await self.process_manual_jobs()
            except Exception:
                logger.exception("Worker synchronization failed")
            try:
                await asyncio.wait_for(
                    self.stop_event.wait(),
                    timeout=min(
                        self.settings.scheduler_sync_seconds, self.settings.manual_poll_seconds
                    ),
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
        await self.periodic_sync()
        self.scheduler.shutdown(wait=False)
        await engine.dispose()


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    asyncio.run(CollectorWorker().run())


if __name__ == "__main__":
    main()
