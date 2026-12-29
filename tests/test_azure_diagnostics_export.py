"""Encrypted diagnostic export tests use synthetic data and a throwaway certificate."""

from __future__ import annotations

import base64
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from scripts import azure_diagnostics_export as export

EPISODE = "11111111-1111-4111-8111-111111111111"


def blob(path, modified):
    return {
        "name": f"{EPISODE}/revisions/{path}",
        "properties": {"contentLength": 128, "lastModified": modified},
    }


def test_revision_selection_includes_receipts_and_rejects_media_and_traversal():
    rows = [
        blob("0001/plan.json", "2026-01-01"),
        blob("0002/attempts/research-01/evidence.json", "2026-01-02"),
        blob("0002/receipts/R01.json", "2026-01-02"),
        blob("0002/../escape.json", "2026-01-03"),
        blob("0002/video.mp4", "2026-01-03"),
    ]
    selected = export.select_revision(rows, EPISODE)
    assert [item[1] for item in selected] == [
        "attempts/research-01/evidence.json",
        "receipts/R01.json",
    ]


def test_json_redacts_credentials_but_keeps_diagnostic_data():
    output = export.json_bytes(
        {"secret": "a-real-key", "status": "insufficient_evidence", "notes": "tool refused"}
    ).decode()
    assert "a-real-key" not in output
    assert "insufficient_evidence" in output
    assert "tool refused" in output


@pytest.mark.skipif(shutil.which("openssl") is None, reason="OpenSSL required")
def test_encrypted_bundle_roundtrip(tmp_path):
    key = tmp_path / "key.pem"
    cert = tmp_path / "cert.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=tao-test",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    source = tmp_path / "plain.zip"
    source.write_bytes(b"private synthetic diagnostic test")
    encrypted = tmp_path / "diagnostics.cms"
    export.encrypt_bundle(source, encrypted, base64.b64encode(cert.read_bytes()).decode())
    assert b"private synthetic diagnostic test" not in encrypted.read_bytes()
    restored = tmp_path / "restored.zip"
    subprocess.run(
        [
            "openssl",
            "cms",
            "-decrypt",
            "-binary",
            "-inform",
            "DER",
            "-in",
            str(encrypted),
            "-recip",
            str(cert),
            "-inkey",
            str(key),
            "-out",
            str(restored),
        ],
        check=True,
        capture_output=True,
    )
    assert restored.read_bytes() == source.read_bytes()


def test_episode_export_preserves_exact_receipt_bytes(tmp_path, monkeypatch):
    raw = b'{"jsonrpc":"2.0", "result":{"text":"verified source"}}'
    rows = [blob("0001/receipts/R01.json", "2026-01-01")]

    def cli(*args, **kwargs):
        if args[:3] == ("storage", "blob", "list"):
            return rows
        assert args[:3] == ("storage", "blob", "download")
        assert args[args.index("--auth-mode") + 1] == "login"
        Path(args[args.index("--file") + 1]).write_bytes(raw)

    monkeypatch.setattr(export, "resolve_storage", lambda _: "taostorage")
    monkeypatch.setattr(export.diag, "read_cli", cli)
    archive = tmp_path / "test.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        result = export.copy_episode("base", EPISODE, tmp_path, bundle)
    assert result["included_text_artifacts"] == 1
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.read("episode/" + rows[0]["name"]) == raw
