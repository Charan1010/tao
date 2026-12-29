"""Decide whether an automatic routine update has any deployment-relevant changes."""

from __future__ import annotations

import json
import os
import re
import subprocess

SHA = re.compile(r"^[0-9a-f]{40}$")
RUNTIME_DOCS = tuple(f"docs/Tao_M{i}/" for i in range(3, 8))


def deployment_relevant(path: str) -> bool:
    # The M3–M7 documents include executable prompt inputs copied into images.
    # All other docs are reference material, not runtime inputs.
    if path.startswith(RUNTIME_DOCS):
        return True
    if path.startswith(("docs/", "tests/", ".github/")):
        return False
    if path in {"README.md", "LICENSE", "CONTRIBUTING.md", ".gitignore"}:
        return False
    # Conservatively require deployment for unknown paths.
    return True


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def api(path: str) -> dict:
    return json.loads(subprocess.check_output(["gh", "api", path]))


def deployed_baseline(repo: str, current: str) -> str | None:
    """Only a successful actual deployment job counts; never a skipped run."""
    runs = api(
        f"repos/{repo}/actions/workflows/azure-routine-update.yml/runs"
        "?status=success&branch=main&per_page=30"
    )["workflow_runs"]
    for run in runs:
        candidate = run["head_sha"]
        if not SHA.fullmatch(candidate):
            continue
        # A successful but skipped detection run cannot become a deployment baseline.
        jobs = api(f"repos/{repo}/actions/runs/{run['id']}/jobs?filter=latest&per_page=100")["jobs"]
        if not any(j["name"] == "deployment" and j["conclusion"] == "success" for j in jobs):
            continue
        if (
            subprocess.run(
                ["git", "merge-base", "--is-ancestor", candidate, current],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        ):
            return candidate
    return None


def should_deploy(repo: str, current: str, event: str) -> bool:
    if event == "workflow_dispatch":
        print("Manual routine update: deployment explicitly requested.")
        return True
    if event != "workflow_run" or not SHA.fullmatch(current):
        raise ValueError("Unexpected workflow event or commit")
    try:
        baseline = deployed_baseline(repo, current)
        if baseline is None:
            print("No verified successful ancestor deployment; deploy conservatively.")
            return True
        # Compare the entire net diff since successful deployment, not HEAD^.
        # Therefore skipped/cancelled/failed releases do not hide pending code changes.
        changed = git("diff", "--no-renames", "--name-only", "-z", baseline, current)
        paths = [p for p in changed.decode("utf-8").split("\0") if p]
    except (KeyError, ValueError, UnicodeError, OSError, subprocess.CalledProcessError):
        print("Could not establish a verified change baseline; deploy conservatively.")
        return True
    relevant = [path for path in paths if deployment_relevant(path)]
    print(f"Compared last successful deployment {baseline[:12]} to {current[:12]}")
    print(f"{len(paths)} changed paths; {len(relevant)} deployment-relevant paths")
    return bool(relevant)


if __name__ == "__main__":
    deploy = should_deploy(
        os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"], os.environ["GITHUB_EVENT_NAME"]
    )
    print("Routine Azure deployment required." if deploy else "Docs/CI/tests only; no Azure work.")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"deploy={str(deploy).lower()}", file=output)
