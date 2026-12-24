import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend import job
from backend.api.main import create_app
from backend.core.config import Settings
from backend.core.logs import redact
from backend.core.models import EpisodeStatus as S
from backend.core.models import EvidenceRecord, ResearchPlan
from backend.core.state import ALLOWED_TRANSITIONS, InvalidTransition, check_transition

CLEAN_ENV = [
    "STUDIO_MODE",
    "STUDIO_STORAGE",
    "STUDIO_EXECUTOR",
    "AZURE_OPENAI_BASE_URL",
    "AZURE_FLUX_URL",
    "AZURE_SPEECH_REGION",
    "AZURE_STORAGE_ACCOUNT",
    "AZURE_JOB_RESOURCE_ID",
    "EPISODE_ID",
    "JOB_MODE",
    "REVISION",
    "RUN_ID",
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in CLEAN_ENV:
        monkeypatch.delenv(name, raising=False)


def demo_settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_demo_mode_starts_without_any_keys():
    settings = demo_settings()
    assert settings.studio_mode == "demo"
    assert set(settings.missing_live_settings()) == {
        "AZURE_OPENAI_BASE_URL",
        "AZURE_FLUX_URL",
        "AZURE_SPEECH_REGION",
    }


def test_cloud_storage_requires_account():
    with pytest.raises(ValidationError, match="AZURE_STORAGE_ACCOUNT"):
        demo_settings(studio_storage="azure")


def test_mcp_url_must_be_https():
    with pytest.raises(ValidationError):
        demo_settings(visvarupa_mcp_url="http://visvarupa.pages.dev/api/mcp")


def test_health_reports_mode_without_secret_values():
    settings = demo_settings(azure_openai_api_key="super-secret-key")
    body = TestClient(create_app(settings)).get("/api/health").json()
    assert body["status"] == "ok"
    assert body["demo"] is True
    assert body["live_ready"] is False
    assert "super-secret-key" not in str(body)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (S.NEEDS_REVIEW, S.DRAFT_REQUESTED),
        (S.FAILED, S.STARTING_PRODUCTION),
        (S.STARTING_DRAFT, S.FAILED),
        (S.VERIFYING, S.FAILED),
        (S.START_UNKNOWN, S.PRODUCING),
    ],
)
def test_gap_filled_transitions_are_allowed(current, target):
    check_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (S.RESEARCHING, S.PRODUCING),  # no media before approval
        (S.REVIEWING, S.PRODUCTION_REQUESTED),  # approval must come from awaiting_approval
        (S.COMPLETE, S.DRAFT_REQUESTED),
        (S.AWAITING_APPROVAL, S.PRODUCING),
    ],
)
def test_illegal_transitions_rejected(current, target):
    with pytest.raises(InvalidTransition):
        check_transition(current, target)


def test_every_status_has_transition_entry():
    assert set(ALLOWED_TRANSITIONS) == set(S)


def test_research_plan_rejects_unsupported_corpus():
    with pytest.raises(ValidationError, match="Unsupported corpora"):
        ResearchPlan(
            topic="Wu wei",
            angle="Taoist action",
            tradition="Taoism",
            audience="beginners",
            research_questions=["?"],
            candidate_search_terms=["wu wei"],
            preferred_corpora=["tao-te-ching"],
            target_seconds=75,
        )


def test_translation_requires_verse_alignment():
    base = dict(
        evidence_id="E01",
        receipt_id="R03",
        work="Bhagavad Gita",
        locus="bg:2.47",
        source_url="https://visvarupa.pages.dev/x",
        verification_status="verified_quote",
        english_translation="Thy right is to work only",
        translator="K. M. Ganguli",
        translation_license="public domain",
    )
    with pytest.raises(ValidationError, match="verse alignment"):
        EvidenceRecord(**base, translation_alignment=None)
    assert EvidenceRecord(**base, translation_alignment="verse").locus == "bg:2.47"


def test_redact_hides_keys_and_sas():
    text = "api-key=abc123 url=https://x.blob.core.windows.net/c/f.png?sv=1&sig=SECRETSIG"
    out = redact(text)
    assert "abc123" not in out and "SECRETSIG" not in out


def test_job_cli_rejects_bad_input():
    assert (
        job.main(
            [
                "--episode-id",
                "EP-001",
                "--mode",
                "draft",
                "--revision",
                "1",
                "--run-id",
                str(uuid.uuid4()),
            ]
        )
        == job.EXIT_USAGE
    )
    assert job.main(["--mode", "draft"]) == job.EXIT_USAGE


def test_job_cli_reads_env_and_reports_not_implemented(monkeypatch):
    monkeypatch.setenv("EPISODE_ID", str(uuid.uuid4()))
    monkeypatch.setenv("JOB_MODE", "produce")
    monkeypatch.setenv("REVISION", "1")
    monkeypatch.setenv("RUN_ID", str(uuid.uuid4()))
    assert job.main([]) == job.EXIT_NOT_IMPLEMENTED
