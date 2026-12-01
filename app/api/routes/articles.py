import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import asc, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import CollectionLog, NewsArticle
from app.database.session import get_session
from app.schemas.articles import ArticlePage, ArticleRead

router = APIRouter(tags=["articles"])


@router.get("/articles", response_model=ArticlePage)
async def list_articles(
    source_id: uuid.UUID | None = None, category: str | None = None,
    language: str | None = None, status: str | None = None,
    published_from: datetime | None = None, published_to: datetime | None = None,
    collected_from: datetime | None = None, collected_to: datetime | None = None,
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
    sort_by: Literal["collected_at", "published_at"] = "collected_at",
    sort_order: Literal["asc", "desc"] = "desc",
    session: AsyncSession = Depends(get_session),
):
    filters = []
    for column, value in ((NewsArticle.source_id, source_id), (NewsArticle.category, category),
                          (NewsArticle.language, language), (NewsArticle.status, status)):
        if value is not None:
            filters.append(column == value)
    for column, lower, upper in (
        (NewsArticle.published_at, published_from, published_to),
        (NewsArticle.collected_at, collected_from, collected_to),
    ):
        if lower is not None:
            filters.append(column >= lower)
        if upper is not None:
            filters.append(column <= upper)
    total = await session.scalar(select(func.count()).select_from(NewsArticle).where(*filters))
    column = getattr(NewsArticle, sort_by)
    ordering = asc if sort_order == "asc" else desc
    query = select(NewsArticle).where(*filters).order_by(
        ordering(column), ordering(NewsArticle.id)
    ).limit(limit).offset(offset)
    items = (await session.scalars(query)).all()
    return ArticlePage(items=items, total=total or 0, limit=limit, offset=offset)


@router.get("/articles/{article_id}", response_model=ArticleRead)
async def get_article(article_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    article = await session.get(NewsArticle, article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="Article not found")
    return article


@router.get("/collection-logs")
async def list_logs(
    source_id: uuid.UUID | None = None, limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0), session: AsyncSession = Depends(get_session),
):
    query = select(CollectionLog).order_by(CollectionLog.created_at.desc()).limit(limit).offset(offset)
    if source_id:
        query = query.where(CollectionLog.source_id == source_id)
    rows = (await session.scalars(query)).all()
    return [{column.name: getattr(row, column.name) for column in CollectionLog.__table__.columns} for row in rows]

