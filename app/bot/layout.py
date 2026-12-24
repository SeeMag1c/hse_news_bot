"""Shared Telegram navigation and category layout."""

from itertools import batched

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

PAGE_SIZE = 8
ICONS = {
    "политика": "🏛",
    "экономика": "📈",
    "общество": "👥",
    "технологии": "💻",
    "наука": "🔬",
    "культура": "🎭",
    "спорт": "🏆",
    "мир": "🌍",
}
NEWS = "📰 Моя лента"
BROWSE = "🔎 По темам"
TOPICS = "✨ Мои темы"
SCHEDULE = "🕒 Расписание"
SETTINGS = "⚙️ Настройки"
HELP_BUTTON = "💬 Помощь"

type Row = list[tuple[str, str]]


def keyboard(prefix: str, rows: list[Row]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=label[:64], callback_data=f"{prefix}:{action}")
                for label, action in row
            ]
            for row in rows
        ]
    )


def category_rows(
    catalog: list[tuple[str, str]], page: int, selected: set[str] | None = None
) -> list[Row]:
    """None means browse a single topic. An empty set means edit an empty subscription."""
    rows: list[Row] = []
    start = page * PAGE_SIZE
    for identity, name in catalog[start : start + PAGE_SIZE]:
        icon = ICONS.get(name.casefold(), "📌")
        if selected is not None and identity in selected:
            icon = "✅"
        action = "category" if selected is None else "cat"
        label = f"{icon} {name}"
        if len(label) > 64:
            label = label[:63] + "…"
        if not rows or len(rows[-1]) == 2 or max(len(label), len(rows[-1][0][0])) > 14:
            rows.append([])
        rows[-1].append((label, action + ":" + identity.replace("-", "")))
    nav = []
    if page:
        nav.append(("‹ Назад", "prev" if selected is not None else f"categories:{page - 1}"))
    if start + PAGE_SIZE < len(catalog):
        nav.append(("Далее ›", "next" if selected is not None else f"categories:{page + 1}"))
    if nav:
        rows.append(nav)
    return rows


def grid(buttons: Row, columns: int = 2) -> list[Row]:
    return [list(row) for row in batched(buttons, columns)]


async def render(
    message: Message, text: str, markup: InlineKeyboardMarkup | None = None, *, edit=False
) -> Message:
    """Edit the current bot message, with fallback for a deleted or uneditable card."""
    if edit:
        try:
            await message.edit_text(text, reply_markup=markup, parse_mode="HTML")
            return message
        except TelegramBadRequest as exc:
            if "message is not modified" in exc.message:
                return message
            if not any(
                reason in exc.message
                for reason in ("message to edit not found", "message can't be edited")
            ):
                raise
    return await message.answer(text, reply_markup=markup, parse_mode="HTML")
