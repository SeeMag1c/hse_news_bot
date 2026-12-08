import re

from pydantic import BaseModel, Field

from app.ai.contracts import AIError
from app.services.normalizer import NewsNormalizer


class ProcessorOptions(BaseModel):
    summary_max_chars: int = Field(default=600, ge=100, le=5000)
    candidate_limit: int = Field(default=5, ge=1, le=20)
    candidate_window_hours: int = Field(default=48, ge=1, le=168)
    max_attempts: int = Field(default=5, ge=1, le=20)
    batch_size: int = Field(default=20, ge=1, le=100)


def words(title: str) -> set[str]:
    return {word for word in re.findall(r"[\w]+", title.casefold()) if len(word) >= 4}


def validate_summary(value: str, original: str, limit: int) -> str:
    """Conservative grounding: only source sentences, never generated factual additions."""
    clean = NewsNormalizer.text(value) or ""
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", clean) if s.strip()]
    source = {s.strip().casefold() for s in re.split(r"(?<=[.!?])\s+", NewsNormalizer.text(original) or "") if s.strip()}
    if not 2 <= len(sentences) <= 4 or len(clean) > limit:
        raise AIError("invalid_summary_length")
    if not re.search(r"[А-Яа-яЁё]", clean) or len(re.findall(r"[А-Яа-яЁё]", clean)) < len(
        re.findall(r"[A-Za-z]", clean)
    ):
        raise AIError("summary_not_russian")
    if any(sentence.casefold() not in source for sentence in sentences):
        raise AIError("summary_not_grounded")
    return clean
