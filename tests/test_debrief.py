from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from miner2049er.benchmark_config import load_benchmark_config
from miner2049er.debrief import build_debrief, overfitting_monitor, render_markdown
from miner2049er.research_log import append_research_event
from miner2049er.run_artifacts import initialize_run
from miner2049er.settings import ROOT

SUMMARY = {
    "families_explored": ["shared-target transfer"],
    "surviving_rule_ids": [],
    "failed_families": ["pathway overlap"],
    "pareto_summary": "Nothing beat the direct-evidence baseline yet.",
    "graph_gaps": [],
    "next_round_priorities": ["direction qualifiers"],
    "questions_for_operator": [
        {
            "question": "Should rules that use clinical-trial edges count as discovery?",
            "why_it_matters": "They dominate precision but restate known evidence.",
            "default_if_unanswered": "Report them only on the treats-included surface.",
        }
    ],
    "experiments": [
        {
            "question": "Can a drug be predicted for a disease from drugs that treat similar diseases?",
            "what_was_done": "Linked diseases that share many known treatments and transferred them.",
            "result": "About half of the predictions were right, and it found one in eight hidden treatments.",
            "takeaway": "Borrowing treatments from similar diseases is the strongest signal so far.",
        }
    ],
    "proposed_directions": [
        {
            "direction": "Add gain or loss of function direction to target rules.",
            "rationale": "Unsigned target rules mix agonists and antagonists.",
        }
    ],
}


def _run(tmp_path: Path, deadline: datetime) -> Path:
    return initialize_run(
        runs_dir=tmp_path / "runs",
        evaluations_dir=tmp_path / "evaluations",
        authorization_dir=tmp_path / "sealed" / "authorized-runs",
        run_id="nightly",
        config=load_benchmark_config(),
        prompt_path=ROOT / "prompts" / "treats-rule-mining.md",
        deadline=deadline.isoformat(),
        instruction="Strip down the over-fancy rules.",
    )


def _debrief(tmp_path: Path, run_dir: Path, now: datetime) -> dict:
    return build_debrief(
        run_dir=run_dir,
        evaluations_dir=tmp_path / "evaluations",
        rule_set_evaluations_dir=tmp_path / "rule-set-evaluations",
        agents_dir=tmp_path / "agents",
        limits={"per_round": 15, "per_run": None, "minimum_new_pair_difference": 20},
        training_labels=set(),
        now=now,
    )


def test_debrief_surfaces_questions_and_instruction(tmp_path: Path):
    deadline = datetime.now(UTC) + timedelta(hours=1)
    run_dir = _run(tmp_path, deadline)
    append_research_event(
        run_dir=run_dir,
        event_type="final_summary",
        summary="First night done.",
        details=SUMMARY,
    )
    state_dir = tmp_path / "agents" / "nightly-round-0001"
    state_dir.mkdir(parents=True)
    (state_dir / "state.json").write_text(
        json.dumps({"status": "awaiting_operator_seal", "invocations": 1})
    )

    debrief = _debrief(tmp_path, run_dir, deadline + timedelta(minutes=5))
    text = render_markdown(debrief)

    assert debrief["needs_attention"]
    assert debrief["attention"] == ["the agent asked 1 question(s)"]
    assert debrief["feedback_used"] == 0
    assert "- Grading requests this round: 0 of 15 (run total 0)" in text
    assert "Strip down the over-fancy rules." in text
    assert "Should rules that use clinical-trial edges count as discovery?" in text
    assert "Add gain or loss of function direction" in text
    assert text.index("What the agent tried") < text.index("Questions for you")
    assert "About half of the predictions were right" in text


def test_debrief_flags_a_night_without_a_final_summary(tmp_path: Path):
    deadline = datetime.now(UTC) + timedelta(hours=1)
    run_dir = _run(tmp_path, deadline)

    during = _debrief(tmp_path, run_dir, deadline - timedelta(minutes=5))
    after = _debrief(tmp_path, run_dir, deadline + timedelta(minutes=5))

    assert during["in_progress"] and not during["needs_attention"]
    assert after["attention"] == ["round-0001 passed its deadline without a final summary"]


def test_recording_refuses_more_than_five_questions(tmp_path: Path):
    import pytest

    run_dir = _run(tmp_path, datetime.now(UTC) + timedelta(hours=1))
    question = SUMMARY["questions_for_operator"][0]
    with pytest.raises(ValueError, match="at most 5 questions"):
        append_research_event(
            run_dir=run_dir,
            event_type="final_summary",
            summary="Too many questions.",
            details={**SUMMARY, "questions_for_operator": [question] * 6},
        )


def _graded(round_id: str, rule_id: str, hidden_hits: int) -> dict:
    return {
        "partition": "feedback",
        "round_id": round_id,
        "rule_id": rule_id,
        "counts": {"known_hits": hidden_hits},
    }


def test_overfitting_monitor_predicts_each_round_from_earlier_rounds_only():
    monitor = overfitting_monitor(
        round_ids=["round-0001", "round-0002", "round-0003"],
        evaluations=[
            _graded("round-0001", "a", 25),
            _graded("round-0002", "b", 20),
            _graded("round-0003", "c", 10),
        ],
        visible_hits={"a": 100, "b": 100, "c": 20},
    )

    first, second, third = monitor["rounds"]
    assert first["calibration"] is None and first["predicted_hidden_hits"] is None
    assert second["calibration"] == 0.25
    assert second["predicted_hidden_hits"] == 25.0
    assert third["calibration"] == 45 / 200
    assert third["ratio"] == 10 / (0.225 * 20)
    assert monitor["cumulative"]["predicted_hidden_hits"] == 25.0 + 4.5
    assert not monitor["flag"]


def test_overfitting_monitor_flags_rounds_consistently_above_prediction():
    rounds = [f"round-{index:04d}" for index in range(1, 6)]
    evaluations = [_graded("round-0001", "r1", 25)] + [
        _graded(round_id, f"r{index}", 60)
        for index, round_id in enumerate(rounds[1:], start=2)
    ]
    monitor = overfitting_monitor(
        round_ids=rounds,
        evaluations=evaluations,
        visible_hits={f"r{index}": 100 for index in range(1, 6)},
    )

    assert all(item["ratio"] > 1 for item in monitor["rounds"][-3:])
    assert monitor["cumulative"]["sigma"] >= 2
    assert monitor["flag"]
    debrief_text = render_markdown(
        {
            "run_id": "run", "round_id": "round-0005", "run_status": "running",
            "round_count": 5, "deadline": "2026-12-01T07:00:00-05:00",
            "in_progress": False, "feedback_used": 1, "feedback_used_total": 5,
            "feedback_limits": {"per_round": 15, "per_run": None,
                                "minimum_new_pair_difference": 20},
            "rules_total": 5, "new_rules": [], "agent_state": None, "attention": [],
            "overfitting": monitor, "experiments": [], "final_summary": None,
            "checker": None, "questions": [], "proposed_directions": [],
            "instruction": None,
        }
    )
    assert "## Overfitting monitor" in debrief_text
    assert "| round-0002 | 1 | 100 | 0.250 | 25.0 | 60 | 2.40 |" in debrief_text
    assert "**Consistently above prediction.**" in debrief_text
