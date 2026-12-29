"""Only mocked deployment runner tests. Never authenticate or call Azure here."""

from __future__ import annotations

import copy
import json
from urllib.error import HTTPError

import pytest

from scripts import deploy_azure as deploy

OWNER = "3a111111-1111-4111-8111-111111111111"
TENANT = "3a222222-2222-4222-8222-222222222222"
CLIENT = "3a333333-3333-4333-8333-333333333333"
PARAMS = {"ownerTenantId": TENANT, "ownerObjectId": OWNER, "entraClientId": CLIENT}


@pytest.mark.parametrize("action,phrase", deploy.CONFIRMATIONS.items())
def test_exact_confirmation(action, phrase):
    deploy.require_confirmation(action, phrase)
    with pytest.raises(SystemExit):
        deploy.require_confirmation(action, phrase.lower())
    with pytest.raises(SystemExit):
        deploy.require_confirmation(action, "")


def test_no_provision_before_confirmation(monkeypatch):
    monkeypatch.setattr(deploy, "azure_context", lambda: pytest.fail("Azure must not be contacted"))
    with pytest.raises(SystemExit):
        deploy.main("bootstrap-apply", "yes")


def test_main_exact_checkout(monkeypatch):
    sha = "a" * 40
    monkeypatch.setenv("GITHUB_SHA", sha)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setattr(deploy, "run", lambda *a: sha)
    assert deploy.reviewed_sha() == sha
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    with pytest.raises(SystemExit):
        deploy.reviewed_sha()


def test_what_if_rejects_delete_unsupported_and_missing():
    plan = {"changes": [{"resourceId": "/tao/job", "changeType": "Create", "sensitive": "x"}]}
    assert deploy.checked_plan(plan) == [{"resourceId": "/tao/job", "changeType": "Create"}]
    for kind in ("Delete", "Unsupported"):
        with pytest.raises(SystemExit):
            deploy.checked_plan({"changes": [{"resourceId": "/tao/job", "changeType": kind}]})
    with pytest.raises(ValueError):
        deploy.checked_plan({})


def auth_doc():
    return {
        "properties": {
            "platform": {"enabled": True},
            "globalValidation": {
                "unauthenticatedClientAction": "RedirectToLoginPage",
                "redirectToProvider": "azureactivedirectory",
                "excludedPaths": [],
            },
            "httpSettings": {"requireHttps": True},
            "identityProviders": {
                "azureActiveDirectory": {
                    "enabled": True,
                    "registration": {
                        "openIdIssuer": f"https://login.microsoftonline.com/{TENANT}/v2.0",
                        "clientId": CLIENT,
                        "clientSecretSettingName": "entra-client-secret",
                    },
                    "validation": {
                        "allowedAudiences": [CLIENT],
                        "defaultAuthorizationPolicy": {
                            "allowedPrincipals": {"identities": [OWNER]}
                        },
                    },
                }
            },
        }
    }


@pytest.mark.parametrize(
    "change", ["anonymous", "excluded", "owner", "tenant", "https", "disabled"]
)
def test_auth_config_must_match_owner_exactly(change):
    original = auth_doc()
    deploy.check_auth(original, PARAMS)
    bad = copy.deepcopy(original)
    p = bad["properties"]
    aad = p["identityProviders"]["azureActiveDirectory"]
    if change == "anonymous":
        p["globalValidation"]["unauthenticatedClientAction"] = "AllowAnonymous"
    elif change == "excluded":
        p["globalValidation"]["excludedPaths"] = ["/api/*"]
    elif change == "owner":
        aad["validation"]["defaultAuthorizationPolicy"]["allowedPrincipals"]["identities"].append(
            CLIENT
        )
    elif change == "tenant":
        aad["registration"]["openIdIssuer"] = f"https://login.microsoftonline.com/{CLIENT}/v2.0"
    elif change == "https":
        p["httpSettings"]["requireHttps"] = False
    else:
        p["platform"]["enabled"] = False
    with pytest.raises(SystemExit):
        deploy.check_auth(bad, PARAMS)


def test_forged_header_rejected_at_https_ingress(monkeypatch):
    seen = []

    class Opener:
        def open(self, request, timeout):
            seen.append(request)
            raise HTTPError(
                request.full_url, 302, "challenge", {"Location": "/.auth/login/aad"}, None
            )

    monkeypatch.setattr(deploy, "build_opener", lambda *_: Opener())
    deploy.assert_ingress_auth("https://studio.example", PARAMS)
    assert len(seen) == 2 and not seen[0].headers
    assert seen[1].get_header("X-ms-client-principal")

    class Unauthenticated:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 503, "locked app not auth", {}, None)

    monkeypatch.setattr(deploy, "build_opener", lambda *_: Unauthenticated())
    with pytest.raises(SystemExit):
        deploy.assert_ingress_auth("https://studio.example", PARAMS)


def test_existing_sha_tag_never_overwritten(monkeypatch):
    rev = "a" * 40
    seen = []

    def az(*args, **kwargs):
        seen.append(args)
        if args[:3] == ("acr", "repository", "list"):
            return ["tao/produce"]
        if args[:3] == ("acr", "repository", "show-tags"):
            return [rev]
        pytest.fail(f"Unexpected Azure write {args}")

    monkeypatch.setattr(deploy, "az", az)
    monkeypatch.setattr(deploy, "run", lambda *a, **kw: pytest.fail("Docker must not run"))
    with pytest.raises(SystemExit):
        deploy.publish_images(
            {"registryName": "taoacr", "registryLoginServer": "taoacr.azurecr.io"}, rev
        )
    assert len(seen) == 2


def test_three_role_digests_are_confirmed_after_push(monkeypatch):
    rev = "b" * 40
    seen = []
    boot = {"registryName": "taoacr", "registryLoginServer": "taoacr.azurecr.io"}
    digest = "sha256:" + "c" * 64

    def az(*args, **kwargs):
        if args[:3] == ("acr", "repository", "list"):
            return []
        if args[:2] == ("acr", "login"):
            return ""
        if args[:3] == ("acr", "repository", "show"):
            return digest
        pytest.fail(f"Unexpected call {args}")

    def run(*args, **kw):
        seen.append(args)
        if args[:3] == ("docker", "image", "inspect"):
            return json.dumps([args[3].split(":")[0] + "@" + digest])
        return ""

    monkeypatch.setattr(deploy, "az", az)
    monkeypatch.setattr(deploy, "run", run)
    deploy.publish_images(boot, rev)
    assert sum(a[:2] == ("docker", "build") for a in seen) == 3
    assert sum(a[:2] == ("docker", "push") for a in seen) == 3


def test_environment_blank_defaults_and_endpoint_validation(monkeypatch):
    monkeypatch.setenv("TAO_PREFIX", "")
    assert deploy.env("TAO_PREFIX", "tao") == "tao"
    for url in (
        "http://x.openai.azure.com",
        "https://evil.example",
        "https://x.openai.azure.com/?key=abc",
        "https://a:b@x.openai.azure.com",
    ):
        with pytest.raises(ValueError):
            deploy.https_url(url, suffixes=(".azure.com",))


def test_job_dispatch_assignments_required_before_enable(monkeypatch):
    subscription = "00000000-0000-0000-0000-000000000000"
    rg = "tao-rg"
    principal = OWNER
    role_guid = "11111111-1111-1111-1111-111111111111"
    role_id = (
        f"/subscriptions/{subscription}/providers/Microsoft.Authorization/"
        f"roleDefinitions/{role_guid}"
    )
    boot = {
        "dispatchRoleId": (
            f"/subscriptions/{subscription}/resourceGroups/{rg}"
            f"/providers/Microsoft.Authorization/roleDefinitions/{role_guid}"
        )
    }
    params = {"prefix": "tao"}
    missing = False

    def az(*args, **kwargs):
        if args[:2] == ("identity", "show"):
            return principal
        if args[:3] == ("role", "assignment", "list"):
            assert args[:4] == ("role", "assignment", "list", "--scope")
            assert len(args) == 5
            scope = args[4]
            if missing and scope.endswith("produce"):
                return []
            return [{"principalId": principal, "roleDefinitionId": role_id, "scope": scope}]
        pytest.fail("Unexpected Azure operation")

    monkeypatch.setattr(deploy, "az", az)
    deploy.assert_job_dispatch_roles(subscription, rg, boot, params)
    missing = True
    with pytest.raises(SystemExit):
        deploy.assert_job_dispatch_roles(subscription, rg, boot, params)


@pytest.mark.parametrize("location", ["Central India", "centralindia", "central india"])
def test_bootstrap_outputs_accepts_azure_display_region(monkeypatch, location):
    monkeypatch.setenv("TAO_LOCATION", "centralindia")
    monkeypatch.setenv("TAO_VAULT_NAME", "tao-vault")
    outputs = {
        "identityNames": {
            "api": "tao-api-mi",
            "draft": "tao-draft-mi",
            "produce": "tao-produce-mi",
        },
        "environmentLocation": location,
        "registryLoginServer": "taoacr.azurecr.io",
        "vaultUri": "https://tao-vault.vault.azure.net/",
    }

    def az(*args, **kwargs):
        assert args[:3] == ("deployment", "group", "show")
        return {key: {"value": value} for key, value in outputs.items()}

    monkeypatch.setattr(deploy, "az", az)
    assert deploy.bootstrap_outputs("tao-rg", "tao")["environmentLocation"] == "centralindia"
    outputs["environmentLocation"] = "South India"
    with pytest.raises(ValueError, match="Bootstrap location differs"):
        deploy.bootstrap_outputs("tao-rg", "tao")


@pytest.mark.parametrize("actual", ["central-india", "Central India!", "", None, "East US"])
def test_reviewed_location_rejects_invalid_or_different_regions(actual):
    assert not deploy.reviewed_location(actual, "centralindia")


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://tao-model.services.ai.azure.com",
        "https://tao-model.services.ai.azure.com/providers/blackforestlabs/v1/flux-2-pro",
        "https://tao-model.services.ai.azure.com/providers/blackforestlabs/v1/flux-2-pro?api-version=preview",
    ],
)
def test_flux_url_accepts_provider_endpoint_without_relaxing_other_checks(endpoint):
    assert deploy.flux_url(endpoint) == endpoint
    if "?" in endpoint:
        with pytest.raises(ValueError):
            deploy.https_url(endpoint, suffixes=(".azure.com",))


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://tao-model.services.ai.azure.com/?key=abc",
        "https://tao-model.services.ai.azure.com/?api-version=preview&key=abc",
        "https://tao-model.services.ai.azure.com/providers/other?api-version=preview",
        "https://untrusted.azure.com/providers/blackforestlabs/v1/flux-2-pro?api-version=preview",
        "https://name:password@tao-model.services.ai.azure.com",
    ],
)
def test_flux_url_rejects_unapproved_path_host_or_query(endpoint):
    with pytest.raises(ValueError):
        deploy.flux_url(endpoint)


def test_locked_release_digests_are_independent_of_new_main_sha(monkeypatch):
    digests = {
        role: "sha256:" + char * 64
        for role, char in zip(("api", "draft", "produce"), "abc", strict=True)
    }
    release = {"state": "Succeeded", "enabled": False, **digests}

    def az(*args, **kwargs):
        assert args[:3] == ("deployment", "group", "show")
        assert args[args.index("--name") + 1] == "tao-studio-release"
        return release

    monkeypatch.setattr(deploy, "az", az)
    assert deploy.locked_release_digests("tao-rg", "tao") == digests
    release["enabled"] = True
    with pytest.raises(SystemExit):
        deploy.locked_release_digests("tao-rg", "tao")


def test_wait_ingress_retries_only_transient_gateway_failures(monkeypatch):
    calls = []

    def probe(*args):
        calls.append(args)
        if len(calls) == 1:
            raise SystemExit("Expected Entra challenge, got HTTP 502")

    monkeypatch.setattr(deploy, "assert_ingress_auth", probe)
    monkeypatch.setattr(deploy.time, "sleep", lambda _: None)
    deploy.wait_ingress_auth("https://studio.example", PARAMS)
    assert len(calls) == 2

    def unsafe(*args):
        raise SystemExit("Unauthenticated request unexpectedly reached a readable API")

    monkeypatch.setattr(deploy, "assert_ingress_auth", unsafe)
    monkeypatch.setattr(deploy.time, "sleep", lambda _: pytest.fail("Must fail immediately"))
    with pytest.raises(SystemExit, match="unexpectedly reached"):
        deploy.wait_ingress_auth("https://studio.example", PARAMS)


def test_public_ingress_allows_only_the_exact_showcase_paths():
    public = auth_doc()
    params = {**PARAMS, "publicDemoOnly": True}
    paths = public["properties"]["globalValidation"]["excludedPaths"]
    paths.extend(sorted(deploy.PUBLIC_DEMO_PATHS))
    deploy.check_auth(public, params)
    paths.append("/api/episodes")
    with pytest.raises(SystemExit):
        deploy.check_auth(public, params)
    with pytest.raises(SystemExit):
        deploy.check_auth(auth_doc(), params)
