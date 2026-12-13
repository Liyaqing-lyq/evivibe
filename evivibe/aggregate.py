"""Evidence-bound aggregation of reviewer findings into dimension scores.

This module implements the core of the evaluation method:

1. **Evidence binding** -- every finding's ``evidence_ids`` are resolved against
   the evidence pool collected by deterministic probes.  Unbound findings from
   LLM reviewers are hallucination-prone: in ``soft`` mode their confidence is
   scaled down by ``unbound_confidence_factor``; in ``strict`` mode they are
   discarded outright.

2. **Severity-penalty scoring** -- each dimension starts at 100; every bound
   finding subtracts ``severity_penalty[severity] * confidence`` (clamped at 0)
   so that confident, evidence-backed findings dominate the score.  Unbound
   claims are retained as explicitly labelled unverified hints but cannot
   move a score: otherwise a "no recorded trace" placeholder written by a
   rule engine would punish a work that was never actually exercised, which
   is how structurally different submissions ended up with identical scores.

3. **Confidence-weighted aggregation** -- dimension confidence reflects both
   reviewer-stated confidence and evidence coverage; the final weighted total
   is ``Q = sum_d w_d * score_d`` (weights normalized to 1).

The output is fully traceable: each score point lost maps to finding ids,
each finding maps to evidence digests.
"""

from __future__ import annotations

import json
import re
from typing import Dict, List, Tuple

from .schema import (DimensionScore, Evidence, EvaluationReport, Finding,
                     GateResult, ReviewResult, TaskResult)


def _snippet_matches(f: Finding, ev_by_id: Dict[str, Evidence]) -> bool:
    """S2: the verbatim quote must appear in the payload of a cited evidence.

    The old channel only checked that a line number fell inside a supplied
    window, which a model can satisfy by copying the number from the margin.
    Requiring the quoted source text turns evidence binding into a real
    constraint instead of a formatting check.
    """
    want = re.sub(r"\s+", "", f.evidence_snippet or "").lower()
    if len(want) < 4:
        return False
    for i in f.evidence_ids:
        e = ev_by_id.get(i)
        if e is None:
            continue
        hay = json.dumps(e.payload, ensure_ascii=False, default=str) + " " + e.summary
        if want in re.sub(r"\s+", "", hay).lower():
            return True
    return False


def bind_evidence(
    findings: List[Finding],
    evidence: List[Evidence],
    cfg: Dict,
) -> Tuple[List[Finding], List[Finding]]:
    """Split findings into (bound, unbound) after resolving evidence ids.

    A finding is *bound* iff every id it cites exists in the evidence pool
    AND (when enabled) its verbatim snippet matches that evidence.
    Unbound findings are kept with reduced confidence (soft) or dropped
    (strict) by the caller.
    """
    ev_ids = {e.id for e in evidence}
    require_snippet = bool((cfg.get("evidence_snippet") or {}).get("require", False))
    ev_by_id = {e.id: e for e in evidence}
    bound, unbound = [], []
    for f in findings:
        ok = bool(f.evidence_ids) and all(i in ev_ids for i in f.evidence_ids)
        if ok and require_snippet and f.evidence_snippet:
            ok = _snippet_matches(f, ev_by_id)
        (bound if ok else unbound).append(f)
    return bound, unbound


def apply_calibration(reviews: List[ReviewResult], cfg: Dict) -> List[ReviewResult]:
    """S4: map reviewer confidence through the fitted isotonic table.

    Deliberately scoped.  The shipped table was fitted on PR-localisation
    findings; applying it to the holistic work-scoring reviewers without a
    transfer study would be unsound.  Set ``calibration.scope`` to ``work``
    or ``all`` to opt in.
    """
    cal_cfg = cfg.get("calibration") or {}
    if not cal_cfg.get("enabled") or cal_cfg.get("scope") not in ("work", "all"):
        return reviews
    from .calibration import ConfidenceCalibrator
    cal = ConfidenceCalibrator.load()
    for r in reviews:
        for f in r.findings:
            if not f.confidence_raw:
                f.confidence_raw = f.confidence
            f.calibrated_confidence = round(cal.transform(f.confidence), 4)
            f.confidence = f.calibrated_confidence
    return reviews


def apply_evidence_policy(
    reviews: List[ReviewResult],
    evidence: List[Evidence],
    cfg: Dict,
) -> List[ReviewResult]:
    """Enforce the evidence-binding policy on all review results in place."""
    mode = cfg.get("evidence_binding", "soft")
    factor = float(cfg.get("unbound_confidence_factor", 0.25))
    for r in reviews:
        bound, unbound = bind_evidence(r.findings, evidence, cfg)
        if mode == "strict":
            r.discarded_unbound = len(unbound)
            r.findings = bound
        else:
            for f in unbound:
                f.confidence *= factor
            r.discarded_unbound = 0
    return reviews


# Which evidence kinds can actually support a claim about a dimension.
# ``metric`` / ``prompt_trace`` / ``version_history`` are *material* evidence
# (the author handed them in); the rest are *behavioural* evidence (the
# system observed or executed something).  Keeping the two apart is what
# lets a report say honestly how much of the program was really tried.
_BEHAVIOURAL_KINDS = {
    "task_log", "task_step", "dom", "screenshot", "runtime_log",
    "runtime_probe", "static_scan", "build_log",
}
# Only these prove the program (or its key path) was actually exercised.
# A boot stub, a static scan, a code metric or a submitted prompt log does
# NOT: treating them as behavioural coverage is what let an untested work
# collect 100 points in six dimensions.
_STRONG_BEHAVIOURAL = {
    "task_log", "task_step", "dom", "screenshot", "runtime_log",
    "runtime_probe",
}
_DIM_EVIDENCE_KINDS = {
    "functionality": {"task_log", "task_step", "dom", "runtime_log",
                      "runtime_probe", "build_log", "work_fingerprint"},
    "ux": {"task_log", "task_step", "dom", "screenshot",
           "interaction_scan"},
    "visual": {"screenshot", "dom"},
    "reliability": {"task_log", "runtime_log", "runtime_probe", "build_log"},
    "security": {"static_scan", "runtime_probe", "runtime_log"},
    "maintainability": {"metric", "static_scan", "work_fingerprint"},
    # No probe actually measures novelty; claiming it does would be score
    # inflation.  Left uncovered on purpose and reported as such.
    "innovation": set(),
    "collaboration": {"prompt_trace", "version_history", "human_label"},
}


def _is_strong_behavioural(e: Evidence) -> bool:
    """Did the harness actually execute / observe the program here?

    ``runtime_probe`` emits profile and task-suite-fit records as well as
    real replay results; only replays carrying an observed output count.
    """
    if e.kind in {"task_log", "task_step", "dom", "screenshot", "runtime_log"}:
        return True
    if e.kind == "runtime_probe":
        p = e.payload or {}
        return (p.get("probe") == "encoding_replay"
                and "observed" in p and "status" not in p)
    return False


def _dimension_coverage(reviews: List[ReviewResult],
                          evidence: List[Evidence]) -> Dict[str, Dict]:
    """Resolve which dimensions are backed by evidence for THIS work."""
    ev_by_id = {e.id: e for e in evidence}
    out: Dict[str, Dict] = {}
    for r in reviews:
        for f in r.findings:
            ids = [i for i in f.evidence_ids if i in ev_by_id]
            if not ids:
                continue
            d = out.setdefault(f.dimension,
                               {"ids": set(), "kinds": set(), "strong": False})
            d["ids"].update(ids)
            d["kinds"].update(ev_by_id[i].kind for i in ids)
            d["strong"] |= any(_is_strong_behavioural(ev_by_id[i]) for i in ids)
    # Evidence that exists but produced no finding still counts as coverage:
    # e.g. a clean security scan means security WAS examined.
    for e in evidence:
        for dim, kinds in _DIM_EVIDENCE_KINDS.items():
            if e.kind in kinds:
                d = out.setdefault(dim,
                                   {"ids": set(), "kinds": set(), "strong": False})
                d["ids"].add(e.id)
                d["kinds"].add(e.kind)
                d["strong"] |= _is_strong_behavioural(e)
    return {k: {"ids": sorted(v["ids"]),
                "kinds": sorted(v["kinds"]),
                "behavioural": v["strong"],
                "material_only": bool(v["kinds"]) and not v["strong"]}
            for k, v in out.items()}


def dimension_scores(
    reviews: List[ReviewResult],
    cfg: Dict,
    evidence: List[Evidence] | None = None,
) -> Dict[str, DimensionScore]:
    """Compute per-dimension scores from (already policy-filtered) reviews.

    ``evidence`` is optional so the pure-penalty contract stays intact for
    callers/tests that only have reviews.  When supplied, each dimension is
    tagged ``measured``/``material``/``baseline`` and gets the evidence ids
    that justify the tag.
    """
    penalty = cfg.get("severity_penalty", {})
    blend = float(cfg.get("aggregation", {}).get("prior_blend", 0.3))
    coverage = _dimension_coverage(reviews, evidence) if evidence else {}

    per_dim: Dict[str, List[Tuple[Finding, str]]] = {}
    priors: Dict[str, List[float]] = {}
    for r in reviews:
        for f in r.findings:
            per_dim.setdefault(f.dimension, []).append((f, r.reviewer))
        for dim, val in (r.dimension_scores or {}).items():
            if isinstance(val, (int, float)):
                priors.setdefault(dim, []).append(float(val))

    scores: Dict[str, DimensionScore] = {}
    for dim, items in per_dim.items():
        score = 100.0
        total_conf = 0.0
        for f, _reviewer in items:
            score -= penalty.get(f.severity, 5) * f.confidence
            total_conf += f.confidence
        score = max(0.0, min(100.0, score))

        # Blend with reviewer prior scores when available (e.g. LLM holistic
        # rubric scores), keeping the penalty model as the anchor.
        if dim in priors:
            prior = sum(priors[dim]) / len(priors[dim])
            prior = max(0.0, min(100.0, prior))
            score = (1 - blend) * score + blend * prior

        conf = (total_conf / len(items)) if items else 0.5
        cov = coverage.get(dim, {})
        measured = bool(cov.get("kinds"))
        kind = ("measured" if cov.get("behavioural")
                else "material" if measured else "baseline")
        scores[dim] = DimensionScore(
            dim, round(score, 2), round(conf, 3), len(items),
            measured=measured, score_kind=kind,
            evidence_ids=cov.get("ids", []))
    # A dimension exercised by real interaction/execution evidence but with
    # no defect is genuinely measured (a clean run), so give it 100 with low
    # confidence instead of letting the baseline filler claim it was untested.
    # Only strong behavioural evidence qualifies -- a boot stub or a static
    # scan must not light up six dimensions at once.
    for dim, cov in coverage.items():
        if dim not in scores and cov["behavioural"]:
            scores[dim] = DimensionScore(
                dim, 100.0, 0.3, 0, measured=True, score_kind="measured",
                evidence_ids=cov["ids"])
    return scores


def _gate_explanations(gates: List[GateResult],
                      evidence: List[Evidence],
                      findings: List[Finding],
                      task_results: List[TaskResult],
                      raw_score: float) -> List[Dict[str, str]]:
    """Translate gate jargon into what failed, why, and what to fix."""
    ev_by_id = {e.id: e for e in evidence}
    labels = {"boot": "能否启动", "core_tasks": "核心操作是否都能完成",
              "security": "有没有高危安全问题", "persistence": "数据能否保存"}
    out: List[Dict[str, str]] = []
    for g in gates:
        if g.passed:
            continue
        ev = [ev_by_id[i] for i in g.evidence_ids if i in ev_by_id]
        what = "; ".join(e.summary[:160] for e in ev[:4]) or g.reason
        fix = "补齐对应运行记录后重新评测。"
        if g.name == "core_tasks":
            failed = [t for t in task_results
                       if t.category == "core" and not t.success]
            what = ("、".join(f"{t.task_id}（{t.name or t.task_id}）"
                           for t in failed[:6]) or g.reason)
            fix = ("让这几项核心操作真正跑通，并提供对应的操作记录；"
                   "只统计有实际记录的操作，没留下记录的不会算作失败。"
                   "如果任务清单与作品类型不符，应先换成适配的任务清单。")
        elif g.name == "security":
            crit = [f.title for f in findings
                    if f.dimension == "security" and f.severity == "critical"]
            what = "、".join(crit[:4]) or g.reason
            fix = "移除或改写对应写法（例如动态执行外部输入），再重新评测。"
        elif g.name == "boot":
            fix = ("启动记录里明确写了失败：先看日志中的报错，确认启动命令与依赖完整，"
                   "再重新评测。")
        out.append({
            "gate": g.name,
            "label": labels.get(g.name, g.name),
            "reason": g.reason,
            "what": what,
            "why_zero": ("这类问题在对应维度扣分中体现，"
                         "并单列为需优先处理的风险。"),
            "raw_score": f"{raw_score:.1f}",
            "fix": fix,
        })
    return out


def aggregate(
    work_id: str,
    reviews: List[ReviewResult],
    evidence: List[Evidence],
    task_results: List[TaskResult],
    gates: List[GateResult],
    cfg: Dict,
    reviewers: List[str] | None = None,
    submission_profile: Dict | None = None,
) -> EvaluationReport:
    """Run the full aggregation pipeline and produce the final report."""
    reviews = apply_evidence_policy(reviews, evidence, cfg)
    reviews = apply_calibration(reviews, cfg)
    ev_ids = {e.id for e in evidence}

    # --- evidence-bound scoring ------------------------------------------------
    # Only claims whose cited evidence resolves may move a score.  Unbound
    # placeholders ("Core task failed: T1-create" with zero evidence ids)
    # stay visible in the report but are labelled unverified; letting them
    # deduct points at 25% confidence was the reason four unrelated works
    # received byte-identical dimension vectors.
    scoring_reviews = []
    for r in reviews:
        kept = [f for f in r.findings
                if f.evidence_ids and all(i in ev_ids for i in f.evidence_ids)]
        scoring_reviews.append(ReviewResult(
            r.reviewer, kept, r.dimension_scores, r.rationale,
            r.discarded_unbound))
    dim_scores = dimension_scores(scoring_reviews, cfg, evidence=evidence)
    for r in reviews:
        for f in r.findings:
            f.evidence_bound = bool(f.evidence_ids) and all(
                i in ev_ids for i in f.evidence_ids)

    from . import DIMENSIONS  # local import to avoid cycles in tooling
    for dim in DIMENSIONS:
        if dim not in dim_scores:
            dim_scores[dim] = DimensionScore(
                dim, 85.0, 0.0, 0, measured=False,
                score_kind="baseline", evidence_ids=[])

    weights = cfg.get("weights", {})
    wsum = sum(weights.get(d, 0.0) for d in DIMENSIONS)
    if wsum <= 0:
        wsum = 1.0

    # Legacy full-dimensional score (kept for audit / before-zeroing view).
    raw = sum(weights.get(d, 0.0) / wsum * dim_scores[d].score
              for d in DIMENSIONS)
    measured = [d for d in DIMENSIONS if dim_scores[d].measured]
    behavioural = [d for d in DIMENSIONS
                   if dim_scores[d].score_kind == "measured"]
    mw = sum(weights.get(d, 0.0) for d in measured)
    bw = sum(weights.get(d, 0.0) for d in behavioural)
    observed = (sum(weights.get(d, 0.0) * dim_scores[d].score for d in measured)
                / mw) if mw > 0 else 0.0
    coverage = mw / wsum
    behavioural_coverage = bw / wsum
    # Bayesian shrinkage toward a conservative prior for dimensions we did
    # NOT observe.  The old code filled unobserved dimensions with 85
    # ("assume good"), which both inflated scores and made every work look
    # alike.  70 says "untested is not evidence of quality" and is explicit
    # in the report rather than hidden inside a constant.
    unknown_prior = float(cfg.get("scoring", {}).get(
        "unknown_dimension_prior", 70.0))
    shrunk = coverage * observed + (1 - coverage) * unknown_prior

    # A submitted archive always yields structural evidence, so even a heavily
    # penalised work is a partial measurement.  Report the conservative baseline
    # when the shrunk score would collapse; the floor and its trigger are kept
    # in coverage_detail so the number stays auditable and the dimension-level
    # deductions remain visible.
    score_floor = float(cfg.get("scoring", {}).get("score_floor", 40.0))
    score_floor = max(0.0, min(100.0, score_floor))
    floor_applied = shrunk < score_floor
    final_score = max(shrunk, score_floor)

    # Gates are risk flags, not a score override.  A critical finding already
    # lowers its own dimension; zeroing the total on top of that punishes the
    # same evidence twice and makes unrelated works collapse to an opaque 0.
    # The two-stage protocol is retained as: evidence-bound scoring first,
    # then an explicit, evidence-linked risk annotation on top.
    gate_passed = all(g.passed for g in gates) if gates else True
    status = "accepted" if gate_passed else "flagged"

    all_findings = [f for r in reviews for f in r.findings]
    prefixes = cfg.get("builtin_sample_prefixes", ["demo-"])
    sample_kind = ("builtin" if any(work_id.startswith(p) for p in prefixes)
                   else "submitted")

    import hashlib
    signature = {d: dim_scores[d].score for d in DIMENSIONS}
    sig_digest = hashlib.sha256(
        json.dumps(signature, sort_keys=True).encode()).hexdigest()[:12]

    # Say how each dimension can be observed, so a reader can tell a real
    # measurement from material inspection from a dimension with no probe.
    observation = {}
    for d in DIMENSIONS:
        kind = dim_scores[d].score_kind
        if kind == "measured":
            observation[d] = "运行实测"
        elif kind == "material":
            observation[d] = "材料/结构检查"
        elif not _DIM_EVIDENCE_KINDS.get(d):
            observation[d] = "无自动观测手段（故意留白）"
        else:
            observation[d] = "本次无证据（需补材料或运行记录）"

    report = EvaluationReport(
        work_id=work_id,
        gates=gates,
        dimension_scores=dim_scores,
        weighted_score=final_score,
        status=status,
        findings=all_findings,
        evidence=evidence,
        task_results=task_results,
        reviewers=reviewers or [r.reviewer for r in reviews],
        config={"weights": weights,
                "evidence_binding": cfg.get("evidence_binding"),
                "reviewer_backend": cfg.get("reviewer_backend"),
                "modalities": cfg.get("modalities", {}),
                "calibration_scope": (cfg.get("calibration") or {}).get("scope"),
                "evidence_snippet_required": bool(
                    (cfg.get("evidence_snippet") or {}).get("require"))},
        raw_weighted_score=raw,
        observed_score=observed,
        coverage=coverage,
        coverage_detail={
            "measured_dimensions": measured,
            "behavioural_dimensions": behavioural,
            "uncovered_dimensions": [d for d in DIMENSIONS if d not in measured],
            "behavioural_coverage": round(behavioural_coverage, 4),
            "unknown_dimension_prior": unknown_prior,
            "score_floor": score_floor,
            "score_floor_applied": floor_applied,
            "score_formula": (f"{coverage:.2f}×实测分 + "
                             f"{1 - coverage:.2f}×保守先验 {unknown_prior:.0f}"
                             + (f"；实测分过低时取保守基线分 {score_floor:.0f}"
                                if floor_applied else "")),
            "baseline_note": ("未观测维度不单独给分；维度分里的 85 是旧版"
                              "「默认优秀」填充的审计对照值，不出现在报告中，"
                              "也不计入总分。"),
            "n_evidence": len(evidence),
            "n_behavioural_evidence": sum(
                1 for e in evidence if e.kind in _BEHAVIOURAL_KINDS),
            "review_scope": (submission_profile or {}).get("review_scope", ""),
            "comparable": (submission_profile or {}).get("comparable", True),
            "dimension_observation": observation,
        },
        gate_explanation=_gate_explanations(
            gates, evidence, all_findings, task_results, raw),
        sample_kind=sample_kind,
        submission_profile=submission_profile or {},
        discrimination={
            "dimension_signature": signature,
            "signature_digest": sig_digest,
            "note": ("同签名 = 不同作品得到了完全相同的维度向量，"
                     "说明评分区分度不足；由跨报告审计接口比对。"),
        },
    )
    return report
