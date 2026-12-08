import asyncio
import html
import logging
import secrets
import time
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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

from app.services.personalization import NewsItem, PersonalizationService
from app.services.user_preferences import UserPreferences


class NewsView(StatesGroup):
    pending = State()
    categories = State()
    page = State()


def clipped(value: str, limit: int) -> str:
    return html.escape(value[:limit] + ("…" if len(value) > limit else ""))


def format_news(item: NewsItem, zone: str) -> str:
    try:
        timezone = ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        timezone = ZoneInfo("Europe/Moscow")
    label = "Дата получения" if item.publication_date_missing else "Дата публикации"
    # Bound escaped output too: adversarial '&' must not exceed Telegram's limits.
    values = [item.title[:1000], item.summary[:3000], ", ".join(item.categories)[:1000]]

    def render():
        title, summary, categories = [html.escape(value) for value in values]
        return f"<b>{title}</b>\n\n{summary}\n\nКатегории: {categories}\n{label}: {item.published_at.astimezone(timezone):%d.%m.%Y %H:%M} ({html.escape(timezone.key)})\nИсточник: {clipped(item.source, 255)}"

    while len(render()) > 3800:
        index = max(range(3), key=lambda i: len(html.escape(values[i])))
        values[index] = values[index][: max(1, len(values[index]) // 2)] + "…"
    return render()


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
            await state.clear()
            await message.answer(
                "Актуальных публикаций по выбранным категориям нет. Попробуйте позже или измените /categories."
            )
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
        sent = await message.answer(
            f"{index + 1} из {len(items)}\n" + format_news(item, zone),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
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
                        await message.answer(text)
                    except Exception:
                        logging.getLogger(__name__).info("News notification could not be sent")

    async def request(message, state, telegram_id, category_id=None):
        await state.clear()
        token = secrets.token_hex(4)
        await state.set_state(NewsView.pending)
        await state.update_data(token=token)
        await message.answer("Подбираю новости…")
        if not jobs.submit(load(message, state, telegram_id, token, category_id)):
            await state.clear()
            await message.answer("Сервис занят. Попробуйте через несколько секунд.")

    @router.message(Command("news"))
    @router.message(F.text == "Получить новости")
    async def news(message: Message, state: FSMContext):
        await request(message, state, message.from_user.id)

    @router.message(F.text == "Новости по категориям")
    async def category_menu(message: Message, state: FSMContext):
        profile = await preferences.get(message.from_user.id)
        selected = [
            (identity, name)
            for identity, name in profile["categories"]
            if identity in profile["selected"]
        ]
        if not selected:
            await message.answer("Сначала выберите категории в /categories.")
            return
        await state.clear()
        await state.update_data(news_categories=selected, category_page=0)
        await category_screen(message, state)

    async def category_screen(message, state):
        data = await state.get_data()
        page = data.get("category_page", 0)
        token = secrets.token_hex(4)
        choices = data["news_categories"]
        rows = [
            [
                InlineKeyboardButton(
                    text=name[:64], callback_data=f"n:{token}:category:{identity.replace('-', '')}"
                )
            ]
            for identity, name in choices[page * 8 : page * 8 + 8]
        ]
        for label, target in [("← Назад", page - 1), ("Далее →", page + 1)]:
            if 0 <= target < (len(choices) + 7) // 8:
                rows.append(
                    [
                        InlineKeyboardButton(
                            text=label, callback_data=f"n:{token}:categories:{target}"
                        )
                    ]
                )
        sent = await message.answer(
            "Выберите категорию для просмотра:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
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
        if time.monotonic() - data.get("last_page_at", 0) < 1:
            await query.answer("Подождите секунду.")
            return
        await query.answer()
        if parts[2] == "category" and await state.get_state() == NewsView.categories.state:
            await request(query.message, state, query.from_user.id, uuid.UUID(parts[3]))
        elif parts[2] == "categories" and await state.get_state() == NewsView.categories.state:
            await state.update_data(
                category_page=max(0, min(int(parts[3]), (len(data["news_categories"]) - 1) // 8)),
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
            or (message and (message.text or "").split(" ")[0].split("@")[0] == "/news")
            or (message and message.text in {"Получить новости", "Новости по категориям"})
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
