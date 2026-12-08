import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from app.ai.contracts import AIError, Task
from app.ai.prompts import restore_prompts
from app.ai.storage import AIStore
from app.database.models import AIConfiguration, AIProfile, AIPrompt

pytestmark = pytest.mark.integration


async def test_prompts_encryption_and_shared_limits(pg_sessions, monkeypatch):
    monkeypatch.setenv("AI_MASTER_KEY", Fernet.generate_key().decode())
    async with pg_sessions.begin() as s:
        await restore_prompts(s)
        await restore_prompts(s)
        assert await s.scalar(select(func.count()).select_from(AIPrompt)) == 4
        await restore_prompts(s, restore=True)
        assert await s.scalar(select(func.count()).select_from(AIPrompt)) == 8
        config = AIConfiguration(
            name="test",
            model="test-model",
            base_url="https://example.invalid/v1",
            secret_ref="env:TEST_AI_KEY",  # noqa: S106
        )
        s.add(config)
        await s.flush()
        s.add(
            AIProfile(task="summary", configuration_id=config.id, options={"requests_per_day": 1})
        )
    repository = AIStore(pg_sessions)
    await repository.set_key(Task.summary, "test-secret")
    connection = await repository.load(Task.summary)
    assert connection.key == "test-secret"
    assert "test-secret" not in repr(connection)
    await repository.reserve(Task.summary, connection)
    with pytest.raises(AIError, match="usage_limit"):
        await AIStore(pg_sessions).reserve(Task.summary, connection)
