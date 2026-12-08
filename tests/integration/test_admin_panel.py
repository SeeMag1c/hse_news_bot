import re
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import func, select, update

from app.admin.initialize import create_first
from app.database.models import (
    Admin,
    AdminSession,
    AuditLog,
    Category,
    CollectionLog,
    NewsArticle,
    NewsSource,
)
from app.database.session import get_session
from app.main import app
from app.services.user_preferences import UserPreferences

pytestmark = pytest.mark.integration
PASSWORD = "test-admin-passphrase"  # noqa: S105


def csrf(response):
    return re.search(r'name="csrf" value="([^"]+)"', response.text).group(1)


async def client_for(sessions):
    async def session_override():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_session] = session_override
    await create_first(sessions, "admin", PASSWORD)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test")


async def login(client):
    page = await client.get("/admin/login")
    response = await client.post(
        "/admin/login", data={"csrf": csrf(page), "login": "admin", "password": PASSWORD}
    )
    assert response.status_code == 303
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "Secure" in response.headers["set-cookie"]
    return csrf(await client.get("/admin/"))


async def test_login_csrf_access_and_logout(pg_sessions):
    client = await client_for(pg_sessions)
    try:
        async with client:
            css = await client.get("/admin/static/bootstrap.min.css")
            assert css.status_code == 200 and "Bootstrap" in css.text
            assert (await client.get("/admin/")).status_code == 303
            assert (
                await client.post("/admin/categories/save", data={"name": "bad"})
            ).status_code == 303
            assert (
                await client.post(
                    "/api/v1/sources",
                    json={"name": "bad", "url": "https://example.com/feed", "type": "rss"},
                )
            ).status_code == 401
            page = await client.get("/admin/login")
            assert (
                await client.post(
                    "/admin/categories/save",
                    data={
                        "csrf": csrf(page),
                        "name": "unauthorized",
                        "code": "forbidden",
                        "order": "0",
                    },
                )
            ).status_code == 303
            assert (
                await client.post("/admin/login", data={"login": "admin", "password": PASSWORD})
            ).status_code == 403
            assert (
                await client.post(
                    "/admin/login", data={"csrf": csrf(page), "login": "admin", "password": "wrong"}
                )
            ).status_code == 401
            token = await login(client)
            assert (
                await client.post("/admin/categories/save", data={"name": "bad"})
            ).status_code == 403
            assert (await client.post("/admin/logout", data={"csrf": token})).status_code == 303
            assert (await client.get("/admin/")).status_code == 303
            async with pg_sessions() as s:
                admin = await s.scalar(select(Admin))
                assert admin.password_hash.startswith("$argon2id$")
                assert PASSWORD not in admin.password_hash
                assert not list(
                    await s.scalars(select(AdminSession).where(AdminSession.admin_id.is_not(None)))
                )
                assert await s.scalar(select(func.count()).select_from(Category)) == 0
    finally:
        app.dependency_overrides.pop(get_session, None)


async def test_source_crud_and_archive_preserves_history(pg_sessions):
    client = await client_for(pg_sessions)
    try:
        async with client:
            token = await login(client)
            values = {
                "csrf": token,
                "name": "Тестовый источник",
                "url": "https://example.com/feed",
                "interval": "10",
                "active": "on",
            }
            with patch(
                "app.admin.routes.validate_public_url", AsyncMock(return_value="93.184.216.34")
            ):
                assert (await client.post("/admin/sources/save", data=values)).status_code == 303
                async with pg_sessions() as s:
                    source = await s.scalar(select(NewsSource))
                values.update(id=str(source.id), name="Изменённый источник", interval="15")
                assert (await client.post("/admin/sources/save", data=values)).status_code == 303
            assert "Изменённый источник" in (await client.get("/admin/sources")).text
            assert (
                await client.get("/admin/sources/edit", params={"id": str(source.id)})
            ).status_code == 200
            with patch("app.admin.routes.RSSCollector.collect", AsyncMock(return_value=([], None))):
                result = await client.post(
                    f"/admin/sources/{source.id}/check", data={"csrf": token}
                )
                assert "Источник доступен" in result.text
            assert (
                await client.post(f"/admin/sources/{source.id}/collect", data={"csrf": token})
            ).status_code == 303
            assert (await client.get(f"/admin/sources/{source.id}/errors")).status_code == 200
            async with pg_sessions.begin() as s:
                s.add(
                    NewsArticle(
                        source_id=source.id,
                        title="Новость",
                        url="https://example.com/news",
                        canonical_url="https://example.com/news",
                        content_hash="a" * 64,
                    )
                )
            await client.post(f"/admin/sources/{source.id}/archive", data={"csrf": token})
            async with pg_sessions() as s:
                assert not (await s.get(NewsSource, source.id)).is_active
                assert await s.scalar(select(func.count()).select_from(NewsArticle)) == 1
                assert await s.scalar(select(func.count()).select_from(CollectionLog)) == 1
                assert await s.scalar(select(func.count()).select_from(AuditLog)) >= 4
            assert (
                await client.post(f"/admin/sources/{source.id}/collect", data={"csrf": token})
            ).status_code == 409
            assert (
                await client.post(f"/admin/sources/{source.id}/toggle", data={"csrf": token})
            ).status_code == 303
    finally:
        app.dependency_overrides.pop(get_session, None)


async def test_categories_order_and_disabled_admin(pg_sessions):
    client = await client_for(pg_sessions)
    try:
        async with client:
            token = await login(client)
            values = {
                "csrf": token,
                "name": "Наука <script>",
                "code": "science",
                "order": "5",
                "active": "on",
            }
            assert (await client.post("/admin/categories/save", data=values)).status_code == 303
            listing = await client.get("/admin/categories")
            assert "&lt;script&gt;" in listing.text
            assert "Наука <script>" not in listing.text
            assert (await client.post("/admin/categories/save", data=values)).status_code == 409
            async with pg_sessions() as s:
                category = await s.scalar(select(Category))
            values.update(id=str(category.id), name="Наука", order="-10")
            assert (await client.post("/admin/categories/save", data=values)).status_code == 303
            assert (await UserPreferences(pg_sessions).get(42))["categories"][0][1] == "Наука"
            values.pop("active")
            await client.post("/admin/categories/save", data=values)
            assert not (await UserPreferences(pg_sessions).get(42))["categories"]
            async with pg_sessions.begin() as s:
                await s.execute(update(Admin).values(is_active=False))
            assert (await client.post("/admin/categories/save", data=values)).status_code == 303
    finally:
        app.dependency_overrides.pop(get_session, None)


async def test_login_rate_limit(pg_sessions):
    client = await client_for(pg_sessions)
    try:
        async with client:
            token = csrf(await client.get("/admin/login"))
            for _ in range(5):
                assert (
                    await client.post(
                        "/admin/login",
                        data={"csrf": token, "login": "missing", "password": "wrong"},
                    )
                ).status_code == 401
            assert (
                await client.post(
                    "/admin/login", data={"csrf": token, "login": "admin", "password": PASSWORD}
                )
            ).status_code == 429
            with pytest.raises(ValueError, match="уже создан"):
                await create_first(pg_sessions, "other", PASSWORD)
    finally:
        app.dependency_overrides.pop(get_session, None)
