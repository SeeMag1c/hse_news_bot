from unittest.mock import AsyncMock

from app.scheduler.worker import TelegramMessenger


async def test_delivery_button_contains_russian_text_and_original_url():
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 123
    url = "https://example.com/news"

    message_id = await TelegramMessenger(bot).send(42, "Новость", url)

    assert message_id == 123
    bot.send_message.assert_awaited_once()
    button = bot.send_message.call_args.kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.text == "Читать оригинал"
    assert button.url == url
