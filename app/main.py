from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.access_log import AccessLog
from app.admin.extended import router as extended_admin_router
from app.admin.routes import render
from app.admin.routes import router as admin_router
from app.api.routes import articles, health, sources
from app.config import get_settings
from app.logging_setup import configure_logging

settings = get_settings()
configure_logging(settings.log_level)

app = FastAPI(title="News Collector", version="1.0.0")
if settings.environment == "development":
    app.add_middleware(AccessLog)
app.include_router(sources.router, prefix="/api/v1")
app.include_router(articles.router, prefix="/api/v1")
app.include_router(health.router)
app.include_router(admin_router)
app.include_router(extended_admin_router)
app.mount(
    "/admin/static",
    StaticFiles(directory=str(Path(__file__).parent / "admin" / "static")),
    name="admin-static",
)


@app.exception_handler(HTTPException)
async def admin_http_error(request: Request, exc: HTTPException):
    if not request.url.path.startswith("/admin"):
        return await http_exception_handler(request, exc)
    if exc.status_code == 303:
        return RedirectResponse(exc.headers["Location"], 303)
    response = render(request, "error.html", csrf=None, message=exc.detail)
    response.status_code = exc.status_code
    return response


@app.exception_handler(RequestValidationError)
async def admin_validation_error(request: Request, exc: RequestValidationError):
    if not request.url.path.startswith("/admin"):
        return await request_validation_exception_handler(request, exc)
    response = render(
        request, "error.html", csrf=None, message="Проверьте поля формы и адрес страницы."
    )
    response.status_code = 422
    return response
