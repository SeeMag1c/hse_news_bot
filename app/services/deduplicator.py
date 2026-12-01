from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import NewsArticle


class NewsDeduplicator:
    async def insert(self, session: AsyncSession, values: dict) -> bool:
        statement = insert(NewsArticle).values(**values).on_conflict_do_nothing().returning(NewsArticle.id)
        return (await session.execute(statement)).scalar_one_or_none() is not None

