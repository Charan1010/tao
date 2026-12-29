"""Non-blocking Azure Resource Manager start/reconciliation for distinct Container Apps Jobs.

No provisioning or credentials here. The deployment adapter injects managed-identity token
acquisition for the public Azure ARM scope. Only configured job resource IDs and their
trusted deployed templates are used; user question, image, args and keys never form ARM URLs.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx2

from backend.api.execution import LaunchReceipt
from backend.core.models import JobMode
from backend.workflows.contracts import EpisodeState

ARM = "https://management.azure.com"
API_VERSION = "2025-07-01"
ARM_SCOPE = "https://management.azure.com/.default"
_JOB = re.compile(
    r"^/subscriptions/(?P<subscription>[0-9a-f-]{36})/resourceGroups/"
    r"[A-Za-z0-9._()-]{1,90}/providers/Microsoft\.App/jobs/[a-zA-Z0-9_-]{1,64}$",
    re.IGNORECASE,
)
_ALLOWED_CONTAINER = {"name", "image", "resources", "env", "command", "args"}


@dataclass(frozen=True)
class AzureJobTarget:
    resource_id: str
    container: str = "worker"

    def __post_init__(self) -> None:
        match = _JOB.fullmatch(self.resource_id)
        if not match:
            raise ValueError("Expected configured Container Apps Job resource ID")
        UUID(match["subscription"])
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", self.container):
            raise ValueError("Invalid configured container name")

    @property
    def subscription_id(self) -> str:
        return self.resource_id.split("/")[2]

    def valid_execution(self, ref: object) -> bool:
        prefix = self.resource_id.lower() + "/executions/"
        return (
            isinstance(ref, str)
            and ref.lower().startswith(prefix)
            and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ref[len(prefix) :]))
        )

    def valid_operation(self, ref: str | None) -> bool:
        if not ref or len(ref) > 1024:
            return False
        try:
            u = urlsplit(ref)
        except ValueError:
            return False
        return (
            u.scheme == "https"
            and u.netloc == "management.azure.com"
            and u.path.lower().startswith(f"/subscriptions/{self.subscription_id.lower()}/")
            and "/providers/microsoft.app/" in u.path.lower()
            and ".." not in u.path
            and bool(re.fullmatch(r"/[a-zA-Z0-9._()/\-]+", u.path))
            and not u.fragment
            and set(parse_qs(u.query, keep_blank_values=True)) <= {"api-version"}
        )


class AzureJobStarter:
    """One POST maximum for a reserved run; accepted ARM identity may arrive later."""

    def __init__(
        self,
        *,
        draft: AzureJobTarget,
        produce: AzureJobTarget,
        token_provider: Callable[[], Awaitable[str]],
        client: httpx2.AsyncClient,
    ) -> None:
        if draft.resource_id.lower() == produce.resource_id.lower():
            raise ValueError("Draft and produce Jobs must be independent resources")
        self._targets = {JobMode.DRAFT: draft, JobMode.PRODUCE: produce}
        self._token = token_provider
        self._client = client
        self._observed: dict[UUID, tuple[float, int | None]] = {}
        self._resolved: dict[UUID, tuple[float, str | None]] = {}

    async def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {await self._token()}"}

    async def _get(
        self, path: str, headers: dict[str, str], *, request_timeout: float = 15
    ) -> httpx2.Response:
        return await self._client.get(
            ARM + path,
            params={"api-version": API_VERSION},
            headers=headers,
            follow_redirects=False,
            timeout=request_timeout,
        )

    @staticmethod
    def _template(job: dict, target: AzureJobTarget, state: EpisodeState) -> dict:
        if str(job.get("id", "")).lower() != target.resource_id.lower():
            raise ValueError("ARM returned a different job")
        props = job["properties"]
        config = props["configuration"]
        if config.get("triggerType") != "Manual":
            raise ValueError("Expected independently manually triggered job")
        manual = config.get("manualTriggerConfig") or {}
        if (
            manual.get("parallelism", 1) != 1
            or manual.get("replicaCompletionCount", 1) != 1
            or config.get("replicaRetryLimit", 0) != 0
        ):
            raise ValueError("V1 job must have one replica and no automatic retries")
        template = props["template"]
        if template.get("initContainers") or template.get("volumes"):
            raise ValueError("Unexpected V1 job topology; refusing to discard template settings")
        containers = template["containers"]
        if len(containers) != 1 or containers[0].get("name") != target.container:
            raise ValueError("Expected only the configured worker container")
        worker = containers[0]
        if any(v for k, v in worker.items() if k not in _ALLOWED_CONTAINER):
            raise ValueError("Unsupported configured worker property")
        if not worker.get("image") or not worker.get("resources"):
            raise ValueError("Missing immutable deployment template")
        env = {entry["name"]: dict(entry) for entry in worker.get("env", [])}
        if len(env) != len(worker.get("env", [])):
            raise ValueError("Duplicate configured environment variable")
        # A live job may run an explicitly enabled replay, never the reverse. Select
        # mode from the persisted reservation, not arbitrary request-supplied variables.
        deployed_mode = env.get("STUDIO_MODE", {}).get("value")
        hosted_replay = (
            state.input.mode == "demo"
            and deployed_mode == "live"
            and env.get("STUDIO_REPLAY_ENABLED", {}).get("value") == "true"
            and env.get("STUDIO_EXECUTOR", {}).get("value") == "azure"
            and env.get("STUDIO_AUTH", {}).get("value") == "entra"
        )
        if (deployed_mode != state.input.mode and not hosted_replay) or env.get(
            "STUDIO_STORAGE", {}
        ).get("value") != "azure":
            raise ValueError("Deployed job mode/storage do not match the reservation")
        if hosted_replay:
            # No inference credentials are passed to the replay execution, even though
            # the base live job template uses Key Vault. Azure managed identity remains
            # available for episode state and artifacts only through the storage adapter.
            prefixes = (
                "AZURE_OPENAI_",
                "AZURE_FLUX_",
                "AZURE_SPEECH_",
                "AZURE_VIDEO_",
                "GROQ_",
                "GEMINI_",
                "XAI_",
                "OLLAMA_",
            )
            env = {
                name: entry
                for name, entry in env.items()
                if not entry.get("secretRef")
                and not name.startswith(prefixes)
                and name not in {"LLM_PROVIDER", "VISVARUPA_MCP_URL", "MUSIC_FILE"}
            }
            env["STUDIO_MODE"] = {"name": "STUDIO_MODE", "value": "demo"}
            env["ENABLE_ANIMATION"] = {"name": "ENABLE_ANIMATION", "value": "false"}
        if state.input.mode == "live":
            # Cloud API must never hold provider credentials. Inspect only the deployed
            # worker's environment and named Key Vault references; the worker verifies
            # resolution and its real provider configuration before making billed calls.
            plain = {"AZURE_OPENAI_BASE_URL", "AZURE_OPENAI_DEPLOYMENT", "VISVARUPA_MCP_URL"}
            secret_names = {"AZURE_OPENAI_API_KEY"}
            if state.active_run.mode == JobMode.PRODUCE:
                plain |= {"AZURE_SPEECH_REGION", "AZURE_FLUX_URL", "AZURE_FLUX_DEPLOYMENT"}
                secret_names |= {"AZURE_SPEECH_KEY", "AZURE_FLUX_API_KEY"}
            secret_refs = {item.get("name"): item for item in (config.get("secrets") or [])}
            if any(not env.get(name, {}).get("value") for name in plain):
                raise ValueError("Live worker configuration incomplete")
            if env.get("LLM_PROVIDER", {}).get("value") != "azure":
                raise ValueError("Azure deployment permits only configured Azure inference")
            for name in secret_names:
                entry = env.get(name, {})
                ref = entry.get("secretRef")
                secret = secret_refs.get(ref)
                if not ref or entry.get("value") or not secret:
                    raise ValueError("Live worker requires a configured Key Vault secret reference")
                url = secret.get("keyVaultUrl", "")
                if not re.fullmatch(
                    r"https://[a-z0-9-]+\.vault\.azure\.net/secrets/[A-Za-z0-9-]+"
                    r"(?:/[A-Za-z0-9]+)?",
                    url,
                ) or not secret.get("identity"):
                    raise ValueError("Live worker secret reference is not a managed Key Vault URL")
        for name, value in {
            "EPISODE_ID": str(state.episode_id),
            "REVISION": str(state.revision),
            "RUN_ID": str(state.active_run_id),
            "JOB_MODE": state.active_run.mode.value,
        }.items():
            env[name] = {"name": name, "value": value}
        result = {k: v for k, v in worker.items() if k in _ALLOWED_CONTAINER}
        result["env"] = list(env.values())
        return {"containers": [result]}

    async def start(self, state: EpisodeState) -> LaunchReceipt:
        target = self._targets[state.active_run.mode]
        try:
            headers = await self._headers()
            current = await self._get(target.resource_id, headers)
            if current.status_code != 200:
                return LaunchReceipt("rejected")
            template = self._template(current.json(), target, state)
        except Exception:
            # No POST occurred; we know the job was not submitted by this attempt.
            return LaunchReceipt("rejected")
        try:
            response = await self._client.post(
                ARM + target.resource_id + "/start",
                params={"api-version": API_VERSION},
                headers=headers,
                json=template,
                follow_redirects=False,
                timeout=20,
            )
        except httpx2.HTTPError:
            return LaunchReceipt("unknown")
        if response.status_code in {200, 202}:
            try:
                ref = response.json().get("id")
            except (ValueError, AttributeError):
                ref = None
            if target.valid_execution(ref):
                return LaunchReceipt("accepted", ref)
            operation = response.headers.get("location")
            if target.valid_operation(operation):
                return LaunchReceipt("unknown", operation_ref=operation)
            return LaunchReceipt("unknown")
        if response.status_code in {400, 401, 403, 404, 422}:
            return LaunchReceipt("rejected")
        # Other statuses may be ambiguous. No POST retry, even for 429/5xx.
        return LaunchReceipt("unknown")

    async def resolve_execution(self, state: EpisodeState) -> str | None:
        target = self._targets[state.active_run.mode]
        operation = state.active_run.operation_ref
        if not target.valid_operation(operation):
            return None
        assert operation is not None
        cache = self._resolved.get(state.active_run_id)
        if cache and monotonic() - cache[0] < 5:
            return cache[1]
        ref = None
        try:
            response = await self._client.get(
                operation, headers=await self._headers(), follow_redirects=False, timeout=3
            )
            if response.status_code == 200:
                result = response.json().get("id")
                if target.valid_execution(result):
                    ref = result
        except Exception:
            # A transient read/token failure is not evidence of a failed execution.
            pass
        self._resolved[state.active_run_id] = (monotonic(), ref)
        return ref

    async def observed_exit_code(self, state: EpisodeState) -> int | None:
        target = self._targets[state.active_run.mode]
        ref = state.active_run.execution_ref
        if not target.valid_execution(ref):
            return None
        assert ref is not None
        cache = self._observed.get(state.active_run_id)
        if cache and monotonic() - cache[0] < 5:
            return cache[1]
        code = None
        try:
            response = await self._get(ref, await self._headers(), request_timeout=3)
            if response.status_code == 200:
                data = response.json()
                if str(data.get("id", "")).lower() == ref.lower():
                    status = data["properties"]["status"]
                    if status == "Succeeded":
                        code = 0
                    elif status in {"Failed", "Stopped", "Canceled", "Cancelled"}:
                        code = 1
        except Exception:
            # Never convert an unavailable observation to a terminal state.
            pass
        self._observed[state.active_run_id] = (monotonic(), code)
        return code
