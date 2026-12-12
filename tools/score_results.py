#!/usr/bin/env python3
"""Create a result for a Harbor attempt, or summarize attempts on a task panel."""

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import tempfile

SCORED = {"scored", "submission_missing", "submission_invalid"}
NO_SCORE = {"unresolved", "verifier_error", "solver_error", "unrun", "evidence_conflict"}
INVALID = {"submission_invalid", "invalid_submission", "candidate_invalid"}
MISSING = {"submission_missing", "missing_submission", "no_submission"}
ERROR = {"error", "evaluation_error", "verifier_error", "infrastructure_error", "judge_error"}
UNRESOLVED = {"awaiting_vlm", "evaluation_unresolved", "unresolved", "needs_review", "needs_evidence", "ready_for_visual_review", "diagnostic_only"}
ROOT = Path(__file__).resolve().parents[1]


def number(value, upper=100):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError("Expected a numeric score")
    if not math.isfinite(value) or not 0 <= value <= upper:
        raise ValueError(f"Score outside [0, {upper}]")
    return float(value)


def reject_constant(value):
    raise ValueError(f"Invalid JSON numeric constant: {value}")


def object_file(path):
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(), parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path.name}")
    return value


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_reward(trial, result):
    """Require consistent scalar rewards when multiple records exist."""
    log = trial / "verifier"
    evidence = []
    rewards = (result.get("verifier_result") or {}).get("rewards") or {}
    if "reward" in rewards:
        evidence.append(number(rewards["reward"], 1))
    reward_json = object_file(log / "reward.json")
    if "reward" in reward_json:
        evidence.append(number(reward_json["reward"], 1))
    reward_txt = log / "reward.txt"
    if reward_txt.is_file():
        evidence.append(number(float(reward_txt.read_text()), 1))
    if not evidence:
        return None
    if any(not math.isclose(evidence[0], n, abs_tol=1e-6) for n in evidence[1:]):
        raise ValueError("Conflicting Harbor reward values")
    return evidence[0] * 100


def score_details(decision):
    """Retain criterion results and a small set of score components."""
    keys = ("id", "criterion_id", "requirement_id", "name", "status", "passed",
            "score", "points", "awarded_points", "max_score", "max_points", "weight", "reason")
    detail = {}
    for container in ("verifiers", "criteria"):
        entries = decision.get(container)
        if isinstance(entries, list):
            detail[container] = [
                {key: entry[key] for key in keys if key in entry}
                for entry in entries if isinstance(entry, dict)
            ]
    for key in ("score_interval", "machine_score", "visual_score", "gate_passed", "gate_failures"):
        if key in decision:
            detail[key] = decision[key]
    return detail

def receipt(task, group, trial):
    trial = trial.resolve()
    evidence = {}
    row = dict(case_key=task["case_key"], group=group, status="unrun", score=None,
               reason="No terminal Harbor result", trial=trial.name, evidence=evidence,
               evaluator_identity=task.get("evaluator_version") or task.get("verifier_import_path") or "harbor-default")
    result_path = trial / "result.json"
    if not result_path.is_file():
        return row
    log = trial / "verifier"
    try:
        result = object_file(result_path)
        accepted_names = {task["case_key"], task.get("task_slug", task["case_key"])}
        if result.get("task_name") not in accepted_names:
            raise ValueError("Harbor task name differs from the requested task")
        evidence["result_sha256"] = digest(result_path)
        if result.get("finished_at") is None:
            return row
        decision_path = log / "evaluation.json"
        decision = object_file(decision_path)
        if decision:
            evidence["evaluation_sha256"] = digest(decision_path)
        for filename in ("reward.json", "reward.txt"):
            path = log / filename
            if path.is_file():
                evidence[filename + "_sha256"] = digest(path)
        adapter_error = object_file(log / "adapter_error.json") or object_file(log / "ADAPTER_ERROR.json")
        status = decision.get("status") or decision.get("adapter_status") or ""
        if not status and adapter_error:
            status = "verifier_error"
        delivery_error = decision.get("reason") or [e.get("code") for e in decision.get("errors", []) or [] if isinstance(e, dict)]
        if status in INVALID and (delivery_error in (
            "Required Blender submission missing", "No actual result.blend file was submitted", "missing_repaired_blend"
        ) or isinstance(delivery_error, str) and delivery_error.startswith("missing_output_")
                           or isinstance(delivery_error, list) and any(c in {
            "artifact_missing", "candidate_missing", "required_blend_missing"
        } for c in delivery_error)):
            status = "submission_missing"
        revision = next((decision[key] for key in ("evaluator_version", "evaluation_revision", "evaluator_revision", "evaluation_release", "version")
                         if isinstance(decision.get(key), str)), None)
        row.update(observed_evaluator_version=revision, raw_evaluation_status=status,
                   score_authority=decision.get("score_authority"), score_details=score_details(decision))
        exception = result.get("exception_info") or {}
        if exception:
            row["trial_exception_type"] = exception.get("exception_type")
        # A conflicting evaluator failure cannot become a scalar through a stale reward file.
        if status in ERROR | UNRESOLVED or adapter_error:
            err_codes = {item.get("code") for item in (decision.get("errors") or []) if isinstance(item, dict)}
            unresolved = status in UNRESOLVED or "unresolved_verifier" in err_codes
            row.update(status="unresolved" if unresolved else "verifier_error",
                       reason="Evaluation is unresolved" if unresolved else "Evaluator reported an error")
            return row
        reward = read_reward(trial, result)
        missing_delivery_confirmation = (
            exception.get("exception_type") == "RewardFileNotFoundError"
            or str(exception.get("exception_message", "")).startswith("Required model.blend not delivered;")
        )
        if status in MISSING and exception and not missing_delivery_confirmation:
            row.update(status="solver_error", reason="No required delivery and the trial ended with an exception")
            return row
        reported = decision.get("official_score")
        if reported is not None:
            reported = 100 * number(reported, 1)
        elif decision.get("score") is not None:
            if decision.get("max_score", 100) != 100:
                raise ValueError("Unsupported evaluation score scale")
            reported = number(decision["score"])
        if reward is not None and reported is not None and not math.isclose(reward, reported, abs_tol=1e-4):
            raise ValueError("Evaluation score disagrees with Harbor reward")
        if status in MISSING | INVALID:
            if any(x not in (None, 0.0) for x in (reward, reported)):
                raise ValueError("Nonzero score contradicts the delivery decision")
            if reward is not None or status in MISSING:
                row.update(status="submission_missing" if status in MISSING else "submission_invalid",
                           score=0.0, reason="Required delivery was missing" if status in MISSING else "Evaluator rejected the submission",
                           score_source="harbor_reward" if reward is not None else "missing_delivery_policy")
                return row
        if reward is not None and (result.get("verifier_result") or {}).get("rewards", {}).get("reward") is not None:
            row.update(status="scored", score=reward, reason="Harbor recorded a scalar reward",
                       score_source="harbor_reward")
        else:
            row.update(status="verifier_error" if decision else "solver_error" if exception else "verifier_error",
                       reason="No validated scalar reward")
    except (ValueError, TypeError, AttributeError, KeyError, OSError) as error:
        row.update(status="evidence_conflict", score=None, reason=str(error))
    return row


def aggregate(records, tasks, groups):
    """Return one row for every task/group and equal-task-weight aggregates."""
    if len(groups) != len(set(groups)):
        raise ValueError("Group names must be unique")
    by_key = {}
    for row in records:
        key = row["group"], row["case_key"]
        if key in by_key or key[0] not in groups or key[1] not in tasks:
            raise ValueError(f"Duplicate or out-of-panel record {key}")
        status = row["status"]
        if status in SCORED:
            number(row.get("score"))
            if status != "scored" and row["score"] != 0:
                raise ValueError(f"Delivery zero must have score 0 in {key}")
        elif status not in NO_SCORE or row.get("score") is not None:
            raise ValueError(f"Invalid status/score in {key}")
        by_key[key] = row
    detail = []
    summaries = []
    for group in groups:
        buckets = {("all", "all"): []}
        for key, task in tasks.items():
            row = by_key.get((group, key), dict(case_key=key, group=group, status="unrun", score=None))
            detail.append({**{k: row.get(k) for k in ("group", "case_key", "status", "score")},
                           **row, **{k: task[k] for k in (
                               "domain", "track", "task_name", "task_number", "task_slug", "task_directory"
                           )}})
            for level, label in (("all", "all"), ("domain", task["domain"]), ("track", task["track"])):
                buckets.setdefault((level, label), []).append(row)
        for (level, label), rows in buckets.items():
            scores = [r["score"] for r in rows if r["score"] is not None]
            n, expected = len(scores), len(rows)
            s = sum(scores)
            summaries.append(dict(group=group, level=level, label=label, expected=expected, scored=n,
                                  unscored=expected-n, coverage=n/expected,
                                  zero_scores=scores.count(0.0), observed_mean=s/n if n else None,
                                  full_panel_mean=s/expected if n==expected else None,
                                  full_panel_lower=s/expected, full_panel_upper=(s+100*(expected-n))/expected,
                                  **{f"status_{k}":sum(r["status"]==k for r in rows) for k in sorted(SCORED|NO_SCORE)}))
    return detail, summaries


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    Path(stream.name).replace(path)


def write_csv(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        writer.writerows({k:json.dumps(v, ensure_ascii=False) if isinstance(v,(list,dict)) else v for k,v in r.items()} for r in rows)


def write_summaries(output, detail, summaries):
    output.mkdir(parents=True, exist_ok=True)
    write_csv(output/"TASK_RESULTS.csv", detail)
    for level, filename in (("all", "OVERALL_SUMMARY.csv"), ("domain", "DOMAIN_SUMMARY.csv"),
                            ("track", "TRACK_SUMMARY.csv")):
        write_csv(output/filename, [r for r in summaries if r["level"]==level])
    if any(row.get("reported_score") is not None for row in detail):
        for group in dict.fromkeys(row["group"] for row in detail):
            cells = [row for row in detail if row["group"] == group]
            values = [row["reported_score"] for row in cells if row.get("reported_score") is not None]
            group_summary = next(row for row in summaries if row["group"] == group and row["level"] == "all")
            group_summary["reported_scores_present"] = len(values)
            group_summary["reported_full_panel_mean"] = sum(values) / len(values) if len(values) == len(cells) else None
        write_csv(output / "OVERALL_SUMMARY.csv", [row for row in summaries if row["level"] == "all"])
    by_task = {}
    for row in detail:
        by_task.setdefault(row["case_key"], []).append(row)
    for key, rows in by_task.items():
        task = rows[0]
        write_json(output / task["domain"] / task["track"] / task["task_slug"] / "results.json",
                   {"task_name": task["task_name"], "task_number": task["task_number"],
                    "task_slug": task["task_slug"], "case_key": key, "results": rows})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT)
    commands = parser.add_subparsers(required=True, dest="command")
    single = commands.add_parser("record")
    single.add_argument("--case", required=True, help="Task name, folder name, or original task ID")
    single.add_argument("--group", required=True)
    single.add_argument("--trial", required=True, type=Path)
    single.add_argument("--output", required=True, type=Path)
    report = commands.add_parser("summarize")
    report.add_argument("--records", nargs="*", type=Path, default=[])
    report.add_argument("--trials-manifest", type=Path, help="CSV with task_name (or case_key), group, and trial columns")
    report.add_argument("--selection", choices=("all","ablation"), default="all")
    report.add_argument("--group", action="append", required=True)
    report.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    tasks = {r["case_key"]: r for r in object_file(args.dataset/"metadata/task-index.json")["task_records"]}
    aliases = {value: key for key, task in tasks.items()
               for value in (key, task["task_name"], task["task_slug"])}
    if args.command == "record":
        write_json(args.output, receipt(tasks[aliases[args.case]], args.group, args.trial))
    else:
        if args.selection == "ablation":
            with (args.dataset/"metadata/ablation-tasks.csv").open(newline="") as stream:
                keys={r["case_key"] for r in csv.DictReader(stream)}
            tasks={key:task for key,task in tasks.items() if key in keys}
        records = [object_file(path) for path in args.records]
        if args.trials_manifest:
            with args.trials_manifest.open(newline="") as stream:
                for row in csv.DictReader(stream):
                    trial_path = args.trials_manifest.parent / row["trial"]
                    key = aliases[row.get("task_name") or row["case_key"]]
                    records.append(receipt(tasks[key], row["group"], trial_path))
        write_summaries(args.output, *aggregate(records,tasks,args.group))


if __name__ == "__main__":
    main()
