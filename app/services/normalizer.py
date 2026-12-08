import hashlib
import re
import unicodedata
from datetime import UTC, datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from dateutil import parser as date_parser

from app.schemas.articles import RawArticle

TRACKING_PARAMS = {"fbclid", "gclid", "yclid", "mc_cid", "mc_eid", "ref", "referrer"}


class NewsNormalizer:
    MAX_DESCRIPTION = 10_000
    MAX_CONTENT = 2_000_000

    @staticmethod
    def text(value: str | None, max_length: int | None = None) -> str | None:
        if not value:
            return None
        soup = BeautifulSoup(value, "html.parser")
        for node in soup(["script", "style", "noscript", "iframe", "nav", "footer"]):
            node.decompose()
        clean = soup.get_text(" ")
        clean = unicodedata.normalize("NFKC", clean)
        clean = "".join(ch for ch in clean if ch.isprintable()).strip()
        clean = re.sub(r"\s+", " ", clean)
        if not clean:
            return None
        return clean[:max_length] if max_length else clean

    @staticmethod
    def url(value: str) -> str:
        parsed = urlsplit(value.strip())
        host = (parsed.hostname or "").lower()
        port = parsed.port
        netloc = host
        if port and not ((parsed.scheme == "http" and port == 80) or (parsed.scheme == "https" and port == 443)):
            netloc = f"{host}:{port}"
        query = urlencode(sorted(
            (key, val) for key, val in parse_qsl(parsed.query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in TRACKING_PARAMS
        ))
        path = re.sub(r"/{2,}", "/", parsed.path) or "/"
        return urlunsplit((parsed.scheme.lower(), netloc, path, query, ""))

    @staticmethod
    def date(value: datetime | str | None) -> datetime | None:
        if value is None:
            return None
        parsed = date_parser.parse(value) if isinstance(value, str) else value
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

    def normalize(self, raw: RawArticle) -> dict:
        title = self.text(raw.title, 1000)
        if not title:
            raise ValueError("Article title is empty after normalization")
        original_url = raw.url.strip()
        canonical_url = self.url(raw.canonical_url or original_url)
        description = self.text(raw.description, self.MAX_DESCRIPTION)
        content = self.text(raw.content, self.MAX_CONTENT)
        hash_material = content or description or title
        return {
            "external_id": self.text(raw.external_id, 1024), "title": title,
            "url": original_url, "canonical_url": canonical_url,
            "description": description, "content": content,
            "author": self.text(raw.author, 500), "published_at": self.date(raw.published_at),
            "language": self.text(raw.language, 16), "category": self.text(raw.category, 32),
            "image_url": self.url(raw.image_url) if raw.image_url else None,
            "content_hash": hashlib.sha256(hash_material.casefold().encode()).hexdigest(),
        }

