"""Export a single Tao diagnostic bundle encrypted for the owner's recipient."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path
from uuid import UUID

from backend.core.logs import redact
from scripts import azure_diagnostics as diag
from scripts import azure_operations as ops

ROOT = re.compile(r"([0-9a-f-]{36}/revisions/[0-9]{4})/([A-Za-z0-9_.\-/]+)")
SENSITIVE = re.compile(
    r"(?i)^(authorization|api.?key|azure_.*_key|.*_secret|.*_token|password|client.?secret|"
    r"connection.?string|.*sas.*|access.?token|refresh.?token|id.?token)$"
)
MAX_FILES = 300
MAX_TOTAL = 32 * 1024 * 1024
MAX_FILE = 8 * 1024 * 1024


def redact_fields(value):
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if SENSITIVE.fullmatch(key) else redact_fields(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_fields(item) for item in value]
    if isinstance(value, str):
        return redact(value)
    return value


def json_bytes(data):
    return json.dumps(redact_fields(data), ensure_ascii=False, indent=2).encode("utf-8")


def valid_blob(row):
    name = row.get("name", "")
    props = diag.obj(row.get("properties"))
    if not isinstance(name, str):
        return None
    match = ROOT.fullmatch(name)
    if not match or not name.endswith((".json", ".txt", ".md", ".log")):
        return None
    root, relative = match.groups()
    if any(part in ("", ".", "..") for part in relative.split("/")):
        return None
    identifier = root.split("/")[0]
    try:
        if identifier != str(UUID(identifier)):
            return None
    except ValueError:
        return None
    size = props.get("contentLength")
    modified = props.get("lastModified")
    if (
        not isinstance(size, int)
        or isinstance(size, bool)
        or not 0 <= size <= MAX_FILE
        or not isinstance(modified, str)
    ):
        return None
    return root, relative, size, modified


def select_revision(rows, episode):
    if episode:
        episode = str(UUID(episode))
    if len(rows) >= 5000:
        raise diag.DiagnosticError("too_many_blobs_specify_episode")
    candidates = []
    for row in rows:
        info = valid_blob(row)
        if info and (not episode or info[0].split("/")[0] == episode):
            candidates.append(info)
    if not candidates:
        return []
    root = max(candidates, key=lambda value: value[3])[0]
    return sorted((v for v in candidates if v[0] == root), key=lambda value: value[1])


def resolve_storage(base):
    account = diag.read_cli(
        "deployment",
        "group",
        "show",
        "-g",
        ops.RG,
        "-n",
        "tao-bootstrap",
        "--query",
        "properties.outputs.storageAccountName.value",
    )
    if not isinstance(account, str) or not re.fullmatch(r"tao[a-z0-9]{3,21}", account):
        raise diag.DiagnosticError("unexpected_storage_account")
    doc = diag.read_cli("storage", "account", "show", "-g", ops.RG, "-n", account)
    expected = f"{base}/providers/Microsoft.Storage/storageAccounts/{account}"
    if (
        doc.get("id", "").lower() != expected.lower()
        or doc.get("tags", {}).get("project") != "tao"
    ):
        raise diag.DiagnosticError("unexpected_storage_account")
    return account


def resolve_workspace(base):
    workspaces = diag.read_cli("monitor", "log-analytics", "workspace", "list", "-g", ops.RG)
    prefix = (base + "/providers/Microsoft.OperationalInsights/workspaces/tao-logs-").lower()
    matches = [
        w
        for w in workspaces
        if w.get("tags", {}).get("project") == "tao"
        and w.get("id", "").lower().startswith(prefix)
    ]
    if len(matches) != 1:
        raise diag.DiagnosticError("unexpected_log_workspace")
    return str(UUID(matches[0]["customerId"]))


def log_rows(base, hours):
    customer = resolve_workspace(base)
    query = diag.logs_query(hours).split("| extend Reason=case(", 1)[0]
    query += (
        "| project TimeGenerated, Workload, Kind, Message=substring(Msg,0,12000)"
        " | top 1000 by TimeGenerated desc"
    )
    return diag.read_cli(
        "rest",
        "--method",
        "post",
        "--uri",
        f"https://api.loganalytics.azure.com/v1/workspaces/{customer}/query",
        "--resource",
        "https://api.loganalytics.io",
        "--body",
        json.dumps({"query": query}),
    )


def copy_episode(base, episode, directory, bundle):
    account = resolve_storage(base)
    auth = ("--account-name", account, "--container-name", "episodes", "--auth-mode", "login")
    prefix = ("--prefix", str(UUID(episode)) + "/") if episode else ()
    rows = diag.read_cli("storage", "blob", "list", *auth, *prefix, "--num-results", "5000")
    chosen = select_revision(rows, episode)
    total = 0
    included = 0
    skipped = 0
    blob = directory / "text-artifact"
    for root, relative, size, _ in chosen:
        if included >= MAX_FILES or total + size > MAX_TOTAL:
            skipped += 1
            continue
        blob.unlink(missing_ok=True)
        diag.read_cli(
            "storage",
            "blob",
            "download",
            *auth,
            "--name",
            f"{root}/{relative}",
            "--file",
            str(blob),
            "--no-progress",
            output="none",
        )
        actual_size = blob.stat().st_size
        if actual_size > MAX_FILE or total + actual_size > MAX_TOTAL:
            skipped += 1
            continue
        text = blob.read_text(encoding="utf-8", errors="replace")
        if relative.endswith(".json"):
            try:
                content = json_bytes(json.loads(text))
            except ValueError:
                content = redact(text).encode("utf-8")
        else:
            content = redact(text).encode("utf-8")
        bundle.writestr(f"episode/{root}/{relative}", content)
        total += actual_size
        included += 1
    return {"included_text_artifacts": included, "skipped_due_to_limits": skipped}


def encrypt_bundle(source, output, cert):
    # The certificate is public. Only the matching private key, kept off CI,
    # can decrypt this CMS AuthEnvelopedData (AES-256-GCM) archive.
    raw = base64.b64decode(cert, validate=True)
    if not 0 < len(raw) <= 16000 or raw.count(b"-----BEGIN CERTIFICATE-----") != 1:
        raise diag.DiagnosticError("invalid_recipient_certificate")
    if b"PRIVATE KEY" in raw:
        raise diag.DiagnosticError("invalid_recipient_certificate")
    recipient = source.parent / "recipient.pem"
    recipient.write_bytes(raw)
    commands = [
        ["openssl", "x509", "-in", str(recipient), "-noout", "-checkend", "0"],
        [
            "openssl",
            "cms",
            "-encrypt",
            "-aes-256-gcm",
            "-binary",
            "-in",
            str(source),
            "-out",
            str(output),
            "-outform",
            "DER",
            str(recipient),
        ],
    ]
    output.unlink(missing_ok=True)
    try:
        for command in commands:
            subprocess.run(command, capture_output=True, check=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        output.unlink(missing_ok=True)
        raise diag.DiagnosticError("encrypted_export_failed") from None


def export(hours, episode, output, cert):
    if hours not in (1, 6, 24):
        raise SystemExit("Select an approved diagnostic lookback")
    if episode:
        episode = str(UUID(episode))
    base = ops.context()
    with tempfile.TemporaryDirectory(prefix="tao-private-diagnostic-") as tmp:
        directory = Path(tmp)
        source = directory / "bundle.zip"
        with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as bundle:
            logs = diag.safe_result(log_rows, base, hours)
            bundle.writestr("runtime-logs.json", json_bytes(logs))
            result = diag.safe_result(copy_episode, base, episode, directory, bundle)
            bundle.writestr("export-status.json", json_bytes(result))
        encrypt_bundle(source, output, cert)
    print("Encrypted Tao diagnostic bundle created; no plaintext was published.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--hours", type=int, choices=(1, 6, 24), default=6)
    parser.add_argument("--episode", default="")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        export(args.hours, args.episode, args.output, os.environ["TAO_DIAGNOSTIC_CERT_B64"])
    except (diag.DiagnosticError, ValueError, KeyError, OSError, RuntimeError):
        raise SystemExit("Encrypted diagnostic export failed; no plaintext was published") from None
