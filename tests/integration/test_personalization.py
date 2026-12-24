import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from aiogram.methods import EditMessageText
from aiogram.types import CallbackQuery, Update
from sqlalchemy import select, update
from test_bot_preferences import Conversation

from app.ai.contracts import AIError, Relevance, Task
from app.database.initialize import initialize
from app.database.models import (
    ArticleStatus,
    Category,
    NewsArticle,
    NewsCategory,
    NewsGroup,
    NewsSource,
    SourceType,
    SystemSetting,
    UserSettings,
)
from app.services.personalization import PersonalizationService
from app.services.user_preferences import UserPreferences

pytestmark = pytest.mark.integration
NOW = datetime.now(UTC)


async def setup(s):
    await initialize(s)
    source = NewsSource(name="Тестовое СМИ", url="https://example.com/feed", type=SourceType.rss)
    s.add(source)
    await s.flush()
    categories = {c.code: c.id for c in await s.scalars(select(Category))}
    return source, categories


async def publication(s, source, category_id, *, minutes=0, **changes):
    identity = uuid.uuid4()
    values = dict(
        id=identity,
        source_id=source.id,
        title="Новый парк открылся",
        summary="В городе открылся парк. Посетители пришли утром.",
        url=f"https://example.com/{identity}",
        canonical_url=f"https://example.com/{identity}",
        content_hash=identity.hex * 2,
        status=ArticleStatus.processed,
        published_at=NOW - timedelta(minutes=minutes),
    )
    values.update(changes)
    item = NewsArticle(**values)
    s.add(item)
    await s.flush()
    s.add(NewsCategory(article_id=item.id, category_id=category_id))
    return item.id


async def subscribe(sessions, category_id):
    preferences = UserPreferences(sessions)
    await preferences.get(42)
    await preferences.save(42, categories=[str(category_id)], complete=True)


async def reset_rate(sessions):
    async with sessions.begin() as s:
        await s.execute(update(UserSettings).values(last_news_request_at=None))


async def news_click(chat, action):
    state = chat.dp.fsm.get_context(bot=chat.bot, chat_id=42, user_id=42)
    await state.update_data(last_page_at=0)
    data = await state.get_data()
    chat.counter += 1
    query = CallbackQuery(
        id=str(chat.counter),
        from_user=chat.user,
        chat_instance="test",
        data=f"n:{data['token']}:{action}",
        message=chat.message("news", data["message_id"]),
    )
    await chat.dp.feed_update(chat.bot, Update(update_id=chat.counter, callback_query=query))
    await asyncio.gather(*list(chat.dp["news_jobs"].tasks))


async def test_rss_fallback_without_ai(pg_sessions):
    async with pg_sessions.begin() as s:
        source, cats = await setup(s)
        article = NewsArticle(
            source_id=source.id,
            title="Новости технологий",
            category="technology",
            description="Описание из RSS",
            status=ArticleStatus.new,
            url="https://example.com/rss-item",
            canonical_url="https://example.com/rss-item",
            content_hash="a" * 64,
            published_at=NOW,
        )
        s.add(article)
        await s.flush()
        identity = article.id
    await subscribe(pg_sessions, cats["technology"])
    service = PersonalizationService(pg_sessions)
    assert await service.current(42, [identity]) == []
    async with pg_sessions.begin() as s:
        await s.execute(
            update(SystemSetting)
            .where(SystemSetting.key == "personalization")
            .values(value={"rss_fallback": True})
        )
    (item,) = await service.build(42)
    assert item.summary == "Описание из RSS"
    assert item.categories == ("Технологии",)
    async with pg_sessions.begin() as s:
        (await s.get(NewsArticle, identity)).is_excluded = True
    assert await service.current(42, [identity]) == []


async def test_filters_events_order_and_limits(pg_sessions):
    async with pg_sessions.begin() as s:
        source, cats = await setup(s)
        group = NewsGroup(event_key="park", title="Парк")
        s.add(group)
        await s.flush()
        newest = await publication(s, source, cats["society"], minutes=1, group_id=group.id)
        older_same_event = await publication(
            s, source, cats["society"], minutes=2, group_id=group.id
        )
        second = await publication(s, source, cats["society"], minutes=3)
        await publication(s, source, cats["society"], minutes=4)
        await publication(s, source, cats["sports"])
        await publication(s, source, cats["society"], minutes=1500)
        await publication(s, source, cats["society"], minutes=-60)
        await publication(s, source, cats["society"], status=ArticleStatus.new)
        await publication(s, source, cats["society"], summary="")
        await publication(s, source, cats["society"], url="javascript:alert(1)")
        disabled = NewsSource(
            name="Отключённый", url="https://example.com/off", type=SourceType.rss, is_active=False
        )
        s.add(disabled)
        await s.flush()
        await publication(s, disabled, cats["society"])
        await s.execute(
            update(SystemSetting).where(SystemSetting.key == "digest_limit").values(value=2)
        )
    await subscribe(pg_sessions, cats["society"])
    service = PersonalizationService(pg_sessions)
    result = await service.build(42)
    assert [item.id for item in result] == [newest, second]
    assert len(result[0].originals) == 2
    assert older_same_event not in [item.id for item in result]
    with pytest.raises(ValueError, match="частые"):
        await service.build(42)
    await reset_rate(pg_sessions)
    assert [item.id for item in await service.build(42)] == [newest, second]
    async with pg_sessions.begin() as s:
        await s.execute(
            update(NewsSource).where(NewsSource.id == source.id).values(is_active=False)
        )
    assert await service.current(42, [newest, second]) == []


async def test_categories_empty_and_ai_failure(pg_sessions):
    async with pg_sessions.begin() as s:
        source, cats = await setup(s)
        identity = await publication(s, source, cats["society"], minutes=1)
        await s.execute(
            update(SystemSetting)
            .where(SystemSetting.key == "personalization")
            .values(value={"ai_enabled": True})
        )
    await subscribe(pg_sessions, cats["society"])
    ai = AsyncMock()
    ai.generate.side_effect = AIError("http_503")
    service = PersonalizationService(pg_sessions, ai)
    assert [item.id for item in await service.build(42, cats["society"])] == [identity]
    call = ai.generate.call_args
    assert call.args[0] == Task.relevance
    assert call.args[1].categories == ["society"]
    assert "telegram_id" not in call.args[1].model_dump()
    await reset_rate(pg_sessions)
    with pytest.raises(ValueError, match="недоступна"):
        await service.build(42, cats["sports"])
    await UserPreferences(pg_sessions).save(42, categories=[])
    assert await service.build(42) == []


async def test_ai_relevance_within_recency_cohort(pg_sessions):
    async with pg_sessions.begin() as s:
        source, cats = await setup(s)
        now = NOW.replace(minute=40, second=0, microsecond=0) - timedelta(hours=1)
        await publication(s, source, cats["society"], published_at=now, title="Первая")
        relevant = await publication(
            s, source, cats["society"], published_at=now - timedelta(minutes=5), title="Вторая"
        )
        await s.execute(
            update(SystemSetting)
            .where(SystemSetting.key == "personalization")
            .values(value={"ai_enabled": True})
        )
    await subscribe(pg_sessions, cats["society"])
    ai = AsyncMock()
    ai.generate.side_effect = lambda task, news: Relevance(score=1 if news.title == "Вторая" else 0)
    result = await PersonalizationService(pg_sessions, ai).build(42)
    assert result[0].id == relevant


async def test_telegram_registration_to_news(pg_sessions):
    async with pg_sessions.begin() as s:
        source, cats = await setup(s)
        group = NewsGroup(event_key="test-event", title="Парк")
        s.add(group)
        await s.flush()
        await publication(
            s, source, cats["society"], title="Парк <новый> & открытие", group_id=group.id
        )
        await publication(s, source, cats["society"], minutes=1, group_id=group.id)
        await publication(s, source, cats["society"], minutes=2, title="Другая новость")
    chat = Conversation(pg_sessions)
    await chat.send("/start")
    await chat.click("cat:" + cats["society"].hex)
    await chat.click("save")
    await chat.click("zone:Europe/Moscow")
    await chat.click("save")
    await chat.send("09:00")
    await chat.click("save")
    await chat.send("Получить новости")
    await asyncio.gather(*list(chat.dp["news_jobs"].tasks))
    responses = [
        method
        for method in chat.api.calls
        if isinstance(method, EditMessageText)
        and method.parse_mode == "HTML"
        and method.reply_markup
        and method.reply_markup.inline_keyboard[0][0].url
    ]
    assert len(responses) == 1
    assert "&lt;новый&gt; &amp;" in responses[0].text
    assert "Тестовое СМИ" in responses[0].text
    assert responses[0].reply_markup.inline_keyboard[0][0].text == "Читать оригинал"
    assert responses[0].reply_markup.inline_keyboard[0][0].url.startswith("https://example.com/")
    assert responses[0].reply_markup.inline_keyboard[1][0].url.startswith("https://example.com/")
    await news_click(chat, "page:1")
    assert any(
        isinstance(method, EditMessageText) and "Другая новость" in method.text
        for method in chat.api.calls
    )
    await reset_rate(pg_sessions)
    await chat.send("Новости по категориям")
    await news_click(chat, "category:" + cats["society"].hex)
    assert chat.api.calls[-1].reply_markup.inline_keyboard[-1][0].text == "‹ К темам"
    await news_click(chat, "topics:0")
    assert "По темам" in chat.api.calls[-1].text
    profile = await chat.preferences.get(42)
    assert profile["selected"] == [str(cats["society"])]


async def test_empty_telegram_response(pg_sessions):
    async with pg_sessions.begin() as s:
        _, cats = await setup(s)
    await subscribe(pg_sessions, cats["society"])
    chat = Conversation(pg_sessions)
    await chat.send("/news")
    await asyncio.gather(*list(chat.dp["news_jobs"].tasks))
    assert any(
        isinstance(method, EditMessageText) and "Актуальных публикаций" in method.text
        for method in chat.api.calls
    )

    await news_click(chat, "topics:0")
    assert "По темам" in chat.api.calls[-1].text
