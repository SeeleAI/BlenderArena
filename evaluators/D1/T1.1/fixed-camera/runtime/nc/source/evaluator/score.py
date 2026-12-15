#!/usr/bin/env python3
"""Aggregate trusted verifier observations; does not implement Blender measurements."""
from __future__ import annotations
import argparse
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import re


class ContractError(ValueError):
    pass


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ContractError("Expected a finite JSON number, excluding booleans")
    return Fraction(str(value))


def validate_profile(profile):
    if profile.get("schema_version") != "candidate-rubric-v1":
        raise ContractError("Unsupported rubric version")
    metrics = profile.get("metrics")
    if not isinstance(metrics, list) or not metrics:
        raise ContractError("Rubric must contain metrics")
    ids = [m.get("id") for m in metrics]
    if any(not isinstance(x, str) or not x for x in ids) or len(ids) != len(set(ids)):
        raise ContractError("Invalid/duplicate metric IDs")
    if sum((number(m.get("weight")) for m in metrics), Fraction()) != 100:
        raise ContractError("Metric weights must sum exactly to 100")
    for m in metrics:
        if number(m["weight"]) <= 0:
            raise ContractError("Weights must be positive")
        views = m.get("evidence")
        if not isinstance(views, list) or not views or any(not isinstance(v, str) or not v for v in views) or len(views) != len(set(views)):
            raise ContractError("Nonempty, unique evidence IDs required")
        if m.get("kind") == "visual":
            anchors = m.get("anchors")
            if not isinstance(anchors, dict) or set(anchors) != set(map(str, range(6))):
                raise ContractError("Visual anchors must define 0..5")
            if any(not isinstance(s, str) or not s.strip() for s in anchors.values()):
                raise ContractError("Empty visual anchor")
        elif m.get("kind") == "deterministic":
            knots = m.get("knots")
            if not isinstance(knots, list) or len(knots) < 2:
                raise ContractError("At least two measurement knots required")
            if any(not isinstance(p, list) or len(p) != 2 for p in knots):
                raise ContractError("Each knot needs a raw value and normalized score")
            xs = [number(p[0]) for p in knots]
            ys = [number(p[1]) for p in knots]
            if any(a >= b for a, b in zip(xs, xs[1:])) or any(not 0 <= y <= 1 for y in ys):
                raise ContractError("Knots need increasing x and normalized y")
            if not m.get("unit") or not m.get("measurement"):
                raise ContractError("Measurement unit and recipe required")
        else:
            raise ContractError("Unknown metric kind")
        if "critical" in m:
            c = m["critical"]
            if not 0 <= number(c.get("minimum")) <= 1 or not 0 <= number(c.get("cap")) < 100 or not c.get("reason"):
                raise ContractError("Invalid public critical condition")


def interpolate(value, knots):
    x = number(value)
    points = [(number(a), number(b)) for a, b in knots]
    if x <= points[0][0]:
        return points[0][1]
    if x >= points[-1][0]:
        return points[-1][1]
    for (a, ya), (b, yb) in zip(points, points[1:]):
        if a <= x <= b:
            return ya + (yb - ya) * (x - a) / (b - a)
    raise ContractError("Interpolation interval missing")


def cited_views(value, required):
    views = value.get("evidence")
    return (isinstance(views, list) and all(isinstance(v, str) for v in views)
            and len(views) == len(set(views)) and set(views) == set(required))


def visual_score(metric, observation):
    reviews = observation.get("reviews")
    if not isinstance(reviews, list) or len(reviews) != 3:
        return None, "three_reviews_required"
    review_ids = [r.get("review_id") for r in reviews if isinstance(r, dict)]
    if len(review_ids) != 3 or any(not isinstance(x, str) or not x for x in review_ids) or len(set(review_ids)) != 3:
        raise ContractError("Reviews must have three distinct provenance IDs")
    ratings = []
    insufficient = False
    for r in reviews:
        if r.get("status") == "insufficient_evidence":
            if not isinstance(r.get("observation"), str) or not r["observation"].strip():
                raise ContractError("Insufficient evidence needs an explanation")
            insufficient = True
            continue
        if r.get("status") != "judged":
            raise ContractError("Unknown review status")
        rating = r.get("rating")
        if type(rating) is not int or rating not in range(6):
            raise ContractError("Visual ratings must be integer 0..5")
        if not cited_views(r, metric["evidence"]):
            return None, "required_review_views_missing"
        if not isinstance(r.get("observation"), str) or not r["observation"].strip():
            raise ContractError("Concrete review observation required")
        defects = r.get("defects")
        if not isinstance(defects, list) or any(not isinstance(s, str) or not s.strip() for s in defects):
            raise ContractError("Defects must be a list of specific text observations")
        ratings.append(rating)
    critical = metric.get('critical', {})
    crosses_failure = (critical.get('review_on_threshold_crossing') is True and ratings and
                       any(Fraction(r, 5) < number(critical['minimum']) for r in ratings) and
                       any(Fraction(r, 5) >= number(critical['minimum']) for r in ratings))
    disputed = insufficient or len(ratings) != 3 or max(ratings) - min(ratings) >= 2 or crosses_failure
    adjudication = observation.get("adjudication")
    if disputed:
        if not isinstance(adjudication, dict):
            return None, "independent_adjudication_required"
        a = adjudication
        if type(a.get("rating")) is not int or a["rating"] not in range(6):
            raise ContractError("Adjudication needs an ordinal rating 0..5")
        if any(not isinstance(a.get(k), str) or not a[k].strip() for k in ("reviewer", "reason")):
            raise ContractError("Adjudication provenance/reason missing")
        if not re.fullmatch(r"[0-9a-f]{64}", a.get("record_sha256", "")) or not cited_views(a, metric["evidence"]):
            raise ContractError("Adjudication record hash or evidence missing")
        return Fraction(a["rating"], 5), "adjudicated"
    if adjudication is not None:
        raise ContractError("Unexpected adjudication for undisputed reviews")
    return Fraction(sum(ratings), 15), "three_review_mean"


def aggregate(profile, observation):
    validate_profile(profile)
    if observation.get("task_id") != profile.get("id"):
        raise ContractError("Task ID mismatch")
    if observation.get("schema_version") != "candidate-observations-v1":
        raise ContractError("Unsupported observation version")
    base = dict(schema_version="candidate-result-v1", task_id=profile["id"],
                rubric_version=profile["version"], score=None, raw_score=None,
                empirical_asset_validation=False)
    artifact = observation.get("artifact", {})
    if artifact.get("status") == "invalid":
        if not artifact.get("reason"):
            raise ContractError("Invalid artifact needs a verifier reason")
        return dict(base, status="submission_invalid", score=0.0, raw_score=0.0,
                    reason=artifact["reason"], metrics=[], caps=[])
    if artifact.get("status") != "valid":
        return dict(base, status="evaluation_unresolved", reason="artifact_verification_unavailable", metrics=[], caps=[])
    rows = observation.get("metrics", {})
    evidence = observation.get("evidence", {})
    if not isinstance(rows, dict) or not isinstance(evidence, dict):
        raise ContractError("Metric and evidence maps required")
    if set(rows) - {m["id"] for m in profile["metrics"]}:
        raise ContractError("Unregistered observed metric")
    results, caps, pending = [], [], []
    partial = Fraction()
    for metric in profile["metrics"]:
        cid = metric["id"]
        row = rows.get(cid)
        missing = [v for v in metric["evidence"] if not isinstance(evidence.get(v), dict) or evidence[v].get("complete") is not True]
        normalized, method = None, None
        reason = ""
        if missing:
            reason = "required_evidence_missing:" + ",".join(missing)
        elif not isinstance(row, dict) or row.get("status") == "unresolved":
            reason = "measurement_or_review_unavailable"
        elif not cited_views(row, metric["evidence"]):
            reason = "metric_evidence_set_mismatch"
        elif metric["kind"] == "deterministic":
            if row.get("status") != "measured" or row.get("unit") != metric["unit"]:
                raise ContractError("Measurement status or unit mismatch")
            normalized, method = interpolate(row.get("value"), metric["knots"]), "piecewise_linear"
        else:
            if row.get("status") != "reviewed":
                raise ContractError("Visual observation must be reviewed")
            normalized, method = visual_score(metric, row)
            if normalized is None:
                reason = method
        result = dict(id=cid, weight=metric["weight"], kind=metric["kind"], observation=row)
        if normalized is None:
            result.update(status="unresolved", contribution=None, reason=reason)
            pending.append(cid)
        else:
            contribution = number(metric["weight"]) * normalized
            partial += contribution
            result.update(status="scored", normalized=float(normalized), contribution=float(contribution), method=method)
            critical = metric.get("critical")
            if critical and normalized < number(critical["minimum"]):
                caps.append(dict(metric_id=cid, cap=critical["cap"], reason=critical["reason"]))
        results.append(result)
    if pending:
        return dict(base, status="evaluation_unresolved", resolved_contribution=float(partial),
                    pending_metrics=pending, metrics=results, caps=caps)
    final = min([partial] + [number(c["cap"]) for c in caps])
    return dict(base, status="scored", score=float(final), raw_score=float(partial),
                metrics=results, caps=caps)


def verify_evidence_files(profile, observation, root):
    """Verify bytes referenced by the trusted observation before CLI aggregation."""
    root = Path(root).resolve()
    visual_views = {v for m in profile["metrics"] if m["kind"] == "visual" for v in m["evidence"]}
    evidence = observation.get("evidence", {})
    if not isinstance(evidence, dict):
        raise ContractError("Evidence must be a map")
    for view, row in evidence.items():
        if not isinstance(row, dict):
            raise ContractError("Evidence group must be an object")
        if row.get("complete") is not True:
            continue
        files = row.get("files")
        if not isinstance(files, list) or not files:
            raise ContractError(f"Evidence files missing: {view}")
        has_png = False
        for f in files:
            if not isinstance(f, dict) or not isinstance(f.get("path"), str) or not f["path"]:
                raise ContractError("Evidence file requires a relative path")
            rel = Path(f.get("path", ""))
            path = (root / rel).resolve()
            if rel.is_absolute() or path == root or root not in path.parents:
                raise ContractError("Evidence file escaped verifier evidence root")
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != f.get("sha256"):
                raise ContractError("Evidence bytes do not match SHA256")
            has_png |= data.startswith(b"\x89PNG\r\n\x1a\n")
        if view in visual_views and not has_png:
            raise ContractError(f"Visual evidence lacks verifier PNG: {view}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rubric", required=True)
    parser.add_argument("--observations", required=True)
    parser.add_argument("--evidence-root", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        profile = json.loads(Path(args.rubric).read_text())
        observation = json.loads(Path(args.observations).read_text())
        validate_profile(profile)
        verify_evidence_files(profile, observation, args.evidence_root)
        result = aggregate(profile, observation)
    except (ContractError, OSError, ValueError, TypeError, KeyError) as exc:
        result = dict(status="evaluation_error", score=None, raw_score=None, reason=str(exc))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(result["status"], result["score"])
    return 2 if result["status"] == "evaluation_error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
