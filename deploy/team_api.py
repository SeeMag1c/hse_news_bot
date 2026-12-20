"""Public news and source listings with authenticated management routes."""
from ipaddress import ip_address
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from app.access_log import AccessLog
from app.admin import routes
from app.admin.extended import router as extended_admin_router
from app.api.dependencies import require_api_key
from app.api.routes import articles, health, sources
from app.database.models import SourceType
from app.main import admin_http_error, admin_validation_error
from app.schemas.articles import ArticlePage, ArticleRead
from app.schemas.sources import CollectionAccepted, SourceRead


class PublicSource(BaseModel):
    # Feed URLs and custom settings may contain private credentials.
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    type: SourceType
    language: str | None
    category: str | None
    is_active: bool


async def restrict_source_settings(request: Request):
    # Source settings can reference secrets from the worker environment.
    body = await request.json()
    if isinstance(body, dict) and body.get("settings"):
        raise HTTPException(403, "Configure custom source settings in the admin panel")


app = FastAPI(title="HSE News API", redoc_url=None)
app.include_router(routes.router, include_in_schema=False)
app.include_router(extended_admin_router, include_in_schema=False)
app.mount("/admin/static", StaticFiles(directory=Path(routes.__file__).parent / "static"))
app.add_exception_handler(HTTPException, admin_http_error)
app.add_exception_handler(RequestValidationError, admin_validation_error)
public = APIRouter(prefix="/api/v1")
public.get("/sources", response_model=list[PublicSource], tags=["sources"])(sources.list_sources)
public.get("/sources/{source_id}", response_model=PublicSource, tags=["sources"])(sources.get_source)
public.get("/articles", response_model=ArticlePage, tags=["articles"])(articles.list_articles)
public.get("/articles/{article_id}", response_model=ArticleRead, tags=["articles"])(articles.get_article)
app.include_router(public)

private = APIRouter(dependencies=[Depends(require_api_key)])
manage = APIRouter(prefix="/api/v1/sources", tags=["sources"])
settings_guard = [Depends(restrict_source_settings)]
manage.post("", response_model=SourceRead, status_code=201, dependencies=settings_guard)(
    sources.create_source
)
manage.patch("/{source_id}", response_model=SourceRead, dependencies=settings_guard)(
    sources.update_source
)
manage.delete("/{source_id}", status_code=204)(sources.disable_source)
manage.post("/{source_id}/collect", response_model=CollectionAccepted, status_code=202)(
    sources.collect_source
)
private.include_router(manage)
private.get("/api/v1/collection-logs", tags=["articles"])(articles.list_logs)
private.include_router(health.router)
app.include_router(private)


@app.middleware("http")
async def prevent_caching(request: Request, call_next):
    if request.url.path == "/admin" or request.url.path.startswith("/admin/"):
        if request.scope["scheme"] != "https":
            return PlainTextResponse("Use HTTPS for the admin panel", status_code=403)
        if request.url.path == "/admin":
            return RedirectResponse("/admin/", status_code=303)
    response = await call_next(request)
    if request.url.path.startswith("/admin/static/") and response.status_code == 200:
        response.headers["Cache-Control"] = "private, max-age=3600"
    else:
        response.headers["Cache-Control"] = "private, no-store"
    return response


app.add_middleware(AccessLog)


@app.middleware("http")
async def ngrok_client(request: Request, call_next):
    # The internal port is only published by ngrok, which appends both values.
    def last(name: str) -> str:
        values = request.headers.getlist(name)
        return values[-1].rsplit(",", 1)[-1].strip() if values else ""

    if last("x-forwarded-proto") == "https":
        request.scope["scheme"] = "https"
    if client := last("x-forwarded-for"):
        try:
            request.scope["client"] = (str(ip_address(client)), 0)
        except ValueError:
            return PlainTextResponse("Invalid client address", status_code=400)
    return await call_next(request)
