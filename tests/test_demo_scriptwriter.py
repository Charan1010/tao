from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.demo_scriptwriter import _resolve_workloads_from_index

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "docs" / "Tao_M3" / "fixtures"


def _write_m2_revision(tmp_path: Path, episode_id: str, fixture_name: str, question: str) -> str:
    revision_dir = tmp_path / "artifacts" / episode_id / "revisions" / "0001"
    (revision_dir / "attempts" / "research-01").mkdir(parents=True, exist_ok=True)
    (revision_dir / "receipts").mkdir(parents=True, exist_ok=True)
    payload = json.loads((FIXTURES / f"{fixture_name}_m2_curated.json").read_text(encoding="utf-8"))
    (revision_dir / "attempts" / "research-01" / "evidence.json").write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    (revision_dir / "attempts" / "research-01" / "mcp_receipts_index.json").write_text(
        json.dumps({"receipts": []}, ensure_ascii=False),
        encoding="utf-8",
    )
    return json.dumps(
        {
            "episode_id": episode_id,
            "question": question,
            "path": f"artifacts/{episode_id}/revisions/0001",
        },
        ensure_ascii=False,
    )


def test_resolve_workloads_from_index_selects_both_families(tmp_path):
    line_gita = _write_m2_revision(
        tmp_path,
        "2a002002-f531-454a-9e23-5c430c187efa",
        "gita",
        "How can we act without attachment to results according to the Bhagavad Gita?",
    )
    line_katha = _write_m2_revision(
        tmp_path,
        "32c49301-caa4-4a89-a1fb-1494fb999312",
        "katha",
        "In Katha Upanishad, what is the difference between the good and the pleasant?",
    )
    index = tmp_path / "index.jsonl"
    index.write_text("\n".join([line_gita, line_katha]) + "\n", encoding="utf-8")
    workloads = _resolve_workloads_from_index(
        index,
        episode_selection="both",
        expected_source_run="https://github.com/Charan1010/tao/actions/runs/51771934367",
        evidence_rel="attempts/research-01/evidence.json",
        receipts_index_rel="attempts/research-01/mcp_receipts_index.json",
    )
    assert [row[0] for row in workloads] == ["gita", "katha"]
    assert all(
        row[4]["source_run"] == "https://github.com/Charan1010/tao/actions/runs/51771934367"
        for row in workloads
    )


def test_resolve_workloads_from_index_fails_on_source_run_mismatch(tmp_path):
    line_gita = _write_m2_revision(
        tmp_path,
        "2a002002-f531-454a-9e23-5c430c187efa",
        "gita",
        "How can we act without attachment to results according to the Bhagavad Gita?",
    )
    index = tmp_path / "index.jsonl"
    index.write_text(line_gita + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="Mismatched source_run"):
        _resolve_workloads_from_index(
            index,
            episode_selection="gita",
            expected_source_run="https://github.com/Charan1010/tao/actions/runs/99999999999",
            evidence_rel="attempts/research-01/evidence.json",
            receipts_index_rel="attempts/research-01/mcp_receipts_index.json",
        )
