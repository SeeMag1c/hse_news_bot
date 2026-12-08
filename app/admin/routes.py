import asyncio
import uuid
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.admin import auth
from app.collectors.base import NotModified
from app.collectors.rss import RSSCollector
from app.config import get_settings
from app.database.models import (
    Admin,
    ArticleStatus,
    AuditLog,
    Category,
    CollectionLog,
    DeliveryJob,
    LogStatus,
    NewsArticle,
    NewsSource,
    SourceType,
    TaskLog,
    User,
)
from app.database.session import get_session
from app.schemas.sources import SourceCreate
from app.utils.security import UnsafeURLError, validate_public_url

router = APIRouter(prefix="/admin", include_in_schema=False)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def parse_identity(value) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        raise HTTPException(422, "Некорректная запись. Обновите страницу.") from None


def render(request, name, **values):
    response = templates.TemplateResponse(request=request, name=name, context=values)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
    )
    return response


def cookie(response, token):
    response.set_cookie(
        auth.COOKIE,
        token,
        max_age=28800,
        httponly=True,
        secure=get_settings().admin_cookie_secure,
        samesite="strict",
        path="/admin",
    )


async def form(request, db, protected=True):
    if int(request.headers.get("content-length", "0")) > 262144:
        raise HTTPException(413, "Слишком большая форма.")
    admin, row = (
        await auth.require_admin(request, db)
        if protected
        else (None, await auth.session(request, db))
    )
    data = await request.form(max_fields=30, max_files=0)
    auth.csrf(row, str(data.get("csrf", "")))
    return admin, row, data


@router.get("/login")
async def login(request: Request, db: AsyncSession = Depends(get_session)):
    row = await auth.session(request, db)
    if row and row.admin_id:
        admin = await db.get(Admin, row.admin_id)
        if admin and admin.is_active:
            return RedirectResponse("/admin/", 303)
    token = None
    if row is None:
        token, row = auth.new_session()
        db.add(row)
        await db.commit()
    response = render(request, "login.html", csrf=row.csrf_token, error=None)
    if token:
        cookie(response, token)
    return response


@router.post("/login")
async def sign_in(request: Request, db: AsyncSession = Depends(get_session)):
    _, row, data = await form(request, db, protected=False)
    admin = await auth.verify_login(
        db, request, str(data.get("login", ""))[:128], str(data.get("password", ""))
    )
    if admin is None:
        response = render(
            request, "login.html", csrf=row.csrf_token, error="Неверный логин или пароль."
        )
        response.status_code = 401
        return response
    await db.delete(row)
    token, new = auth.new_session(admin.id)
    db.add(new)
    db.add(AuditLog(admin_id=admin.id, action="login"))
    await db.commit()
    response = RedirectResponse("/admin/", 303)
    cookie(response, token)
    return response


@router.post("/logout")
async def logout(request: Request, db: AsyncSession = Depends(get_session)):
    admin, row, _ = await form(request, db)
    await db.delete(row)
    db.add(AuditLog(admin_id=admin.id, action="logout"))
    await db.commit()
    response = RedirectResponse("/admin/login", 303)
    response.delete_cookie(auth.COOKIE, path="/admin")
    return response


@router.get("/")
async def dashboard(request: Request, db: AsyncSession = Depends(get_session)):
    _, row = await auth.require_admin(request, db)
    metrics = {}
    queries = [
        ("Зарегистрированные пользователи", select(func.count()).select_from(User)),
        (
            "Активные RSS-источники",
            select(func.count())
            .select_from(NewsSource)
            .where(NewsSource.is_active, NewsSource.type == SourceType.rss),
        ),
        ("Все публикации", select(func.count()).select_from(NewsArticle)),
        (
            "Обработанные публикации",
            select(func.count())
            .select_from(NewsArticle)
            .where(NewsArticle.status == ArticleStatus.processed),
        ),
        (
            "Выполненные рассылки",
            select(func.count()).select_from(DeliveryJob).where(DeliveryJob.status == "sent"),
        ),
        (
            "Ошибки фоновых задач",
            select(func.count()).select_from(TaskLog).where(TaskLog.status == "failed"),
        ),
    ]
    for label, query in queries:
        metrics[label] = await db.scalar(query)
    return render(request, "dashboard.html", csrf=row.csrf_token, metrics=metrics)


@router.get("/sources")
async def sources(request: Request, page: int = 0, db: AsyncSession = Depends(get_session)):
    _, row = await auth.require_admin(request, db)
    page = max(0, page)
    items = list(
        await db.scalars(
            select(NewsSource)
            .where(NewsSource.type == SourceType.rss)
            .order_by(NewsSource.created_at.desc(), NewsSource.id)
            .offset(page * 25)
            .limit(26)
        )
    )
    return render(
        request,
        "sources.html",
        csrf=row.csrf_token,
        items=items[:25],
        page=page,
        more=len(items) > 25,
    )


@router.get("/sources/edit")
async def source_form(
    request: Request, id: uuid.UUID | None = None, db: AsyncSession = Depends(get_session)
):
    _, row = await auth.require_admin(request, db)
    item = await source(db, id) if id else None
    return render(request, "source_form.html", csrf=row.csrf_token, item=item)


async def source(db, identity):
    item = await db.get(NewsSource, identity)
    if item is None or item.type != SourceType.rss:
        raise HTTPException(404, "RSS-источник не найден.")
    return item


async def commit(db):
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, "Запись с таким кодом уже существует.") from None


@router.post("/sources/save")
async def save_source(request: Request, db: AsyncSession = Depends(get_session)):
    admin, _, data = await form(request, db)
    try:
        payload = SourceCreate(
            name=data.get("name"),
            url=data.get("url"),
            type=SourceType.rss,
            check_interval_minutes=data.get("interval"),
            is_active=data.get("active") == "on",
        )
        await validate_public_url(str(payload.url))
    except (ValidationError, UnsafeURLError, ValueError):
        raise HTTPException(
            422, "Проверьте название, публичный HTTP(S)-адрес и интервал от 1 до 10080 минут."
        ) from None
    item = (
        await source(db, parse_identity(data["id"]))
        if data.get("id")
        else NewsSource(id=uuid.uuid4(), type=SourceType.rss)
    )
    changed = item.url != str(payload.url)
    item.name, item.url = payload.name, str(payload.url)
    item.check_interval_minutes, item.is_active = payload.check_interval_minutes, payload.is_active
    if changed:
        item.etag, item.last_modified, item.last_checked_at = None, None, None
    db.add(item)
    db.add(AuditLog(admin_id=admin.id, action="source_save", target_id=item.id))
    await commit(db)
    return RedirectResponse("/admin/sources", 303)


@router.post("/sources/{identity}/{action}")
async def source_action(
    identity: uuid.UUID, action: str, request: Request, db: AsyncSession = Depends(get_session)
):
    admin, row, _ = await form(request, db)
    item = await source(db, identity)
    if action == "check":
        settings = get_settings()
        await db.commit()
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                collector = RSSCollector(
                    item,
                    client,
                    settings.model_copy(update={"http_retries": 0, "http_timeout_seconds": 10}),
                    asyncio.Semaphore(1),
                )
                async with asyncio.timeout(12):
                    await collector.collect()
            message = "Источник доступен. Лента RSS/Atom разобрана."
        except NotModified:
            message = "Источник доступен. Новых изменений нет."
        except Exception:
            message = "Проверка не удалась. Проверьте адрес, доступность и правила robots.txt."
        db.add(AuditLog(admin_id=admin.id, action="source_check", target_id=item.id))
        await db.commit()
        return render(request, "result.html", csrf=row.csrf_token, message=message)
    if action == "collect":
        if not item.is_active:
            raise HTTPException(409, "Сначала включите источник.")
        db.add(CollectionLog(source_id=item.id, status=LogStatus.queued))
    elif action == "toggle":
        item.is_active = not item.is_active
    elif action == "archive":
        item.is_active = False
    else:
        raise HTTPException(404, "Действие не найдено.")
    db.add(AuditLog(admin_id=admin.id, action="source_" + action, target_id=item.id))
    await commit(db)
    return RedirectResponse("/admin/sources", 303)


@router.get("/sources/{identity}/errors")
async def source_errors(
    identity: uuid.UUID, request: Request, db: AsyncSession = Depends(get_session)
):
    _, row = await auth.require_admin(request, db)
    item = await source(db, identity)
    logs = list(
        await db.scalars(
            select(CollectionLog)
            .where(CollectionLog.source_id == item.id)
            .order_by(CollectionLog.created_at.desc())
            .limit(50)
        )
    )
    return render(request, "errors.html", csrf=row.csrf_token, item=item, logs=logs)


@router.get("/categories")
async def categories(request: Request, db: AsyncSession = Depends(get_session)):
    _, row = await auth.require_admin(request, db)
    items = list(
        await db.scalars(select(Category).order_by(Category.sort_order, Category.name, Category.id))
    )
    return render(request, "categories.html", csrf=row.csrf_token, items=items)


@router.post("/categories/save")
async def save_category(request: Request, db: AsyncSession = Depends(get_session)):
    admin, _, data = await form(request, db)
    import re

    name, code = str(data.get("name", "")).strip(), str(data.get("code", "")).strip()
    try:
        order = int(data.get("order", "0"))
        if (
            not 1 <= len(name) <= 255
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code)
            or not -100000 <= order <= 100000
        ):
            raise ValueError
    except ValueError:
        raise HTTPException(
            422, "Проверьте название, код латиницей и порядок от -100000 до 100000."
        ) from None
    item = (
        await db.get(Category, parse_identity(data["id"]))
        if data.get("id")
        else Category(id=uuid.uuid4())
    )
    if item is None:
        raise HTTPException(404, "Категория не найдена.")
    if data.get("id") and code != item.code:
        raise HTTPException(422, "Код существующей категории менять нельзя.")
    item.name, item.code, item.sort_order, item.is_active = (
        name,
        code,
        order,
        data.get("active") == "on",
    )
    db.add(item)
    db.add(AuditLog(admin_id=admin.id, action="category_save", target_id=item.id))
    await commit(db)
    return RedirectResponse("/admin/categories", 303)
