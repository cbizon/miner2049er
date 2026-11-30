"""Morning digest of a run's latest round, for the operator's daily review.

Reads only what the dashboard can read (run folder, aggregate evaluations,
agent controller state), never sealed labels. `--check` reports whether
anything needs the operator, for an unattended morning nudge.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from miner2049er.benchmark_config import DEFAULT_BENCHMARK_CONFIG, load_benchmark_config
from miner2049er.checker import DEFAULT_REVIEWS_DIR, latest_verdicts, load_reviews
from miner2049er.final_scoring import rule_predictions
from miner2049er.partitioning import Pair, load_label_pairs
from miner2049er.rule_set_selector import DEFAULT_PUBLIC_BENCHMARK_ROOT
from miner2049er.run_artifacts import DEFAULT_EVALUATIONS_DIR, DEFAULT_RUNS_DIR, load_run
from miner2049er.schema_validation import read_jsonl
from miner2049er.settings import ROOT

DEFAULT_AGENTS_DIR = ROOT / "agents"
DEFAULT_RULE_SET_EVALUATIONS_DIR = ROOT / "data" / "rule-set-evaluations"
LOW_BUDGET = 30
# Overfitting monitor: flag when this many most recent calibrated rounds all
# graded above prediction and the cumulative excess is this many standard
# errors (Poisson, sqrt of predicted hits).
OVERFIT_STREAK = 3
OVERFIT_SIGMA = 2.0
# Controller states that mean the night ended properly and awaits sealing.
FINISHED_STATES = {"awaiting_operator_seal", "round_complete"}


def _round_summary(events: list[dict[str, Any]], round_id: str) -> dict[str, Any] | None:
    summaries = [
        event
        for event in events
        if event["event_type"] == "final_summary" and event["round_id"] == round_id
    ]
    return summaries[-1] if summaries else None


def _feedback_used(
    run_id: str, evaluations: list[dict[str, Any]], rule_set_dir: Path
) -> dict[str, int]:
    """Feedback grading requests used, per round."""
    used: dict[str, int] = {}
    for evaluation in evaluations:
        if evaluation["partition"] == "feedback":
            used[evaluation["round_id"]] = used.get(evaluation["round_id"], 0) + 1
    rule_set_path = rule_set_dir / f"{run_id}.jsonl"
    if rule_set_path.is_file():
        for record in read_jsonl(rule_set_path, "rule-set-evaluation.schema.json"):
            if record["partition"] == "feedback":
                round_id = record["through_round_id"]
                used[round_id] = used.get(round_id, 0) + 1
    return used


def overfitting_monitor(
    *,
    round_ids: list[str],
    evaluations: list[dict[str, Any]],
    visible_hits: dict[str, int],
) -> dict[str, Any]:
    """Graded hidden hits against the number predicted from visible hits.

    Each round's prediction uses the run's own calibration ratio (hidden hits
    per visible hit) pooled over the rounds before it, so a round never
    calibrates itself. Graded results running consistently above prediction
    mean the grading is teaching the agent the hidden pairs: the signal to
    tighten the allowance.
    """
    graded = [item for item in evaluations if item["partition"] == "feedback"]
    rounds = []
    prior_visible = prior_hidden = 0
    for round_id in round_ids:
        this_round = [item for item in graded if item["round_id"] == round_id]
        if not this_round:
            continue
        visible = sum(visible_hits[item["rule_id"]] for item in this_round)
        hidden = sum(item["counts"]["known_hits"] for item in this_round)
        calibration = prior_hidden / prior_visible if prior_visible else None
        predicted = None if calibration is None else calibration * visible
        rounds.append(
            {
                "round_id": round_id,
                "graded": len(this_round),
                "visible_hits": visible,
                "hidden_hits": hidden,
                "calibration": calibration,
                "predicted_hidden_hits": predicted,
                "ratio": hidden / predicted if predicted else None,
            }
        )
        prior_visible += visible
        prior_hidden += hidden
    calibrated = [item for item in rounds if item["predicted_hidden_hits"]]
    predicted = sum(item["predicted_hidden_hits"] for item in calibrated)
    observed = sum(item["hidden_hits"] for item in calibrated)
    sigma = (observed - predicted) / predicted**0.5 if predicted else None
    recent = calibrated[-OVERFIT_STREAK:]
    flag = (
        len(recent) == OVERFIT_STREAK
        and all(item["ratio"] > 1 for item in recent)
        and sigma is not None
        and sigma >= OVERFIT_SIGMA
    )
    return {
        "rounds": rounds,
        "cumulative": {
            "predicted_hidden_hits": predicted,
            "hidden_hits": observed,
            "ratio": observed / predicted if predicted else None,
            "sigma": sigma,
        },
        "flag": flag,
    }


def visible_hit_counts(
    predictions_path: Path, rule_ids: list[str], training_labels: set[Pair]
) -> dict[str, int]:
    if not rule_ids:
        return {}
    pairs = rule_predictions(predictions_path, rule_ids)
    return {rule_id: len(pairs[rule_id] & training_labels) for rule_id in rule_ids}


def build_debrief(
    *,
    run_dir: Path,
    evaluations_dir: Path,
    rule_set_evaluations_dir: Path,
    agents_dir: Path,
    limits: dict[str, int | None],
    training_labels: set[Pair],
    reviews_dir: Path = DEFAULT_REVIEWS_DIR,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    run = load_run(run_dir, evaluations_dir)
    manifest = run["manifest"]
    run_id = manifest["run_id"]
    latest = run["rounds"][-1]
    round_id = latest["round_id"]
    deadline = datetime.fromisoformat(latest["deadline"])
    summary_event = _round_summary(run["research_events"], round_id)
    summary = summary_event["details"] if summary_event else None

    state_path = agents_dir / f"{run_id}-{round_id}" / "state.json"
    agent_state = (
        json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else None
    )
    feedback = {
        evaluation["rule_id"]: evaluation
        for evaluation in run["evaluations"]
        if evaluation["partition"] == "feedback"
    }
    new_rules = [
        {
            "rule_id": rule["rule_id"],
            "name": rule["name"],
            "rule": rule["plain_language_rule"],
            "evidence_tier": rule.get("evidence_tier", "untiered"),
            "status": rule["status"],
            "feedback_precision": feedback.get(rule["rule_id"], {})
            .get("metrics", {})
            .get("precision_lower_bound"),
            "feedback_recall": feedback.get(rule["rule_id"], {})
            .get("metrics", {})
            .get("recall"),
        }
        for rule in run["rules"]
        if rule["round_id"] == round_id
    ]
    used_by_round = _feedback_used(run_id, run["evaluations"], rule_set_evaluations_dir)
    used = used_by_round.get(round_id, 0)
    used_total = sum(used_by_round.values())
    graded_ids = sorted(
        {item["rule_id"] for item in run["evaluations"] if item["partition"] == "feedback"}
    )
    monitor = overfitting_monitor(
        round_ids=[item["round_id"] for item in run["rounds"]],
        evaluations=run["evaluations"],
        visible_hits=visible_hit_counts(
            run_dir / manifest["artifacts"]["predictions"], graded_ids, training_labels
        ),
    )

    reviews = load_reviews(reviews_dir, run_id)
    round_review = next((item for item in reviews if item["round_id"] == round_id), None)
    verdicts = latest_verdicts(reviews)
    for rule in new_rules:
        rule["checker_verdict"] = verdicts.get(rule["rule_id"], {}).get("verdict")

    attention: list[str] = []
    finished = summary is not None
    if round_review:
        counts = {
            verdict: sum(entry["verdict"] == verdict for entry in round_review["reviews"])
            for verdict in ("broken", "doubtful")
        }
        if counts["broken"] or counts["doubtful"]:
            attention.append(
                f"the checker found {counts['broken']} broken and "
                f"{counts['doubtful']} doubtful claim(s)"
            )
    if now >= deadline and not finished:
        attention.append(f"{round_id} passed its deadline without a final summary")
    if agent_state and now >= deadline and agent_state.get("status") not in FINISHED_STATES:
        attention.append(f"{round_id} agent ended in state {agent_state.get('status')!r}")
    questions = (summary or {}).get("questions_for_operator", [])
    if questions:
        attention.append(f"the agent asked {len(questions)} question(s)")
    per_run = limits["per_run"]
    if per_run is not None and per_run - used_total <= LOW_BUDGET:
        attention.append(f"only {per_run - used_total} of {per_run} run grading requests left")
    if monitor["flag"]:
        cumulative = monitor["cumulative"]
        attention.append(
            f"graded results have run above prediction for {OVERFIT_STREAK} rounds "
            f"({cumulative['hidden_hits']} hidden hits against "
            f"{cumulative['predicted_hidden_hits']:.0f} predicted, "
            f"{cumulative['sigma']:.1f} standard errors): consider tightening the allowance"
        )

    instruction_path = run_dir / "rounds" / round_id / "instructions.md"
    return {
        "run_id": run_id,
        "run_status": manifest["status"],
        "round_id": round_id,
        "round_count": manifest["round_count"],
        "deadline": latest["deadline"],
        "in_progress": now < deadline and not finished,
        "instruction": instruction_path.read_text(encoding="utf-8")
        if instruction_path.is_file()
        else None,
        "agent_state": None
        if agent_state is None
        else {
            key: agent_state.get(key)
            for key in ("status", "invocations", "completion_mode", "finalization_error")
        },
        "summary": None if summary_event is None else summary_event["summary"],
        "final_summary": summary,
        "experiments": (summary or {}).get("experiments", []),
        "questions": questions,
        "proposed_directions": (summary or {}).get("proposed_directions", []),
        "new_rules": new_rules,
        "checker": round_review,
        "rules_total": len(run["rules"]),
        "feedback_used": used,
        "feedback_used_total": used_total,
        "feedback_limits": limits,
        "overfitting": monitor,
        "needs_attention": bool(attention),
        "attention": attention,
    }


def _percent(value: float | None) -> str:
    return "not graded" if value is None else f"{value * 100:.1f}%"


def _budget_line(debrief: dict[str, Any]) -> str:
    limits = debrief["feedback_limits"]
    total = debrief["feedback_used_total"]
    run_total = (
        f"run total {total} of {limits['per_run']}"
        if limits["per_run"] is not None
        else f"run total {total}"
    )
    return (
        f"- Grading requests this round: {debrief['feedback_used']} of "
        f"{limits['per_round']} ({run_total})"
    )


def _number(value: float | None, spec: str) -> str:
    return "-" if value is None else format(value, spec)


def _overfitting_lines(monitor: dict[str, Any]) -> list[str]:
    if not monitor["rounds"]:
        return []
    lines = [
        "",
        "## Overfitting monitor",
        "",
        (
            "Hidden hits graded against the number predicted from the rules' visible "
            "hits, at the hidden-per-visible ratio of earlier rounds."
        ),
        "",
        (
            "| Round | Graded | Visible hits | Hidden per visible (earlier rounds) "
            "| Predicted hidden | Graded hidden | Graded / predicted |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in monitor["rounds"]:
        calibration = _number(item["calibration"], ".3f")
        predicted = _number(item["predicted_hidden_hits"], ".1f")
        ratio = _number(item["ratio"], ".2f")
        lines.append(
            f"| {item['round_id']} | {item['graded']} | {item['visible_hits']} | "
            f"{calibration} | {predicted} | {item['hidden_hits']} | {ratio} |"
        )
    cumulative = monitor["cumulative"]
    if cumulative["ratio"] is not None:
        lines += [
            "",
            f"Cumulative: {cumulative['hidden_hits']} graded against "
            f"{cumulative['predicted_hidden_hits']:.1f} predicted "
            f"({cumulative['ratio']:.2f}, {cumulative['sigma']:+.1f} standard errors)."
            + (" **Consistently above prediction.**" if monitor["flag"] else ""),
        ]
    return lines


def render_markdown(debrief: dict[str, Any]) -> str:
    lines = [
        f"# {debrief['run_id']}: {debrief['round_id']}",
        "",
        f"- Run status: {debrief['run_status']}, {debrief['round_count']} round(s)",
        f"- Deadline: {debrief['deadline']}"
        + (" (still running)" if debrief["in_progress"] else ""),
        _budget_line(debrief),
        f"- Rules this round: {len(debrief['new_rules'])} (run total {debrief['rules_total']})",
    ]
    if debrief["agent_state"]:
        state = debrief["agent_state"]
        lines.append(
            f"- Agent finished as: {state['status']}"
            + (f" ({state['completion_mode']})" if state.get("completion_mode") else "")
        )
    if debrief["attention"]:
        lines += ["", "## Needs you", *[f"- {item}" for item in debrief["attention"]]]
    lines += _overfitting_lines(debrief["overfitting"])
    if debrief["experiments"]:
        lines += ["", "## What the agent tried"]
        for number, item in enumerate(debrief["experiments"], start=1):
            lines += [
                "",
                f"### {number}. {item['question']}",
                f"- What it did: {item['what_was_done']}",
                f"- What happened: {item['result']}",
                f"- What it means: {item['takeaway']}",
            ]
    elif debrief["final_summary"]:
        lines += [
            "",
            "## What the agent tried",
            "",
            (
                "(This summary predates the plain-language experiments section; "
                "reconstruct the experiments from the research log.)"
            ),
        ]
    final = debrief["final_summary"]
    if final:
        lines += ["", "## Agent's summary", "", debrief["summary"], "", final["pareto_summary"]]
        for title, key in (
            ("Families explored", "families_explored"),
            ("Failed families", "failed_families"),
            ("Graph gaps", "graph_gaps"),
        ):
            if final.get(key):
                lines += ["", f"**{title}**", *[f"- {item}" for item in final[key]]]
    if debrief["checker"]:
        review = debrief["checker"]
        lines += ["", "## The checker's review", "", review["summary"]]
        for entry in review["reviews"]:
            lines += ["", f"- **{entry['verdict']}**: {entry['plain_claim']}"]
            lines += [f"  - {attack['finding']}" for attack in entry["attacks"]]
            if entry.get("what_would_resolve"):
                lines.append(f"  - To resolve: {entry['what_would_resolve']}")
    elif debrief["final_summary"]:
        lines += ["", "## The checker's review", "", "(The checker hasn't reviewed this round.)"]
    if debrief["questions"]:
        lines += ["", "## Questions for you"]
        for number, item in enumerate(debrief["questions"], start=1):
            lines += [
                f"{number}. {item['question']}",
                f"   - Why it matters: {item['why_it_matters']}",
                f"   - If unanswered: {item['default_if_unanswered']}",
            ]
    if debrief["proposed_directions"]:
        lines += ["", "## Proposed next directions"]
        for number, item in enumerate(debrief["proposed_directions"], start=1):
            lines += [f"{number}. {item['direction']}", f"   - {item['rationale']}"]
    if debrief["instruction"]:
        lines += ["", "## Last night's instruction", "", debrief["instruction"].strip()]
    if debrief["new_rules"]:
        lines += [
            "",
            "## Rules this round",
            "",
            "| Rule | Tier | Precision | Recall | Status | Checker |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for rule in sorted(
            debrief["new_rules"],
            key=lambda item: -(item["feedback_precision"] or -1),
        ):
            lines.append(
                f"| {rule['name']} (`{rule['rule_id']}`) | {rule['evidence_tier']} | "
                f"{_percent(rule['feedback_precision'])} | "
                f"{_percent(rule['feedback_recall'])} | {rule['status']} | "
                f"{rule.get('checker_verdict') or 'not reviewed'} |"
            )
    return "\n".join(lines) + "\n"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Summarize a run's latest round")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR)
    parser.add_argument("--evaluations-dir", type=Path, default=DEFAULT_EVALUATIONS_DIR)
    parser.add_argument(
        "--rule-set-evaluations-dir",
        type=Path,
        default=DEFAULT_RULE_SET_EVALUATIONS_DIR,
    )
    parser.add_argument("--agents-dir", type=Path, default=DEFAULT_AGENTS_DIR)
    parser.add_argument("--reviews-dir", type=Path, default=DEFAULT_REVIEWS_DIR)
    parser.add_argument("--config", type=Path, default=DEFAULT_BENCHMARK_CONFIG)
    parser.add_argument(
        "--public-benchmark-root", type=Path, default=DEFAULT_PUBLIC_BENCHMARK_ROOT
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Print only whether the operator is needed, as JSON",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    manifest = json.loads((args.runs_dir / args.run_id / "run.json").read_text(encoding="utf-8"))
    split_id = manifest["split_id"]
    debrief = build_debrief(
        run_dir=args.runs_dir / args.run_id,
        evaluations_dir=args.evaluations_dir,
        rule_set_evaluations_dir=args.rule_set_evaluations_dir,
        agents_dir=args.agents_dir,
        reviews_dir=args.reviews_dir,
        limits=load_benchmark_config(args.config).scoring.feedback_limits,
        training_labels=load_label_pairs(
            args.public_benchmark_root / split_id / "training-labels.jsonl"
        ),
    )
    if args.check:
        print(
            json.dumps(
                {
                    key: debrief[key]
                    for key in ("run_id", "round_id", "in_progress", "needs_attention", "attention")
                }
            )
        )
    else:
        print(render_markdown(debrief), end="")


if __name__ == "__main__":
    main()
