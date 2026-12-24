from uuid import uuid4

from app.bot.layout import category_rows, keyboard


def test_pagination_long_names_and_callback_limits():
    catalog = [(str(uuid4()), "Мир") for _ in range(8)]
    catalog.append((str(uuid4()), "Важная тема " * 18))
    first = category_rows(catalog, 0, set())
    assert len(first) == 5
    assert first[-1][0][1] == "next"
    last = category_rows(catalog, 1, {catalog[-1][0]})
    assert last[-1][0][1] == "prev"
    button = keyboard("u:01234567", last).inline_keyboard[0][0]
    assert button.text.startswith("✅") and button.text.endswith("…")
    assert len(button.callback_data.encode()) <= 64
    assert category_rows(catalog, 1)[-1][0][1] == "categories:0"
    assert category_rows([], 0) == []
