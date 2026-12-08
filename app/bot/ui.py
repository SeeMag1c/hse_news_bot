import logging
import secrets

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from app.services.user_preferences import UserPreferences, parse_times, validate_zone

DAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=a), KeyboardButton(text=b)]
        for a, b in [
            ("Получить новости", "Новости по категориям"),
            ("Мои категории", "Расписание"),
            ("Настройки", "Помощь"),
        ]
    ],
    resize_keyboard=True,
)
HELP = "Выберите действие в меню. /news — новости, /categories — категории, /schedule — расписание, /settings — параметры, /cancel — отмена. В подборке доступны оригиналы и кнопки перелистывания."


class Wizard(StatesGroup):
    categories = State()
    zone = State()
    days = State()
    times = State()
    settings = State()
    delete = State()


async def screen(
    message: Message, state: FSMContext, step: State, text: str, buttons: list[tuple[str, str]]
) -> None:
    token = secrets.token_hex(4)
    await state.set_state(step)
    await state.update_data(token=token)
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label[:64], callback_data=f"u:{token}:{action}")]
            for label, action in buttons + [("Отмена", "cancel")]
        ]
    )
    sent = await message.answer(text, reply_markup=keyboard)
    await state.update_data(message_id=sent.message_id)


async def categories_screen(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    selected = set(data["selected"])
    page = data.get("page", 0)
    catalog = data["categories"]
    buttons = [
        (("✓ " if identity in selected else "") + name, "cat:" + identity.replace("-", ""))
        for identity, name in catalog[page * 8 : (page + 1) * 8]
    ]
    if page:
        buttons.append(("Назад", "prev"))
    if (page + 1) * 8 < len(catalog):
        buttons.append(("Далее", "next"))
    buttons.append(("Сохранить выбор", "save"))
    await screen(
        message,
        state,
        Wizard.categories,
        "Выберите несколько категорий. Пустой выбор отключает подборки.",
        buttons,
    )


async def zone_screen(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await screen(
        message,
        state,
        Wizard.zone,
        f"Часовой пояс: {data['zone']}. Выберите кнопку или введите IANA-зону, например Asia/Novosibirsk.",
        [("Оставить текущий", "zone:" + data["zone"])]
        + [
            (zone, "zone:" + zone)
            for zone in [
                "Europe/Moscow",
                "Europe/Kaliningrad",
                "Asia/Yekaterinburg",
                "Asia/Vladivostok",
            ]
        ],
    )


async def days_screen(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await screen(
        message,
        state,
        Wizard.days,
        "Выберите дни рассылки:",
        [
            (("✓ " if data["days"] & (1 << day) else "") + label, f"day:{day}")
            for day, label in enumerate(DAYS)
        ]
        + [("Ежедневно", "daily"), ("Продолжить", "save")],
    )


async def times_screen(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await screen(
        message,
        state,
        Wizard.times,
        "Выбранное время: "
        + (", ".join(data["times"]) or "нет")
        + ". Выберите несколько кнопок или введите до 8 времён через запятую, например 09:00, 18:30.",
        [
            (("✓ " if value in data["times"] else "") + value, "time:" + value)
            for value in ["09:00", "13:00", "18:00", "21:00"]
        ]
        + [("Сохранить расписание", "save")],
    )


def build_router() -> Router:
    router = Router()
    router.message.filter(F.chat.type == "private")
    router.callback_query.filter(F.message.chat.type == "private")

    async def begin(message: Message, state: FSMContext, preferences: UserPreferences, mode: str):
        profile = await preferences.get(message.from_user.id)
        await state.clear()
        await state.update_data(
            **profile,
            mode=mode,
            times=[row["time"] for row in profile["schedule"]],
            days=profile["schedule"][0]["days"] if profile["schedule"] else 127,
        )
        if mode in {"onboarding", "categories"}:
            await categories_screen(message, state)
        else:
            await zone_screen(message, state)

    @router.message(Command("start"))
    async def start(message: Message, state: FSMContext, preferences: UserPreferences):
        profile = await preferences.get(message.from_user.id)
        await state.clear()
        await message.answer(
            "Добро пожаловать! Настроим вашу подборку."
            if not profile["complete"]
            else "С возвращением! Ваши настройки сохранены.",
            reply_markup=MENU,
        )
        if not profile["complete"]:
            await begin(message, state, preferences, "onboarding")

    @router.message(Command("cancel"))
    @router.message(F.text == "Отмена")
    async def cancel(message: Message, state: FSMContext):
        await state.clear()
        await message.answer(
            "Настройка отменена. Сохранённые параметры не изменены.", reply_markup=MENU
        )

    @router.message(Command("categories"))
    @router.message(F.text == "Мои категории")
    async def categories(message: Message, state: FSMContext, preferences: UserPreferences):
        await begin(message, state, preferences, "categories")

    @router.message(Command("schedule"))
    @router.message(F.text == "Расписание")
    async def schedule(message: Message, state: FSMContext, preferences: UserPreferences):
        profile = await preferences.get(message.from_user.id)
        lines = [
            f"{', '.join(label for i, label in enumerate(DAYS) if row['days'] & (1 << i))}: {row['time']} ({row['zone']})"
            for row in profile["schedule"]
        ]
        await message.answer("Текущее расписание:\n" + ("\n".join(lines) or "Не задано."))
        await begin(message, state, preferences, "schedule")

    async def show_settings(
        message: Message, state: FSMContext, preferences: UserPreferences, telegram_id: int
    ):
        profile = await preferences.get(telegram_id)
        selected = [
            name for identity, name in profile["categories"] if identity in profile["selected"]
        ]
        lines = [
            f"{row['time']} ({row['zone']}; {','.join(label for i, label in enumerate(DAYS) if row['days'] & (1 << i))})"
            for row in profile["schedule"]
        ]
        await state.clear()
        await screen(
            message,
            state,
            Wizard.settings,
            f"Категории: {', '.join(selected) or 'не выбраны'}\nЧасовой пояс: {profile['zone']}\nРасписание: {'; '.join(lines) or 'не задано'}\nАвторассылка: {'включена' if profile['enabled'] else 'выключена'}",
            [
                (
                    "Выключить рассылку" if profile["enabled"] else "Включить рассылку",
                    "enable:0" if profile["enabled"] else "enable:1",
                ),
                ("Удалить профиль", "delete"),
            ],
        )

    @router.message(Command("settings"))
    @router.message(F.text == "Настройки")
    async def settings(message: Message, state: FSMContext, preferences: UserPreferences):
        await show_settings(message, state, preferences, message.from_user.id)

    @router.message(Command("help"))
    @router.message(F.text == "Помощь")
    async def help_message(message: Message):
        await message.answer(HELP, reply_markup=MENU)

    async def finish_schedule(message, state, preferences, telegram_id):
        data = await state.get_data()
        await preferences.save(
            telegram_id,
            categories=data["selected"] if data["mode"] == "onboarding" else None,
            zone=data["zone"],
            days=data["days"],
            times=data["times"],
            complete=data["mode"] == "onboarding",
        )
        await state.clear()
        await message.answer(
            "Настройки сохранены. Время: "
            + ", ".join(data["times"])
            + " ("
            + data["zone"]
            + "). Дни: "
            + ", ".join(label for i, label in enumerate(DAYS) if data["days"] & (1 << i)),
            reply_markup=MENU,
        )

    @router.callback_query()
    async def callback(query: CallbackQuery, state: FSMContext, preferences: UserPreferences):
        if not isinstance(query.message, Message):
            await query.answer("Сообщение недоступно. Откройте нужный раздел заново.")
            return
        data = await state.get_data()
        parts = (query.data or "").split(":", 2)
        if (
            len(parts) != 3
            or parts[0] != "u"
            or parts[1] != data.get("token")
            or query.message.message_id != data.get("message_id")
        ):
            await query.answer("Кнопка устарела. Откройте нужный раздел заново.")
            return
        await query.answer()
        action, step = parts[2], await state.get_state()
        message = query.message
        if action == "cancel":
            await cancel(message, state)
        elif step == Wizard.categories.state:
            selected = set(data["selected"])
            if action.startswith("cat:"):
                identity = next(
                    (
                        identity
                        for identity, _ in data["categories"]
                        if identity.replace("-", "") == action[4:]
                    ),
                    None,
                )
                if identity is None:
                    return
                selected.symmetric_difference_update({identity})
                await state.update_data(selected=sorted(selected))
            elif action in {"next", "prev"}:
                await state.update_data(
                    page=max(0, data.get("page", 0) + (1 if action == "next" else -1))
                )
            elif action == "save":
                if data["mode"] == "onboarding":
                    await zone_screen(message, state)
                else:
                    await preferences.save(query.from_user.id, categories=list(selected))
                    await state.clear()
                    await message.answer("Категории сохранены.", reply_markup=MENU)
                return
            await categories_screen(message, state)
        elif step == Wizard.zone.state and action.startswith("zone:"):
            await state.update_data(zone=validate_zone(action[5:]))
            await days_screen(message, state)
        elif step == Wizard.days.state:
            days = data["days"]
            if action.startswith("day:") and action[4:] in [str(i) for i in range(7)]:
                days ^= 1 << int(action[4:])
            elif action == "daily":
                days = 127
            elif action == "save":
                if not days:
                    await message.answer("Выберите хотя бы один день.")
                else:
                    await times_screen(message, state)
                return
            await state.update_data(days=days)
            await days_screen(message, state)
        elif step == Wizard.times.state:
            if action == "save":
                await finish_schedule(message, state, preferences, query.from_user.id)
            elif action.startswith("time:"):
                times = set(data["times"])
                times.symmetric_difference_update({action[5:]})
                await state.update_data(times=sorted(times))
                await times_screen(message, state)
        elif step == Wizard.settings.state:
            if action.startswith("enable:"):
                await preferences.save(query.from_user.id, enabled=action == "enable:1")
                await show_settings(message, state, preferences, query.from_user.id)
            elif action == "delete":
                await screen(
                    message,
                    state,
                    Wizard.delete,
                    "Удалить профиль и все его настройки? Действие необратимо.",
                    [("Подтвердить удаление", "confirm")],
                )
        elif step == Wizard.delete.state and action == "confirm":
            await preferences.delete(query.from_user.id)
            await state.clear()
            await message.answer("Профиль удалён. Для новой регистрации используйте /start.")

    @router.message(Wizard.zone)
    async def zone_input(message: Message, state: FSMContext):
        await state.update_data(zone=validate_zone((message.text or "").strip()))
        await days_screen(message, state)

    @router.message(Wizard.times)
    async def times_input(message: Message, state: FSMContext):
        await state.update_data(times=parse_times(message.text or ""))
        await times_screen(message, state)

    @router.message()
    async def fallback(message: Message):
        await message.answer("Используйте кнопки или команды меню. Для отмены настройки — /cancel.")

    @router.errors()
    async def errors(event: ErrorEvent):
        query = event.update.callback_query
        message = event.update.message or (query.message if query else None)
        if isinstance(event.exception, TelegramBadRequest):
            return True
        text = (
            str(event.exception)
            if isinstance(event.exception, ValueError)
            else "Не удалось сохранить настройки. Повторите действие позже."
        )
        if not isinstance(event.exception, ValueError):
            logging.getLogger(__name__).error(
                "Bot operation failed: %s", type(event.exception).__name__
            )
        if isinstance(message, Message):
            await message.answer(text)
        return True

    return router
