"""ARM protocol tests only; no actual Azure resources or model calls."""

from __future__ import annotations

import json

import httpx2
import pytest

from backend.api.azure_execution import API_VERSION, ARM, AzureJobStarter, AzureJobTarget
from backend.core.config import Settings
from backend.core.models import JobMode
from backend.storage.local import LocalArtifactStore
from backend.storage.workflow_state import LocalStateStore
from backend.workflows.coordinator import WorkflowCoordinator
from tests.test_workflow_state import owner, reserve, run_draft

SUB = "34adfa4f-cedf-4dc0-ba29-b6d1a69ab345"
BASE = f"/subscriptions/{SUB}/resourceGroups/tao/providers/Microsoft.App/jobs/"
DRAFT = AzureJobTarget(BASE + "tao-draft")
PRODUCE = AzureJobTarget(BASE + "tao-produce")
OP = f"{ARM}/subscriptions/{SUB}/providers/Microsoft.App/locations/eastus/operationResults/xyz"
EXECUTION = DRAFT.resource_id + "/executions/tao-draft-abc"


def configured_job(target, mode, *, retry=0):
    return {
        "id": target.resource_id,
        "properties": {
            "configuration": {
                "triggerType": "Manual",
                "replicaRetryLimit": retry,
                "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
            },
            "template": {
                "containers": [
                    {
                        "name": target.container,
                        "image": "tao.azurecr.io/worker:sha",
                        "command": ["python", "-m", "backend.job"],
                        "resources": {"cpu": 1, "memory": "2Gi"},
                        "env": [
                            {"name": "STUDIO_STORAGE", "value": "azure"},
                            {"name": "STUDIO_MODE", "value": mode},
                            {"name": "AZURE_OPENAI_API_KEY", "secretRef": "llm-key"},
                        ],
                    }
                ],
            },
        },
    }


async def token():
    return "test-arm-token"


@pytest.mark.parametrize(("mode", "target"), [(JobMode.DRAFT, DRAFT), (JobMode.PRODUCE, PRODUCE)])
async def test_exact_target_and_template_override(tmp_path, mode, target):
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    principal = owner()
    state = await reserve(c, principal)
    if mode == JobMode.PRODUCE:
        draft = await run_draft(c, state)
        state = await c.approve(
            draft.episode_id,
            principal,
            draft.revision,
            draft.candidate_script.sha256,
            authorize_paid_calls=False,
        )
    sent = []
    ref = target.resource_id + "/executions/one-execution"

    def handler(request):
        sent.append(request)
        assert request.headers["Authorization"] == "Bearer test-arm-token"
        assert request.url.host == "management.azure.com"
        assert request.url.params["api-version"] == API_VERSION
        if request.method == "GET":
            return httpx2.Response(200, json=configured_job(target, "demo"))
        assert request.url.path == target.resource_id + "/start"
        container = json.loads(request.content)["containers"][0]
        assert container["image"] == "tao.azurecr.io/worker:sha"
        assert container["resources"] == {"cpu": 1, "memory": "2Gi"}
        assert container["command"] == ["python", "-m", "backend.job"]
        env = {entry["name"]: entry for entry in container["env"]}
        assert env["AZURE_OPENAI_API_KEY"] == {
            "name": "AZURE_OPENAI_API_KEY",
            "secretRef": "llm-key",
        }
        assert env["EPISODE_ID"]["value"] == str(state.episode_id)
        assert env["REVISION"]["value"] == str(state.revision)
        assert env["RUN_ID"]["value"] == str(state.active_run_id)
        assert env["JOB_MODE"]["value"] == mode.value
        return httpx2.Response(200, json={"id": ref})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        starter = AzureJobStarter(draft=DRAFT, produce=PRODUCE, token_provider=token, client=client)
        receipt = await starter.start(state)
    assert receipt.outcome == "accepted" and receipt.execution_ref == ref
    assert [r.method for r in sent] == ["GET", "POST"]


async def test_202_arm_operation_then_exact_execution_and_exit(tmp_path):
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    state = await reserve(c, owner())
    methods = []

    def handler(request):
        methods.append(request.method)
        if request.method == "POST":
            return httpx2.Response(202, headers={"Location": OP})
        if str(request.url) == OP:
            return httpx2.Response(200, json={"id": EXECUTION})
        if request.url.path == EXECUTION:
            return httpx2.Response(
                200, json={"id": EXECUTION, "properties": {"status": "Succeeded"}}
            )
        return httpx2.Response(200, json=configured_job(DRAFT, "demo"))

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        starter = AzureJobStarter(draft=DRAFT, produce=PRODUCE, token_provider=token, client=client)
        receipt = await starter.start(state)
        assert receipt.outcome == "unknown" and receipt.operation_ref == OP
        state = await c.record_operation(state.episode_id, 1, state.active_run_id, OP)
        state = await c.mark_start_unknown(state.episode_id, 1, state.active_run_id)
        ref = await starter.resolve_execution(state)
        assert ref == EXECUTION
        state = await c.record_execution(state.episode_id, 1, state.active_run_id, ref)
        assert await starter.observed_exit_code(state) == 0
        # Repeated UI polls are bounded, not extra ARM requests.
        assert await starter.observed_exit_code(state) == 0
    assert methods == ["GET", "POST", "GET", "GET"]


@pytest.mark.parametrize("status", [408, 409, 429, 500])
async def test_uncertain_submission_never_retries(tmp_path, status):
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    state = await reserve(c, owner())
    sent = []

    def handler(request):
        sent.append(request.method)
        return (
            httpx2.Response(status)
            if request.method == "POST"
            else httpx2.Response(200, json=configured_job(DRAFT, "demo"))
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        receipt = await AzureJobStarter(
            draft=DRAFT, produce=PRODUCE, token_provider=token, client=client
        ).start(state)
    assert receipt.outcome == "unknown"
    assert sent == ["GET", "POST"]


async def test_template_rejects_drift_before_post(tmp_path):
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    state = await reserve(c, owner())
    sent = []

    def handler(request):
        sent.append(request.method)
        return httpx2.Response(200, json=configured_job(DRAFT, "demo", retry=2))

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        receipt = await AzureJobStarter(
            draft=DRAFT, produce=PRODUCE, token_provider=token, client=client
        ).start(state)
    assert receipt.outcome == "rejected"
    assert sent == ["GET"]


async def test_operation_and_execution_ref_cannot_redirect_bearer(tmp_path):
    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    state = await reserve(c, owner())
    sent = []

    def handler(request):
        sent.append(request.method)
        if request.method == "POST":
            return httpx2.Response(202, headers={"Location": "https://evil.invalid/token"})
        return httpx2.Response(200, json=configured_job(DRAFT, "demo"))

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        starter = AzureJobStarter(draft=DRAFT, produce=PRODUCE, token_provider=token, client=client)
        receipt = await starter.start(state)
        assert receipt.outcome == "unknown" and receipt.operation_ref is None
        assert await starter.resolve_execution(state) is None
        assert await starter.observed_exit_code(state) is None
    assert sent == ["GET", "POST"]


def test_cloud_configuration_requires_two_distinct_jobs():
    with pytest.raises(ValueError, match="AZURE_DRAFT_JOB_RESOURCE_ID"):
        Settings(_env_file=None, studio_executor="azure", azure_job_resource_id=DRAFT.resource_id)
    with pytest.raises(ValueError, match="distinct"):
        Settings(
            _env_file=None,
            studio_executor="azure",
            azure_draft_job_resource_id=DRAFT.resource_id,
            azure_produce_job_resource_id=DRAFT.resource_id,
        )


@pytest.mark.parametrize("bad_secret", [False, True])
async def test_live_dispatch_checks_named_worker_key_vault_references(tmp_path, bad_secret):
    from backend.workflows.contracts import EpisodeInput

    c = WorkflowCoordinator(LocalStateStore(tmp_path), LocalArtifactStore(tmp_path))
    reserved = await c.create_episode(
        owner(),
        EpisodeInput(question="What is cosmic order?", mode="live", draft_paid_authorized=True),
        idempotency_key="live-test",
    )
    cfg = configured_job(DRAFT, "live")
    worker = cfg["properties"]["template"]["containers"][0]
    worker["env"].extend(
        [
            {"name": "LLM_PROVIDER", "value": "azure"},
            {"name": "AZURE_OPENAI_BASE_URL", "value": "https://fake.openai.azure.com/openai/v1/"},
            {"name": "AZURE_OPENAI_DEPLOYMENT", "value": "gpt-4.1-mini"},
            {"name": "VISVARUPA_MCP_URL", "value": "https://visvarupa.pages.dev/api/mcp"},
        ]
    )
    cfg["properties"]["configuration"]["secrets"] = [
        {
            "name": "llm-key",
            "keyVaultUrl": "https://taovault.vault.azure.net/secrets/gpt",
            "identity": "/subscriptions/fake/identity",
        }
    ]
    if bad_secret:
        cfg["properties"]["configuration"]["secrets"][0].pop("keyVaultUrl")
    sent = []

    def handler(request):
        sent.append(request.method)
        if request.method == "GET":
            return httpx2.Response(200, json=cfg)
        return httpx2.Response(200, json={"id": EXECUTION})

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as client:
        result = await AzureJobStarter(
            draft=DRAFT, produce=PRODUCE, token_provider=token, client=client
        ).start(reserved.state)
    assert result.outcome == ("rejected" if bad_secret else "accepted")
    assert sent == (["GET"] if bad_secret else ["GET", "POST"])
