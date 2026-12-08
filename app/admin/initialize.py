"""Create the first administrator with an interactive password prompt."""

import asyncio
import getpass

from sqlalchemy import func, select, text

from app.admin.auth import hash_password
from app.database.models import Admin


async def create_first(sessions, login: str, password: str) -> None:
    if not login.strip() or len(login) > 128:
        raise ValueError("Укажите логин длиной до 128 символов.")
    hashed = await hash_password(password)
    async with sessions.begin() as db:
        await db.execute(text("SELECT pg_advisory_xact_lock(813949)"))
        if await db.scalar(select(func.count()).select_from(Admin)):
            raise ValueError("Администратор уже создан.")
        db.add(Admin(login=login.strip(), password_hash=hashed))


async def main():
    from app.database.session import SessionFactory, engine

    try:
        login = await asyncio.to_thread(input, "Логин администратора: ")
        password = await asyncio.to_thread(getpass.getpass, "Пароль (не менее 12 символов): ")
        if password != await asyncio.to_thread(getpass.getpass, "Повторите пароль: "):
            raise ValueError("Пароли не совпадают.")
        await create_first(SessionFactory, login, password)
        print("Администратор создан.")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
