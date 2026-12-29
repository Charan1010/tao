"""Regression coverage for the main CI→deployment change gate."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    "tao_deployment_changes",
    Path(__file__).resolve().parents[1] / ".github/scripts/tao_deployment_changes.py",
)
assert spec and spec.loader
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

OLDER = "a" * 40
NEWER = "b" * 40


@pytest.mark.parametrize(
    ("path", "relevant"),
    [
        ("docs/Tao_M8/17_CINEMATIC_WALKTHROUGH.md", False),
        ("README.md", False),
        ("tests/test_draft_workflow.py", False),
        (".github/workflows/azure-routine-update.yml", False),
        (".github/scripts/tao_deployment_changes.py", False),
        ("docs/Tao_M3/04_Scriptwriter_Prompt.md", True),
        ("docs/Tao_M7/editor_prompt.md", True),
        ("frontend/src/main.tsx", True),
        ("backend/job.py", True),
        ("renderer/remotion/package-lock.json", True),
        ("infra/studio.bicep", True),
        ("Dockerfile", True),
        ("uv.lock", True),
        ("scripts/update_azure.py", True),
        ("unknown/new-config.json", True),
    ],
)
def test_deployment_inputs(path, relevant):
    assert gate.deployment_relevant(path) is relevant


def test_compare_since_actual_deployment_not_last_commit(monkeypatch):
    monkeypatch.setattr(gate, "deployed_baseline", lambda *_: OLDER)
    seen = []

    def diff(*args):
        seen.append(args)
        return b"docs/Tao_M8/design.md\x00backend/job.py\x00"

    monkeypatch.setattr(gate, "git", diff)
    assert gate.should_deploy("owner/repo", NEWER, "workflow_run") is True
    assert seen == [("diff", "--no-renames", "--name-only", "-z", OLDER, NEWER)]


def test_docs_only_skips_but_manual_always_deploys(monkeypatch):
    monkeypatch.setattr(gate, "deployed_baseline", lambda *_: OLDER)
    monkeypatch.setattr(gate, "git", lambda *_: b"docs/Tao_M8/design.md\x00")
    assert gate.should_deploy("owner/repo", NEWER, "workflow_run") is False
    assert gate.should_deploy("owner/repo", NEWER, "workflow_dispatch") is True


def test_no_verified_baseline_deploys(monkeypatch):
    monkeypatch.setattr(gate, "deployed_baseline", lambda *_: None)
    assert gate.should_deploy("owner/repo", NEWER, "workflow_run") is True


def test_skipped_jobs_never_count_as_actual_deployment(monkeypatch):
    def api(path):
        if "/workflows/" in path:
            return {
                "workflow_runs": [
                    {"id": 2, "head_sha": NEWER},
                    {"id": 1, "head_sha": OLDER},
                ]
            }
        if "/2/jobs" in path:
            return {"jobs": [{"name": "deployment", "conclusion": "skipped"}]}
        return {"jobs": [{"name": "deployment", "conclusion": "success"}]}

    monkeypatch.setattr(gate, "api", api)
    monkeypatch.setattr(gate.subprocess, "run", lambda *_a, **_k: SimpleNamespace(returncode=0))
    assert gate.deployed_baseline("owner/repo", NEWER) == OLDER
