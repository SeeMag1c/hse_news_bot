import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import require_api_key
from app.database.models import CollectionLog, LogStatus, NewsSource
from app.database.session import get_session
from app.schemas.sources import CollectionAccepted, SourceCreate, SourceRead, SourceUpdate
from app.utils.security import UnsafeURLError, validate_public_url

router = APIRouter(prefix="/sources", tags=["sources"])


async def source_or_404(
    source_id: uuid.UUID, session: AsyncSession, *, for_update: bool = False
) -> NewsSource:
    source = await session.get(NewsSource, source_id, with_for_update=for_update)
    if source is None:
        raise HTTPException(status_code=404, detail="Source not found")
    return source


@router.get("", response_model=list[SourceRead])
async def list_sources(
    active: bool | None = None, limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0), session: AsyncSession = Depends(get_session),
):
    query = select(NewsSource).order_by(NewsSource.created_at.desc()).limit(limit).offset(offset)
    if active is not None:
        query = query.where(NewsSource.is_active == active)
    return (await session.scalars(query)).all()


@router.post("", response_model=SourceRead, status_code=201, dependencies=[Depends(require_api_key)])
async def create_source(payload: SourceCreate, session: AsyncSession = Depends(get_session)):
    try:
        await validate_public_url(str(payload.url))
    except UnsafeURLError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    source = NewsSource(**payload.model_dump(mode="json"))
    session.add(source)
    await session.commit()
    await session.refresh(source)
    return source


@router.get("/{source_id}", response_model=SourceRead)
async def get_source(source_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    return await source_or_404(source_id, session)


@router.patch("/{source_id}", response_model=SourceRead, dependencies=[Depends(require_api_key)])
async def update_source(
    source_id: uuid.UUID, payload: SourceUpdate, session: AsyncSession = Depends(get_session)
):
    values = payload.model_dump(exclude_unset=True, mode="json")
    if "url" in values:
        try:
            await validate_public_url(values["url"])
        except UnsafeURLError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    source = await source_or_404(source_id, session, for_update=True)
    source.configure_feed(values.pop("url", source.url), payload.type or source.type)
    values.pop("type", None)
    for key, value in values.items():
        setattr(source, key, value)
    await session.commit()
    await session.refresh(source)
    return source


@router.delete("/{source_id}", status_code=204, dependencies=[Depends(require_api_key)])
async def disable_source(source_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    source = await source_or_404(source_id, session)
    source.is_active = False
    await session.commit()


@router.post(
    "/{source_id}/collect", response_model=CollectionAccepted,
    status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_api_key)],
)
async def collect_source(source_id: uuid.UUID, session: AsyncSession = Depends(get_session)):
    source = await source_or_404(source_id, session)
    if not source.is_active:
        raise HTTPException(status_code=409, detail="Source is disabled")
    operation = CollectionLog(source_id=source_id, status=LogStatus.queued)
    session.add(operation)
    await session.commit()
    await session.refresh(operation)
    return CollectionAccepted(operation_id=operation.id)

