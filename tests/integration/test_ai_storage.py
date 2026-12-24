import asyncio
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from app.ai.contracts import AIError, Task
from app.ai.prompts import restore_prompts
from app.ai.storage import AIStore
from app.database.models import AIConfiguration, AIProfile, AIPrompt, AIRequest, SystemSetting

pytestmark = pytest.mark.integration


async def test_prompts_encryption_and_shared_limits(pg_sessions, monkeypatch):
    monkeypatch.setenv("AI_MASTER_KEY", Fernet.generate_key().decode())
    async with pg_sessions.begin() as s:
        await restore_prompts(s)
        await restore_prompts(s)
        assert await s.scalar(select(func.count()).select_from(AIPrompt)) == 4
        await restore_prompts(s, restore=True)
        assert await s.scalar(select(func.count()).select_from(AIPrompt)) == 8
        config = AIConfiguration(
            name="test",
            model="test-model",
            base_url="https://example.invalid/v1",
            secret_ref="env:TEST_AI_KEY",  # noqa: S106
        )
        s.add(config)
        await s.flush()
        s.add(
            AIProfile(task="summary", configuration_id=config.id, options={"requests_per_day": 1})
        )
    repository = AIStore(pg_sessions)
    await repository.set_key(Task.summary, "test-secret")
    connection = await repository.load(Task.summary)
    assert connection.key == "test-secret"
    assert "test-secret" not in repr(connection)
    await repository.reserve(Task.summary, connection)
    with pytest.raises(AIError, match="usage_limit"):
        await AIStore(pg_sessions).reserve(Task.summary, connection)


async def test_shared_provider_cooldown(pg_sessions, monkeypatch):
    monkeypatch.setenv("TEST_AI_KEY", "mock")
    async with pg_sessions.begin() as s:
        await restore_prompts(s)
        config = AIConfiguration(
            name="test",
            model="model",
            base_url="https://example.invalid/v1",
            secret_ref="env:TEST_AI_KEY",  # noqa: S106
        )
        s.add(config)
        await s.flush()
        for task in (Task.classification, Task.summary):
            s.add(AIProfile(task=task, configuration_id=config.id))
    store = AIStore(pg_sessions)
    connection = await store.load(Task.classification)
    with patch("app.ai.storage.REQUEST_SPACING", 0):
        ids = [await store.reserve(Task.classification, connection) for _ in range(2)]
    for identity, delay in zip(ids, [180, 60], strict=True):
        await store.finish(identity, "http_429", 100, {}, connection=connection, retry_after=delay)
    with pytest.raises(AIError, match="provider_cooldown") as exc:
        await AIStore(pg_sessions).reserve(Task.summary, await store.load(Task.summary))
    assert 150 < exc.value.retry_after <= 182


async def test_model_pacing_between_processes(pg_sessions, monkeypatch):
    monkeypatch.setenv("TEST_AI_KEY", "mock")
    async with pg_sessions.begin() as s:
        await restore_prompts(s)
        config = AIConfiguration(
            name="test",
            model="model",
            base_url="https://example.invalid/v1",
            secret_ref="env:TEST_AI_KEY",  # noqa: S106
        )
        s.add(config)
        await s.flush()
        for task in Task:
            s.add(AIProfile(task=task, configuration_id=config.id))
    store = AIStore(pg_sessions)
    connection = await store.load(Task.classification)
    results = await asyncio.gather(
        *(AIStore(pg_sessions).reserve(task, connection, wait=False) for task in Task),
        return_exceptions=True,
    )
    blocked = [r for r in results if isinstance(r, AIError)]
    assert len(blocked) == len(Task) - 1
    assert all(r.code == "model_spacing" and 18 <= r.retry_after <= 20 for r in blocked)
    async with pg_sessions() as s:
        assert await s.scalar(select(func.count()).select_from(AIRequest)) == 1

    async def on_sleep(delay):
        assert 0 < delay <= 20
        async with pg_sessions.begin() as s:
            row = await s.scalar(
                select(SystemSetting)
                .where(SystemSetting.key == "pace_" + connection.cooldown_key)
                .with_for_update(nowait=True)
            )
            row.value = {**row.value, "next_at": 0}

    with patch("app.ai.storage.asyncio.sleep", side_effect=on_sleep) as sleep:
        await store.reserve(Task.summary, connection)
        sleep.assert_awaited_once()
    # Other model names on the same host have their own schedule.
    connection.model = "other"
    await store.reserve(Task.duplicates, connection, wait=False)


async def test_backoff_progression(pg_sessions, monkeypatch):
    monkeypatch.setenv("TEST_AI_KEY", "mock")
    async with pg_sessions.begin() as s:
        await restore_prompts(s)
        config = AIConfiguration(
            name="test",
            model="model",
            base_url="https://example.invalid/v1",
            secret_ref="env:TEST_AI_KEY",  # noqa: S106
        )
        s.add(config)
        await s.flush()
        for task in Task:
            s.add(AIProfile(task=task, configuration_id=config.id))
    connection = await AIStore(pg_sessions).load(Task.summary)
    for i, expected in enumerate([60, 120, 240, 240, None, 120, None, None, 60, 360]):
        async with pg_sessions.begin() as s:
            for setting in await s.scalars(
                select(SystemSetting).where(
                    SystemSetting.key.in_(
                        [connection.cooldown_key, "pace_" + connection.cooldown_key]
                    )
                )
            ):
                setting.value = (
                    0 if setting.key == connection.cooldown_key else {**setting.value, "next_at": 0}
                )
        task = list(Task)[i % len(Task)]
        store = AIStore(pg_sessions)
        identity = await store.reserve(task, connection, wait=False)
        status = "success" if expected is None else "http_429"
        delay = await store.finish(
            identity,
            status,
            100,
            {},
            connection=connection,
            retry_after=360 if expected == 360 else None,
        )
        assert delay == expected
        if expected:
            async with pg_sessions() as s:
                assert (await s.get(AIRequest, identity)).diagnostics["delay_s"] == expected
            with pytest.raises(AIError, match="provider_cooldown"):
                await AIStore(pg_sessions).reserve(Task.duplicates, connection, wait=False)
