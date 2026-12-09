import asyncio
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy.engine import make_url

from app.config import Settings
from app.runtime_health import heartbeat
from app.scheduler.worker import CollectorWorker


def test_database_password_is_url_encoded():
    settings = Settings(database_url="", postgres_password="p@ss:/word", database_host="postgres")  # noqa: S106
    url = make_url(settings.database_url)
    assert url.password == "p@ss:/word" and url.host == "postgres"  # noqa: S105


def test_alembic_handles_percent_encoded_password():
    url = Settings(database_url="", postgres_password="p%@ss:/word").database_url  # noqa: S106
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        check=True,
    )
    assert b"CREATE TABLE alembic_version" in result.stdout
    assert url.encode() not in result.stdout + result.stderr


def test_insecure_production_cookie_rejected():
    with pytest.raises(ValueError):
        Settings(environment="production", api_key="test-key", admin_cookie_secure=False)


async def test_heartbeat_removed_on_shutdown(tmp_path):
    marker = tmp_path / "health"
    with (
        patch("app.runtime_health.HEARTBEAT", marker),
        patch("app.runtime_health.probe", AsyncMock()),
    ):
        async with heartbeat():
            for _ in range(100):
                if marker.exists():
                    break
                await asyncio.sleep(0.01)
            assert marker.exists()
        assert not marker.exists()


async def test_worker_tracks_running_job():
    worker = CollectorWorker()
    entered, finish = asyncio.Event(), asyncio.Event()

    async def job():
        entered.set()
        await finish.wait()

    task = asyncio.create_task(worker.tracked(job))
    await entered.wait()
    assert task in worker.active_tasks
    finish.set()
    await task
    assert not worker.active_tasks


def test_build_context_excludes_secrets():
    rules = Path(".dockerignore").read_text().splitlines()
    assert rules[0] == "**"
    assert not any(rule.startswith("!.env") for rule in rules)
