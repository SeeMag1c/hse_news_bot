import logging

from fastapi import FastAPI

from app.api.routes import articles, health, sources
from app.config import get_settings

settings = get_settings()
logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")

app = FastAPI(title="News Collector", version="1.0.0")
app.include_router(sources.router, prefix="/api/v1")
app.include_router(articles.router, prefix="/api/v1")
app.include_router(health.router)

