import re

from app.schemas.sources import ALLOWED_CATEGORIES

CATEGORY_WORDS = {
    "technology": ("technology", "software", "ai", "технолог", "искусственн"),
    "science": ("science", "research", "учен", "исследован"),
    "sports": ("sport", "match", "спорт", "матч"),
    "economy": ("econom", "inflation", "эконом", "инфляц"),
    "politics": ("politic", "election", "полит", "выбор"),
    "culture": ("culture", "film", "культур", "кино"),
    "business": ("business", "company", "бизнес", "компан"),
    "society": ("society", "education", "обществ", "образован"),
}


class NewsClassifier:
    def classify(self, data: dict, *, source_language: str | None, source_category: str | None) -> dict:
        if not data.get("language"):
            text = f"{data.get('title', '')} {data.get('description', '')}"
            cyrillic = len(re.findall(r"[а-яё]", text.lower()))
            latin = len(re.findall(r"[a-z]", text.lower()))
            data["language"] = "ru" if cyrillic > latin else ("en" if latin else None)
        data["language"] = source_language or data.get("language")
        if source_category in ALLOWED_CATEGORIES:
            data["category"] = source_category
        elif data.get("category") not in ALLOWED_CATEGORIES:
            haystack = f"{data.get('title', '')} {data.get('description', '')}".casefold()
            data["category"] = next(
                (cat for cat, words in CATEGORY_WORDS.items() if any(w in haystack for w in words)),
                "uncategorized",
            )
        return data

