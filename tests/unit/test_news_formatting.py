import uuid
from datetime import UTC, datetime

from app.bot.news import format_news
from app.services.personalization import NewsItem


def test_html_and_telegram_length():
    item = NewsItem(
        uuid.uuid4(),
        "<script>&" * 500,
        "&<>'\"" * 2000,
        ("<Категория>",),
        datetime.now(UTC),
        False,
        "Источник & СМИ",
        "https://example.com/",
        (),
    )
    text = format_news(item, "Europe/Moscow")
    assert len(text) < 4000
    assert "<script>" not in text
    assert "&lt;" in text and "&amp;" in text
    assert "Источник &amp; СМИ" in text
    assert str(item.id) not in text


def test_missing_publication_date():
    item = NewsItem(
        uuid.uuid4(),
        "Заголовок",
        "Краткое содержание.",
        ("Наука",),
        datetime(2026, 1, 1, 9, tzinfo=UTC),
        True,
        "СМИ",
        "https://example.com/",
        (),
    )
    text = format_news(item, "Europe/Moscow")
    assert "Дата получения: 01.01.2026 12:00" in text
