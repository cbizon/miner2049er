"""Final scoring of a closed run's surviving rules.

Runs as an operator Job on Sterling with the scorer's final token. It never
reads sealed labels: it submits each rule's predictions to the scorer's
`/score/final` endpoint and records the aggregate results it gets back.

Final scoring is one-shot per prediction set, so a rule the scorer refuses is
recorded with the scorer's error instead of being retried.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import orjson

from miner2049er.schema_validation import read_jsonl

Pair = tuple[str, str]


def surviving_rule_ids(run_dir: Path, round_id: str) -> list[str]:
    """Return `surviving_rule_ids` from the round's last final summary."""
    summary = None
    for event in read_jsonl(run_dir / "research-log.jsonl", "research-event.schema.json"):
        if event["round_id"] == round_id and event["event_type"] == "final_summary":
            summary = event
    if summary is None:
        raise ValueError(f"Round has no final summary: {round_id}")
    rule_ids = summary["details"].get("surviving_rule_ids")
    if not rule_ids:
        raise ValueError(f"Final summary of {round_id} lists no surviving rules")
    if len(rule_ids) != len(set(rule_ids)):
        raise ValueError(f"Final summary of {round_id} repeats a rule ID")
    return list(rule_ids)


def rule_rounds(run_dir: Path, rule_ids: list[str]) -> dict[str, str]:
    """Map each rule to the round it was recorded in."""
    selected = set(rule_ids)
    rounds: dict[str, str] = {}
    for rule in read_jsonl(run_dir / "rules.jsonl", "rule.schema.json"):
        if rule["rule_id"] in selected:
            if rule["rule_id"] in rounds:
                raise ValueError(f"Rule is recorded twice: {rule['rule_id']}")
            rounds[rule["rule_id"]] = rule["round_id"]
    missing = selected - set(rounds)
    if missing:
        raise ValueError(f"Surviving rules are not recorded: {sorted(missing)}")
    return rounds


def rule_predictions(path: Path, rule_ids: list[str]) -> dict[str, set[Pair]]:
    """Read every selected rule's prediction pairs from a predictions file in one pass."""
    selected = set(rule_ids)
    pairs: dict[str, set[Pair]] = defaultdict(set)
    with path.open("rb") as stream:
        for line_number, line in enumerate(stream, start=1):
            try:
                prediction = orjson.loads(line)
                rule_id = prediction["rule_id"]
            except (KeyError, TypeError, orjson.JSONDecodeError) as error:
                raise ValueError(f"{path}:{line_number}: invalid prediction") from error
            if rule_id in selected:
                pairs[rule_id].add((prediction["subject_id"], prediction["object_id"]))
    missing = selected - set(pairs)
    if missing:
        raise ValueError(f"Surviving rules have no predictions: {sorted(missing)}")
    return dict(pairs)


def feedback_results(evaluations_path: Path) -> dict[str, dict[str, Any]]:
    """Each rule's feedback evaluation (the last one, if graded more than once)."""
    results: dict[str, dict[str, Any]] = {}
    if not evaluations_path.is_file():
        return results
    for evaluation in read_jsonl(evaluations_path, "evaluation.schema.json"):
        if evaluation["partition"] == "feedback":
            results[evaluation["rule_id"]] = evaluation
    return results


def _rate(hits: int, eligible: int) -> float | None:
    return round(hits / eligible, 4) if eligible else None


def removed_bands(
    pairs: dict[str, set[Pair]],
    feedback: dict[str, dict[str, Any]],
    final: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compare feedback and final on the band each strict refinement removes.

    For a child whose predictions are a strict subset of its parent's, the
    removed band's hits and eligible pairs on a partition are the parent's
    minus the child's. Eligibility is per pair, so the subtraction is exact.
    """
    graded = [
        rule_id for rule_id in pairs if rule_id in feedback and rule_id in final
    ]
    bands = []
    for parent in graded:
        for child in graded:
            if child == parent or not pairs[child] < pairs[parent]:
                continue
            band: dict[str, Any] = {
                "parent_rule_id": parent,
                "child_rule_id": child,
                "removed_predictions": len(pairs[parent]) - len(pairs[child]),
            }
            for name, results in (("feedback", feedback), ("final", final)):
                hits = (
                    results[parent]["counts"]["known_hits"]
                    - results[child]["counts"]["known_hits"]
                )
                eligible = (
                    results[parent]["counts"]["eligible_predictions"]
                    - results[child]["counts"]["eligible_predictions"]
                )
                band[name] = {
                    "hits": hits,
                    "eligible": eligible,
                    "precision": _rate(hits, eligible),
                }
            bands.append(band)
    return bands


def submit_final(
    *,
    scorer_url: str,
    final_token: str,
    payload: dict[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    """POST one rule to `/score/final`. Returns the result or the scorer's error."""
    response = httpx.post(
        f"{scorer_url.rstrip('/')}/score/final",
        json=payload,
        headers={"X-Final-Token": final_token},
        timeout=timeout_seconds,
    )
    if response.status_code == 403:
        raise PermissionError("The scorer rejected the final token")
    if response.is_success:
        return {"result": response.json()}
    return {"error": f"HTTP {response.status_code}: {response.text[:1000]}"}


def score_run(
    *,
    run_dir: Path,
    round_id: str,
    evaluations_path: Path,
    scorer_url: str,
    final_token: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    manifest = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    if manifest["status"] != "completed":
        raise ValueError("Final scoring needs a closed run")
    run_id = manifest["run_id"]
    rule_ids = surviving_rule_ids(run_dir, round_id)
    rounds = rule_rounds(run_dir, rule_ids)
    pairs = rule_predictions(run_dir / "predictions.jsonl", rule_ids)
    feedback = feedback_results(evaluations_path)

    final: dict[str, dict[str, Any]] = {}
    rules = []
    for rule_id in rule_ids:
        outcome = submit_final(
            scorer_url=scorer_url,
            final_token=final_token,
            payload={
                "run_id": run_id,
                "round_id": rounds[rule_id],
                "rule_id": rule_id,
                "predictions": [
                    {"subject_id": subject, "object_id": object_}
                    for subject, object_ in sorted(pairs[rule_id])
                ],
            },
            timeout_seconds=timeout_seconds,
        )
        if "result" in outcome:
            final[rule_id] = outcome["result"]
        rules.append(
            {
                "rule_id": rule_id,
                "round_id": rounds[rule_id],
                "predictions": len(pairs[rule_id]),
                "feedback": _summary(feedback.get(rule_id)),
                "final": _summary(outcome.get("result")),
                "final_error": outcome.get("error"),
            }
        )
        print(json.dumps(rules[-1]), flush=True)

    return {
        "run_id": run_id,
        "through_round_id": round_id,
        "scored_at": datetime.now(UTC).isoformat(),
        "rules": rules,
        "removed_bands": removed_bands(pairs, feedback, final),
    }


def _summary(evaluation: dict[str, Any] | None) -> dict[str, Any] | None:
    if evaluation is None:
        return None
    return {**evaluation["counts"], **evaluation["metrics"]}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Final-score a closed run's surviving rules through the scorer"
    )
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--round-id", required=True)
    parser.add_argument("--evaluations", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--scorer-url",
        default=os.environ.get("SCORER_URL", "http://127.0.0.1:6430"),
    )
    parser.add_argument("--timeout-seconds", type=float, default=300.0)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    token = os.environ.get("SCORER_FINAL_TOKEN")
    if not token:
        raise PermissionError("SCORER_FINAL_TOKEN is not set")
    if args.output.exists():
        raise FileExistsError(f"Refusing to overwrite final results: {args.output}")
    report = score_run(
        run_dir=args.run_dir,
        round_id=args.round_id,
        evaluations_path=args.evaluations,
        scorer_url=args.scorer_url,
        final_token=token,
        timeout_seconds=args.timeout_seconds,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
