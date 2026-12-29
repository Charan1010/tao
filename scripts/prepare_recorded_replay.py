"""Restore the approved replay pack from private ACR (or seed it from pinned GitHub artifacts)."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from zipfile import ZipFile

from backend.workflows.recorded_replay import PACK, PACK_MANIFEST_SHA, pack_manifest, read_asset
from scripts import deploy_azure as deploy
from scripts.build_recorded_replay import RUNS, build


def verify(path: Path) -> None:
    with ZipFile(path) as archive:
        meta = pack_manifest(archive)
        for example in meta["episodes"].values():
            for stage in example["stages"].values():
                for entry in stage.values():
                    read_asset(archive, entry)


def prepare() -> None:
    _, rg, prefix = deploy.azure_context()
    if (rg, prefix) != ("tao-rg", "tao"):
        raise SystemExit("Replay cache confined to Tao")
    boot = deploy.bootstrap_outputs(rg, prefix)
    registry, server = boot["registryName"], boot["registryLoginServer"]
    repository = "tao/replay-archive"
    tag = "pack-" + PACK_MANIFEST_SHA
    image = f"{server}/{repository}:{tag}"
    deploy.az("acr", "login", "--name", registry, output="none")
    repos = deploy.az("acr", "repository", "list", "--name", registry)
    tags = (
        deploy.az("acr", "repository", "show-tags", "--name", registry, "--repository", repository)
        if repository in repos
        else []
    )
    PACK.parent.mkdir(parents=True, exist_ok=True)
    if tag in tags:
        digest = deploy.registry_digest(registry, "replay-archive", tag)
        pinned = f"{server}/{repository}@{digest}"
        deploy.run("docker", "pull", pinned, capture=False)
        container = deploy.run("docker", "create", pinned, "/unused")
        try:
            deploy.run("docker", "cp", f"{container}:/replay.zip", str(PACK), capture=False)
        finally:
            deploy.run("docker", "rm", container, capture=False)
        verify(PACK)
        print("Restored verified pinned replay from ACR")
        return
    with tempfile.TemporaryDirectory(prefix="tao-replay-") as tmp:
        root = Path(tmp)
        for stage, (run_id, artifact_name) in RUNS.items():
            deploy.run(
                "gh",
                "run",
                "download",
                run_id,
                "--name",
                artifact_name,
                "--dir",
                str(root / f"m{stage}"),
                capture=False,
            )
        if build(root, PACK) != PACK_MANIFEST_SHA:
            raise ValueError("Pinned historical artifact content differs")
        verify(PACK)
        context = root / "image"
        context.mkdir()
        (context / "Dockerfile").write_text(
            'FROM scratch\nCOPY replay.zip /replay.zip\nCMD ["/unused"]\n', encoding="utf-8"
        )
        shutil.copyfile(PACK, context / "replay.zip")
        deploy.run("docker", "build", "--tag", image, str(context), capture=False)
        deploy.run("docker", "push", image, capture=False)
        print("Seeded content-addressed replay pack in private ACR")


if __name__ == "__main__":
    prepare()
