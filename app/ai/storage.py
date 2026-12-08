import os
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.contracts import AIError, Options, Task
from app.ai.secrets import KeyCipher
from app.database.models import AIConfiguration, AIProfile, AIPrompt, AIRequest


@dataclass
class Connection:
    base_url: str
    model: str
    key: str = field(repr=False)
    prompt: str
    options: Options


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

    async def reserve(self, task: Task, connection: Connection) -> uuid.UUID:
        async with self.sessions.begin() as s:
            await s.scalar(select(AIProfile).where(AIProfile.task == task).with_for_update())
            now = datetime.now(UTC)
            opt = connection.options
            for since, limit in [
                (now - timedelta(minutes=1), opt.requests_per_minute),
                (now.replace(hour=0, minute=0, second=0, microsecond=0), opt.requests_per_day),
            ]:
                count = await s.scalar(
                    select(func.count())
                    .select_from(AIRequest)
                    .where(AIRequest.task == task, AIRequest.created_at >= since)
                )
                if count >= limit:
                    raise AIError("usage_limit")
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
                raise AIError("concurrency_limit")
            record = AIRequest(task=task, model=connection.model, status="running")
            s.add(record)
            await s.flush()
            return record.id

    async def finish(self, identity: uuid.UUID, status: str, duration: int, usage: dict) -> None:
        async with self.sessions.begin() as s:
            record = await s.get(AIRequest, identity)
            record.status, record.duration_ms = status, duration
            for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = usage.get(name)
                if type(value) is int and value >= 0:
                    setattr(record, name, value)

    async def set_key(self, task: Task, secret: str) -> None:
        encrypted = KeyCipher().encrypt(secret)
        async with self.sessions.begin() as s:
            profile = await s.get(AIProfile, task)
            if profile is None:
                raise AIError("task_not_configured")
            profile.encrypted_key = encrypted
