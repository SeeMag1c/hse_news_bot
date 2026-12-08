import pytest

from app.services.user_preferences import parse_times, validate_zone


@pytest.mark.parametrize("value", ["24:00", "9:30", "10:60", "", "10:00,", "aa:bb"])
def test_invalid_times(value):
    with pytest.raises(ValueError):
        parse_times(value)


def test_times_and_timezone():
    assert parse_times("18:30, 09:00, 18:30") == ["09:00", "18:30"]
    assert validate_zone("Europe/Moscow") == "Europe/Moscow"
    with pytest.raises(ValueError):
        validate_zone("Invalid/Timezone")
