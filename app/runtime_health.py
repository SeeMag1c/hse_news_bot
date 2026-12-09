"""Container event-loop heartbeat and bounded database probes."""

import asyncio
import logging
import os
import sys
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from sqlalchemy import text

HEARTBEAT = Path(os.getenv("HEALTH_PATH", "/tmp/news-health"))  # noqa: S108 - private container tmpfs


async def probe() -> None:
    from app.database.session import engine

    async with asyncio.timeout(5), engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


@asynccontextmanager
async def heartbeat():
    async def tick():
        while True:
            try:
                await probe()
                await asyncio.to_thread(HEARTBEAT.touch)
            except Exception:
                logging.getLogger(__name__).warning("Health probe failed")
            await asyncio.sleep(10)

    task = asyncio.create_task(tick())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await asyncio.to_thread(HEARTBEAT.unlink, missing_ok=True)


async def main():
    if sys.argv[1:] == ["admin"]:
        import httpx

        async with httpx.AsyncClient(trust_env=False, timeout=5) as client:
            (await client.get("http://127.0.0.1:8000/health")).raise_for_status()
    else:
        if time.time() - (await asyncio.to_thread(HEARTBEAT.stat)).st_mtime > 45:
            raise RuntimeError("stale heartbeat")
        await probe()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        sys.exit(1)
