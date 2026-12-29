"""Owner-invoked deployment runner. Never invoked by CI on push/PR.

No provider secret values, Azure account keys, or SAS are read. The caller must
authenticate with a reviewed Entra deployment identity and approve the action.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

CONFIRMATIONS = {
    "bootstrap-plan": "PLAN TAO BOOTSTRAP",
    "bootstrap-apply": "APPLY TAO BOOTSTRAP",
    "publish-images": "PUBLISH TAO IMAGES",
    "release-plan": "PLAN TAO LOCKED RELEASE",
    "release-locked": "APPLY TAO LOCKED RELEASE",
    "enable-studio": "ENABLE TAO AFTER OWNER SIGN-IN",
    "lock-studio": "LOCK TAO STUDIO",
}
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._()-]{0,89}")
ARM = "https://management.azure.com"
ACA_VERSION = "2025-07-01"
PUBLIC_DEMO_PATHS = {
    "/",
    "/public-demo/config",
    "/public-demo/data",
    "/public-demo/media",
    "/public-demo/script.js",
    "/public-demo/style.css",
}


def require_confirmation(action: str, text: str) -> None:
    if CONFIRMATIONS.get(action) != text:
        raise SystemExit("The typed confirmation does not match the requested deployment action")


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name) or default
    if value is None or not value.strip() or value.startswith("REPLACE_"):
        raise SystemExit(f"Required non-secret deployment setting is missing: {name}")
    return value.strip()


def optional(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def uuid_value(value: str) -> str:
    return str(UUID(value))


def name_value(value: str) -> str:
    if not SAFE_NAME.fullmatch(value):
        raise ValueError("Invalid resource name")
    return value


def https_url(
    value: str,
    *,
    suffixes: tuple[str, ...] | None = None,
    allowed_queries: tuple[str, ...] = ("",),
) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query not in allowed_queries
        or parsed.fragment
        or parsed.port not in (None, 443)
        or (suffixes is not None and not parsed.hostname.endswith(suffixes))
    ):
        raise ValueError("Expected a reviewed HTTPS service endpoint")
    return value


def flux_url(value: str) -> str:
    # Match the provider's accepted Azure hosts, path and fixed preview version.
    # Other service URLs retain the no-query policy.
    https_url(
        value,
        suffixes=(
            ".api.cognitive.microsoft.com",
            ".cognitiveservices.azure.com",
            ".services.ai.azure.com",
        ),
        allowed_queries=("", "api-version=preview"),
    )
    if urlsplit(value).path.rstrip("/") not in (
        "",
        "/providers/blackforestlabs/v1/flux-2-pro",
    ):
        raise ValueError("Expected a reviewed FLUX.2-pro endpoint")
    return value


def reviewed_location(actual: str, expected: str) -> bool:
    # ARM may return a display name such as Central India rather than centralindia.
    return (
        isinstance(actual, str)
        and re.fullmatch(r"[a-z0-9]+", expected) is not None
        and re.fullmatch(r"[A-Za-z0-9 ]+", actual) is not None
        and actual.lower().replace(" ", "") == expected
    )


def run(*args: str, capture: bool = True) -> str:
    result = subprocess.run(
        args,
        check=True,
        text=True,
        capture_output=capture,
    )
    return result.stdout.strip() if capture else ""


def az(*args: str, output: str = "json"):
    # Never print a full ARM response; it may contain configuration metadata.
    raw = run("az", *args, "--only-show-errors", "--output", output)
    if output == "json":
        return json.loads(raw) if raw else None
    return raw


def azure_context() -> tuple[str, str, str]:
    if az("cloud", "show", "--query", "name", output="tsv") != "AzureCloud":
        raise SystemExit("Tao v1 supports public Azure only")
    subscription = uuid_value(env("AZURE_SUBSCRIPTION_ID"))
    tenant = uuid_value(env("AZURE_TENANT_ID"))
    account = az("account", "show")
    if account["id"] != subscription or account["tenantId"] != tenant:
        raise SystemExit("Azure CLI identity is not the reviewed subscription/tenant")
    rg = name_value(env("TAO_RESOURCE_GROUP"))
    if not az("group", "exists", "--name", rg):
        raise SystemExit("Create the dedicated Tao resource group explicitly first")
    prefix = env("TAO_PREFIX", "tao")
    if not re.fullmatch(r"[a-z][a-z0-9]{2,9}", prefix):
        raise ValueError("TAO_PREFIX must be 3–10 lowercase alphanumeric characters")
    return subscription, rg, prefix


def secret_names() -> dict[str, str]:
    names = {
        "entraSecretName": env("TAO_ENTRA_SECRET_NAME", "tao-entra-client-secret"),
        "openAiSecretName": env("TAO_OPENAI_SECRET_NAME", "tao-openai-key"),
        "speechSecretName": env("TAO_SPEECH_SECRET_NAME", "tao-speech-key"),
        "fluxSecretName": env("TAO_FLUX_SECRET_NAME", "tao-flux-key"),
    }
    if any(not re.fullmatch(r"[A-Za-z0-9-]{1,127}", v) for v in names.values()):
        raise ValueError("Invalid Key Vault secret name")
    return names


def bootstrap_params(rg: str, prefix: str) -> dict:
    location = env("TAO_LOCATION")
    if not re.fullmatch(r"[a-z0-9]+", location):
        raise ValueError("Invalid Azure region")
    reuse = env("TAO_REUSE_EXISTING_ENVIRONMENT", "false")
    if reuse not in {"true", "false"}:
        raise ValueError("TAO_REUSE_EXISTING_ENVIRONMENT must be true or false")
    existing_name, existing_rg = "", rg
    if reuse == "true":
        existing_name = name_value(env("TAO_EXISTING_ENVIRONMENT_NAME"))
        existing_rg = name_value(env("TAO_EXISTING_ENVIRONMENT_RG"))
        # Existing environment is inspected, never modified here.
        actual = az(
            "resource",
            "show",
            "--resource-group",
            existing_rg,
            "--name",
            existing_name,
            "--resource-type",
            "Microsoft.App/managedEnvironments",
            "--query",
            "location",
            output="tsv",
        )
        if not reviewed_location(actual, location):
            raise ValueError("Existing environment location differs from reviewed location")
    vault = env("TAO_VAULT_NAME")
    vault_rg = name_value(env("TAO_VAULT_RG", rg))
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{1,22}[A-Za-z0-9]", vault):
        raise ValueError("Invalid Key Vault name")
    if (
        az(
            "keyvault",
            "show",
            "--name",
            vault,
            "--resource-group",
            vault_rg,
            "--query",
            "properties.enableRbacAuthorization",
            output="tsv",
        ).lower()
        != "true"
    ):
        raise SystemExit("The existing Key Vault must use Azure RBAC authorization")
    pusher = optional("TAO_ACR_PUSH_OBJECT_ID")
    return {
        "prefix": prefix,
        "location": location,
        "reuseExistingEnvironment": reuse == "true",
        "existingEnvironmentName": existing_name,
        "existingEnvironmentResourceGroup": existing_rg,
        "vaultName": vault,
        "vaultResourceGroup": vault_rg,
        **secret_names(),
        "registryPushPrincipalObjectId": uuid_value(pusher) if pusher else "",
    }


def parameter_file(path: Path, parameters: dict) -> Path:
    path.write_text(
        json.dumps(
            {
                "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
                "contentVersion": "1.0.0.0",
                "parameters": {k: {"value": v} for k, v in parameters.items()},
            }
        ),
        encoding="utf-8",
    )
    return path


def checked_plan(plan: dict) -> list[dict]:
    changes = plan.get("changes")
    if not isinstance(changes, list):
        raise ValueError("No usable ARM what-if changes")
    concise = [
        {"changeType": row["changeType"], "resourceId": row["resourceId"]} for row in changes
    ]
    if any(row["changeType"].lower() == "delete" for row in concise):
        raise SystemExit("Refusing a deployment plan containing a resource deletion")
    if any(row["changeType"].lower() == "unsupported" for row in concise):
        raise SystemExit("ARM could not evaluate a resource; inspect the what-if before deploying")
    return concise


def deployment(rg: str, name: str, template: Path, params: dict, apply: bool, temp: Path):
    file = parameter_file(temp / "parameters.json", params)
    common = (
        "--resource-group",
        rg,
        "--name",
        name,
        "--template-file",
        str(template),
        "--parameters",
        "@" + str(file),
    )
    plan = az(
        "deployment",
        "group",
        "what-if",
        *common,
        "--mode",
        "Incremental",
        "--result-format",
        "ResourceIdOnly",
        "--no-pretty-print",
    )
    print(json.dumps(checked_plan(plan), indent=2))
    if apply:
        az("deployment", "group", "create", *common, "--mode", "Incremental", output="none")
        print("Azure deployment completed. No jobs were started.")


def bootstrap_outputs(rg: str, prefix: str) -> dict:
    raw = az(
        "deployment",
        "group",
        "show",
        "--resource-group",
        rg,
        "--name",
        f"{prefix}-bootstrap",
        "--query",
        "properties.outputs",
    )
    output = {k: row["value"] for k, row in raw.items()}
    if output["identityNames"] != {r: f"{prefix}-{r}-mi" for r in ("api", "draft", "produce")}:
        raise ValueError("The existing bootstrap does not match the reviewed prefix")
    location = env("TAO_LOCATION")
    if not reviewed_location(output["environmentLocation"], location):
        raise ValueError("Bootstrap location differs from reviewed location")
    output["environmentLocation"] = location
    if not re.fullmatch(r"[a-z0-9]+\.azurecr\.io", output["registryLoginServer"]):
        raise ValueError("Unexpected ACR endpoint")
    vault = https_url(output["vaultUri"], suffixes=(".vault.azure.net",))
    if urlsplit(vault).hostname != env("TAO_VAULT_NAME").lower() + ".vault.azure.net":
        raise ValueError("Bootstrap vault differs from reviewed vault")
    return output


def reviewed_sha() -> str:
    revision = env("GITHUB_SHA")
    if not SHA.fullmatch(revision) or run("git", "rev-parse", "HEAD") != revision:
        raise SystemExit("Image and templates must use the same reviewed main commit")
    if env("GITHUB_REF") != "refs/heads/main":
        raise SystemExit("Deployments may run only from the main branch")
    return revision


def registry_digest(registry: str, role: str, revision: str) -> str:
    digest = az(
        "acr",
        "repository",
        "show",
        "--name",
        registry,
        "--image",
        f"tao/{role}:{revision}",
        "--query",
        "digest",
        output="tsv",
    )
    if not DIGEST.fullmatch(digest) or digest == "sha256:" + "0" * 64:
        raise ValueError("ACR did not return a valid manifest digest")
    return digest


def publish_images(boot: dict, revision: str) -> None:
    registry = boot["registryName"]
    server = boot["registryLoginServer"]
    # Check all tags before any push. A repeat publish must not replace existing SHA tags.
    repositories = az("acr", "repository", "list", "--name", registry)
    for role in ("api", "draft", "produce"):
        repository = f"tao/{role}"
        if repository in repositories:
            tags = az(
                "acr", "repository", "show-tags", "--name", registry, "--repository", repository
            )
            if revision in tags:
                raise SystemExit(
                    "At least one SHA tag already exists. Reuse the reviewed triplet or "
                    "resolve partial publish manually; never overwrite."
                )
    az("acr", "login", "--name", registry, output="none")
    for role in ("api", "draft", "produce"):
        image = f"{server}/tao/{role}:{revision}"
        run("docker", "build", "--target", role, "--tag", image, ".", capture=False)
        run("docker", "push", image, capture=False)
        digest = registry_digest(registry, role, revision)
        local = run("docker", "image", "inspect", image, "--format", "{{json .RepoDigests}}")
        if f"{server}/tao/{role}@{digest}" not in json.loads(local):
            raise ValueError("Registry digest differs from the pushed local image")
        print(f"{role}: {digest}")


def checked_digest(value: str) -> str:
    if not DIGEST.fullmatch(value) or value == "sha256:" + "0" * 64:
        raise ValueError("Expected nonzero immutable image digest")
    return value


def studio_params(
    boot: dict, prefix: str, revision: str, *, image_digests: dict[str, str] | None = None
) -> dict:
    tenant = uuid_value(env("TAO_OWNER_TENANT_ID"))
    if tenant != uuid_value(env("AZURE_TENANT_ID")):
        raise ValueError("Owner tenant must be the reviewed Azure tenant")
    max_seconds = int(env("TAO_MAX_TARGET_SECONDS", "180"))
    min_replicas = int(env("TAO_API_MIN_REPLICAS", "1"))
    if not 15 <= max_seconds <= 180 or min_replicas not in (0, 1):
        raise ValueError("Invalid V1 duration/replica limit")
    public_mode = env("TAO_PUBLIC_DEMO_ONLY", "true").lower()
    if public_mode not in {"true", "false"}:
        raise SystemExit("TAO_PUBLIC_DEMO_ONLY must be true or false")
    keys = (
        "environmentId",
        "environmentDefaultDomain",
        "registryName",
        "storageAccountName",
        "dispatchRoleId",
        "vaultUri",
    )
    return {
        "prefix": prefix,
        "location": boot["environmentLocation"],
        **{k: boot[k] for k in keys},
        **secret_names(),
        "entraClientId": uuid_value(env("TAO_ENTRA_CLIENT_ID")),
        "ownerTenantId": tenant,
        "ownerObjectId": uuid_value(env("TAO_OWNER_OBJECT_ID")),
        **{
            f"{r}ImageDigest": (
                registry_digest(boot["registryName"], r, revision)
                if image_digests is None
                else checked_digest(image_digests[r])
            )
            for r in ("api", "draft", "produce")
        },
        "azureOpenAiBaseUrl": https_url(env("TAO_AZURE_OPENAI_BASE_URL"), suffixes=(".azure.com",)),
        "azureOpenAiDeployment": env("TAO_AZURE_OPENAI_DEPLOYMENT", "gpt-4.1-mini"),
        "azureSpeechRegion": env("TAO_AZURE_SPEECH_REGION"),
        "azureFluxUrl": flux_url(env("TAO_AZURE_FLUX_URL")),
        "azureFluxDeployment": env("TAO_AZURE_FLUX_DEPLOYMENT", "FLUX.2-pro"),
        "enableStudio": False,
        "publicDemoOnly": public_mode == "true",
        # First-time role assignment is an owner operation, not a routine Contributor release.
        "assignJobDispatchRoles": False,
        "apiMinReplicas": min_replicas,
        "maxTargetSeconds": max_seconds,
    }


def arm_get(resource_id: str):
    return az("rest", "--method", "get", "--uri", f"{ARM}{resource_id}?api-version={ACA_VERSION}")


def check_auth(doc: dict, params: dict) -> None:
    p = doc["properties"]
    v = p["globalValidation"]
    aad = p["identityProviders"]["azureActiveDirectory"]
    issuer = f"https://login.microsoftonline.com/{params['ownerTenantId']}/v2.0"
    if not (
        p["platform"]["enabled"]
        and v["unauthenticatedClientAction"] == "RedirectToLoginPage"
        and v.get("redirectToProvider") == "azureactivedirectory"
        and set(v.get("excludedPaths") or [])
        == (PUBLIC_DEMO_PATHS if params.get("publicDemoOnly") else set())
        and p["httpSettings"]["requireHttps"]
        and aad["enabled"]
        and aad["registration"]["openIdIssuer"].rstrip("/") == issuer
        and aad["registration"]["clientId"] == params["entraClientId"]
        and aad["registration"]["clientSecretSettingName"] == "entra-client-secret"
        and aad["validation"]["allowedAudiences"] == [params["entraClientId"]]
        and aad["validation"]["defaultAuthorizationPolicy"]["allowedPrincipals"]["identities"]
        == [params["ownerObjectId"]]
    ):
        raise SystemExit(
            "Easy Auth tenant/audience/owner allowlist is not the exact reviewed configuration"
        )


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def assert_ingress_auth(origin: str, params: dict):
    # Test both unauthenticated and a forged, exact owner-shaped header. Neither may reach
    # the locked app or reveal any actual episode. Do not follow redirects or send tokens.
    principal = base64.b64encode(
        json.dumps(
            {
                "auth_typ": "aad",
                "claims": [
                    {"typ": "tid", "val": params["ownerTenantId"]},
                    {"typ": "oid", "val": params["ownerObjectId"]},
                ],
            }
        ).encode()
    ).decode()
    opener = build_opener(NoRedirect())
    for headers in ({}, {"X-MS-CLIENT-PRINCIPAL": principal}):
        try:
            with opener.open(Request(origin + "/api/episodes", headers=headers), timeout=80):
                raise SystemExit("Unauthenticated request unexpectedly reached a readable API")
        except HTTPError as exc:
            if exc.code in (401, 403):
                continue
            target = exc.headers.get("Location", "")
            if exc.code in (302, 303, 307) and "/.auth/login/aad" in target:
                continue
            raise SystemExit(f"Expected Entra challenge, got HTTP {exc.code}") from None
    print("HTTPS ingress rejected unauthenticated and forged owner claims.")


def app_resource(subscription: str, rg: str, prefix: str) -> str:
    return (
        f"/subscriptions/{subscription}/resourceGroups/{rg}"
        f"/providers/Microsoft.App/containerApps/{prefix}-studio"
    )


def deployed_bool(entries: list[dict], name: str, *, absent: bool | None = None) -> bool:
    """Parse ARM's string bool representation without accepting malformed or duplicate flags."""
    matches = [e for e in entries if e.get("name") == name]
    if not matches and absent is not None:
        return absent
    if len(matches) != 1:
        raise SystemExit(f"Missing or duplicate deployed boolean flag: {name}")
    value = matches[0].get("value")
    if not isinstance(value, str) or value.lower() not in {"true", "false"}:
        raise SystemExit(f"Unexpected deployed boolean flag: {name}")
    if matches[0].get("secretRef"):
        raise SystemExit(f"Unexpected deployed boolean secret reference: {name}")
    return value.lower() == "true"


def deployed_public_mode(app: dict) -> bool:
    # Missing is only the pre-public-demo private deployment compatibility case;
    # assert_app and check_auth still compare the expected mode and exact exclusions.
    return deployed_bool(
        app["properties"]["template"]["containers"][0]["env"],
        "STUDIO_PUBLIC_DEMO_ONLY",
        absent=False,
    )


def assert_public_ingress(origin: str, *, enabled: bool) -> None:
    """Verify the narrowly excluded public endpoints, not an owner session."""
    opener = build_opener(NoRedirect())
    try:
        with opener.open(Request(origin + "/public-demo/config"), timeout=80) as response:
            doc = json.loads(response.read(32_768))
            if (
                not enabled
                or doc.get("mode") != "public-demo"
                or doc.get("read_only") is not True
                or {row["id"] for row in doc.get("samples", [])} != {"gita", "katha"}
            ):
                raise SystemExit("Public demo did not return the exact read-only allowlist")
    except HTTPError as exc:
        if not enabled and exc.code == 503:
            return
        raise SystemExit(f"Expected public demo, got HTTP {exc.code}") from None
    with opener.open(Request(origin + "/"), timeout=80) as response:
        if b"PUBLIC DEMO" not in response.read(65_536):
            raise SystemExit("Public demo root is not the read-only showcase")


def assert_app(app: dict, boot: dict, params: dict, *, enabled: bool) -> str:
    expected = f"https://{params['prefix']}-studio.{boot['environmentDefaultDomain']}"
    p = app["properties"]
    actual = "https://" + p["configuration"]["ingress"]["fqdn"]
    container = p["template"]["containers"][0]
    values = {e["name"]: e.get("value") for e in container["env"]}
    if (
        actual != expected
        or p["configuration"]["ingress"]["allowInsecure"]
        or values.get("STUDIO_ALLOWED_ORIGIN") != expected
        or deployed_bool(container["env"], "STUDIO_SERVING_ENABLED") != enabled
        or deployed_public_mode(app) != bool(params.get("publicDemoOnly"))
        or container["image"] != f"{boot['registryLoginServer']}/tao/api@{params['apiImageDigest']}"
    ):
        raise SystemExit("App origin, lock state, or image differs from reviewed deployment")
    return actual


def assert_jobs(subscription: str, rg: str, boot: dict, params: dict):
    for role in ("draft", "produce"):
        rid = (
            f"/subscriptions/{subscription}/resourceGroups/{rg}"
            f"/providers/Microsoft.App/jobs/{params['prefix']}-{role}"
        )
        props = arm_get(rid)["properties"]
        cfg = props["configuration"]
        worker = props["template"]["containers"]
        if len(worker) != 1:
            raise SystemExit(
                "A worker image or manual job contract differs from the reviewed release"
            )
        entries = worker[0].get("env", [])
        worker_env = {e["name"] for e in entries}
        public_mode = bool(params.get("publicDemoOnly"))
        if public_mode and (
            not deployed_bool(entries, "STUDIO_PUBLIC_DEMO_ONLY")
            or {"AZURE_OPENAI_API_KEY", "AZURE_SPEECH_KEY", "AZURE_FLUX_API_KEY"} & worker_env
        ):
            raise SystemExit("Public demo worker kill switch or credential isolation missing")
        if not public_mode and deployed_bool(entries, "STUDIO_PUBLIC_DEMO_ONLY", absent=False):
            raise SystemExit("Private deployment worker mode mismatch")
        if not (
            cfg["triggerType"] == "Manual"
            and cfg["replicaRetryLimit"] == 0
            and cfg["manualTriggerConfig"]["parallelism"] == 1
            and cfg["manualTriggerConfig"]["replicaCompletionCount"] == 1
            and len(worker) == 1
            and worker[0]["image"]
            == f"{boot['registryLoginServer']}/tao/{role}@{params[f'{role}ImageDigest']}"
        ):
            raise SystemExit(
                "A worker image or manual job contract differs from the reviewed release"
            )


def dispatch_role_guid(value: str, subscription: str, rg: str) -> str:
    # Azure can return the same role definition with the subscription-level
    # resource ID even when Bicep created it through a resource-group scope.
    prefix = f"/subscriptions/{subscription}".lower()
    path, _, guid = value.lower().rpartition("/")
    suffix = "/providers/microsoft.authorization/roledefinitions"
    if path not in (prefix + suffix, prefix + f"/resourcegroups/{rg.lower()}" + suffix):
        raise ValueError("Unexpected job dispatch role definition scope")
    return uuid_value(guid)


def assert_job_dispatch_roles(subscription: str, rg: str, boot: dict, params: dict) -> None:
    """Owner grants these once; routine Contributor releases cannot assign roles."""
    principal = az(
        "identity",
        "show",
        "--name",
        f"{params['prefix']}-api-mi",
        "--resource-group",
        rg,
        "--query",
        "principalId",
        output="tsv",
    )
    expected_role = dispatch_role_guid(boot["dispatchRoleId"], subscription, rg)
    for role in ("draft", "produce"):
        scope = (
            f"/subscriptions/{subscription}/resourceGroups/{rg}"
            f"/providers/Microsoft.App/jobs/{params['prefix']}-{role}"
        )
        # Azure CLI rejects --all combined with --scope. Restrict the listing
        # to the exact job; retain the canonical role GUID and principal checks.
        assignments = az("role", "assignment", "list", "--scope", scope)
        matched = False
        for row in assignments:
            if (
                row["principalId"].lower() != principal.lower()
                or row["scope"].lower() != scope.lower()
                or row.get("condition")
            ):
                continue
            try:
                matched = (
                    dispatch_role_guid(row["roleDefinitionId"], subscription, rg) == expected_role
                )
            except ValueError:
                continue
            if matched:
                break
        if not matched:
            raise SystemExit(
                f"Owner must grant the scoped Tao {role} job dispatch role before enabling."
            )


def locked_release_digests(rg: str, prefix: str) -> dict[str, str]:
    # Enabling is not an image release. Read only the non-secret digest fields
    # of the successful, previously approved locked ARM deployment.
    release = az(
        "deployment",
        "group",
        "show",
        "--resource-group",
        rg,
        "--name",
        f"{prefix}-studio-release",
        "--query",
        "{state:properties.provisioningState,enabled:properties.outputs.servingEnabled.value,"
        "api:properties.parameters.apiImageDigest.value,"
        "draft:properties.parameters.draftImageDigest.value,"
        "produce:properties.parameters.produceImageDigest.value}",
    )
    if release["state"] != "Succeeded" or release["enabled"] is not False:
        raise SystemExit("Expected a successful prior locked release")
    return {role: checked_digest(release[role]) for role in ("api", "draft", "produce")}


def wait_ingress_auth(origin: str, params: dict, *, enabled: bool = False) -> None:
    # Retry transient Azure routing/startup errors; never accept them as proof
    # of authentication. Other errors (including readable unauthenticated API)
    # fail immediately.
    for attempt in range(18):
        try:
            assert_ingress_auth(origin, params)
            if params.get("publicDemoOnly"):
                assert_public_ingress(origin, enabled=enabled)
            return
        except SystemExit as exc:
            if not re.fullmatch(
                r"Expected (?:Entra challenge|public demo), got HTTP (502|503|504)", str(exc)
            ):
                raise
            if attempt == 17:
                raise
            time.sleep(10)


def set_lock(rg: str, prefix: str, enabled: bool) -> None:
    az(
        "containerapp",
        "update",
        "--name",
        f"{prefix}-studio",
        "--resource-group",
        rg,
        "--set-env-vars",
        f"STUDIO_SERVING_ENABLED={str(enabled).lower()}",
        output="none",
    )


def main(action: str, confirmation: str):
    require_confirmation(action, confirmation)
    revision = reviewed_sha()
    subscription, rg, prefix = azure_context()
    compiled = Path(env("TAO_COMPILED_INFRA_DIR"))
    with tempfile.TemporaryDirectory(prefix="tao-deploy-") as tmp:
        temp = Path(tmp)
        if action in {"bootstrap-plan", "bootstrap-apply"}:
            deployment(
                rg,
                f"{prefix}-bootstrap",
                compiled / "bootstrap.json",
                bootstrap_params(rg, prefix),
                action == "bootstrap-apply",
                temp,
            )
            return
        if action == "lock-studio":
            # Emergency lock does not depend on ACR or current image / bootstrap metadata.
            set_lock(rg, prefix, False)
            print("Studio serving locked; no jobs were started or stopped.")
            return
        boot = bootstrap_outputs(rg, prefix)
        if action == "publish-images":
            publish_images(boot, revision)
            return
        params = studio_params(
            boot,
            prefix,
            revision,
            image_digests=locked_release_digests(rg, prefix) if action == "enable-studio" else None,
        )
        if action in {"release-plan", "release-locked"}:
            deployment(
                rg,
                f"{prefix}-studio-release",
                compiled / "studio.json",
                params,
                action == "release-locked",
                temp,
            )
            if action == "release-locked":
                rid = app_resource(subscription, rg, prefix)
                origin = assert_app(arm_get(rid), boot, params, enabled=False)
                check_auth(arm_get(rid + "/authConfigs/current"), params)
                assert_jobs(subscription, rg, boot, params)
                wait_ingress_auth(origin, params)
                print("Studio deployed locked. Verify owner sign-in and callback before enabling.")
            return
        if action == "enable-studio":
            rid = app_resource(subscription, rg, prefix)
            origin = assert_app(arm_get(rid), boot, params, enabled=False)
            check_auth(arm_get(rid + "/authConfigs/current"), params)
            assert_jobs(subscription, rg, boot, params)
            assert_job_dispatch_roles(subscription, rg, boot, params)
            wait_ingress_auth(origin, params)
            try:
                set_lock(rg, prefix, True)
                assert_app(arm_get(rid), boot, params, enabled=True)
                check_auth(arm_get(rid + "/authConfigs/current"), params)
                wait_ingress_auth(origin, params, enabled=True)
            except BaseException:
                # The owner approved enabling only if the security checks pass.
                # Fail closed on an ambiguous or unsuccessful enable.
                set_lock(rg, prefix, False)
                raise
            print("Studio enabled in configured mode. No jobs or paid inference were triggered.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--action", required=True, choices=CONFIRMATIONS)
    parser.add_argument("--confirmation", required=True)
    args = parser.parse_args()
    main(args.action, args.confirmation)
