"""Owner-gated Tao Azure operations; only bounded management-plane actions."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
from collections import Counter
from urllib.parse import quote, urlsplit
from uuid import UUID

RG = "tao-rg"
ARM = "https://management.azure.com"
API = "2025-07-01"
PROFILES = {"small": (0.5, "1Gi"), "medium": (1, "2Gi"), "large": (2, "4Gi")}
TARGETS = {
    "api": ("containerApps", "tao-studio"),
    "draft": ("jobs", "tao-draft"),
    "produce": ("jobs", "tao-produce"),
}
STATES = {
    "Succeeded",
    "Failed",
    "Running",
    "Pending",
    "Stopped",
    "Processing",
    "Provisioning",
    "Deprovisioning",
    "Unknown",
    "Healthy",
    "Unhealthy",
    "None",
    "Active",
    "Inactive",
    "Progressing",
    "ScaleToZero",
    "Activating",
    "Deactivating",
    "Ready",
    "NotReady",
    "NotRunning",
    "RunningAtMaxScale",
    "Completed",
    "Canceled",
    "Cancelled",
    "Terminated",
}


def state(value):
    return value if isinstance(value, str) and value in STATES else "Unknown"


def cli(*args, output="json"):
    # Never replay ARM responses or stderr into public GitHub Actions logs.
    res = subprocess.run(
        ["az", *args, "--only-show-errors", "--output", output],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if res.returncode:
        raise RuntimeError("Azure operation failed; inspect the named resource privately.")
    return json.loads(res.stdout) if output == "json" and res.stdout else None


def context():
    if os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise ValueError("Operations require the reviewed main branch.")
    sub = str(UUID(os.environ["AZURE_SUBSCRIPTION_ID"]))
    tenant = str(UUID(os.environ["AZURE_TENANT_ID"]))
    account = cli("account", "show")
    if account["id"] != sub or account["tenantId"] != tenant:
        raise ValueError("Wrong Azure subscription or tenant.")
    if account.get("user", {}).get("type") != "servicePrincipal":
        raise ValueError("Operations require the federated workflow identity.")
    return f"/subscriptions/{sub}/resourceGroups/{RG}"


def rid(base, target):
    kind, name = TARGETS[target]
    return f"{base}/providers/Microsoft.App/{kind}/{name}"


def arm(path):
    return cli("rest", "--method", "get", "--uri", f"{ARM}{path}?api-version={API}")


def collection(path):
    expected = f"{ARM}{path}"
    url = f"{expected}?api-version={API}"
    rows = []
    # Accept an ARM continuation only for this exact resource collection.
    for _ in range(10):
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "management.azure.com"
            or parsed.path.lower() != urlsplit(expected).path.lower()
            or parsed.fragment
        ):
            raise ValueError("Refusing unexpected collection continuation.")
        page = cli("rest", "--method", "get", "--uri", url)
        rows.extend(page["value"])
        url = page.get("nextLink")
        if not url:
            return rows
    raise ValueError("Resource collection exceeded safe page limit.")


def target_doc(base, target):
    doc = arm(rid(base, target))
    if (
        doc.get("id", "").lower() != rid(base, target).lower()
        or doc.get("tags", {}).get("project") != "tao"
    ):
        raise ValueError("The selected resource is not the reviewed Tao workload.")
    containers = doc["properties"]["template"]["containers"]
    if len(containers) != 1 or containers[0]["name"] != ("api" if target == "api" else "worker"):
        raise ValueError("Unexpected Tao container contract.")
    if not re.fullmatch(
        r"[a-z0-9]+\.azurecr\.io/tao/(api|draft|produce)@sha256:[a-f0-9]{64}",
        containers[0]["image"],
    ):
        raise ValueError("Expected a digest-pinned Tao image.")
    if f"/tao/{target}@" not in containers[0]["image"]:
        raise ValueError("Image role differs from requested workload.")
    return doc


def resources(doc):
    c = doc["properties"]["template"]["containers"][0]
    r = c["resources"]
    return {"cpu": r["cpu"], "memory": r["memory"]}


def revision_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"tao-studio--[a-z0-9-]{1,60}", value):
        raise ValueError("Invalid Tao revision name.")
    return value


def snapshot(base):
    inventory = cli("resource", "list", "--resource-group", RG)
    kinds = Counter()
    present = set()
    for row in inventory:
        kind = row["type"].lower()
        if re.fullmatch(r"[a-z0-9./-]{1,100}", kind):
            kinds[kind] += 1
            present.add((kind, row["name"]))
    result = {"resource_types": dict(sorted(kinds.items())), "workloads": {}}
    if ("microsoft.app/managedenvironments", "tao-env") in present:
        env = arm(f"{base}/providers/Microsoft.App/managedEnvironments/tao-env")
        if env.get("tags", {}).get("project") != "tao":
            raise ValueError("Unexpected Container Apps environment.")
        props = env["properties"]
        result["container_apps_environment"] = {
            "provisioning": state(props.get("provisioningState")),
            "zone_redundant": props.get("zoneRedundant"),
            "consumption_profiles": sum(
                p.get("workloadProfileType") == "Consumption"
                for p in props.get("workloadProfiles", [])
            ),
            "log_analytics_configured": props.get("appLogsConfiguration", {}).get("destination")
            == "log-analytics",
        }
    else:
        result["container_apps_environment"] = {"status": "not_created"}
    for target, (kind, name) in TARGETS.items():
        if (f"microsoft.app/{kind.lower()}", name) not in present:
            result["workloads"][target] = {"status": "not_created"}
            continue
        p = target_doc(base, target)["properties"]
        item = {"provisioning": state(p.get("provisioningState"))}
        item.update(resources({"properties": p}))
        if target == "api":
            scale = p["template"]["scale"]
            item.update(min_replicas=scale["minReplicas"], max_replicas=scale["maxReplicas"])
            revisions = collection(rid(base, target) + "/revisions")
            item["revisions"] = []
            for rev in revisions:
                rp = rev["properties"]
                safe = {
                    "name": revision_name(rev["name"]),
                    "active": bool(rp.get("active")),
                    "replicas": rp.get("replicas"),
                    "health": state(rp.get("healthState")),
                    "running": state(rp.get("runningState")),
                }
                if safe["active"]:
                    path = rid(base, target) + "/revisions/" + quote(safe["name"], safe="")
                    replicas = collection(path + "/replicas")
                    safe["observed_replica_count"] = len(replicas)
                    safe["ready_container_count"] = sum(
                        1
                        for replica in replicas
                        for c in replica["properties"].get("containers", [])
                        if c.get("ready") is True
                    )
                item["revisions"].append(safe)
        else:
            item["executions_by_state"] = dict(
                Counter(
                    state(execution["properties"].get("status"))
                    for execution in collection(rid(base, target) + "/executions")
                )
            )
            item["manual_trigger"] = p["configuration"]["triggerType"] == "Manual"
        result["workloads"][target] = item
    return result


def authenticate_app(base, doc):
    # Compare the actual platform authorization policy, without displaying it.
    auth = arm(rid(base, "api") + "/authConfigs/current")["properties"]
    aad = auth["identityProviders"]["azureActiveDirectory"]
    v = auth["globalValidation"]
    web_client = str(UUID(os.environ["TAO_ENTRA_CLIENT_ID"]))
    owner = str(UUID(os.environ["TAO_OWNER_OBJECT_ID"]))
    tenant = str(UUID(os.environ["AZURE_TENANT_ID"]))
    if not (
        auth["platform"]["enabled"]
        and auth["httpSettings"]["requireHttps"]
        and v["unauthenticatedClientAction"] == "RedirectToLoginPage"
        and v.get("redirectToProvider") == "azureactivedirectory"
        and not v.get("excludedPaths")
        and aad["enabled"]
        and aad["registration"]["clientId"] == web_client
        and aad["registration"]["clientSecretSettingName"] == "entra-client-secret"
        and aad["registration"]["openIdIssuer"].rstrip("/")
        == f"https://login.microsoftonline.com/{tenant}/v2.0"
        and aad["validation"]["allowedAudiences"] == [web_client]
        and aad["validation"]["defaultAuthorizationPolicy"]["allowedPrincipals"]["identities"]
        == [owner]
        and doc["properties"]["configuration"]["activeRevisionsMode"] == "Single"
        and not doc["properties"]["configuration"]["ingress"]["allowInsecure"]
        and auth["login"]["tokenStore"]["enabled"] is False
    ):
        raise ValueError("Refusing an operation on an unverified owner-only studio.")
    return auth


def workload_contract(doc, target):
    # Sensitive fields are only compared in memory, not returned in the public plan.
    p = doc["properties"]
    c = p["template"]["containers"][0]
    contract = {
        "image": c["image"],
        "environment": sorted(c.get("env", []), key=lambda x: x["name"]),
        "identity": doc["identity"],
        "secrets": sorted(p["configuration"].get("secrets", []), key=lambda x: x["name"]),
    }
    if target == "api":
        ingress = p["configuration"]["ingress"]
        contract["ingress"] = {
            key: ingress.get(key)
            for key in ("external", "allowInsecure", "targetPort", "transport")
        }
        contract["scale_rules"] = p["template"]["scale"].get("rules", [])
    else:
        cfg = p["configuration"]
        if (
            cfg["triggerType"] != "Manual"
            or cfg["replicaRetryLimit"] != 0
            or cfg["manualTriggerConfig"]["parallelism"] != 1
            or cfg["manualTriggerConfig"]["replicaCompletionCount"] != 1
        ):
            raise ValueError("Refusing an operation on an unexpected job trigger contract.")
        contract["trigger"] = cfg["manualTriggerConfig"]
        contract["retry_limit"] = cfg["replicaRetryLimit"]
        contract["timeout"] = cfg["replicaTimeout"]
    return contract


def make_plan(base, target, operation, profile, minimum, maximum):
    doc = target_doc(base, target)
    p = doc["properties"]
    contract = workload_contract(doc, target)
    auth = authenticate_app(base, doc) if target == "api" else None
    before = resources(doc)
    if target == "api":
        if p.get("latestReadyRevisionName") != p.get("latestRevisionName"):
            raise ValueError("Wait for the current revision to become ready.")
        scale = p["template"]["scale"]
        before.update(min_replicas=scale["minReplicas"], max_replicas=scale["maxReplicas"])
    if operation == "restart":
        if target != "api":
            raise ValueError("Only the API's current ready revision can be restarted.")
        revision = revision_name(p["latestReadyRevisionName"])
        if revision != p.get("latestRevisionName"):
            raise ValueError("Latest revision is not ready.")
        row = arm(rid(base, target) + "/revisions/" + quote(revision, safe=""))
        if not row["properties"].get("active"):
            raise ValueError("Latest ready revision is not active.")
        after = {"restart": revision}
    elif operation == "profile":
        cpu, memory = PROFILES[profile]
        if (target == "draft" and cpu < 1) or (target == "produce" and cpu < 2):
            raise ValueError("Profile is below the reviewed worker resource floor.")
        after = {"cpu": cpu, "memory": memory}
        if target == "api":
            if not 0 <= minimum <= 1 or not 1 <= maximum <= 3 or minimum > maximum:
                raise ValueError("API scale limits are outside the reviewed bounds.")
            after.update(min_replicas=minimum, max_replicas=maximum)
        else:
            states = [
                row["properties"].get("status")
                for row in collection(rid(base, target) + "/executions")
            ]
            if any(
                s not in ("Succeeded", "Failed", "Stopped", "Canceled", "Cancelled")
                for s in states
            ):
                raise ValueError("Wait for all job executions to finish before changing profile.")
    else:
        raise ValueError("Unsupported operation.")
    commit = os.environ.get("GITHUB_SHA", "")
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Expected the reviewed workflow commit.")
    plan = {
        "reviewed_commit": commit,
        "target": target,
        "operation": operation,
        "before": before,
        "after": after,
        "image_digest": contract["image"].split("@")[1],
    }
    if target == "api":
        plan["current_revision"] = revision_name(p["latestReadyRevisionName"])
    digest = hashlib.sha256(
        json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return plan, digest, contract, auth


def apply(base, target, operation, profile, minimum, maximum, expected_plan, confirmation):
    plan, digest, contract, auth = make_plan(base, target, operation, profile, minimum, maximum)
    if expected_plan != digest or confirmation != f"APPLY TAO {operation.upper()} {target.upper()}":
        raise ValueError("A current matching plan digest and exact confirmation are required.")
    name = TARGETS[target][1]
    after = plan["after"]
    if operation == "restart":
        cli(
            "containerapp",
            "revision",
            "restart",
            "--name",
            name,
            "--resource-group",
            RG,
            "--revision",
            after["restart"],
            output="none",
        )
        return {"submitted": "revision restart", "revision": after["restart"]}
    action = ["containerapp"] if target == "api" else ["containerapp", "job"]
    args = [
        *action,
        "update",
        "--name",
        name,
        "--resource-group",
        RG,
        "--cpu",
        str(after["cpu"]),
        "--memory",
        after["memory"],
    ]
    if target == "api":
        args.extend(
            (
                "--min-replicas",
                str(after["min_replicas"]),
                "--max-replicas",
                str(after["max_replicas"]),
            )
        )
    cli(*args, output="none")
    updated = target_doc(base, target)
    if workload_contract(updated, target) != contract:
        raise ValueError("Unexpected workload configuration drift; inspect before using the app.")
    if target == "api" and authenticate_app(base, updated) != auth:
        raise ValueError("Unexpected authorization drift; inspect before using the app.")
    observed = resources(updated)
    if target == "api":
        scale = updated["properties"]["template"]["scale"]
        observed.update(min_replicas=scale["minReplicas"], max_replicas=scale["maxReplicas"])
    if observed != after:
        raise ValueError("Azure did not confirm the requested profile.")
    return {"applied": target, "observed": observed, "note": "Persist changes in Bicep separately."}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=("snapshot", "profile-plan", "profile-apply", "restart-plan", "restart-apply"),
    )
    parser.add_argument("--target", choices=TARGETS, default="api")
    parser.add_argument("--profile", choices=PROFILES, default="small")
    parser.add_argument("--minimum", type=int, default=0)
    parser.add_argument("--maximum", type=int, default=1)
    parser.add_argument("--expected-plan", default="")
    parser.add_argument("--confirmation", default="")
    args = parser.parse_args()
    base = context()
    if args.action == "snapshot":
        result = snapshot(base)
    else:
        operation, mode = args.action.split("-")
        config = (base, args.target, operation, args.profile, args.minimum, args.maximum)
        if mode == "plan":
            plan, digest, _, _ = make_plan(*config)
            result = {"plan": plan, "plan_digest": digest}
        else:
            result = apply(*config, args.expected_plan, args.confirmation)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
