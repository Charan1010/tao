"""Offline tests: no Azure login or real operations."""

import copy
import json

import pytest

from scripts import azure_operations as ops

BASE = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/tao-rg"


def app():
    return {
        "id": ops.rid(BASE, "api"),
        "tags": {"project": "tao"},
        "identity": {},
        "properties": {
            "latestReadyRevisionName": "tao-studio--abc",
            "latestRevisionName": "tao-studio--abc",
            "configuration": {
                "activeRevisionsMode": "Single",
                "ingress": {"allowInsecure": False},
                "secrets": [{"name": "ref", "keyVaultUrl": "PRIVATE_VALUE"}],
            },
            "template": {
                "containers": [
                    {
                        "name": "api",
                        "image": "taoacr.azurecr.io/tao/api@sha256:" + "a" * 64,
                        "resources": {"cpu": 0.5, "memory": "1Gi"},
                        "env": [{"name": "PRIVATE", "value": "PRIVATE_VALUE"}],
                    }
                ],
                "scale": {"minReplicas": 0, "maxReplicas": 1},
            },
        },
    }


@pytest.fixture
def api(monkeypatch):
    doc = app()
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setattr(ops, "arm", lambda _: copy.deepcopy(doc))
    monkeypatch.setattr(ops, "authenticate_app", lambda *_: {})
    return doc


def test_context_refuses_nonmain(monkeypatch):
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature")
    monkeypatch.setattr(ops, "cli", lambda *a: pytest.fail("Azure must not be contacted"))
    with pytest.raises(ValueError):
        ops.context()


def test_scope_and_image_role_are_checked(api, monkeypatch):
    ops.target_doc(BASE, "api")
    api["id"] = "/subscriptions/other/resourceGroups/logistics"
    with pytest.raises(ValueError):
        ops.target_doc(BASE, "api")
    monkeypatch.setattr(ops, "arm", lambda _: app())


def test_snapshot_before_bootstrap_does_not_emit_names(monkeypatch):
    monkeypatch.setattr(
        ops,
        "cli",
        lambda *a: [{"type": "Microsoft.CognitiveServices/accounts", "name": "PRIVATE_NAME"}],
    )
    result = ops.snapshot(BASE)
    assert all(v["status"] == "not_created" for v in result["workloads"].values())
    assert "PRIVATE_NAME" not in json.dumps(result)


def test_plan_does_not_output_env_secrets_image_registry(api):
    plan, digest, _, _ = ops.make_plan(BASE, "api", "profile", "medium", 0, 2)
    assert plan["before"] == {"cpu": 0.5, "memory": "1Gi", "min_replicas": 0, "max_replicas": 1}
    assert plan["after"] == {"cpu": 1, "memory": "2Gi", "min_replicas": 0, "max_replicas": 2}
    assert len(digest) == 64
    assert "PRIVATE_VALUE" not in json.dumps(plan)
    assert "taoacr" not in json.dumps(plan)


@pytest.mark.parametrize(("minimum", "maximum"), [(2, 3), (0, 10), (-1, 1), (1, 0)])
def test_profile_limits(api, minimum, maximum):
    with pytest.raises(ValueError):
        ops.make_plan(BASE, "api", "profile", "medium", minimum, maximum)


def test_apply_refuses_without_exact_current_plan(api, monkeypatch):
    _, digest, _, _ = ops.make_plan(BASE, "api", "profile", "medium", 0, 1)
    monkeypatch.setattr(ops, "cli", lambda *a, **kw: pytest.fail("Must not write"))
    with pytest.raises(ValueError):
        ops.apply(BASE, "api", "profile", "medium", 0, 1, "bad", "APPLY TAO PROFILE API")
    with pytest.raises(ValueError):
        ops.apply(BASE, "api", "profile", "medium", 0, 1, digest, "yes")
    api["properties"]["latestReadyRevisionName"] = "tao-studio--new"
    api["properties"]["latestRevisionName"] = "tao-studio--new"
    with pytest.raises(ValueError):
        ops.apply(BASE, "api", "profile", "medium", 0, 1, digest, "APPLY TAO PROFILE API")


def test_apply_emits_only_bounded_api_update(api, monkeypatch):
    _, digest, _, _ = ops.make_plan(BASE, "api", "profile", "medium", 0, 2)
    calls = []

    def cli(*args, output="json"):
        calls.append(args)
        assert args[:2] == ("containerapp", "update")
        assert args[args.index("--resource-group") + 1] == "tao-rg"
        c = api["properties"]["template"]["containers"][0]
        c["resources"] = {"cpu": 1, "memory": "2Gi"}
        api["properties"]["template"]["scale"]["maxReplicas"] = 2

    monkeypatch.setattr(ops, "cli", cli)
    result = ops.apply(BASE, "api", "profile", "medium", 0, 2, digest, "APPLY TAO PROFILE API")
    assert len(calls) == 1
    assert result["observed"]["max_replicas"] == 2


def test_collection_rejects_cross_scope_continuation(monkeypatch):
    monkeypatch.setattr(
        ops,
        "cli",
        lambda *a: {"value": [], "nextLink": "https://management.azure.com/other"},
    )
    with pytest.raises(ValueError):
        ops.collection(ops.rid(BASE, "api") + "/revisions")
