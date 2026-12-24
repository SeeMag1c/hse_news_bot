import asyncio
import logging
import os
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from math import ceil

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.contracts import AIError, Options, Task
from app.ai.secrets import KeyCipher
from app.database.models import AIConfiguration, AIProfile, AIPrompt, AIRequest, SystemSetting

logger = logging.getLogger(__name__)
REQUEST_SPACING = 20
BACKOFF = (60, 120, 240)


@dataclass
class Connection:
    base_url: str
    model: str
    key: str = field(repr=False)
    prompt: str
    options: Options

    @property
    def cooldown_key(self) -> str:
        # Distinct credentials and prompts are never written to the cooldown record.
        return (
            "ai_cooldown_"
            + uuid.uuid5(uuid.NAMESPACE_URL, self.base_url.rstrip("/") + "/" + self.model).hex
        )


async def lock_pacing(s: AsyncSession, connection: Connection) -> SystemSetting:
    # Serialize callers across profiles and processes. Keep the legacy cooldown
    # timestamp separate so a rolling upgrade can still read outstanding pauses.
    key = "pace_" + connection.cooldown_key
    await s.execute(
        insert(SystemSetting)
        .values(key=key, value={"next_at": 0, "level": 0})
        .on_conflict_do_nothing(index_elements=["key"])
    )
    return (
        await s.scalars(select(SystemSetting).where(SystemSetting.key == key).with_for_update())
    ).one()


class AIStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    async def load(self, task: Task) -> Connection:
        async with self.sessions() as s:
            profile = await s.get(AIProfile, task)
            if profile is None:
                raise AIError("task_not_configured")
            config = await s.get(AIConfiguration, profile.configuration_id)
            prompt = await s.scalar(
                select(AIPrompt)
                .where(AIPrompt.name == task)
                .order_by(AIPrompt.version.desc())
                .limit(1)
            )
            if config is None or not config.is_active or prompt is None:
                raise AIError("configuration_inactive_or_prompt_missing")
            key = (
                KeyCipher().decrypt(profile.encrypted_key)
                if profile.encrypted_key
                else os.getenv(config.secret_ref.removeprefix("env:"))
            )
            if not key:
                raise AIError("credential_missing")
            try:
                options = Options.model_validate(profile.options)
            except ValidationError:
                raise AIError("invalid_options") from None
            return Connection(
                config.base_url,
                config.model,
                key,
                prompt.content,
                options,
            )

    async def reserve(self, task: Task, connection: Connection, *, wait: bool = True) -> uuid.UUID:
        while True:
            result = await self._try_reserve(task, connection)
            if isinstance(result, uuid.UUID):
                return result
            if not wait:
                raise AIError("model_spacing", retry_after=ceil(result))
            # No transaction or row lock is held during the wait. Recheck all
            # limits on wakeup: another process may have used the slot or hit 429.
            logger.info("AI pacing task=%s wait_s=%.2f", task.value, result)
            await asyncio.sleep(result)

    async def _try_reserve(self, task: Task, connection: Connection) -> uuid.UUID | float:
        async with self.sessions.begin() as s:
            await s.scalar(select(AIProfile).where(AIProfile.task == task).with_for_update())
            pacing = await lock_pacing(s, connection)
            now = datetime.now(UTC)
            opt = connection.options
            until = await s.scalar(
                select(SystemSetting.value).where(SystemSetting.key == connection.cooldown_key)
            )
            if until and until > now.timestamp():
                raise AIError("provider_cooldown", retry_after=ceil(until - now.timestamp()))
            midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
            for since, limit, daily in [
                (midnight, opt.requests_per_day, True),
                (now - timedelta(minutes=1), opt.requests_per_minute, False),
            ]:
                boundary = await s.scalar(
                    select(AIRequest.created_at)
                    .where(AIRequest.task == task, AIRequest.created_at >= since)
                    .order_by(AIRequest.created_at.desc())
                    .offset(limit - 1)
                    .limit(1)
                )
                if boundary is not None:
                    reset = (
                        midnight + timedelta(days=1) if daily else boundary + timedelta(minutes=1)
                    )
                    raise AIError(
                        "usage_limit", retry_after=max(1, ceil((reset - now).total_seconds()))
                    )
            running = await s.scalar(
                select(func.count())
                .select_from(AIRequest)
                .where(
                    AIRequest.task == task,
                    AIRequest.status == "running",
                    AIRequest.created_at >= now - timedelta(seconds=opt.timeout + 10),
                )
            )
            if running >= opt.concurrency:
                raise AIError("concurrency_limit", retry_after=10)
            remaining = pacing.value["next_at"] - now.timestamp()
            if remaining > 0:
                return remaining
            # Use the reservation time, not the transaction start (before locking).
            started = datetime.now(UTC)
            pacing.value = {**pacing.value, "next_at": started.timestamp() + REQUEST_SPACING}
            record = AIRequest(
                task=task, model=connection.model, status="running", created_at=started
            )
            s.add(record)
            await s.flush()
            return record.id

    async def finish(
        self,
        identity: uuid.UUID,
        status: str,
        duration: int,
        usage: dict,
        *,
        diagnostics: dict | None = None,
        connection: Connection,
        retry_after: int | None = None,
    ) -> int | None:
        delay = None
        async with self.sessions.begin() as s:
            record = await s.get(AIRequest, identity)
            record.status, record.duration_ms = status, duration
            if status in {"http_429", "success"}:
                pacing = await lock_pacing(s, connection)
                level = pacing.value["level"]
                if status == "http_429":
                    delay = max(BACKOFF[level], retry_after or 0)
                    now = ceil(datetime.now(UTC).timestamp())
                    until = now + delay
                    stmt = insert(SystemSetting).values(key=connection.cooldown_key, value=until)
                    effective = await s.scalar(
                        stmt.on_conflict_do_update(
                            index_elements=["key"],
                            set_={"value": func.greatest(SystemSetting.value, stmt.excluded.value)},
                        ).returning(SystemSetting.value)
                    )
                    delay = effective - now
                    level = min(level + 1, len(BACKOFF) - 1)
                    diagnostics = {**(diagnostics or {}), "delay_s": delay}
                else:
                    # An older, slow success must not undo a more recent 429.
                    if record.created_at.timestamp() >= pacing.value.get("last_429", 0):
                        level = max(0, level - 1)
                state = {**pacing.value, "level": level}
                if status == "http_429":
                    state["last_429"] = datetime.now(UTC).timestamp()
                pacing.value = state
            record.diagnostics = diagnostics
            for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = usage.get(name)
                if type(value) is int and value >= 0:
                    setattr(record, name, value)

        return delay

    async def set_key(self, task: Task, secret: str) -> None:
        encrypted = KeyCipher().encrypt(secret)
        async with self.sessions.begin() as s:
            profile = await s.get(AIProfile, task)
            if profile is None:
                raise AIError("task_not_configured")
            profile.encrypted_key = encrypted
