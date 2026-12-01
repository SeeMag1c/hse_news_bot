from datetime import UTC

from app.schemas.articles import RawArticle
from app.services.normalizer import NewsNormalizer


def test_normalizes_text_url_and_date():
    result = NewsNormalizer().normalize(RawArticle(
        title=" <b> News\t title </b> ", url="HTTPS://Example.COM:443/a//b?utm_source=x&z=2#part",
        description="<p>Hello&nbsp; world</p>", published_at="2024-01-01T03:00:00+03:00",
    ))
    assert result["title"] == "News title"
    assert result["canonical_url"] == "https://example.com/a/b?z=2"
    assert result["description"] == "Hello world"
    assert result["published_at"].tzinfo == UTC
    assert result["published_at"].hour == 0
    assert len(result["content_hash"]) == 64


def test_optional_fields_are_allowed():
    result = NewsNormalizer().normalize(RawArticle(title="Valid", url="https://example.com/x"))
    assert result["author"] is None
    assert result["content"] is None

