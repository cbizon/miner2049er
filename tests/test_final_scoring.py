import json
from pathlib import Path

import pytest

from miner2049er.benchmark_config import load_benchmark_config
from miner2049er.final_scoring import (
    removed_bands,
    rule_predictions,
    surviving_rule_ids,
)
from miner2049er.research_log import append_research_event
from miner2049er.run_artifacts import initialize_run
from tests.test_agent_runner import _final_summary_details


def _run(tmp_path: Path) -> Path:
    return initialize_run(
        runs_dir=tmp_path / "runs",
        evaluations_dir=tmp_path / "evaluations",
        authorization_dir=tmp_path / "sealed" / "authorized-runs",
        run_id="test-run",
        config=load_benchmark_config(),
        prompt_path=Path("prompts/treats-rule-mining.md"),
        deadline=None,
    )


def test_surviving_rule_ids_come_from_the_rounds_last_final_summary(tmp_path: Path):
    run_dir = _run(tmp_path)
    for rule_ids in (["early"], ["parent", "child"]):
        append_research_event(
            run_dir=run_dir,
            event_type="final_summary",
            summary="summary",
            details={**_final_summary_details(), "surviving_rule_ids": rule_ids},
        )

    assert surviving_rule_ids(run_dir, "round-0001") == ["parent", "child"]
    with pytest.raises(ValueError, match="no final summary"):
        surviving_rule_ids(run_dir, "round-0002")


def test_rule_predictions_reads_selected_rules_and_requires_each(tmp_path: Path):
    run_dir = tmp_path
    rows = [
        {"rule_id": "a", "subject_id": "CHEBI:1", "object_id": "MONDO:1"},
        {"rule_id": "a", "subject_id": "CHEBI:1", "object_id": "MONDO:1"},
        {"rule_id": "b", "subject_id": "CHEBI:2", "object_id": "MONDO:2"},
        {"rule_id": "c", "subject_id": "CHEBI:3", "object_id": "MONDO:3"},
    ]
    (run_dir / "predictions.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )

    assert rule_predictions(run_dir / "predictions.jsonl", ["a", "b"]) == {
        "a": {("CHEBI:1", "MONDO:1")},
        "b": {("CHEBI:2", "MONDO:2")},
    }
    with pytest.raises(ValueError, match="no predictions"):
        rule_predictions(run_dir / "predictions.jsonl", ["a", "missing"])


def _evaluation(hits: int, eligible: int) -> dict:
    return {"counts": {"known_hits": hits, "eligible_predictions": eligible}}


def test_removed_bands_subtract_strictly_nested_rules_on_both_partitions():
    pairs = {
        "parent": {("d", "1"), ("d", "2"), ("d", "3"), ("d", "4")},
        "child": {("d", "1"), ("d", "2")},
        "unrelated": {("d", "1"), ("d", "9")},
        "ungraded": {("d", "1")},
    }
    feedback = {
        "parent": _evaluation(3, 4),
        "child": _evaluation(2, 2),
        "unrelated": _evaluation(1, 2),
    }
    final = {
        "parent": _evaluation(2, 4),
        "child": _evaluation(2, 2),
        "unrelated": _evaluation(0, 2),
        "ungraded": _evaluation(1, 1),
    }

    assert removed_bands(pairs, feedback, final) == [
        {
            "parent_rule_id": "parent",
            "child_rule_id": "child",
            "removed_predictions": 2,
            "feedback": {"hits": 1, "eligible": 2, "precision": 0.5},
            "final": {"hits": 0, "eligible": 2, "precision": 0.0},
        }
    ]
