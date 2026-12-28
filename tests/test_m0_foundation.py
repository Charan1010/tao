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
    "AZURE_OPENAI_API_KEY",
    "AZURE_SPEECH_KEY",
    "AZURE_FLUX_API_KEY",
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
    assert settings.missing_settings_for("draft") == [
        "AZURE_OPENAI_BASE_URL",
        "AZURE_OPENAI_API_KEY",
    ]


def test_draft_readiness_does_not_need_media_credentials():
    settings = demo_settings(
        azure_openai_base_url="https://r.openai.azure.com/openai/v1/",
        azure_openai_api_key="fixture-key",
    )
    assert settings.missing_settings_for("draft") == []
    assert set(settings.missing_settings_for("produce")) == {
        "AZURE_SPEECH_REGION",
        "AZURE_SPEECH_KEY",
        "AZURE_FLUX_URL",
        "AZURE_FLUX_API_KEY",
    }


def test_produce_needs_video_provider_only_when_animation_enabled():
    base = dict(
        azure_openai_base_url="https://r.openai.azure.com/openai/v1/",
        azure_openai_api_key="fixture-key",
        azure_speech_key="fixture-key",
        azure_flux_api_key="fixture-key",
        azure_speech_region="centralindia",
        azure_flux_url="https://r.api.cognitive.microsoft.com/providers/blackforestlabs/v1/x",
    )
    assert demo_settings(**base).missing_settings_for("produce") == []
    assert set(demo_settings(**base, enable_animation=True).missing_settings_for("produce")) == {
        "AZURE_VIDEO_BASE_URL",
        "AZURE_VIDEO_DEPLOYMENT",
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
    assert body["live_ready"] == {"draft": False, "produce": False}
    assert "AZURE_FLUX_URL" not in body["live_missing_settings"]["draft"]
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


def test_research_plan_rejects_duplicate_question_ids():
    with pytest.raises(ValidationError, match="unique"):
        ResearchPlan(
            topic="Wu wei",
            angle="Taoist action",
            audience="beginners",
            research_questions=[
                {"id": "rq01", "objective": "first objective"},
                {"id": "rq01", "objective": "duplicate id"},
            ],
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


@pytest.mark.parametrize(
    "text",
    [
        str({"Authorization": "Bearer eyJhbGciOi.payload.sig", "Accept": "application/json"}),
        '{"api_key": "k3y-VALUE-123", "model": "gpt"}',
        "headers={'api-key': 'k3y-VALUE-123'}",
        "{'client_secret': 'k3y-VALUE-123', 'password': \"hunter2 with space\"}",
        "DefaultEndpointsProtocol=https;AccountName=a;AccountKey=k3y-VALUE-123==;Suffix=x",
        "sent Authorization: Bearer " + "eyJhbGciOi" + "JSUzI1NiJ9.k3y-VALUE-123",
    ],
    ids=["dict-bearer", "json-api-key", "quoted-header", "quoted-secret", "conn-string", "header"],
)
def test_redact_structured_credentials(text):
    out = redact(text)
    for secret in ("k3y-VALUE-123", "eyJhbGciOi", "hunter2"):
        assert secret not in out
    assert "REDACTED" in out


def test_redact_keeps_ordinary_text():
    text = "Retrieved bg:2.47 from Visvarupa in 42 ms; secret sauce is evidence."
    assert redact(text) == text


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


def _set_job_env(monkeypatch, **overrides):
    values = {
        "EPISODE_ID": str(uuid.uuid4()),
        "JOB_MODE": "draft",
        "REVISION": "1",
        "RUN_ID": str(uuid.uuid4()),
    }
    values.update(overrides)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(
    "overrides",
    [{"JOB_MODE": "publish"}, {"EPISODE_ID": "EP-001"}, {"REVISION": "zero"}],
    ids=["bad-mode", "bad-episode", "bad-revision"],
)
def test_job_cli_invalid_env_is_usage_error(monkeypatch, overrides):
    _set_job_env(monkeypatch, **overrides)
    assert job.main([]) == job.EXIT_USAGE


def test_live_job_checks_only_its_mode_settings(monkeypatch, tmp_path):
    _set_job_env(monkeypatch, JOB_MODE="draft")
    live = demo_settings(studio_mode="live")
    monkeypatch.setattr(job, "get_settings", lambda: live)
    assert job.main([]) == job.EXIT_CONFIG
    llm_only = demo_settings(
        studio_mode="live",
        azure_openai_base_url="https://r.openai.azure.com/openai/v1/",
        azure_openai_api_key="fixture-key",
        studio_data_dir=tmp_path,
    )
    monkeypatch.setattr(job, "get_settings", lambda: llm_only)
    # No reserved episode, so the real draft entry point safely refuses before provider calls.
    assert job.main([]) == job.EXIT_FAILED  # draft not blocked by media settings
    monkeypatch.setenv("JOB_MODE", "produce")
    assert job.main([]) == job.EXIT_CONFIG


def test_job_cli_reads_env_and_rejects_unconfigured_demo(monkeypatch):
    monkeypatch.setenv("EPISODE_ID", str(uuid.uuid4()))
    monkeypatch.setenv("JOB_MODE", "produce")
    monkeypatch.setenv("REVISION", "1")
    monkeypatch.setenv("RUN_ID", str(uuid.uuid4()))
    assert job.main([]) == job.EXIT_CONFIG


@pytest.mark.parametrize(
    "text",
    [
        "AZURE_OPENAI_API_KEY=k3y-VALUE-123",
        "AZURE_SPEECH_KEY: k3y-VALUE-123",
        "{'AZURE_CLIENT_SECRET': 'k3y-VALUE-123'}",
        "Endpoint=sb://x.servicebus.windows.net/;SharedAccessKeyName=Root;SharedAccessKey=k3y-VALUE-123",
        "Ocp-Apim-Subscription-Key: k3y-VALUE-123",
        '{"primaryKey": "k3y-VALUE-123", "secondary_key": "k3y-VALUE-123"}',
        "XAI_API_KEY=k3y-VALUE-123",
    ],
)
def test_redact_azure_specific_credential_names(text):
    assert "k3y-VALUE-123" not in redact(text)


def test_redact_keeps_token_counts():
    text = "usage input_tokens=120 output_tokens=30 SharedAccessKeyName=Root"
    assert redact(text) == text


def test_llm_provider_readiness_is_provider_specific():
    ollama = demo_settings(llm_provider="ollama")
    assert ollama.missing_settings_for("draft") == ["OLLAMA_MODEL"]
    assert (
        demo_settings(llm_provider="ollama", ollama_model="qwen2.5:3b").missing_settings_for(
            "draft"
        )
        == []
    )
    assert set(demo_settings(llm_provider="xai").missing_settings_for("draft")) == {
        "XAI_MODEL",
        "XAI_API_KEY",
    }
    assert set(demo_settings(llm_provider="groq").missing_settings_for("draft")) == {
        "GROQ_MODEL",
        "GROQ_API_KEY",
    }


def test_research_plan_schema_uses_structured_objectives():
    from backend.providers.azure_llm import strict_json_schema

    schema = strict_json_schema(ResearchPlan)
    questions = schema["properties"]["research_questions"]["items"]["properties"]
    assert set(questions) == {"id", "objective"}
