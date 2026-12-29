"""Routine deployment tests use mocked Azure/Docker only."""

from __future__ import annotations

import json

import pytest

from scripts import update_azure as update

DIGESTS = {role: "sha256:" + ch * 64 for role, ch in zip(update.ROLES, "abc", strict=True)}
BOOT = {"registryName": "taoacr", "registryLoginServer": "taoacr.azurecr.io"}


def test_source_tag_changes_only_for_affected_inputs(monkeypatch):
    calls = []

    def run(*args):
        calls.append(args)
        if args[:2] == ("git", "rev-parse"):
            return update.REVIEWED_DOCKERFILE
        return "tree with frontend" if "frontend" in args else "shared tree"

    monkeypatch.setattr(update.deploy, "run", run)
    tags = {role: update.source_tag(role) for role in update.ROLES}
    trees = [a for a in calls if a[:2] == ("git", "ls-tree")]
    assert len(set(tags.values())) == 3
    assert "frontend" in trees[0] and "frontend" not in trees[1] and "frontend" not in trees[2]
    assert "renderer/remotion" in trees[2] and "renderer/remotion" not in trees[0]
    assert all("Dockerfile" in tree and "backend" in tree for tree in trees)


def test_changed_dockerfile_hashes_entire_checkout(monkeypatch):
    calls = []

    def run(*args):
        calls.append(args)
        return "unknown" if args[:2] == ("git", "rev-parse") else "all tracked"

    monkeypatch.setattr(update.deploy, "run", run)
    update.source_tag("api")
    assert calls[-1] == ("git", "ls-tree", "-r", "HEAD")


def test_build_only_missing_image_and_reuse_others(monkeypatch):
    commands = []

    def az(*args, **kwargs):
        if args[:3] == ("acr", "repository", "list"):
            return ["tao/api", "tao/draft", "tao/produce"]
        if args[:3] == ("acr", "repository", "show-tags"):
            repo = args[args.index("--repository") + 1]
            return [] if repo == "tao/api" else ["src-" + repo.split("/")[-1]]
        if args[:2] == ("acr", "login"):
            return None
        pytest.fail("Unexpected Azure operation")

    def run(*args, **kwargs):
        commands.append(args)
        if args[:2] == ("git", "status"):
            return ""
        if args[:3] == ("docker", "image", "inspect"):
            return json.dumps(["taoacr.azurecr.io/tao/api@" + DIGESTS["api"]])
        return ""

    monkeypatch.setattr(update.deploy, "az", az)
    monkeypatch.setattr(update.deploy, "run", run)
    monkeypatch.setattr(update, "source_tag", lambda role: "src-" + role)
    monkeypatch.setattr(update.deploy, "registry_digest", lambda reg, role, tag: DIGESTS[role])
    assert update.ensure_images(BOOT, "a" * 40, DIGESTS) == DIGESTS
    builds = [a for a in commands if a[:2] == ("docker", "build")]
    pushes = [a for a in commands if a[:2] == ("docker", "push")]
    assert len(builds) == len(pushes) == 1
    assert builds[0][builds[0].index("--target") + 1] == "api"


def test_active_execution_blocks_update(monkeypatch):
    monkeypatch.setattr(
        update.ops,
        "collection",
        lambda _: [{"properties": {"status": "Running"}}],
    )
    with pytest.raises(SystemExit, match="Wait for both Tao jobs"):
        update.assert_idle("/subscriptions/x/resourceGroups/tao-rg")


def test_wrong_confirmation_never_authenticates(monkeypatch):
    monkeypatch.setattr(update.deploy, "azure_context", lambda: pytest.fail("Azure contacted"))
    with pytest.raises(SystemExit):
        update.update("yes")


def mock_release(monkeypatch, *, failure=False):
    calls = []
    params = {"prefix": "tao", "apiMinReplicas": 0}

    def remember(name):
        def f(*a, **kw):
            calls.append((name, a, kw))

        return f

    def ready(*args, enabled):
        calls.append(("ready", enabled, {}))
        if failure and enabled:
            raise SystemExit("Simulated verification failure")

    monkeypatch.setattr(update.deploy, "reviewed_sha", lambda: "a" * 40)
    monkeypatch.setattr(update.deploy, "azure_context", lambda: ("sub", "tao-rg", "tao"))
    monkeypatch.setattr(update.deploy, "bootstrap_outputs", lambda *a: BOOT)
    monkeypatch.setattr(update, "verify_current", lambda *a: (DIGESTS, params.copy(), True))
    monkeypatch.setattr(update, "ensure_images", lambda *a: DIGESTS)
    monkeypatch.setattr(update.deploy, "studio_params", lambda *a, **kw: params.copy())
    monkeypatch.setattr(update.deploy, "env", lambda name, default=None: default or "/tmp")
    monkeypatch.setattr(update, "assert_idle", remember("idle"))
    monkeypatch.setattr(update.deploy, "deployment", remember("deployment"))
    monkeypatch.setattr(update.deploy, "set_lock", remember("lock"))
    monkeypatch.setattr(update, "wait_ready", ready)
    monkeypatch.setattr(update.deploy, "assert_jobs", remember("jobs"))
    monkeypatch.setattr(update.deploy, "assert_job_dispatch_roles", remember("roles"))
    return calls


def test_one_update_previews_locks_applies_and_reenables(monkeypatch):
    calls = mock_release(monkeypatch)
    update.update(update.CONFIRMATION)
    locks = [a[2] for name, a, kw in calls if name == "lock"]
    assert locks == [False, True]
    deploys = [a for name, a, kw in calls if name == "deployment"]
    assert [a[4] for a in deploys] == [False, True]
    assert all(a[3]["apiMinReplicas"] == 1 for a in deploys)


def test_failed_final_verification_locks_again(monkeypatch):
    calls = mock_release(monkeypatch, failure=True)
    with pytest.raises(SystemExit, match="Simulated verification failure"):
        update.update(update.CONFIRMATION)
    assert [a[2] for name, a, kw in calls if name == "lock"] == [False, True, False]


@pytest.mark.parametrize("value,expected", [("True", True), ("False", False)])
def test_current_images_parses_arm_lock_flag_case(monkeypatch, value, expected):
    def target_doc(base, role):
        return {
            "properties": {
                "template": {
                    "containers": [
                        {
                            "image": f"{BOOT['registryLoginServer']}/tao/{role}@{DIGESTS[role]}",
                            "env": [{"name": "STUDIO_SERVING_ENABLED", "value": value}],
                        }
                    ]
                }
            }
        }

    monkeypatch.setattr(update.ops, "target_doc", target_doc)
    assert update.current_images("base", BOOT) == (DIGESTS, expected)
