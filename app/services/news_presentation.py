import html
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.services.personalization import NewsItem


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

    def render() -> str:
        title, summary, categories = [html.escape(value) for value in values]
        topics = f"🏷 {categories}\n" if categories else ""
        return (
            f"<b>{title}</b>\n\n{summary}\n\n"
            f"{topics}<b>{clipped(item.source, 255)}</b>\n"
            f"<i>{label}: {item.published_at.astimezone(timezone):%d.%m.%Y %H:%M} ({html.escape(timezone.key)})</i>"
        )

    while len(render()) > 3800:
        index = max(range(3), key=lambda i: len(html.escape(values[i])))
        values[index] = values[index][: max(1, len(values[index]) // 2)] + "…"
    return render()
