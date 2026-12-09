import asyncio
import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from test_admin_panel import client_for, login

from app.ai.client import AIClient
from app.ai.storage import AIStore
from app.config import Settings, get_settings
from app.database.initialize import initialize
from app.database.models import (
    ArticleProcessing,
    ArticleStatus,
    CollectionLog,
    LogStatus,
    NewsArticle,
    NewsSource,
)
from app.database.session import get_session
from app.main import app
from app.scheduler import worker as worker_module
from app.services.collector_service import CollectorService
from app.services.news_processor import NewsProcessor

pytestmark = pytest.mark.integration
FIRST = "В центре города открылся новый музей. Посетители увидели исторические фотографии."
SECOND = "Школьники приняли участие в олимпиаде. Победителям вручили дипломы и памятные призы."


def feed(identity: str, title: str, content: str) -> bytes:
    published = format_datetime(datetime.now(UTC) - timedelta(minutes=10))
    return f"""<rss version="2.0"><channel><title>Тестовая лента</title>
    <item><title>{title}</title><link>https://example.com/{identity}</link>
    <guid>{identity}</guid><pubDate>{published}</pubDate>
    <description>{content}</description></item></channel></rss>""".encode()


async def test_admin_rss_and_ai_changes_reach_running_worker(pg_sessions, monkeypatch):
    monkeypatch.setenv("AI_MASTER_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(worker_module, "SessionFactory", pg_sessions)
    for location in (
        "app.admin.routes.validate_public_url",
        "app.admin.extended.checked_endpoint",
        "app.api.routes.sources.validate_public_url",
        "app.utils.security.validate_public_url",
    ):
        monkeypatch.setattr(location, AsyncMock(return_value="93.184.216.34"))
    async with pg_sessions.begin() as s:
        await initialize(s)

    entered, release = asyncio.Event(), asyncio.Event()
    feed_requests, model_requests = [], []
    model_unavailable = True

    async def upstream(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            payload = json.loads(request.content)
            model = payload["model"]
            model_requests.append((request.url.host, model))
            if model == "classification":
                result = json.dumps({"categories": ["society"]})
            elif model == "summary-v1":
                result = json.dumps({"summary": FIRST})
            elif model_unavailable:
                result = "invalid JSON"
            else:
                result = json.dumps({"summary": SECOND})
            return httpx.Response(200, json={"choices": [{"message": {"content": result}}]})
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(404)
        feed_requests.append((path, request.headers.get("if-none-match")))
        if path == "/old" and request.headers.get("if-none-match"):
            entered.set()
            await release.wait()
            return httpx.Response(200, content=feed("discard", "Старая лента", SECOND))
        if path == "/old":
            return httpx.Response(
                200, content=feed("museum", "Открытие музея", FIRST), headers={"ETag": '"old"'}
            )
        assert path == "/new"
        return httpx.Response(
            200, content=feed("olympiad", "Школьная олимпиада", SECOND), headers={"ETag": '"new"'}
        )

    transport = httpx.MockTransport(upstream)
    worker = worker_module.CollectorWorker()
    worker.service = CollectorService(
        pg_sessions,
        Settings(http_timeout_seconds=10, http_retries=0),
        client_factory=lambda **kw: httpx.AsyncClient(transport=transport, **kw),
    )
    worker.processor = NewsProcessor(
        pg_sessions, AIClient(AIStore(pg_sessions), transport=transport)
    )

    client = await client_for(pg_sessions)
    api_key = "isolated-test-key"  # noqa: S105
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: Settings(api_key=api_key))
    try:
        async with client:
            csrf = await login(client)
            source_data = {
                "csrf": csrf,
                "name": "Проверка конвейера",
                "url": "https://example.com/old",
                "interval": "10",
                "active": "on",
            }
            assert (await client.post("/admin/sources/save", data=source_data)).status_code == 303
            for task, model in (("classification", "classification"), ("summary", "summary-v1")):
                response = await client.post(
                    f"/admin/ai/{task}/save",
                    data={
                        "csrf": csrf,
                        "base_url": "https://ai-one.example.com/v1",
                        "model": model,
                        "api_key": "test-provider-key",
                        "retries": "0",
                    },
                )
                assert response.status_code == 303
            async with pg_sessions() as s:
                source_id = await s.scalar(select(NewsSource.id))
            collect = f"/admin/sources/{source_id}/collect"
            assert (await client.post(collect, data={"csrf": csrf})).status_code == 303
            await worker.process_manual_jobs()
            assert await worker.processor.run_batch() == 1
            async with pg_sessions() as s:
                original = await s.scalar(select(NewsArticle))
                assert original.status == ArticleStatus.processed and original.summary == FIRST
                assert (await s.get(NewsSource, source_id)).etag == '"old"'
            detail = await client.get(f"/admin/news/{original.id}")
            assert detail.status_code == 200 and FIRST in detail.text

            assert (await client.post(collect, data={"csrf": csrf})).status_code == 303
            pending = asyncio.create_task(worker.process_manual_jobs())
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                response = await client.patch(
                    f"/api/v1/sources/{source_id}",
                    headers={"X-API-Key": api_key},
                    json={"url": "https://example.com/new"},
                )
                assert response.status_code == 200
                assert (
                    response.json()["etag"] is None and response.json()["last_checked_at"] is None
                )
                response = await client.post(
                    "/admin/ai/summary/save",
                    data={
                        "csrf": csrf,
                        "base_url": "https://ai-two.example.com/v1",
                        "model": "summary-v2",
                        "retries": "0",
                    },
                )
                assert response.status_code == 303
            finally:
                release.set()
                await pending

            async with pg_sessions() as s:
                assert list(await s.scalars(select(NewsArticle.id))) == [original.id]
                assert set(await s.scalars(select(CollectionLog.status))) == {
                    LogStatus.success,
                    LogStatus.failed,
                }
                assert (
                    await s.scalar(
                        select(CollectionLog.error_message).where(
                            CollectionLog.status == LogStatus.failed,
                        )
                    )
                    == "source_changed"
                )
            assert await worker.service.collect_source(source_id, scheduled=True)
            assert feed_requests == [("/old", None), ("/old", '"old"'), ("/new", None)]
            assert await worker.processor.run_batch() == 0
            async with pg_sessions.begin() as s:
                latest = await s.scalar(select(NewsArticle).where(NewsArticle.id != original.id))
                job = await s.scalar(
                    select(ArticleProcessing).where(
                        ArticleProcessing.article_id == latest.id,
                    )
                )
                assert latest.status == ArticleStatus.new
                assert job.state == "failed" and job.attempts == 1
                assert job.next_attempt_at > datetime.now(UTC)
                job.next_attempt_at = datetime.now(UTC)
            model_unavailable = False
            assert await worker.processor.run_batch() == 1
            assert ("ai-one.example.com", "summary-v1") in model_requests
            assert model_requests.count(("ai-two.example.com", "summary-v2")) == 2
            async with pg_sessions() as s:
                final = await s.get(NewsArticle, latest.id)
                assert final.status == ArticleStatus.processed and final.summary == SECOND
                assert final.url == "https://example.com/olympiad"
    finally:
        app.dependency_overrides.pop(get_session, None)
