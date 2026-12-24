"""CI secret scanner: catches credentials in any tracked text file and never prints values."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "check_secrets", Path(__file__).resolve().parents[1] / "scripts" / "check_secrets.py"
)
check_secrets = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_secrets)

# Built at runtime so this file itself never contains a literal secret.
FAKE = "Zx9" + "Q" * 20 + "7Lm" + "w" * 20


@pytest.mark.parametrize(
    ("filename", "content", "rule"),
    [
        ("notes.md", f"conn: AccountKey={FAKE}==;", "azure-storage-account-key"),
        (
            "infra.bicep",
            f"url: 'https://a.blob.core.windows.net/c?sv=1&sig={FAKE}'",
            "sas-signature",
        ),
        ("config.toml", f"AZURE_SPEECH_KEY = '{FAKE}'", "env-secret-assignment"),
        ("settings.json", f'{{"api_key": "{FAKE}"}}', "quoted-credential-field"),
        ("ci.yml", f"token: sk-{FAKE}", "openai-style-key"),
        ("key.pem", "-----BEGIN " + "PRIVATE KEY-----", "private-key-block"),
    ],
)
def test_secrets_detected_in_docs_and_config_without_printing_value(
    tmp_path, filename, content, rule
):
    path = tmp_path / filename
    path.write_text(f"intro\n{content}\n", encoding="utf-8")
    report = check_secrets.scan_files([path])
    assert report == [f"{path.as_posix()}:2: {rule}"]
    assert FAKE not in "\n".join(report)


def test_tracked_env_file_reported(tmp_path):
    env = tmp_path / ".env"
    env.write_text("STUDIO_MODE=demo\n", encoding="utf-8")
    assert check_secrets.scan_files([env]) == [f"{env.as_posix()}: env-file-tracked"]


def test_placeholders_and_env_example_are_clean(tmp_path):
    example = tmp_path / ".env.example"
    example.write_text("AZURE_SPEECH_KEY=\nAZURE_OPENAI_API_KEY=   # optional\n", encoding="utf-8")
    assert check_secrets.scan_files([example]) == []


def test_repository_is_clean():
    assert check_secrets.scan_files(check_secrets.tracked_files()) == []
