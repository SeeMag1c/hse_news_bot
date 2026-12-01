import json
from typing import Any

from app.collectors.base import BaseCollector, FetchResult
from app.schemas.articles import RawArticle
from app.schemas.sources import resolve_env_refs


def get_path(data: Any, path: str | None, default: Any = None) -> Any:
    if not path:
        return data
    current = data
    for part in path.split("."):
        if isinstance(current, list) and part.isdigit():
            current = current[int(part)]
        elif isinstance(current, dict):
            current = current.get(part, default)
        else:
            return default
    return current


class APICollector(BaseCollector):
    def request_params(self) -> dict[str, Any]:
        return resolve_env_refs(self.source.settings.get("params", {}))

    async def fetch(self) -> FetchResult:
        # Resolve references only at request time; persisted JSON never contains the secret.
        original = self.source.settings
        self.source.settings = resolve_env_refs(original)
        try:
            auth = self.source.settings.get("auth", {})
            if auth.get("type") == "bearer":
                self.source.settings.setdefault("headers", {})["Authorization"] = (
                    f"Bearer {auth['value']}"
                )
            elif auth.get("type") == "api_key":
                target = auth.get("in", "header")
                bucket = "headers" if target == "header" else "params"
                self.source.settings.setdefault(bucket, {})[auth["name"]] = auth["value"]
            return await super().fetch()
        finally:
            self.source.settings = original

    async def parse(self, result: FetchResult) -> list[RawArticle]:
        data = json.loads(result.content)
        settings = self.source.settings
        items = get_path(data, settings.get("items_path"))
        if not isinstance(items, list):
            raise ValueError("Configured API items_path is not a list")
        mapping = settings.get("field_mapping", {})
        output = []
        for item in items:
            values = {field: get_path(item, path) for field, path in mapping.items()}
            if values.get("title") and values.get("url"):
                output.append(RawArticle(**values))
        return output

