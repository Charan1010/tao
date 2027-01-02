"""Check independent daily ARM template security invariants, offline."""

from __future__ import annotations

import json
import sys
from pathlib import Path


def check(template: dict) -> None:
    parameters = template["parameters"]
    for flag in (
        "deployJobs",
        "assignDailyRoles",
        "assignOwnerAuthorizerRoles",
        "enableLiveGeneration",
        "enablePublication",
        "enableDailyGenerationSchedule",
        "enableStandingPublicationSchedule",
        "manageStagingLifecycle",
    ):
        assert parameters[flag]["defaultValue"] is False, flag
    assert parameters["dailyConfiguration"]["defaultValue"] == {}
    variables = template["variables"]
    assert parameters["dailyGenerationCron"]["defaultValue"] == "30 11 * * *"
    assert parameters["dailyGenerationCron"]["allowedValues"] == ["30 11 * * *", "30 12 * * *"]
    assert variables["generationScheduled"] == (
        "[and(and(parameters('deployJobs'), parameters('enableLiveGeneration')), "
        "parameters('enableDailyGenerationSchedule'))]"
    )
    assert parameters["standingPublicationCron"]["defaultValue"] == "*/30 12-16 * * *"
    assert parameters["standingPublicationCron"]["allowedValues"] == ["*/30 12-16 * * *"]
    assert variables["publisherScheduled"] == (
        "[and(and(parameters('deployJobs'), parameters('enablePublication')), "
        "parameters('enableStandingPublicationSchedule'))]"
    )
    assert variables["dailyStateName"] == "TaoDailyState"
    assert variables["generationGrantName"] == "TaoGenerationGrants"
    assert variables["permitName"] == "TaoPublicationPermits"
    assert variables["publicationLedgerName"] == "TaoPublicationLedger"
    assert variables["stagingName"] == "tao-instagram-staging"
    resources = template["resources"]
    assert not any(
        r["type"]
        in {
            "Microsoft.Storage/storageAccounts",
            "Microsoft.Storage/storageAccounts/blobServices",
            "Microsoft.App/containerApps",
            "Microsoft.Authorization/roleDefinitions",
        }
        for r in resources
    )
    tables = [r for r in resources if r["type"].endswith("/tableServices/tables")]
    assert len(tables) == 4
    staging = [r for r in resources if r["type"].endswith("/blobServices/containers")]
    assert len(staging) == 1 and staging[0]["properties"]["publicAccess"] == "None"
    lifecycle = next(r for r in resources if r["type"].endswith("/managementPolicies"))
    assert lifecycle["condition"] == "[parameters('manageStagingLifecycle')]"
    assert "existingLifecycleRules" in json.dumps(lifecycle)
    assert "/m8/" in json.dumps(lifecycle)
    assert "'stagingName'" in json.dumps(lifecycle)
    jobs = [r for r in resources if r["type"] == "Microsoft.App/jobs"]
    assert len(jobs) == 2
    gen = next(r for r in jobs if "-daily-generate'" in r["name"])
    pub = next(r for r in jobs if "-daily-publish'" in r["name"])
    for job in jobs:
        assert job["condition"] == "[parameters('deployJobs')]"
        container = job["properties"]["template"]["containers"][0]
        assert "/tao/produce@" in container["image"]
        assert "produceImageDigest" in container["image"]
        assert container["command"] == ["python", "-m", "backend.daily_live_job"]
        assert len(job["identity"]["userAssignedIdentities"]) == 1
    gen_cfg = gen["properties"]["configuration"]
    assert "'triggerType', if(variables('generationScheduled'), 'Schedule', 'Manual')" in gen_cfg
    assert "'replicaRetryLimit', 0" in gen_cfg
    assert (
        "if(variables('generationScheduled'), createObject('scheduleTriggerConfig', "
        "createObject('cronExpression', parameters('dailyGenerationCron'), 'parallelism', 1, "
        "'replicaCompletionCount', 1)), createObject('manualTriggerConfig', "
        "createObject('parallelism', 1, 'replicaCompletionCount', 1)))" in gen_cfg
    )
    assert "eventTriggerConfig" not in gen_cfg and "ingress" not in gen_cfg
    pub_cfg = pub["properties"]["configuration"]
    assert "'triggerType', if(variables('publisherScheduled'), 'Schedule', 'Manual')" in pub_cfg
    assert "'replicaRetryLimit', 0" in pub_cfg
    assert (
        "if(variables('publisherScheduled'), createObject('scheduleTriggerConfig', "
        "createObject('cronExpression', parameters('standingPublicationCron'), 'parallelism', 1, "
        "'replicaCompletionCount', 1)), createObject('manualTriggerConfig', "
        "createObject('parallelism', 1, 'replicaCompletionCount', 1)))" in pub_cfg
    )
    assert "eventTriggerConfig" not in pub_cfg and "ingress" not in pub_cfg
    assert gen["properties"]["template"]["containers"][0]["args"] == ["--generate"]
    assert pub["properties"]["template"]["containers"][0]["args"] == (
        "[if(variables('publisherScheduled'), createArray('--publish-standing'), "
        "createArray('--help'))]"
    )
    gen_env = gen["properties"]["template"]["containers"][0]["env"]
    pub_env = pub["properties"]["template"]["containers"][0]["env"]
    assert "enableLiveGeneration" in gen_env
    assert "'TAO_DAILY_PUBLICATION_ENABLED', 'value', 'false'" in gen_env
    assert "TAO_INSTAGRAM_ACCESS_TOKEN" not in gen_env
    assert "'TAO_DAILY_STANDING_PUBLICATION_ENABLED', 'value', 'false'" in gen_env
    assert "enablePublication" in pub_env and "TAO_INSTAGRAM_ACCESS_TOKEN" in pub_env
    assert (
        "'TAO_DAILY_STANDING_PUBLICATION_ENABLED', 'value', "
        "if(variables('publisherScheduled'), 'true', 'false')" in pub_env
    )
    assert "generationEnv" not in pub_env
    assert "'daily-generate-mi'" not in pub_env
    gen_secrets = json.dumps(variables["generationSecrets"])
    assert all(name in gen_secrets for name in ("gpt-key", "speech-key", "flux-key"))
    assert "instagram-token" not in gen_secrets
    assert "keyVaultUrl" in gen_secrets
    assert (
        "'secrets', if(parameters('enableLiveGeneration'), "
        "variables('generationSecrets'), createArray())" in gen_cfg
    )
    assert "enablePublication" in pub_cfg and "instagram-token" in pub_cfg
    assert not any(x in pub_cfg for x in ("gpt-key", "speech-key", "flux-key"))
    common = {x["name"]: x["value"] for x in variables["commonEnv"]}
    assert common["STUDIO_EXECUTOR"] == "local"
    assert common["STUDIO_AUTH"] == "entra"
    assert common["STUDIO_REPLAY_ENABLED"] == "false"
    assert (
        "AZURE_DRAFT_JOB_RESOURCE_ID" not in common
        and "AZURE_PRODUCE_JOB_RESOURCE_ID" not in common
    )
    assert "TAO_INSTAGRAM_ACCESS_TOKEN" not in common
    assert common["TAO_DAILY_CONFIGURATION_JSON"] == "[string(parameters('dailyConfiguration'))]"

    # Check exact principal/scope/role matrix. Future permission widening fails CI.
    role_rows = [r for r in resources if r["type"] == "Microsoft.Authorization/roleAssignments"]
    expected = {
        ("generation", "registry", "acrPull"),
        ("publisher", "registry", "acrPull"),
        ("generation", "episodesBlob", "blobContributor"),
        ("publisher", "episodesBlob", "blobReader"),
        ("generation", "episodesTable", "tableContributor"),
        ("publisher", "episodesTable", "tableReader"),
        ("generation", "dailyStateName", "tableContributor"),
        ("publisher", "dailyStateName", "tableReader"),
        ("generation", "generationGrantName", "tableReader"),
        ("publisher", "generationGrantName", "tableReader"),
        ("publisher", "permitName", "tableReader"),
        ("publisher", "publicationLedgerName", "tableContributor"),
        ("publisher", "stagingName", "blobContributor"),
        ("publisher", "account", "blobDelegator"),
        ("owner", "generationGrantName", "tableContributor"),
        ("owner", "permitName", "tableContributor"),
    }

    def scope_kind(scope: str) -> str:
        for name in (
            "dailyStateName",
            "generationGrantName",
            "permitName",
            "publicationLedgerName",
            "stagingName",
        ):
            if f"variables('{name}')" in scope:
                return name
        if "ContainerRegistry" in scope:
            return "registry"
        if "blobServices/containers" in scope and "'episodes'" in scope:
            return "episodesBlob"
        if "tableServices/tables" in scope and "'Episodes'" in scope:
            return "episodesTable"
        if (
            scope
            == "[resourceId('Microsoft.Storage/storageAccounts', parameters('storageAccountName'))]"
        ):
            return "account"
        raise AssertionError(f"Unexpected daily role scope: {scope}")

    actual = set()
    for r in role_rows:
        prop = r["properties"]
        pid = prop["principalId"]
        if pid == "[parameters('ownerObjectId')]":
            principal = "owner"
            assert r["condition"] == "[parameters('assignOwnerAuthorizerRoles')]"
            assert prop["principalType"] == "User"
        else:
            assert r["condition"] == "[parameters('assignDailyRoles')]"
            assert prop["principalType"] == "ServicePrincipal"
            principal = "generation" if "-daily-generate-mi" in pid else "publisher"
            if principal == "publisher":
                assert "-daily-publish-mi" in pid
        role = prop["roleDefinitionId"].split("'")[1]
        actual.add((principal, scope_kind(r["scope"]), role))
    assert actual == expected and len(role_rows) == len(expected)
    nested = next(r for r in resources if r["type"] == "Microsoft.Resources/deployments")
    nested_resources = nested["properties"]["template"]["resources"]
    assert all(r["type"] == "Microsoft.Authorization/roleAssignments" for r in nested_resources)
    assert len(nested_resources) == 2  # one generation loop, one publication assignment.
    gen_vault, pub_vault = nested_resources
    assert gen_vault["condition"] == "[parameters('grantGenerationSecrets')]"
    assert pub_vault["condition"] == "[parameters('grantPublicationSecret')]"
    assert gen_vault["properties"]["principalId"] == "[parameters('generationPrincipalId')]"
    assert pub_vault["properties"]["principalId"] == "[parameters('publisherPrincipalId')]"
    assert "Microsoft.KeyVault/vaults/secrets" in gen_vault["scope"]
    assert all(
        x in gen_vault["scope"] for x in ("openAiSecretName", "speechSecretName", "fluxSecretName")
    )
    assert "instagramSecretName" not in gen_vault["scope"]
    assert pub_vault["scope"] == (
        "[resourceId('Microsoft.KeyVault/vaults/secrets', parameters('vaultName'), "
        "parameters('instagramSecretName'))]"
    )
    assert gen_vault["properties"]["roleDefinitionId"] == "[variables('secretsUser')]"
    assert pub_vault["properties"]["roleDefinitionId"] == "[variables('secretsUser')]"
    assert not any(
        x in json.dumps(template["outputs"]).lower() for x in ("listkeys(", "listsecrets(")
    )
    print("TAO DAILY INFRASTRUCTURE CONTRACT VERIFIED (compiled ARM, no Azure calls)")


if __name__ == "__main__":
    check(json.loads(Path(sys.argv[1]).read_text()))
