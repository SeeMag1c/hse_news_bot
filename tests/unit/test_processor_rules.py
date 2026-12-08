import pytest

from app.ai.contracts import AIError
from app.services.normalizer import NewsNormalizer
from app.services.processor_rules import validate_summary


def test_removes_technical_markup():
    assert (
        NewsNormalizer.text(
            "<script>tracking()</script><style>x</style><p>Новость</p><nav>Меню</nav>"
        )
        == "Новость"
    )


def test_grounded_summary():
    original = "В Москве открыли парк. Посетители пришли утром. Работы завершены."
    assert validate_summary("В Москве открыли парк. Посетители пришли утром.", original, 200)


@pytest.mark.parametrize(
    "summary",
    [
        "Одна фраза.",
        "A park opened. People came.",
        "В Москве открыли парк. Пришли сто тысяч человек.",
    ],
)
def test_invalid_summary(summary):
    with pytest.raises(AIError):
        validate_summary(summary, "В Москве открыли парк. Посетители пришли утром.", 200)
