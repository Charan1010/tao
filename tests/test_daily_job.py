from argparse import Namespace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from backend import daily_job
from backend.core.config import Settings
from backend.storage.workflow_state import StateConflict
from backend.workflows.daily import local_day
from tests.test_daily_orchestration import Dispatcher


def args():
    return Namespace(
        dry_run=True, policy_id="daily-test", instagram_account_id="12345", target_seconds=75
    )


async def test_entrypoint_runs_real_offline_stages_with_fixture_renderer(tmp_path, monkeypatch):
    settings = Settings(
        _env_file=None,
        studio_data_dir=tmp_path,
        studio_owner_tenant_id=uuid4(),
        studio_owner_object_id=uuid4(),
    )

    # Freeze the day to match the recorded corpus fixture test.
    class Clock:
        @staticmethod
        def now(tz):
            return datetime(2027, 1, 1, tzinfo=UTC)

    monkeypatch.setattr(daily_job, "datetime", Clock)
    monkeypatch.setattr(daily_job, "ReplayDispatcher", lambda c, _: Dispatcher(c, tmp_path))
    first = await daily_job.execute(args(), settings)
    second = await daily_job.execute(args(), settings)
    assert first == second
    assert first["day"] == local_day(Clock.now(UTC)).isoformat()
    assert first["phase"] == "publication_blocked"
    assert first["rehearsal_only"] and not first["publication_authorized"]


async def test_entrypoint_rejects_missing_owner_and_public_mode(tmp_path):
    with pytest.raises(StateConflict, match="owner"):
        await daily_job.execute(args(), Settings(_env_file=None, studio_data_dir=tmp_path))
    with pytest.raises(StateConflict, match="Private"):
        await daily_job.execute(args(), Settings(_env_file=None, studio_public_demo_only=True))
    disabled = args()
    disabled.dry_run = False
    with pytest.raises(StateConflict, match="disabled"):
        await daily_job.execute(disabled, Settings(_env_file=None))
