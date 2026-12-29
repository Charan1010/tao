"""Validate critical security/ownership invariants in compiled ARM (no Azure calls)."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def one(template: dict, kind: str) -> dict:
    rows = [r for r in template["resources"] if r["type"] == kind]
    assert len(rows) == 1, (kind, len(rows))
    return rows[0]


def check(bootstrap: dict, studio: dict) -> None:
    registry = one(bootstrap, "Microsoft.ContainerRegistry/registries")
    assert registry["sku"]["name"] == "Basic"
    assert registry["properties"]["adminUserEnabled"] is False
    assert registry["properties"]["anonymousPullEnabled"] is False
    assert registry["properties"]["roleAssignmentMode"] == "LegacyRegistryPermissions"
    assert (
        registry["properties"]["policies"]["azureADAuthenticationAsArmPolicy"]["status"]
        == "enabled"
    )
    storage = one(bootstrap, "Microsoft.Storage/storageAccounts")["properties"]
    assert storage["allowBlobPublicAccess"] is False and storage["allowSharedKeyAccess"] is False
    assert storage["supportsHttpsTrafficOnly"] and storage["minimumTlsVersion"] == "TLS1_2"
    assert (
        one(bootstrap, "Microsoft.Storage/storageAccounts/blobServices/containers")["properties"][
            "publicAccess"
        ]
        == "None"
    )
    assert one(bootstrap, "Microsoft.Storage/storageAccounts/blobServices")["properties"][
        "isVersioningEnabled"
    ]
    assert bootstrap["parameters"]["reuseExistingEnvironment"]["defaultValue"] is False
    assert bootstrap["variables"]["roles"] == ["api", "draft", "produce"]
    custom_roles = [
        r["properties"]
        for r in bootstrap["resources"]
        if r["type"] == "Microsoft.Authorization/roleDefinitions"
    ]
    assert len(custom_roles) == 2
    actions = {
        action
        for role in custom_roles
        for permission in role["permissions"]
        for action in permission["actions"]
    }
    assert "Microsoft.App/jobs/start/action" in actions
    assert "Microsoft.App/jobs/execution/read" in actions
    assert all("*" not in action and "listsecrets" not in action.lower() for action in actions)
    assert all(role["assignableScopes"] == ["[resourceGroup().id]"] for role in custom_roles)
    assert "listKeys(" not in json.dumps(bootstrap["outputs"])

    # Job resource loop emits two manual executions, never an always-on worker service.
    assert studio["variables"]["roles"] == ["draft", "produce"]
    jobs = one(studio, "Microsoft.App/jobs")
    props = jobs["properties"]
    cfg = props["configuration"]
    assert cfg["triggerType"] == "Manual" and cfg["replicaRetryLimit"] == 0
    assert cfg["manualTriggerConfig"] == {"parallelism": 1, "replicaCompletionCount": 1}
    assert len(props["template"]["containers"]) == 1
    assert "@{2}" in props["template"]["containers"][0]["image"]
    assert "volumes" not in props["template"] and "initContainers" not in props["template"]
    assert "keyVaultUrl" in cfg["secrets"] and "secretRef" not in cfg["secrets"]
    assert "speech-key" in cfg["secrets"] and "'produce'" in cfg["secrets"]
    api = one(studio, "Microsoft.App/containerApps")["properties"]
    assert api["configuration"]["activeRevisionsMode"] == "Single"
    ingress = api["configuration"]["ingress"]
    assert ingress["allowInsecure"] is False and ingress["targetPort"] == 8000
    assert api["template"]["scale"]["maxReplicas"] == 1
    assert studio["parameters"]["enableStudio"]["defaultValue"] is False
    assert studio["parameters"]["publicDemoOnly"]["defaultValue"] is True
    assert studio["parameters"]["assignJobDispatchRoles"]["defaultValue"] is False
    dispatch = one(studio, "Microsoft.Authorization/roleAssignments")
    assert "assignJobDispatchRoles" in dispatch["condition"]
    assert studio["parameters"]["apiMinReplicas"]["defaultValue"] == 1
    api_secrets = api["configuration"]["secrets"]
    assert len(api_secrets) == 1 and api_secrets[0]["name"] == "entra-client-secret"
    assert "keyVaultUrl" in api_secrets[0] and "value" not in api_secrets[0]
    assert all(not e["name"].endswith("_KEY") for e in studio["variables"]["commonEnv"])
    api_env = api["template"]["containers"][0]["env"]
    assert "STUDIO_SERVING_ENABLED" in api_env
    assert "if(parameters('enableStudio'), 'true', 'false')" in api_env
    assert "@{1}" in api["template"]["containers"][0]["image"]
    auth = one(studio, "Microsoft.App/containerApps/authConfigs")["properties"]
    assert auth["platform"]["enabled"] and auth["httpSettings"]["requireHttps"]
    assert auth["globalValidation"]["unauthenticatedClientAction"] == "RedirectToLoginPage"
    assert auth["globalValidation"]["redirectToProvider"] == "azureactivedirectory"
    exclusions = auth["globalValidation"]["excludedPaths"]
    assert "publicDemoOnly" in exclusions and "publicDemoPaths" in exclusions
    assert set(studio["variables"]["publicDemoPaths"]) == {
        "/",
        "/public-demo/config",
        "/public-demo/data",
        "/public-demo/media",
        "/public-demo/script.js",
        "/public-demo/style.css",
    }
    public_flags = [
        e["value"]
        for e in studio["variables"]["commonEnv"]
        if e["name"] == "STUDIO_PUBLIC_DEMO_ONLY"
    ]
    assert public_flags == ["[if(parameters('publicDemoOnly'), 'true', 'false')]"]
    aad = auth["identityProviders"]["azureActiveDirectory"]
    assert aad["validation"]["defaultAuthorizationPolicy"]["allowedPrincipals"]["identities"] == [
        "[parameters('ownerObjectId')]"
    ]
    assert auth["login"]["tokenStore"]["enabled"] is False
    print("TAO INFRASTRUCTURE CONTRACT VERIFIED (compiled ARM only)")


if __name__ == "__main__":
    check(json.loads(Path(sys.argv[1]).read_text()), json.loads(Path(sys.argv[2]).read_text()))
