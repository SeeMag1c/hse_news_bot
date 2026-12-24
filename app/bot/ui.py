import logging
import secrets
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    ErrorEvent,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from app.bot.layout import (
    BROWSE,
    HELP_BUTTON,
    NEWS,
    PAGE_SIZE,
    SCHEDULE,
    SETTINGS,
    TOPICS,
    Row,
    category_rows,
    grid,
    keyboard,
    render,
)
from app.services.user_preferences import UserPreferences, parse_times, validate_zone

DAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=a), KeyboardButton(text=b)]
        for a, b in [(NEWS, BROWSE), (TOPICS, SCHEDULE), (SETTINGS, HELP_BUTTON)]
    ],
    resize_keyboard=True,
    input_field_placeholder="Новости, темы или расписание",
)
HELP = (
    "📰 Моя лента · /news\nСвежие новости по вашим подпискам.\n\n"
    "🔎 По темам · /topics\nОткрыть одну тему без изменения подписок.\n\n"
    "✨ Мои темы · /categories\nВыбрать, что попадет в ленту.\n\n"
    "🕒 Расписание · /schedule\nНастроить дни и время доставки.\n\n"
    "⚙️ Настройки · /settings\nПроверить подписки или поставить рассылку на паузу.\n\n"
    "/cancel · Выйти без сохранения"
)


class Wizard(StatesGroup):
    categories = State()
    zone = State()
    days = State()
    times = State()
    settings = State()
    delete = State()


async def screen(
    message: Message, state: FSMContext, step: State, text: str, rows: list[Row]
) -> None:
    data = await state.get_data()
    edit = data.get("message_id") == message.message_id
    # Keep the token for rapid taps within a step. Invalidate it on transitions.
    token = (
        data["token"] if edit and await state.get_state() == step.state else secrets.token_hex(4)
    )
    rows.append([("Закрыть" if step == Wizard.settings else "Отмена", "cancel")])
    sent = await render(message, text, keyboard(f"u:{token}", rows), edit=edit)
    await state.set_state(step)
    await state.update_data(token=token, message_id=sent.message_id)


async def categories_screen(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    selected = set(data["selected"])
    catalog = data["categories"]
    page = data.get("page", 0)
    rows = category_rows(catalog, page, selected)
    onboarding = data["mode"] == "onboarding"
    title = "Что вам интересно?" if onboarding else "Мои темы"
    text = f"✨ <b>{title}</b>\nВыбрано {len(selected)} из {len(catalog)}"
    if len(catalog) > PAGE_SIZE:
        text += f"  ·  Страница {page + 1} из {(len(catalog) + PAGE_SIZE - 1) // PAGE_SIZE}"
    if catalog:
        text += "\n\nНажмите на тему, чтобы добавить или убрать ее."
        rows.append([("Выбрать все", "all"), ("Снять все", "none")])
    else:
        text += "\n\nСейчас нет доступных тем. Загляните позже."
    if not selected:
        text += "\nБез тем подборки не приходят."
    save = (
        "К расписанию →"
        if onboarding
        else ("Сохранить выбор" if selected else "Отключить подборки")
    )
    rows.append([(save, "save")])
    await screen(message, state, Wizard.categories, text, rows)


async def zone_screen(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    cities = [
        ("Москва", "Europe/Moscow"),
        ("Калининград", "Europe/Kaliningrad"),
        ("Екатеринбург", "Asia/Yekaterinburg"),
        ("Владивосток", "Asia/Vladivostok"),
    ]
    rows = [[("Оставить текущий пояс", "zone:" + data["zone"])]]
    rows.extend(grid([(name, "zone:" + zone) for name, zone in cities]))
    await screen(
        message,
        state,
        Wizard.zone,
        f"🌍 <b>Часовой пояс</b>  ·  1/3\nСейчас: {escape(data['zone'])}\n\n"
        "Выберите город или отправьте свой пояс, например <code>Asia/Novosibirsk</code>.",
        rows,
    )


async def days_screen(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    rows = grid(
        [
            (("✓ " if data["days"] & (1 << day) else "") + label, f"day:{day}")
            for day, label in enumerate(DAYS)
        ],
        4,
    )
    rows.extend(
        [[("По будням", "weekdays"), ("Ежедневно", "daily")], [("К выбору времени →", "save")]]
    )
    await screen(
        message,
        state,
        Wizard.days,
        "📅 <b>Дни рассылки</b>  ·  2/3\nОтметьте дни, когда хотите получать новости.",
        rows,
    )


async def times_screen(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    times = data["times"]
    rows = grid(
        [
            (("✓ " if value in times else "") + value, "time:" + value)
            for value in sorted(set(times) | {"09:00", "13:00", "18:00", "21:00"})
        ]
    )
    rows.append([("Сохранить расписание", "save")])
    await screen(
        message,
        state,
        Wizard.times,
        f"🕒 <b>Время доставки</b>  ·  3/3\n{escape(data['zone'])}\n"
        f"Выбрано: {', '.join(times) or 'пока ничего'}\n\n"
        "Нажмите на время или отправьте свой список до 8 значений, например <code>09:00, 18:30</code>.",
        rows,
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
            "📰 HSE News Collector\n\nВыберите темы и время доставки. Читать новости можно и вручную через /news."
            if not profile["complete"]
            else "📰 С возвращением!\n\nОткройте «Моя лента» для всех подписок или «По темам» для одной рубрики.",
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
    @router.message(F.text.in_({"Мои категории", TOPICS}))
    async def categories(message: Message, state: FSMContext, preferences: UserPreferences):
        await begin(message, state, preferences, "categories")

    @router.message(Command("schedule"))
    @router.message(F.text.in_({"Расписание", SCHEDULE}))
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
            f"{row['time']} · {', '.join(label for i, label in enumerate(DAYS) if row['days'] & (1 << i))}"
            for row in profile["schedule"]
        ]
        await screen(
            message,
            state,
            Wizard.settings,
            f"⚙️ <b>Настройки</b>\n\n<b>Темы</b>\n{escape(', '.join(selected)[:1000]) or 'Не выбраны'}\n\n"
            f"<b>Рассылка {'включена' if profile['enabled'] else 'выключена'}</b>\n"
            f"{escape(profile['zone'])}\n" + (escape("\n".join(lines)) or "Расписание не задано"),
            [
                [
                    (
                        "Выключить рассылку" if profile["enabled"] else "Включить рассылку",
                        "enable:0" if profile["enabled"] else "enable:1",
                    )
                ],
                [("Удалить профиль", "delete")],
            ],
        )

    @router.message(Command("settings"))
    @router.message(F.text.in_({"Настройки", SETTINGS}))
    async def settings(message: Message, state: FSMContext, preferences: UserPreferences):
        await state.clear()
        await show_settings(message, state, preferences, message.from_user.id)

    @router.message(Command("help"))
    @router.message(F.text.in_({"Помощь", HELP_BUTTON}))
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
        await render(
            message,
            "✅ <b>Расписание сохранено</b>\nВремя: "
            + ", ".join(data["times"])
            + " ("
            + escape(data["zone"])
            + ")\nДни: "
            + ", ".join(label for i, label in enumerate(DAYS) if data["days"] & (1 << i))
            + "\n\n/news · Открыть ленту",
            edit=True,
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
            await state.clear()
            await render(
                message,
                "Настройки закрыты." if step == Wizard.settings.state else "Изменения отменены.",
                edit=True,
            )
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
            elif action in {"all", "none"}:
                await state.update_data(
                    selected=[key for key, _ in data["categories"]] if action == "all" else []
                )
            elif action in {"next", "prev"}:
                await state.update_data(
                    page=max(
                        0,
                        min(
                            (len(data["categories"]) - 1) // PAGE_SIZE,
                            data.get("page", 0) + (1 if action == "next" else -1),
                        ),
                    )
                )
            elif action == "save":
                if data["mode"] == "onboarding":
                    await zone_screen(message, state)
                else:
                    await preferences.save(query.from_user.id, categories=list(selected))
                    await state.clear()
                    names = [name for key, name in data["categories"] if key in selected]
                    await render(
                        message,
                        (
                            "✅ <b>Темы сохранены</b>\n"
                            + escape(", ".join(names)[:650])
                            + "\n\n/news · Открыть ленту"
                        )
                        if names
                        else "Подборки отключены. Выбрать темы снова: /categories",
                        edit=True,
                    )
                return
            await categories_screen(message, state)
        elif step == Wizard.zone.state and action.startswith("zone:"):
            await state.update_data(zone=validate_zone(action[5:]))
            await days_screen(message, state)
        elif step == Wizard.days.state:
            days = data["days"]
            if action.startswith("day:") and action[4:] in [str(i) for i in range(7)]:
                days ^= 1 << int(action[4:])
            elif action == "weekdays":
                days = 31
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
                if len(times) > 8:
                    await message.answer(
                        "Можно выбрать до 8 отправок. Снимите отметку с лишнего времени."
                    )
                    return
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
                    [[("Подтвердить удаление", "confirm")]],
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
