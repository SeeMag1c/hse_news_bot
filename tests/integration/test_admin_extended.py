from unittest.mock import AsyncMock, patch

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from test_admin_panel import client_for, login

from app.ai.contracts import Task
from app.ai.storage import AIStore
from app.database.initialize import initialize
from app.database.models import (
    AIProfile,
    AIPrompt,
    AIRequest,
    ArticleProcessing,
    ArticleStatus,
    Category,
    NewsArticle,
    NewsCategory,
    NewsSource,
    SourceType,
    TaskLog,
    User,
)
from app.scheduler import worker as worker_module
from app.services.collector_service import CollectorService
from app.services.news_processor import NewsProcessor
from app.services.personalization import PersonalizationService
from app.services.user_preferences import UserPreferences

pytestmark = pytest.mark.integration


async def test_ai_keys_prompts_and_security(pg_sessions, monkeypatch):
    monkeypatch.setenv("AI_MASTER_KEY", Fernet.generate_key().decode())
    client = await client_for(pg_sessions)
    try:
        async with client:
            token = await login(client)
            data = {
                "csrf": token,
                "base_url": "https://example.com/v1",
                "model": "test-model",
                "api_key": "test-key",
                "timeout": "7",
                "retries": "1",
                "concurrency": "3",
                "requests_per_minute": "9",
                "requests_per_day": "90",
            }
            with patch("app.admin.extended.checked_endpoint", AsyncMock()):
                assert (await client.post("/admin/ai/summary/save", data=data)).status_code == 303
                data["api_key"] = ""
                assert (await client.post("/admin/ai/summary/save", data=data)).status_code == 303
            page = await client.get("/admin/ai")
            assert page.status_code == 200 and "test-key" not in page.text
            async with pg_sessions.begin() as s:
                s.add(AIRequest(task="summary", model="successful-model", status="success"))
                s.add(
                    AIRequest(
                        task="summary",
                        model="limited-model",
                        status="http_429",
                        diagnostics={"delay_s": 77, "signals": "requests_per_minute"},
                    )
                )
            errors = await client.get("/admin/logs?kind=ai")
            assert "Пауза 77 с" in errors.text and "запросы в минуту" in errors.text
            assert "successful-model" not in errors.text
            all_calls = await client.get("/admin/logs?kind=ai_all")
            assert "successful-model" in all_calls.text and "limited-model" in all_calls.text
            connection = await AIStore(pg_sessions).load(Task.summary)
            assert (
                connection.key == "test-key"
                and connection.options.timeout == 7
                and connection.options.concurrency == 3
            )
            async with pg_sessions() as s:
                assert "test-key" not in (await s.get(AIProfile, "summary")).encrypted_key
            assert (
                await client.post("/admin/ai/summary/check", data={"csrf": token})
            ).status_code == 422
            with patch(
                "app.admin.extended.AIClient.check_connection", AsyncMock(return_value=True)
            ):
                assert (
                    await client.post(
                        "/admin/ai/summary/check", data={"csrf": token, "confirm": "on"}
                    )
                ).status_code == 200
            assert (
                await client.post(
                    "/admin/prompts/summary",
                    data={"csrf": token, "content": "Новый проверенный промпт"},
                )
            ).status_code == 303
            assert (
                await AIStore(pg_sessions).load(Task.summary)
            ).prompt == "Новый проверенный промпт"
            assert (await client.get("/admin/prompts?task=summary")).status_code == 200
            await client.post("/admin/prompts/summary", data={"csrf": token, "restore": "yes"})
            async with pg_sessions() as s:
                assert (
                    len(list(await s.scalars(select(AIPrompt).where(AIPrompt.name == "summary"))))
                    == 3
                )
            data["base_url"] = "https://127.0.0.1/v1"
            assert (await client.post("/admin/ai/summary/save", data=data)).status_code == 422
    finally:
        from app.database.session import get_session
        from app.main import app

        app.dependency_overrides.pop(get_session, None)


async def test_settings_scheduler_news_users_and_logs(pg_sessions, monkeypatch):
    client = await client_for(pg_sessions)
    try:
        async with pg_sessions.begin() as s:
            await initialize(s)
            source = NewsSource(name="Тест", url="https://example.com/feed", type=SourceType.rss)
            user = User(telegram_id=9)
            s.add_all([source, user])
            await s.flush()
            article = NewsArticle(
                source_id=source.id,
                title="Новость",
                url="https://example.com/a",
                canonical_url="https://example.com/a",
                content_hash="a" * 64,
                status=ArticleStatus.processed,
                summary="Краткое содержание.",
            )
            s.add(article)
            await s.flush()
            identity, user_id = article.id, user.id
            category_id = await s.scalar(select(Category.id).where(Category.code == "society"))
            s.add(NewsCategory(article_id=identity, category_id=category_id))
        preferences = UserPreferences(pg_sessions)
        await preferences.get(9)
        await preferences.save(9, categories=[str(category_id)])
        assert await PersonalizationService(pg_sessions).current(9, [identity])
        async with client:
            token = await login(client)
            values = {
                "csrf": token,
                "digest_limit": "3",
                "freshness_hours": "12",
                "retention_days": "15",
                "summary_max_chars": "350",
                "http_timeout_seconds": "8",
                "http_retries": "1",
                "http_max_connections": "4",
                "http_max_response_bytes": "20000",
            }
            assert (await client.post("/admin/system", data=values)).status_code == 303
            assert (await PersonalizationService(pg_sessions).options()).digest_limit == 3
            assert (
                await NewsProcessor(pg_sessions, AsyncMock()).options()
            ).summary_max_chars == 350
            collector = CollectorService(pg_sessions)
            await collector.refresh_settings()
            assert (
                collector.settings.http_max_connections == 4
                and collector.settings.http_timeout_seconds == 8
            )
            assert (
                await client.post("/admin/news/" + str(identity) + "/exclude", data={"csrf": token})
            ).status_code == 303
            async with pg_sessions() as s:
                assert (await s.get(NewsArticle, identity)).is_excluded
            assert not await PersonalizationService(pg_sessions).current(9, [identity])
            await client.post("/admin/news/" + str(identity) + "/retry", data={"csrf": token})
            async with pg_sessions() as s:
                assert (await s.scalar(select(ArticleProcessing))).state == "queued"
            assert (
                await client.post("/admin/users/" + str(user_id) + "/toggle", data={"csrf": token})
            ).status_code == 303
            async with pg_sessions() as s:
                assert not (await s.get(User, user_id)).is_active
            with pytest.raises(ValueError):
                await preferences.get(9)
            for path in [
                "/admin/system",
                "/admin/scheduler",
                "/admin/news",
                "/admin/news/" + str(identity),
                "/admin/users",
                "/admin/users/" + str(user_id),
            ]:
                assert (await client.get(path)).status_code == 200
            for kind in ["tasks", "collection", "ai", "processing", "delivery", "audit"]:
                assert (await client.get("/admin/logs?kind=" + kind)).status_code == 200
            assert (
                await client.post("/admin/system", data=values | {"csrf": "invalid"})
            ).status_code == 403
            assert (
                await client.post(
                    "/admin/scheduler/news-processing", data={"csrf": token, "interval": "9"}
                )
            ).status_code == 303
            monkeypatch.setattr(worker_module, "SessionFactory", pg_sessions)
            worker = worker_module.CollectorWorker()
            worker.scheduler.start(paused=True)
            try:
                await worker.sync_jobs()
                assert worker.scheduler.get_job("news-processing") is None
                await client.post(
                    "/admin/scheduler/news-processing",
                    data={"csrf": token, "interval": "9", "enabled": "on"},
                )
                await worker.sync_jobs()
                assert (
                    worker.scheduler.get_job("news-processing").trigger.interval.total_seconds()
                    == 540
                )
                await client.post(
                    "/admin/scheduler/news-processing", data={"csrf": token, "action": "run"}
                )
                action = AsyncMock()
                worker.actions["news-processing"] = (1, action)
                await worker.process_commands()
                action.assert_awaited_once()
                async with pg_sessions() as s:
                    command = await s.scalar(
                        select(TaskLog).where(TaskLog.task_type == "manual:news-processing")
                    )
                    assert command.status == "success"
            finally:
                worker.scheduler.shutdown()
    finally:
        from app.database.session import get_session
        from app.main import app

        app.dependency_overrides.pop(get_session, None)


async def test_new_mutations_require_login_and_csrf(pg_sessions):
    client = await client_for(pg_sessions)
    paths = [
        "/admin/ai/summary/save",
        "/admin/ai/summary/check",
        "/admin/prompts/summary",
        "/admin/scheduler/cleanup",
        "/admin/system",
        "/admin/news/00000000-0000-0000-0000-000000000001/exclude",
        "/admin/users/00000000-0000-0000-0000-000000000001/toggle",
    ]
    try:
        async with client:
            for path in paths:
                assert (await client.post(path, data={})).status_code == 303
            await login(client)
            for path in paths:
                assert (await client.post(path, data={})).status_code == 403
    finally:
        from app.database.session import get_session
        from app.main import app

        app.dependency_overrides.pop(get_session, None)
