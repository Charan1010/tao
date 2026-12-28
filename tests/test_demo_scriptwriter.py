from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.demo_scriptwriter import _resolve_workloads_from_index

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "docs" / "Tao_M3" / "fixtures"


def _write_m2_revision(
    tmp_path: Path,
    episode_id: str,
    fixture_name: str,
    question: str,
    *,
    source_run: str | None = None,
) -> str:
    revision_dir = tmp_path / "artifacts" / episode_id / "revisions" / "0001"
    (revision_dir / "attempts" / "research-01").mkdir(parents=True, exist_ok=True)
    (revision_dir / "receipts").mkdir(parents=True, exist_ok=True)
    payload = json.loads((FIXTURES / f"{fixture_name}_m2_curated.json").read_text(encoding="utf-8"))
    if source_run is None:
        payload.pop("source_run", None)
    else:
        payload["source_run"] = source_run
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
    assert workloads[0][4]["episode_id"] == "2a002002-f531-454a-9e23-5c430c187efa"
    assert workloads[0][4]["research_revision"] == 1


def test_resolve_workloads_from_index_rejects_conflicting_embedded_source_run(tmp_path):
    line_gita = _write_m2_revision(
        tmp_path,
        "2a002002-f531-454a-9e23-5c430c187efa",
        "gita",
        "How can we act without attachment to results according to the Bhagavad Gita?",
        source_run="https://github.com/Charan1010/tao/actions/runs/99999999999",
    )
    index = tmp_path / "index.jsonl"
    index.write_text(line_gita + "\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="Mismatched source_run"):
        _resolve_workloads_from_index(
            index,
            episode_selection="gita",
            expected_source_run="https://github.com/Charan1010/tao/actions/runs/51771934367",
            evidence_rel="attempts/research-01/evidence.json",
            receipts_index_rel="attempts/research-01/mcp_receipts_index.json",
        )


def test_m2_index_all_keeps_unknown_multiple_ids_and_revisions(tmp_path):
    episode_a = "5e80aa54-5f2b-4b42-8fed-191bb97c2100"
    episode_b = "13e09fc1-ea01-4aae-b435-5ae1daa9bc1a"
    rows = []
    # Rebase test-only fixture identity to exercise non-demo episode IDs and titles.
    for episode, rev, topic in (
        (episode_a, 2, "What is wisdom in the Vedas?"),
        (episode_a, 7, "How does a Vedic seeker learn?"),
        (episode_b, 9, "What is the role of silence?"),
    ):
        revision_dir = tmp_path / "artifacts" / episode / "revisions" / f"{rev:04d}"
        attempt = revision_dir / "attempts/research-01"
        attempt.mkdir(parents=True)
        (attempt / "evidence.json").write_text(
            json.dumps({"episode_id": episode, "question": topic, "evidence": []})
        )
        (attempt / "mcp_receipts_index.json").write_text('{"receipts":[]}')
        rows.append(
            json.dumps(
                {
                    "episode_id": episode,
                    "question": topic,
                    "path": str(revision_dir.relative_to(tmp_path)),
                }
            )
        )
    index = tmp_path / "index.jsonl"
    index.write_text("\n".join(rows + rows[:1]) + "\n")

    def resolve(selector):
        return _resolve_workloads_from_index(
            index,
            episode_selection=selector,
            expected_source_run=None,
            evidence_rel="attempts/research-01/evidence.json",
            receipts_index_rel="attempts/research-01/mcp_receipts_index.json",
        )

    found = resolve("all")
    assert {(r[4]["episode_id"], r[4]["research_revision"]) for r in found} == {
        (episode_a, 2),
        (episode_a, 7),
        (episode_b, 9),
    }
    assert all(r[0] is None for r in found)
    assert resolve(episode_a + "/0007")[0][4]["research_revision"] == 7
    assert resolve(episode_b)[0][4]["research_revision"] == 9
    with pytest.raises(SystemExit, match="Ambiguous"):
        resolve(episode_a)
    with pytest.raises(SystemExit, match="Revision"):
        resolve(episode_a + "/../2")


def test_m2_index_rejects_revision_path_traversal(tmp_path):
    index = tmp_path / "index.jsonl"
    index.write_text(json.dumps({"path": "../artifacts/xyz/revisions/0001"}))
    with pytest.raises(SystemExit, match="Invalid research revision path"):
        _resolve_workloads_from_index(
            index,
            episode_selection="all",
            expected_source_run=None,
            evidence_rel="attempts/research-01/evidence.json",
            receipts_index_rel="attempts/research-01/mcp_receipts_index.json",
        )
