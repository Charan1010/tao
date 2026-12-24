"""Secret scan over all git-tracked text files (code, config, docs, workflows, fixtures).

    uv run python scripts/check_secrets.py

Reports ``path:line: rule`` only — never the matched value — so CI logs cannot leak a secret.
Exit code 1 if anything is found or a .env file is tracked.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

MAX_FILE_BYTES = 5 * 1024 * 1024

RULES: dict[str, re.Pattern[str]] = {
    "azure-storage-account-key": re.compile(r"AccountKey=[A-Za-z0-9+/]{40,}={0,2}"),
    "sas-signature": re.compile(r"[?&]sig=[A-Za-z0-9%+/]{20,}"),
    "private-key-block": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |)PRIVATE KEY-----"),
    "openai-style-key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}"),
    "github-token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})"),
    "env-secret-assignment": re.compile(
        r"(?m)^\s*(?:export\s+)?[A-Z0-9_]*(?:KEY|SECRET|TOKEN|PASSWORD|CONNECTION_STRING)"
        r"\s*=\s*['\"]?[A-Za-z0-9+/_.=-]{16,}"
    ),
    "quoted-credential-field": re.compile(
        r"(?i)[\"']?\b(?:api[_-]?key|client[_-]?secret|password|access[_-]?token|secret)\b[\"']?"
        r"\s*[:=]\s*[\"'][A-Za-z0-9+/_.=-]{24,}[\"']"
    ),
    "bearer-token": re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]{30,}=*"),
}


def scan_text(text: str) -> list[tuple[int, str]]:
    findings: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for name, pattern in RULES.items():
            if pattern.search(line):
                findings.append((lineno, name))
    return findings


def scan_files(paths: Iterable[Path]) -> list[str]:
    report: list[str] = []
    for path in paths:
        if path.name == ".env" or (path.name.startswith(".env.") and path.name != ".env.example"):
            report.append(f"{path.as_posix()}: env-file-tracked")
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if len(data) > MAX_FILE_BYTES or b"\x00" in data[:8192]:
            continue
        text = data.decode("utf-8", errors="replace")
        report.extend(f"{path.as_posix()}:{line}: {rule}" for line, rule in scan_text(text))
    return report


def tracked_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], check=True, capture_output=True, text=False
    ).stdout
    return [Path(p) for p in out.decode("utf-8").split("\0") if p]


def main() -> int:
    findings = scan_files(tracked_files())
    if findings:
        print("Potential secrets found (values withheld):")
        print("\n".join(findings))
        return 1
    print("No secrets detected in tracked files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
