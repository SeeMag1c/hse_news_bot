import asyncio
import logging
import secrets
import time
import uuid
from html import escape

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.bot.layout import BROWSE, NEWS, PAGE_SIZE, category_rows, keyboard, render
from app.services.news_presentation import format_news
from app.services.personalization import PersonalizationService
from app.services.user_preferences import UserPreferences


class NewsView(StatesGroup):
    pending = State()
    categories = State()
    page = State()


class NewsJobs:
    def __init__(self):
        self.tasks: set[asyncio.Task] = set()

    def submit(self, coroutine) -> bool:
        if len(self.tasks) >= 20:
            coroutine.close()
            return False
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return True

    async def close(self, **kwargs) -> None:
        for task in list(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)


def build_news_router(
    service: PersonalizationService, preferences: UserPreferences, jobs: NewsJobs, isolation
) -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    router.callback_query.filter(F.message.chat.type == "private")

    async def show(message: Message, state: FSMContext, telegram_id: int, index: int = 0):
        data = await state.get_data()
        items = await service.current(
            telegram_id,
            [uuid.UUID(value) for value in data.get("news_ids", [])],
            category_id=uuid.UUID(data["news_category"]) if data.get("news_category") else None,
        )
        if not items:
            token = secrets.token_hex(4)
            sent = await render(
                message,
                "Актуальных публикаций пока нет.\nПопробуйте другую тему или измените подписки в /categories.",
                keyboard(f"n:{token}", [[("‹ К темам", "topics:0")]]),
                edit=True,
            )
            await state.clear()
            await state.set_state(NewsView.page)
            await state.update_data(token=token, message_id=sent.message_id)
            return
        index = max(0, min(index, len(items) - 1))
        item = items[index]
        token = secrets.token_hex(4)
        buttons = [[InlineKeyboardButton(text="Читать оригинал", url=item.url)]]
        alternatives = [(name, url) for name, url in item.originals if url != item.url]
        source_page = max(0, min(data.get("source_page", 0), max(0, (len(alternatives) - 1) // 5)))
        buttons += [
            [InlineKeyboardButton(text=("Источник: " + name)[:64], url=url)]
            for name, url in alternatives[source_page * 5 : source_page * 5 + 5]
        ]
        source_nav = []
        if source_page:
            source_nav.append(
                InlineKeyboardButton(
                    text="Источники ←", callback_data=f"n:{token}:sources:{source_page - 1}:{index}"
                )
            )
        if (source_page + 1) * 5 < len(alternatives):
            source_nav.append(
                InlineKeyboardButton(
                    text="Другие источники →",
                    callback_data=f"n:{token}:sources:{source_page + 1}:{index}",
                )
            )
        if source_nav:
            buttons.append(source_nav)
        navigation = []
        if index:
            navigation.append(
                InlineKeyboardButton(text="← Назад", callback_data=f"n:{token}:page:{index - 1}")
            )
        if index + 1 < len(items):
            navigation.append(
                InlineKeyboardButton(text="Далее →", callback_data=f"n:{token}:page:{index + 1}")
            )
        if navigation:
            buttons.append(navigation)
        zone = await service.zone(telegram_id)
        if data.get("news_category"):
            buttons.append(
                [InlineKeyboardButton(text="‹ К темам", callback_data=f"n:{token}:topics:0")]
            )
        sent = await render(
            message,
            f"<b>📰 {index + 1} из {len(items)}</b>\n\n" + format_news(item, zone),
            InlineKeyboardMarkup(inline_keyboard=buttons),
            edit=True,
        )
        await state.set_state(NewsView.page)
        await state.update_data(
            token=token,
            message_id=sent.message_id,
            news_ids=[str(item.id) for item in items],
            last_page_at=time.monotonic(),
        )

    async def load(message, state, telegram_id, token, category_id):
        try:
            items = await service.build(telegram_id, category_id)
            async with isolation.lock(key=state.key):
                if (await state.get_data()).get("token") != token:
                    return
                await state.update_data(
                    news_ids=[str(item.id) for item in items],
                    news_category=str(category_id) if category_id else None,
                    source_page=0,
                )
                await show(message, state, telegram_id)
        except Exception as exc:
            async with isolation.lock(key=state.key):
                if (await state.get_data()).get("token") == token:
                    await state.clear()
                    text = (
                        str(exc)
                        if isinstance(exc, ValueError)
                        else "Не удалось получить новости. Попробуйте позже."
                    )
                    logging.getLogger(__name__).info("News request failed: %s", type(exc).__name__)
                    try:
                        await render(message, escape(text), edit=True)
                    except Exception:
                        logging.getLogger(__name__).info("News notification could not be sent")

    async def request(message, state, telegram_id, category_id=None):
        await state.clear()
        token = secrets.token_hex(4)
        await state.set_state(NewsView.pending)
        await state.update_data(token=token)
        message = await render(message, "📰 Подбираю новости…", edit=category_id is not None)
        if not jobs.submit(load(message, state, telegram_id, token, category_id)):
            await state.clear()
            await render(message, "Сервис занят. Попробуйте через несколько секунд.", edit=True)

    @router.message(Command("news"))
    @router.message(F.text.in_({"Получить новости", NEWS}))
    async def news(message: Message, state: FSMContext):
        await request(message, state, message.from_user.id)

    @router.message(Command("topics"))
    @router.message(F.text.in_({"Новости по категориям", BROWSE}))
    async def category_menu(message: Message, state: FSMContext):
        await open_topics(message, state, message.from_user.id)

    async def open_topics(message, state, telegram_id, *, edit=False):
        profile = await preferences.get(telegram_id)
        selected = [
            (identity, name)
            for identity, name in profile["categories"]
            if identity in profile["selected"]
        ]
        await state.clear()
        if not selected:
            await render(
                message,
                "✨ <b>Выберите темы для чтения</b>\nОткройте /categories и сохраните интересные вам темы.",
                edit=edit,
            )
            return
        await state.update_data(news_categories=selected, category_page=0)
        await category_screen(message, state, edit=edit)

    async def category_screen(message, state, *, edit=True):
        data = await state.get_data()
        page = data.get("category_page", 0)
        token = secrets.token_hex(4)
        choices = data["news_categories"]
        rows = category_rows(choices, page)
        title = "🔎 <b>По темам</b>"
        if len(choices) > PAGE_SIZE:
            title += f"  ·  {page + 1} из {(len(choices) + PAGE_SIZE - 1) // PAGE_SIZE}"
        sent = await render(
            message,
            title
            + "\nВыберите тему для чтения. Подписки останутся прежними.\n\n/categories · Изменить мои темы",
            keyboard(f"n:{token}", rows),
            edit=edit,
        )
        await state.set_state(NewsView.categories)
        await state.update_data(token=token, message_id=sent.message_id)

    @router.callback_query(F.data.startswith("n:"))
    async def callback(query: CallbackQuery, state: FSMContext):
        data = await state.get_data()
        parts = (query.data or "").split(":")
        if (
            not isinstance(query.message, Message)
            or len(parts) < 4
            or parts[1] != data.get("token")
            or query.message.message_id != data.get("message_id")
        ):
            await query.answer("Кнопка устарела. Запросите /news заново.")
            return
        if parts[2] in {"page", "sources"} and time.monotonic() - data.get("last_page_at", 0) < 1:
            await query.answer("Подождите секунду.")
            return
        await query.answer()
        if parts[2] == "topics" and await state.get_state() == NewsView.page.state:
            await open_topics(query.message, state, query.from_user.id, edit=True)
        elif parts[2] == "category" and await state.get_state() == NewsView.categories.state:
            await request(query.message, state, query.from_user.id, uuid.UUID(parts[3]))
        elif parts[2] == "categories" and await state.get_state() == NewsView.categories.state:
            await state.update_data(
                category_page=max(
                    0, min(int(parts[3]), (len(data["news_categories"]) - 1) // PAGE_SIZE)
                ),
                last_page_at=time.monotonic(),
            )
            await category_screen(query.message, state)
        elif parts[2] == "page" and await state.get_state() == NewsView.page.state:
            await state.update_data(source_page=0)
            await show(query.message, state, query.from_user.id, int(parts[3]))
        elif (
            parts[2] == "sources"
            and len(parts) == 5
            and await state.get_state() == NewsView.page.state
        ):
            await state.update_data(source_page=int(parts[3]))
            await show(query.message, state, query.from_user.id, int(parts[4]))

    def is_news_error(event: ErrorEvent) -> bool:
        query = event.update.callback_query
        message = event.update.message
        return bool(
            (query and (query.data or "").startswith("n:"))
            or (
                message and (message.text or "").split(" ")[0].split("@")[0] in {"/news", "/topics"}
            )
            or (
                message
                and message.text in {"Получить новости", "Новости по категориям", NEWS, BROWSE}
            )
        )

    @router.errors(is_news_error)
    async def errors(event: ErrorEvent):
        message = event.update.message or (
            event.update.callback_query.message if event.update.callback_query else None
        )
        logging.getLogger(__name__).info("News UI failed: %s", type(event.exception).__name__)
        if isinstance(message, Message):
            try:
                await message.answer(
                    "Не удалось показать новости. Выполните /start или попробуйте позже."
                )
            except Exception:
                logging.getLogger(__name__).info("News UI notification could not be sent")
        return True

    return router
