from datetime import UTC, datetime

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import EditMessageText, SendMessage
from aiogram.types import CallbackQuery, Chat, Message, Update
from aiogram.types import User as TelegramUser
from sqlalchemy import func, select

from app.bot.__main__ import dispatcher
from app.database.initialize import initialize
from app.database.models import User, UserSchedule
from app.services.user_preferences import UserPreferences

pytestmark = pytest.mark.integration


class MockTelegram(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []

    async def close(self):
        pass

    async def make_request(self, bot, method, timeout=None):  # noqa: ASYNC109
        self.calls.append(method)
        if isinstance(method, SendMessage):
            return Message(
                message_id=len(self.calls),
                date=datetime.now(UTC),
                chat=Chat(id=42, type="private"),
                text=method.text,
            ).as_(bot)
        return True

    async def stream_content(self, *args, **kwargs):
        yield b""


class Conversation:
    def __init__(self, sessions):
        self.preferences = UserPreferences(sessions)
        self.api = MockTelegram()
        self.bot = Bot("123456:TEST", session=self.api)
        self.dp = dispatcher(self.preferences)
        self.user = TelegramUser(id=42, is_bot=False, first_name="Тест")
        self.counter = 0

    def message(self, text, identity=None):
        return Message(
            message_id=identity or self.counter,
            date=datetime.now(UTC),
            chat=Chat(id=42, type="private"),
            from_user=self.user,
            text=text,
        )

    async def send(self, text):
        self.counter += 1
        await self.dp.feed_update(
            self.bot, Update(update_id=self.counter, message=self.message(text))
        )

    async def click(self, action, *, stale=False):
        self.counter += 1
        state = self.dp.fsm.get_context(bot=self.bot, chat_id=42, user_id=42)
        data = await state.get_data()
        callback = CallbackQuery(
            id=str(self.counter),
            from_user=self.user,
            chat_instance="test",
            data=f"u:{'outdated' if stale else data['token']}:{action}",
            message=self.message("screen", data.get("message_id", 1)),
        )
        await self.dp.feed_update(self.bot, Update(update_id=self.counter, callback_query=callback))


async def test_onboarding_and_repeated_start(pg_sessions):
    async with pg_sessions.begin() as s:
        await initialize(s)
    chat = Conversation(pg_sessions)
    await chat.send("/start")
    profile = await chat.preferences.get(42)
    identity = profile["categories"][0][0]
    await chat.click("cat:" + identity.replace("-", ""))
    await chat.click("save")
    await chat.click("zone:Europe/Moscow")
    await chat.click("daily")
    await chat.click("save")
    await chat.send("09:00, 18:30")
    await chat.click("save")
    before = await chat.preferences.get(42)
    assert before["complete"] and before["selected"] == [identity]
    assert [row["time"] for row in before["schedule"]] == ["09:00", "18:30"]
    chat = Conversation(pg_sessions)
    await chat.send("/start")
    assert await chat.preferences.get(42) == before
    async with pg_sessions() as s:
        assert await s.scalar(select(func.count()).select_from(User)) == 1


async def test_categories_cancel_and_stale_callbacks(pg_sessions):
    async with pg_sessions.begin() as s:
        await initialize(s)
    chat = Conversation(pg_sessions)
    profile = await chat.preferences.get(42)
    first, second = [item[0] for item in profile["categories"][:2]]
    await chat.preferences.save(42, categories=[first], complete=True)
    await chat.send("/categories")
    await chat.click("cat:" + second.replace("-", ""), stale=True)
    assert (await chat.preferences.get(42))["selected"] == [first]
    await chat.click("cat:" + second.replace("-", ""))
    await chat.click("save")
    assert set((await chat.preferences.get(42))["selected"]) == {first, second}
    await chat.send("/categories")
    await chat.click("cat:" + first.replace("-", ""))
    await chat.send("/cancel")
    assert set((await chat.preferences.get(42))["selected"]) == {first, second}


async def test_schedule_toggle_and_confirmed_deletion(pg_sessions):
    chat = Conversation(pg_sessions)
    await chat.preferences.get(42)
    await chat.send("/schedule")
    await chat.send("Asia/Yekaterinburg")
    await chat.click("day:6")
    await chat.click("save")
    await chat.send("25:00")
    assert not (await chat.preferences.get(42))["schedule"]
    await chat.send("10:15, 20:00")
    await chat.click("save")
    profile = await chat.preferences.get(42)
    assert profile["zone"] == "Asia/Yekaterinburg"
    assert profile["schedule"][0]["days"] == 63
    await chat.send("/settings")
    await chat.click("enable:0")
    assert not (await chat.preferences.get(42))["enabled"]
    await chat.click("delete")
    async with pg_sessions() as s:
        assert await s.scalar(select(func.count()).select_from(User)) == 1
    await chat.click("confirm")
    async with pg_sessions() as s:
        assert await s.scalar(select(func.count()).select_from(User)) == 0
        assert await s.scalar(select(func.count()).select_from(UserSchedule)) == 0


async def test_edit_topics_in_place_and_cancel(pg_sessions):
    async with pg_sessions.begin() as s:
        await initialize(s)
    chat = Conversation(pg_sessions)
    await chat.send("✨ Мои темы")
    menu = chat.api.calls[-1]
    assert isinstance(menu, SendMessage)
    assert "Выбрано 0 из 8" in menu.text
    rows = menu.reply_markup.inline_keyboard
    assert [len(row) for row in rows[:4]] == [2] * 4
    first = rows[0][0].callback_data
    await chat.click("all")
    updated = chat.api.calls[-1]
    assert isinstance(updated, EditMessageText)
    assert "Выбрано 8 из 8" in updated.text
    assert updated.reply_markup.inline_keyboard[0][0].callback_data == first
    await chat.click(first.split(":", 2)[2])
    assert "Выбрано 7 из 8" in chat.api.calls[-1].text
    await chat.click("save")
    assert len((await chat.preferences.get(42))["selected"]) == 7
    await chat.send("Мои категории")
    await chat.click("none")
    assert "Без тем" in chat.api.calls[-1].text
    await chat.click("cancel")
    assert len((await chat.preferences.get(42))["selected"]) == 7
