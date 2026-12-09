import asyncio
from datetime import UTC, datetime, time, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError, TelegramRetryAfter
from aiogram.methods import SendMessage
from sqlalchemy import delete, select, update
from test_admin_panel import client_for, login
from test_personalization import publication, setup, subscribe

from app.config import Settings
from app.database.models import (
    DeliveryHistory,
    DeliveryJob,
    NewsArticle,
    NewsGroup,
    SystemSetting,
    UserSchedule,
    UserSettings,
)
from app.database.session import get_session
from app.main import app
from app.scheduler import worker as worker_module
from app.scheduler.calendar import due_slots
from app.scheduler.maintenance import Maintenance
from app.scheduler.worker import TelegramMessenger
from app.services.automatic_delivery import PAUSE_KEY, AutomaticDelivery
from app.services.user_preferences import UserPreferences

pytestmark = pytest.mark.integration


async def prepare(sessions):
    async with sessions.begin() as s:
        source, cats = await setup(s)
        group = NewsGroup(event_key="delivery-test", title="Парк")
        s.add(group)
        await s.flush()
        await publication(s, source, cats["society"], group_id=group.id)
        await publication(s, source, cats["society"], minutes=1, group_id=group.id)
        await publication(s, source, cats["society"], minutes=2)
    await subscribe(sessions, cats["society"])
    now = datetime.now(UTC)
    slot = (now - timedelta(minutes=5)).replace(second=0, microsecond=0)
    local = slot.astimezone(ZoneInfo("Asia/Yekaterinburg"))
    local_now = now.astimezone(ZoneInfo("Asia/Yekaterinburg"))
    await UserPreferences(sessions).save(
        42,
        zone="Asia/Yekaterinburg",
        days=(1 << local.weekday()) | (1 << local_now.weekday()),
        times=[
            local.strftime("%H:%M"),
            local_now.strftime("%H:%M"),
        ],
    )
    async with sessions.begin() as s:
        await s.execute(
            update(UserSchedule).values(
                created_at=now - timedelta(hours=26), updated_at=now - timedelta(hours=26)
            )
        )
    return now, slot


async def test_concurrent_schedule_and_claim_then_restart(pg_sessions):
    now, first_slot = await prepare(pg_sessions)
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 123
    messenger = TelegramMessenger(bot)
    worker = AutomaticDelivery(pg_sessions, messenger)
    await asyncio.gather(
        worker.enqueue(now), AutomaticDelivery(pg_sessions, messenger).enqueue(now)
    )
    async with pg_sessions() as s:
        slots = list(
            await s.scalars(select(DeliveryJob.scheduled_at).order_by(DeliveryJob.scheduled_at))
        )
        assert slots == [first_slot, now.replace(second=0, microsecond=0)]
    first, second = await asyncio.gather(worker.claim(), worker.claim())
    assert first[0] != second[0]
    async with pg_sessions.begin() as s:
        await s.execute(update(DeliveryJob).values(lease_until=now - timedelta(seconds=1)))
    restarted = AutomaticDelivery(pg_sessions, messenger)
    await restarted.drain()
    assert bot.send_message.await_count == 2
    assert (
        bot.send_message.call_args.kwargs["reply_markup"]
        .inline_keyboard[0][0]
        .url.startswith("https://")
    )
    async with pg_sessions() as s:
        jobs = list(await s.scalars(select(DeliveryJob).order_by(DeliveryJob.scheduled_at)))
        assert [(job.status, job.attempts) for job in jobs] == [("sent", 2), ("cancelled", 2)]
        assert jobs[1].error_code == "no_new_publications"


async def test_retry_after_preserves_delivered_messages(pg_sessions):
    now, _ = await prepare(pg_sessions)
    bot = AsyncMock()
    method = SendMessage(chat_id=42, text="test")
    sent = bot.send_message.return_value
    sent.message_id = 42
    bot.send_message.side_effect = [sent, TelegramRetryAfter(method, "mock", 90), sent]
    worker = AutomaticDelivery(pg_sessions, TelegramMessenger(bot))
    await worker.enqueue(now)
    await worker.drain()
    async with pg_sessions() as s:
        receipts = list(await s.scalars(select(DeliveryHistory)))
        assert sorted((r.status, r.attempts) for r in receipts) == [("queued", 1), ("sent", 1)]
        job = await s.scalar(
            select(DeliveryJob).where(DeliveryJob.error_code == "TelegramRetryAfter")
        )
        assert job.next_attempt_at > now + timedelta(seconds=89)
    await worker.drain()
    assert bot.send_message.await_count == 2
    async with pg_sessions.begin() as s:
        await s.execute(delete(SystemSetting).where(SystemSetting.key == PAUSE_KEY))
        await s.execute(
            update(DeliveryJob).where(DeliveryJob.id == job.id).values(next_attempt_at=now)
        )
    await AutomaticDelivery(pg_sessions, TelegramMessenger(bot)).drain()
    assert bot.send_message.await_count == 3
    async with pg_sessions() as s:
        assert sorted((r.status, r.attempts) for r in await s.scalars(select(DeliveryHistory))) == [
            ("sent", 1),
            ("sent", 2),
        ]


async def test_block_and_schedule_change(pg_sessions):
    now, _ = await prepare(pg_sessions)
    messenger = AsyncMock()
    worker = AutomaticDelivery(pg_sessions, messenger)
    await worker.enqueue(now)
    await UserPreferences(pg_sessions).save(42, zone="Europe/Moscow", times=["23:59"])
    await worker.drain()
    messenger.send.assert_not_called()
    async with pg_sessions() as s:
        assert set(await s.scalars(select(DeliveryJob.status))) == {"cancelled"}
    async with pg_sessions.begin() as s:
        await s.execute(
            update(UserSchedule).values(
                local_time=(now - timedelta(minutes=2))
                .astimezone(ZoneInfo("Europe/Moscow"))
                .time(),
                created_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=2),
            )
        )
    await worker.enqueue(now)
    messenger.send.side_effect = TelegramForbiddenError(
        SendMessage(chat_id=42, text="test"), "mock"
    )
    await worker.drain()
    async with pg_sessions() as s:
        assert await s.scalar(select(UserSettings.delivery_enabled)) is False
        assert (
            await s.scalar(select(DeliveryJob.error_code).where(DeliveryJob.status == "failed"))
            == "telegram_blocked"
        )


async def test_telegram_network_failure_recovered_after_restart(pg_sessions):
    now, first_slot = await prepare(pg_sessions)
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 321
    bot.send_message.side_effect = TelegramNetworkError(
        SendMessage(chat_id=42, text="test"), "offline"
    )
    worker = AutomaticDelivery(pg_sessions, TelegramMessenger(bot))
    await worker.enqueue(first_slot)
    await worker.drain()
    async with pg_sessions.begin() as s:
        job = await s.scalar(select(DeliveryJob))
        assert (job.status, job.attempts, job.error_code) == ("queued", 1, "TelegramNetworkError")
        assert job.next_attempt_at > now
        rows = list(await s.scalars(select(DeliveryHistory)))
        assert sorted((row.status, row.attempts) for row in rows) == [("queued", 0), ("queued", 1)]
        job.next_attempt_at = now

    bot.send_message.side_effect = None
    restarted = AutomaticDelivery(pg_sessions, TelegramMessenger(bot))
    await restarted.drain()
    assert bot.send_message.await_count == 3
    async with pg_sessions() as s:
        job = await s.scalar(select(DeliveryJob))
        assert (job.status, job.attempts) == ("sent", 2)
        rows = list(await s.scalars(select(DeliveryHistory)))
        assert sorted((row.status, row.attempts, row.telegram_message_id) for row in rows) == [
            ("sent", 1, 321), ("sent", 2, 321),
        ]


async def test_admin_can_disable_queued_schedule(pg_sessions):
    now, first_slot = await prepare(pg_sessions)
    messenger = AsyncMock()
    worker = AutomaticDelivery(pg_sessions, messenger)
    await worker.enqueue(first_slot)
    async with pg_sessions() as s:
        job = await s.scalar(select(DeliveryJob))
    client = await client_for(pg_sessions)
    try:
        async with client:
            page = f"/admin/users/{job.user_id}"
            action = f"{page}/schedules/{job.schedule_id}/toggle"
            assert (await client.post(action)).status_code == 303
            token = await login(client)
            assert action in (await client.get(page)).text
            assert (await client.post(action)).status_code == 403
            assert (await client.post(action, data={"csrf": token})).status_code == 303
            await worker.drain()
            messenger.send.assert_not_awaited()
            async with pg_sessions() as s:
                schedule = await s.get(UserSchedule, job.schedule_id)
                cancelled = await s.get(DeliveryJob, job.id)
                assert schedule.is_active is False
                assert cancelled.status == "cancelled" and cancelled.error_code == "schedule_changed"
            assert (await client.post(action, data={"csrf": token})).status_code == 303
            await worker.enqueue(first_slot)
            async with pg_sessions() as s:
                assert (await s.get(UserSchedule, job.schedule_id)).is_active is True
                assert list(await s.scalars(select(DeliveryJob.status))) == ["cancelled"]
    finally:
        app.dependency_overrides.pop(get_session, None)


async def test_dst_and_worker_lock(pg_sessions):
    zone = ZoneInfo("Europe/Berlin")
    for month, day, expected in [(3, 29, 1), (10, 25, 0)]:
        start = datetime(2026, month, day, tzinfo=UTC)
        assert list(due_slots(start, start + timedelta(hours=4), time(2, 30), 64, zone)) == [
            start.replace(hour=expected, minute=0 if month == 3 else 30)
        ]
    entered, release = asyncio.Event(), asyncio.Event()

    async def action():
        entered.set()
        await release.wait()

    first = asyncio.create_task(Maintenance(pg_sessions).run(3, "test", action))
    await entered.wait()
    duplicate = AsyncMock()
    await Maintenance(pg_sessions).run(3, "test", duplicate)
    duplicate.assert_not_awaited()
    release.set()
    await first


async def test_exhausted_lease_and_retention(pg_sessions):
    now, _ = await prepare(pg_sessions)
    worker = AutomaticDelivery(pg_sessions, AsyncMock())
    await worker.enqueue(now)
    claim = await worker.claim()
    async with pg_sessions.begin() as s:
        await s.execute(
            update(DeliveryJob)
            .where(DeliveryJob.id == claim[0])
            .values(attempts=5, lease_until=now - timedelta(seconds=1))
        )
        group = await s.scalar(select(NewsGroup))
        await s.execute(
            update(NewsArticle)
            .where(NewsArticle.group_id == group.id)
            .values(collected_at=now - timedelta(days=31))
        )
    assert (await worker.claim())[0] != claim[0]
    await worker.deliver(*claim)
    worker.messenger.send.assert_not_awaited()
    await Maintenance(pg_sessions).cleanup()
    async with pg_sessions() as s:
        assert (await s.get(DeliveryJob, claim[0])).status == "failed"
        assert len(list(await s.scalars(select(NewsArticle)))) == 1
        assert await s.scalar(select(NewsGroup.id)) is None


async def test_worker_reloads_intervals(pg_sessions, monkeypatch):
    monkeypatch.setattr(worker_module, "SessionFactory", pg_sessions)
    monkeypatch.setattr(worker_module, "get_settings", lambda: Settings(telegram_bot_token=None))
    async with pg_sessions.begin() as s:
        source, _ = await setup(s)
        source.check_interval_minutes = 13
    worker = worker_module.CollectorWorker()
    worker.scheduler.start(paused=True)
    try:
        await worker.sync_jobs()
        source_job = worker.scheduler.get_job(f"source-{source.id}")
        assert source_job.trigger.interval == timedelta(minutes=13)
        assert worker.scheduler.get_job("news-processing").trigger.interval == timedelta(minutes=2)
        async with pg_sessions.begin() as s:
            await s.execute(
                update(SystemSetting)
                .where(SystemSetting.key == "processing_interval_minutes")
                .values(value=7)
            )
        await worker.sync_jobs()
        assert worker.scheduler.get_job("news-processing").trigger.interval == timedelta(minutes=7)
    finally:
        worker.scheduler.shutdown()
