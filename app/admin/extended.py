import asyncio
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import ValidationError
from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.admin import auth
from app.admin.controls import TASK_LABELS, TASKS, SystemValues
from app.admin.routes import commit, form, parse_identity, render
from app.ai.client import AIClient
from app.ai.contracts import AIError, Options, Task
from app.ai.endpoint import checked_endpoint
from app.ai.prompts import DEFAULTS, append_prompt, restore_prompts
from app.ai.secrets import KeyCipher
from app.ai.storage import AIStore
from app.database.models import (
    AIConfiguration,
    AIProfile,
    AIPrompt,
    AIRequest,
    ArticleProcessing,
    ArticleStatus,
    AuditLog,
    Category,
    CollectionLog,
    DeliveryHistory,
    DeliveryJob,
    NewsArticle,
    NewsCategory,
    NewsSource,
    SystemSetting,
    TaskLog,
    User,
    UserCategory,
    UserSchedule,
)
from app.database.repositories.storage import SettingsRepository
from app.database.session import get_session
from app.services.news_processor import NewsProcessor
from app.services.processor_rules import ProcessorOptions

router = APIRouter(prefix="/admin", include_in_schema=False)


async def finish(db, admin, action, target=None, location="/admin/"):
    db.add(AuditLog(admin_id=admin.id, action=action, target_id=target))
    await commit(db)
    return RedirectResponse(location, 303)


@router.get("/ai")
async def ai_settings(request: Request, db: AsyncSession = Depends(get_session)):
    _, row = await auth.require_admin(request, db)
    profiles = []
    for task in Task:
        profile = await db.get(AIProfile, task)
        config = await db.get(AIConfiguration, profile.configuration_id) if profile else None
        profiles.append(
            (
                task.value,
                TASK_LABELS[task.value],
                config,
                Options.model_validate(profile.options) if profile else Options(),
                bool(profile and (profile.encrypted_key or config.secret_ref)),
            )
        )
    return render(request, "ai.html", csrf=row.csrf_token, profiles=profiles)


@router.post("/ai/{task}/save")
async def ai_save(task: Task, request: Request, db: AsyncSession = Depends(get_session)):
    admin, _, data = await form(request, db)
    try:
        options = Options.model_validate(
            {key: data[key] for key in Options.model_fields if key in data and data[key] != ""}
        )
        model = str(data.get("model", "")).strip()
        base_url = str(data.get("base_url", "")).strip()
        if not model or len(model) > 128:
            raise ValueError
        await checked_endpoint(base_url)
        encrypted = KeyCipher().encrypt(str(data["api_key"])) if data.get("api_key") else None
    except (ValueError, AIError):
        raise HTTPException(
            422, "Проверьте публичный HTTPS-адрес, модель, параметры и мастер-ключ шифрования."
        ) from None
    await db.execute(text("SELECT pg_advisory_xact_lock(813950)"))
    profile = await db.get(AIProfile, task)
    config = await db.scalar(
        select(AIConfiguration).where(AIConfiguration.name == "admin_" + task.value)
    )
    if config is None:
        config = AIConfiguration(
            id=uuid.uuid4(),
            name="admin_" + task.value,
            base_url=base_url,
            model=model,
            secret_ref="env:UNUSED",  # noqa: S106
        )
        db.add(config)
        await db.flush()
    if profile is None:
        if encrypted is None:
            raise HTTPException(422, "Для нового назначения укажите API-ключ.")
        profile = AIProfile(task=task, configuration_id=config.id)
        db.add(profile)
    elif profile.configuration_id != config.id:
        previous = await db.get(AIConfiguration, profile.configuration_id)
        config.secret_ref = previous.secret_ref
    config.base_url, config.model, config.is_active = base_url, model, True
    profile.configuration_id, profile.options = config.id, options.model_dump()
    if encrypted:
        profile.encrypted_key = encrypted
    await restore_prompts(db)
    return await finish(db, admin, "ai_configuration_save", config.id, "/admin/ai")


@router.post("/ai/{task}/check")
async def ai_check(task: Task, request: Request, db: AsyncSession = Depends(get_session)):
    admin, row, data = await form(request, db)
    if data.get("confirm") != "on":
        raise HTTPException(422, "Подтвердите тестовый запрос. Провайдер может тарифицировать его.")
    client = AIClient(AIStore(async_sessionmaker(db.bind, expire_on_commit=False)))
    await db.commit()
    try:
        async with asyncio.timeout(15):
            await client.check_connection(task, allow_test_request=True)
        message = "Подключение работает, ответ прошёл проверку."
    except AIError as exc:
        if exc.retry_after:
            message = f"Проверка отложена. Повторите через {exc.retry_after} с ({exc.code})."
        else:
            message = "Проверка не удалась. Проверьте конфигурацию и журнал ИИ."
    except Exception:
        message = "Проверка не удалась. Проверьте конфигурацию и журнал ИИ."
    await finish(db, admin, "ai_connection_check")
    return render(request, "result.html", csrf=row.csrf_token, message=message)


@router.get("/prompts")
async def prompts(
    request: Request, task: Task = Task.classification, db: AsyncSession = Depends(get_session)
):
    _, row = await auth.require_admin(request, db)
    items = list(
        await db.scalars(
            select(AIPrompt)
            .where(AIPrompt.name == task)
            .order_by(AIPrompt.version.desc())
            .limit(50)
        )
    )
    return render(
        request,
        "prompts.html",
        csrf=row.csrf_token,
        items=items,
        task=task.value,
        labels=TASK_LABELS,
        default=DEFAULTS[task],
    )


@router.post("/prompts/{task}")
async def prompt_save(task: Task, request: Request, db: AsyncSession = Depends(get_session)):
    admin, _, data = await form(request, db)
    content = (
        DEFAULTS[task] if data.get("restore") == "yes" else str(data.get("content", "")).strip()
    )
    if not 1 <= len(content) <= 12000:
        raise HTTPException(422, "Промпт должен содержать от 1 до 12000 символов.")
    item = await append_prompt(db, task, content)
    return await finish(
        db,
        admin,
        "prompt_restore" if data.get("restore") else "prompt_save",
        item.id,
        "/admin/prompts?task=" + task.value,
    )


@router.get("/scheduler")
async def scheduler(request: Request, db: AsyncSession = Depends(get_session)):
    _, row = await auth.require_admin(request, db)
    values = dict((await db.execute(select(SystemSetting.key, SystemSetting.value))).all())
    logs = list(await db.scalars(select(TaskLog).order_by(TaskLog.created_at.desc()).limit(50)))
    return render(
        request,
        "scheduler.html",
        csrf=row.csrf_token,
        tasks=TASKS,
        values=values,
        enabled=values.get("scheduler_enabled", {}),
        logs=logs,
    )


@router.post("/scheduler/{name}")
async def schedule_save(name: str, request: Request, db: AsyncSession = Depends(get_session)):
    admin, _, data = await form(request, db)
    if name not in TASKS:
        raise HTTPException(404, "Задача не найдена.")
    if data.get("action") == "run":
        db.add(TaskLog(task_type="manual:" + name, status="queued", attempts=0))
    else:
        await db.execute(text("SELECT pg_advisory_xact_lock(813951)"))
        row = await db.scalar(select(SystemSetting).where(SystemSetting.key == "scheduler_enabled"))
        enabled = dict(row.value) if row else {}
        enabled[name] = data.get("enabled") == "on"
        repository = SettingsRepository(db)
        if TASKS[name][1]:
            try:
                interval = int(data.get("interval", "0"))
                if not 1 <= interval <= (3600 if name == "manual-collection" else 1440):
                    raise ValueError
            except ValueError:
                raise HTTPException(422, "Недопустимый интервал.") from None
            await repository.set(TASKS[name][1], interval)
        await repository.set("scheduler_enabled", enabled)
    return await finish(
        db, admin, "scheduler_" + str(data.get("action", "save")), location="/admin/scheduler"
    )


@router.get("/news")
async def news(
    request: Request,
    q: str = "",
    status: str = "",
    source: str = "",
    category: str = "",
    page: int = 0,
    db: AsyncSession = Depends(get_session),
):
    _, row = await auth.require_admin(request, db)
    query = select(NewsArticle)
    if q:
        query = query.where(
            or_(
                NewsArticle.title.icontains(q[:200], autoescape=True),
                NewsArticle.content.icontains(q[:200], autoescape=True),
            )
        )
    if status in {value.value for value in ArticleStatus}:
        query = query.where(NewsArticle.status == ArticleStatus(status))
    if source:
        query = query.where(NewsArticle.source_id == parse_identity(source))
    if category:
        query = query.where(
            NewsArticle.id.in_(
                select(NewsCategory.article_id).where(
                    NewsCategory.category_id == parse_identity(category)
                )
            )
        )
    page = max(0, page)
    items = list(
        await db.scalars(
            query.order_by(NewsArticle.collected_at.desc(), NewsArticle.id)
            .offset(page * 25)
            .limit(26)
        )
    )
    return render(
        request,
        "news.html",
        csrf=row.csrf_token,
        items=items[:25],
        page=page,
        more=len(items) > 25,
        q=q,
        status=status,
        source=source,
        category=category,
        sources=list(await db.scalars(select(NewsSource).order_by(NewsSource.name))),
        categories=list(
            await db.scalars(select(Category).order_by(Category.sort_order, Category.name))
        ),
    )


@router.get("/news/{identity}")
async def news_detail(
    identity: uuid.UUID, request: Request, db: AsyncSession = Depends(get_session)
):
    _, row = await auth.require_admin(request, db)
    item = await db.get(NewsArticle, identity)
    if item is None:
        raise HTTPException(404, "Публикация не найдена.")
    categories = list(
        await db.scalars(
            select(Category.name).join(NewsCategory).where(NewsCategory.article_id == identity)
        )
    )
    group = (
        list(
            await db.scalars(
                select(NewsArticle).where(NewsArticle.group_id == item.group_id).limit(100)
            )
        )
        if item.group_id
        else []
    )
    return render(
        request,
        "news_detail.html",
        csrf=row.csrf_token,
        item=item,
        categories=categories,
        group=group,
    )


@router.post("/news/{identity}/{action}")
async def news_action(
    identity: uuid.UUID, action: str, request: Request, db: AsyncSession = Depends(get_session)
):
    admin, _, _ = await form(request, db)
    item = await db.get(NewsArticle, identity)
    if item is None:
        raise HTTPException(404, "Публикация не найдена.")
    if action == "retry":
        await db.commit()
        processor = NewsProcessor(
            async_sessionmaker(db.bind, expire_on_commit=False),
            AIClient(AIStore(async_sessionmaker(db.bind, expire_on_commit=False))),
        )
        if not await processor.retry(identity, force=True):
            raise HTTPException(409, "Публикация сейчас обрабатывается.")
    elif action == "exclude":
        item.is_excluded = not item.is_excluded
    else:
        raise HTTPException(404, "Действие не найдено.")
    return await finish(db, admin, "news_" + action, identity, "/admin/news/" + str(identity))


@router.get("/users")
async def users(request: Request, page: int = 0, db: AsyncSession = Depends(get_session)):
    _, row = await auth.require_admin(request, db)
    page = max(0, page)
    items = list(
        await db.scalars(
            select(User).order_by(User.created_at.desc(), User.id).offset(page * 25).limit(26)
        )
    )
    return render(
        request,
        "users.html",
        csrf=row.csrf_token,
        items=items[:25],
        page=page,
        more=len(items) > 25,
    )


@router.get("/users/{identity}")
async def user_detail(
    identity: uuid.UUID, request: Request, db: AsyncSession = Depends(get_session)
):
    _, row = await auth.require_admin(request, db)
    user = await db.get(User, identity)
    if not user:
        raise HTTPException(404, "Пользователь не найден.")
    categories = list(
        await db.scalars(
            select(Category.name).join(UserCategory).where(UserCategory.user_id == identity)
        )
    )
    schedules = list(await db.scalars(select(UserSchedule).where(UserSchedule.user_id == identity)))
    history = list(
        (
            await db.execute(
                select(DeliveryHistory, DeliveryJob.scheduled_at)
                .join(DeliveryJob)
                .where(DeliveryJob.user_id == identity)
                .order_by(DeliveryJob.scheduled_at.desc())
                .limit(100)
            )
        ).all()
    )
    jobs = list(
        await db.scalars(
            select(DeliveryJob)
            .where(DeliveryJob.user_id == identity)
            .order_by(DeliveryJob.scheduled_at.desc())
            .limit(100)
        )
    )
    return render(
        request,
        "user_detail.html",
        csrf=row.csrf_token,
        user=user,
        categories=categories,
        schedules=schedules,
        history=history,
        jobs=jobs,
    )


@router.post("/users/{identity}/toggle")
async def user_toggle(
    identity: uuid.UUID, request: Request, db: AsyncSession = Depends(get_session)
):
    admin, _, _ = await form(request, db)
    user = await db.scalar(select(User).where(User.id == identity).with_for_update())
    if not user:
        raise HTTPException(404, "Пользователь не найден.")
    user.is_active = not user.is_active
    return await finish(db, admin, "user_toggle", identity, "/admin/users/" + str(identity))


@router.post("/users/{identity}/schedules/{schedule_id}/toggle")
async def user_schedule_toggle(
    identity: uuid.UUID,
    schedule_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_session),
):
    admin, _, _ = await form(request, db)
    schedule = await db.scalar(
        select(UserSchedule)
        .where(UserSchedule.id == schedule_id, UserSchedule.user_id == identity)
        .with_for_update()
    )
    if schedule is None:
        raise HTTPException(404, "Расписание не найдено.")
    schedule.is_active = not schedule.is_active
    return await finish(db, admin, "user_schedule_toggle", schedule_id, f"/admin/users/{identity}")


@router.get("/system")
async def system(request: Request, db: AsyncSession = Depends(get_session)):
    _, row = await auth.require_admin(request, db)
    values = dict((await db.execute(select(SystemSetting.key, SystemSetting.value))).all())
    from app.config import get_settings

    settings = get_settings()
    fields = {
        "personalization_ai_enabled": (values.get("personalization") or {}).get(
            "ai_enabled", False
        ),
        "digest_limit": values.get("digest_limit", 10),
        "freshness_hours": values.get("freshness_hours", 24),
        "retention_days": values.get("retention_days", 30),
        "summary_max_chars": (values.get("news_processor") or {}).get("summary_max_chars", 600),
    }
    fields.update(
        {
            key: (values.get("external_http") or {}).get(key, getattr(settings, key))
            for key in [
                "http_timeout_seconds",
                "http_retries",
                "http_max_connections",
                "http_max_response_bytes",
            ]
        }
    )
    return render(request, "system.html", csrf=row.csrf_token, values=fields)


@router.post("/system")
async def save_system(request: Request, db: AsyncSession = Depends(get_session)):
    admin, _, data = await form(request, db)
    try:
        values = SystemValues.model_validate(
            {
                **{
                    key: data.get(key)
                    for key in SystemValues.model_fields
                    if key != "personalization_ai_enabled"
                },
                "personalization_ai_enabled": data.get("personalization_ai_enabled") == "on",
            }
        )
    except ValidationError:
        raise HTTPException(422, "Проверьте диапазоны системных параметров.") from None
    await db.execute(text("SELECT pg_advisory_xact_lock(813952)"))
    repository = SettingsRepository(db)
    processor = (
        await db.scalar(select(SystemSetting.value).where(SystemSetting.key == "news_processor"))
        or {}
    )
    processor = ProcessorOptions.model_validate(
        {**processor, "summary_max_chars": values.summary_max_chars}
    )
    await repository.set("news_processor", processor.model_dump())
    personalization = (
        await db.scalar(select(SystemSetting.value).where(SystemSetting.key == "personalization"))
        or {}
    )
    await repository.set(
        "personalization", {**personalization, "ai_enabled": values.personalization_ai_enabled}
    )
    for key in ["digest_limit", "freshness_hours", "retention_days"]:
        await repository.set(key, getattr(values, key))
    await repository.set(
        "external_http",
        {key: value for key, value in values.model_dump().items() if key.startswith("http_")},
    )
    return await finish(db, admin, "system_save", location="/admin/system")


@router.get("/logs")
async def logs(
    request: Request, kind: str = "tasks", page: int = 0, db: AsyncSession = Depends(get_session)
):
    _, row = await auth.require_admin(request, db)
    models = {
        "tasks": TaskLog,
        "collection": CollectionLog,
        "ai": AIRequest,
        "ai_all": AIRequest,
        "processing": ArticleProcessing,
        "delivery": DeliveryJob,
        "audit": AuditLog,
    }
    if kind not in models:
        raise HTTPException(404, "Журнал не найден.")
    model = models[kind]
    query = select(model)
    if kind == "collection":
        query = query.where(CollectionLog.error_count > 0)
    elif kind == "ai":
        query = query.where(AIRequest.status.notin_(["success", "running"]))
    elif kind == "processing":
        query = query.where(ArticleProcessing.state.in_(["failed", "rejected"]))
    elif kind == "delivery":
        query = query.where(DeliveryJob.error_code.is_not(None))
    page = max(0, page)
    items = list(
        await db.scalars(
            query.order_by(model.created_at.desc(), model.id).offset(page * 50).limit(51)
        )
    )
    return render(
        request,
        "logs.html",
        csrf=row.csrf_token,
        kind=kind,
        items=items[:50],
        page=page,
        more=len(items) > 50,
    )
