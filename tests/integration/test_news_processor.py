import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import select

from app.ai.client import AIClient
from app.ai.contracts import AIError, Classification, Duplicates, Summary, Task
from app.ai.storage import AIStore
from app.config import Settings
from app.database.initialize import initialize
from app.database.models import (
    AIConfiguration,
    AIProfile,
    ArticleProcessing,
    ArticleStatus,
    Category,
    NewsArticle,
    NewsCategory,
    NewsSource,
    SourceType,
)
from app.services.collector_service import CollectorService
from app.services.news_processor import NewsProcessor

pytestmark = pytest.mark.integration
TEXT = "В Москве открыли новый парк. Посетители пришли утром. Работы завершены."
TITLE = "В Москве открыли новый городской парк"


async def test_concurrent_processing_once(pg_sessions):
    async with pg_sessions.begin() as s:
        source = await setup(s)
        identity = await article(s, source, "x")
    client = ai()
    processor = NewsProcessor(pg_sessions, client)
    result = await asyncio.gather(processor.process(identity), processor.process(identity))
    assert sorted(result) == [False, True]
    assert [call.args[0] for call in client.generate.call_args_list].count(Task.classification) == 1


async def test_candidate_limit(pg_sessions):
    async with pg_sessions.begin() as s:
        source = await setup(s)
        category_id = await s.scalar(select(Category.id).where(Category.code == "society"))
        for suffix in "abcdefg":
            identity = await article(s, source, suffix)
            item = await s.get(NewsArticle, identity)
            item.status = ArticleStatus.processed
            s.add(NewsCategory(article_id=identity, category_id=category_id))
        pending = await article(s, source, "y")
    client = ai(False)
    assert await NewsProcessor(pg_sessions, client).process(pending)
    assert [call.args[0] for call in client.generate.call_args_list].count(Task.duplicates) == 5


async def setup(s):
    await initialize(s)
    source = NewsSource(
        name="Источник",
        url="https://example.com/feed",
        type=SourceType.rss,
        settings={"request_delay_seconds": 0},
    )
    s.add(source)
    await s.flush()
    return source


async def article(s, source, suffix, title=TITLE):
    item = NewsArticle(
        source_id=source.id,
        title=title,
        content=TEXT + " " + suffix,
        url="https://example.com/" + suffix,
        canonical_url="https://example.com/" + suffix,
        content_hash=(suffix * 64)[:64],
    )
    s.add(item)
    await s.flush()
    return item.id


def ai(duplicate=True):
    client = AsyncMock()

    async def generate(task, news):
        return {
            Task.classification: Classification(categories=["society", "world"]),
            Task.summary: Summary(summary=TEXT),
            Task.duplicates: Duplicates(duplicate=duplicate),
        }[task]

    client.generate.side_effect = generate
    return client


@pytest.mark.parametrize("same_event", [True, False])
async def test_grouping_and_categories(pg_sessions, same_event):
    async with pg_sessions.begin() as s:
        source = await setup(s)
        first = await article(s, source, "a")
        second = await article(s, source, "b")
    client = ai(same_event)
    processor = NewsProcessor(pg_sessions, client)
    assert await processor.process(first)
    assert await processor.process(second)
    assert not await processor.process(first)
    async with pg_sessions() as s:
        one, two = await s.get(NewsArticle, first), await s.get(NewsArticle, second)
        assert (one.group_id == two.group_id) == same_event
        assert one.url.endswith("a") and two.url.endswith("b")
        assert len(list(await s.scalars(select(NewsCategory)))) == 4
        assert one.status == two.status == ArticleStatus.processed


async def test_error_retry_and_exact_duplicate(pg_sessions):
    async with pg_sessions.begin() as s:
        source = await setup(s)
        identity = await article(s, source, "c")
    client = ai()
    processor = NewsProcessor(pg_sessions, client)
    client.generate.side_effect = AIError("http_503")
    assert not await processor.process(identity)
    async with pg_sessions() as s:
        assert (await s.get(NewsArticle, identity)).status == ArticleStatus.new
        job = await s.scalar(select(ArticleProcessing))
        assert job.state == "failed" and job.attempts == 1
    assert await processor.retry(identity)
    processor.ai = ai()
    assert await processor.process(identity)
    # A legacy row whose raw hash differs but normalized content is identical.
    async with pg_sessions.begin() as s:
        duplicate = NewsArticle(
            source_id=source.id,
            title=TITLE,
            content=TEXT + " c",
            url="https://example.com/duplicate",
            canonical_url="https://example.com/duplicate",
            content_hash="z" * 64,
        )
        s.add(duplicate)
        await s.flush()
        duplicate_id = duplicate.id
    assert not await processor.process(duplicate_id)
    async with pg_sessions() as s:
        job = await s.scalar(
            select(ArticleProcessing).where(ArticleProcessing.article_id == duplicate_id)
        )
        assert job.state == "rejected" and job.duplicate_of == identity


async def test_rss_to_ready_with_real_ai_client(pg_sessions, monkeypatch):
    monkeypatch.setenv("TEST_PROCESSOR_KEY", "mock-only")
    async with pg_sessions.begin() as s:
        source = await setup(s)
        configuration = AIConfiguration(
            name="mock",
            base_url="https://example.invalid/v1",
            model="mock-model",
            secret_ref="env:TEST_PROCESSOR_KEY",  # noqa: S106
        )  # noqa: S106
        s.add(configuration)
        await s.flush()
        for task in (Task.classification, Task.summary, Task.duplicates):
            s.add(AIProfile(task=task, configuration_id=configuration.id))
    feed = (
        (Path(__file__).parents[1] / "fixtures" / "news.rss")
        .read_bytes()
        .replace("Полный текст".encode(), TEXT.encode())
    )

    def handler(request):
        if request.method == "GET":
            return (
                httpx.Response(404)
                if request.url.path == "/robots.txt"
                else httpx.Response(200, content=feed)
            )
        task = json.loads(request.content)["messages"][0]["content"]
        result = {"summary": TEXT} if "summary" in task else {"categories": ["society"]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    transport = httpx.MockTransport(handler)
    collector = CollectorService(
        pg_sessions,
        Settings(http_retries=0),
        client_factory=lambda **kw: httpx.AsyncClient(transport=transport, **kw),
    )
    with patch("app.utils.security.validate_public_url", AsyncMock(return_value="93.184.216.34")):
        assert await collector.collect_source(source.id)
    processor = NewsProcessor(pg_sessions, AIClient(AIStore(pg_sessions), transport=transport))
    assert await processor.run_batch() == 1
    async with pg_sessions() as s:
        ready = await s.scalar(
            select(NewsArticle).where(NewsArticle.status == ArticleStatus.processed)
        )
        assert ready.summary == TEXT and ready.url.startswith("https://example.com/a")
        assert (
            len(
                list(
                    await s.scalars(select(NewsCategory).where(NewsCategory.article_id == ready.id))
                )
            )
            == 1
        )


@pytest.mark.parametrize(
    "code", ["usage_limit", "http_429", "concurrency_limit", "provider_cooldown"]
)
async def test_pause_queue_without_spending_attempts(pg_sessions, code):
    async with pg_sessions.begin() as s:
        source = await setup(s)
        older = await article(s, source, "a")
        newest = await article(s, source, "b")
        (await s.get(NewsArticle, older)).collected_at = datetime.now(UTC) - timedelta(hours=1)
        s.add(
            ArticleProcessing(
                article_id=newest, state="failed", attempts=5, error_code="usage_limit"
            )
        )
    client = ai()
    client.generate.side_effect = AIError(code, retry_after=150)
    processor = NewsProcessor(pg_sessions, client)
    assert await processor.run_batch() == 0
    assert client.generate.await_count == 1
    async with pg_sessions() as s:
        jobs = {x.article_id: x for x in await s.scalars(select(ArticleProcessing))}
        assert jobs[older].attempts == 0 and jobs[older].error_code is None
        job = jobs[newest]
        assert job.state == "queued" and job.attempts == 4 and job.error_code == code
        assert job.next_attempt_at > datetime.now(UTC) + timedelta(seconds=140)
    assert not await processor.process(newest)
    assert client.generate.await_count == 1


async def test_single_sentence_uses_source_without_summary_call(pg_sessions):
    original = "В Москве открылся новый музей науки."
    async with pg_sessions.begin() as s:
        source = await setup(s)
        identity = await article(s, source, "s")
        (await s.get(NewsArticle, identity)).content = original
    client = ai()
    assert await NewsProcessor(pg_sessions, client).process(identity)
    assert [call.args[0] for call in client.generate.call_args_list] == [Task.classification]
    async with pg_sessions() as s:
        assert (await s.get(NewsArticle, identity)).summary == original


async def test_batch_skips_concurrent_cleanup(pg_sessions):
    async with pg_sessions.begin() as s:
        source = await setup(s)
        expired = await article(s, source, "a")
        fresh = await article(s, source, "b")
    async with pg_sessions.begin() as cleanup:
        await cleanup.delete(await cleanup.get(NewsArticle, expired))
        await cleanup.flush()
        async with asyncio.timeout(5):
            assert await NewsProcessor(pg_sessions, ai()).run_batch() == 1
    async with pg_sessions() as s:
        assert list(await s.scalars(select(ArticleProcessing.article_id))) == [fresh]
