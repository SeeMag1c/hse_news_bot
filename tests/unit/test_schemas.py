import pytest
from pydantic import ValidationError

from app.database.models import SourceType
from app.schemas.sources import SourceCreate


def test_plain_secret_is_rejected():
    with pytest.raises(ValidationError):
        SourceCreate(name="x", url="https://example.com", type=SourceType.api,
                     settings={"api_key": "plaintext"})


def test_env_secret_reference_is_accepted():
    source = SourceCreate(name="x", url="https://example.com", type=SourceType.api,
                          settings={"api_key": "env:NEWS_SECRET_API"})
    assert source.settings["api_key"].startswith("env:")

