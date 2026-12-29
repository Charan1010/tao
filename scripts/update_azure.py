"""One owner-approved routine release, reusing images by reviewed source tree.

Never starts jobs, accesses secret values or changes Azure roles. Initial bootstrap
and the human sign-in check remain separate. Failed updates stay locked.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tempfile
import time
from pathlib import Path

from scripts import azure_operations as ops
from scripts import deploy_azure as deploy

CONFIRMATION = "UPDATE TAO STUDIO"
ROLES = ("api", "draft", "produce")
# All inputs copied by the Dockerfile's shared stages. Keep this list in sync
# when changing the Dockerfile; the Dockerfile and .dockerignore are themselves
# part of every fingerprint. An untracked/dirty checkout is rejected.
COMMON = (
    "Dockerfile",
    ".dockerignore",
    "pyproject.toml",
    "uv.lock",
    "README.md",
    "backend",
    "scripts",
    "docs/Tao_M3",
    "docs/Tao_M4",
    "docs/Tao_M5",
    "docs/Tao_M6",
    "docs/Tao_M7",
)
ROLE_PATHS = {"api": ("frontend",), "draft": (), "produce": ("renderer/remotion",)}
# A modified Dockerfile may copy new inputs. Fall back to the entire tracked tree
# until its role-specific inputs are reviewed and this blob ID is updated.
REVIEWED_DOCKERFILE = "2805e8ac09457a2a807024b10e9252a3391d528c"
TERMINAL = {"Succeeded", "Failed", "Stopped", "Canceled", "Cancelled", "Completed"}
READY_ATTEMPTS = 24
READY_DELAY = 10


def require_confirmation(text: str) -> None:
    if text != CONFIRMATION:
        raise SystemExit("Type UPDATE TAO STUDIO exactly")


def source_tag(role: str) -> str:
    if deploy.run("git", "rev-parse", "HEAD:Dockerfile") == REVIEWED_DOCKERFILE:
        tree = deploy.run("git", "ls-tree", "-r", "HEAD", "--", *COMMON, *ROLE_PATHS[role])
    else:
        tree = deploy.run("git", "ls-tree", "-r", "HEAD")
    if not tree:
        raise SystemExit("No tracked Docker inputs in reviewed checkout")
    digest = hashlib.sha256(f"tao-image-v1\n{role}\n{tree}".encode()).hexdigest()
    return f"src-{digest}"


def current_images(base: str, boot: dict) -> tuple[dict[str, str], bool]:
    digests = {}
    enabled = None
    for role in ROLES:
        doc = ops.target_doc(base, role)
        containers = doc["properties"]["template"]["containers"]
        if len(containers) != 1:
            raise SystemExit("Unexpected workload container count")
        image = containers[0]["image"]
        prefix = f"{boot['registryLoginServer']}/tao/{role}@"
        if not image.startswith(prefix):
            raise SystemExit("Unexpected registry or workload image")
        digests[role] = deploy.checked_digest(image.removeprefix(prefix))
        if role == "api":
            values = {e["name"]: e.get("value") for e in containers[0]["env"]}
            status = values.get("STUDIO_SERVING_ENABLED")
            if status not in ("true", "false"):
                raise SystemExit("Unexpected studio lock state")
            enabled = status == "true"
    return digests, bool(enabled)


def ensure_images(boot: dict, revision: str, previous: dict[str, str]) -> dict[str, str]:
    if deploy.run("git", "status", "--porcelain", "--untracked-files=all"):
        raise SystemExit("Routine update requires a clean reviewed checkout")
    registry = boot["registryName"]
    server = boot["registryLoginServer"]
    repositories = deploy.az("acr", "repository", "list", "--name", registry)
    digests = {}
    logged_in = False
    for role in ROLES:
        tag = source_tag(role)
        repository = f"tao/{role}"
        tags = (
            deploy.az(
                "acr", "repository", "show-tags", "--name", registry, "--repository", repository
            )
            if repository in repositories
            else []
        )
        if tag in (tags or []):
            digests[role] = deploy.registry_digest(registry, role, tag)
            print(f"{role}: reuse {tag} {digests[role]}")
            continue
        if not logged_in:
            deploy.az("acr", "login", "--name", registry, output="none")
            logged_in = True
        image = f"{server}/{repository}:{tag}"
        cache = f"{server}/{repository}@{previous[role]}"
        deploy.run(
            "docker",
            "build",
            "--target",
            role,
            "--tag",
            image,
            "--label",
            f"org.opencontainers.image.revision={revision}",
            "--label",
            f"io.tao.source-tag={tag}",
            "--build-arg",
            "BUILDKIT_INLINE_CACHE=1",
            "--cache-from",
            cache,
            ".",
            capture=False,
        )
        deploy.run("docker", "push", image, capture=False)
        digest = deploy.registry_digest(registry, role, tag)
        local = deploy.run("docker", "image", "inspect", image, "--format", "{{json .RepoDigests}}")
        if f"{server}/{repository}@{digest}" not in json.loads(local):
            raise ValueError("Registry digest differs from the pushed image")
        digests[role] = digest
        print(f"{role}: built {tag} {digest}")
    return digests


def assert_idle(base: str) -> None:
    for role in ("draft", "produce"):
        rows = ops.collection(ops.rid(base, role) + "/executions")
        if any(row["properties"].get("status") not in TERMINAL for row in rows):
            raise SystemExit("Wait for both Tao jobs to finish before updating")


def wait_ready(rid: str, boot: dict, params: dict, *, enabled: bool) -> str:
    # Azure can report provisioning success before the new revision has a
    # responsive auth sidecar. Do not accept a 5xx as successful authentication.
    for attempt in range(READY_ATTEMPTS):
        app = deploy.arm_get(rid)
        origin = deploy.assert_app(app, boot, params, enabled=enabled)
        p = app["properties"]
        latest = p.get("latestRevisionName")
        if latest and latest == p.get("latestReadyRevisionName"):
            deploy.check_auth(deploy.arm_get(rid + "/authConfigs/current"), params)
            try:
                deploy.assert_ingress_auth(origin, params)
                if params.get("publicDemoOnly"):
                    deploy.assert_public_ingress(origin, enabled=enabled)
                return origin
            except SystemExit as exc:
                if not re.fullmatch(
                    r"Expected (?:Entra challenge|public demo), got HTTP (502|503|504)", str(exc)
                ):
                    raise
        if attempt + 1 < READY_ATTEMPTS:
            time.sleep(READY_DELAY)
    raise SystemExit("Azure revision/authentication did not become ready; studio remains locked")


def verify_current(
    subscription: str, rg: str, prefix: str, boot: dict, revision: str
) -> tuple[dict[str, str], dict, bool]:
    base = f"/subscriptions/{subscription}/resourceGroups/{rg}"
    old, enabled = current_images(base, boot)
    params = deploy.studio_params(boot, prefix, revision, image_digests=old)
    rid = deploy.app_resource(subscription, rg, prefix)
    current = deploy.arm_get(rid)
    params["publicDemoOnly"] = deploy.deployed_public_mode(current)
    origin = deploy.assert_app(current, boot, params, enabled=enabled)
    deploy.check_auth(deploy.arm_get(rid + "/authConfigs/current"), params)
    deploy.assert_jobs(subscription, rg, boot, params)
    deploy.assert_job_dispatch_roles(subscription, rg, boot, params)
    deploy.wait_ingress_auth(origin, params, enabled=enabled)
    return old, params, enabled


def update(confirmation: str) -> None:
    require_confirmation(confirmation)
    revision = deploy.reviewed_sha()
    subscription, rg, prefix = deploy.azure_context()
    if (rg, prefix) != ("tao-rg", "tao"):
        raise SystemExit("Routine update is confined to the Tao resource group")
    boot = deploy.bootstrap_outputs(rg, prefix)
    old, old_params, enabled = verify_current(subscription, rg, prefix, boot, revision)
    base = f"/subscriptions/{subscription}/resourceGroups/{rg}"
    rid = deploy.app_resource(subscription, rg, prefix)
    assert_idle(base)
    images = ensure_images(boot, revision, old)
    params = deploy.studio_params(boot, prefix, revision, image_digests=images)
    # Keep the API warm during iteration unless the owner explicitly opts back to zero.
    params["apiMinReplicas"] = int(deploy.env("TAO_API_MIN_REPLICAS", "1"))
    if params["apiMinReplicas"] not in (0, 1):
        raise SystemExit("API minimum must be zero or one")
    compiled = Path(deploy.env("TAO_COMPILED_INFRA_DIR"))
    # Verify the plan before locking the current working app.
    with tempfile.TemporaryDirectory(prefix="tao-update-") as tmp:
        temp = Path(tmp)
        deploy.deployment(rg, "tao-studio-release", compiled / "studio.json", params, False, temp)
        assert_idle(base)
        if enabled:
            deploy.set_lock(rg, prefix, False)
        try:
            wait_ready(rid, boot, old_params, enabled=False)
            assert_idle(base)
            deploy.deployment(
                rg, "tao-studio-release", compiled / "studio.json", params, True, temp
            )
            wait_ready(rid, boot, params, enabled=False)
            deploy.assert_jobs(subscription, rg, boot, params)
            deploy.assert_job_dispatch_roles(subscription, rg, boot, params)
            assert_idle(base)
            deploy.set_lock(rg, prefix, True)
            wait_ready(rid, boot, params, enabled=True)
            deploy.assert_jobs(subscription, rg, boot, params)
        except BaseException:
            deploy.set_lock(rg, prefix, False)
            raise
    print("Tao updated and verified. No jobs or paid inference were triggered.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--confirmation", required=True)
    update(parser.parse_args().confirmation)
