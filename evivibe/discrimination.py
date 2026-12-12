"""Cross-report validity audit (self-check for the evaluator).

A benchmark is only useful if it separates different artifacts.  This module
audits a directory of report JSONs for the two failure modes a rubric-only
evaluator is prone to:

* **Degenerate scoring** -- unrelated works receive identical dimension
  vectors, i.e. the score reflects the shared rule set rather than the work.
* **Built-in sample overfitting** -- the evaluator's own demo artifacts are
  the only high scorers because they were written to match its probes.

It also lists gated reports with their pre-zeroing score and the concrete
gate reasons, so a 0.0 is never unexplained.  Read-only, deterministic, no
LLM involvement.
"""

from __future__ import annotations

import glob
import json
import math
import os
import statistics
from typing import Any, Dict, List

DIM_KEYS = ["functionality", "ux", "visual", "reliability", "security",
            "maintainability", "innovation", "collaboration"]


def _load(path: str) -> Dict[str, Any] | None:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) and "dimension_scores" in d else None
    except (OSError, ValueError):
        return None


def _vector(d: Dict) -> List[float]:
    dims = d.get("dimension_scores", {})
    out = []
    for k in DIM_KEYS:
        v = dims.get(k, {})
        out.append(float(v.get("score", 0)) if isinstance(v, dict) else 0.0)
    return out


def _digest_of(d: Dict) -> str:
    sig = (d.get("discrimination") or {}).get("signature_digest")
    if sig:
        return sig
    v = _vector(d)
    return "legacy:" + ",".join(f"{x:.1f}" for x in v)


def _fingerprint_of(d: Dict) -> str:
    for e in d.get("evidence", []):
        if e.get("kind") == "work_fingerprint":
            fp = (e.get("payload") or {}).get("source_digest")
            if fp:
                return fp
    return ""


def _is_legacy(d: Dict) -> bool:
    return not (d.get("discrimination") or {}).get("signature_digest")


def audit_reports(report_dir: str) -> Dict[str, Any]:
    reports: List[Dict] = []
    for p in sorted(glob.glob(os.path.join(report_dir, "*.json"))):
        d = _load(p)
        if d:
            d["_path"] = p
            reports.append(d)

    clusters: Dict[str, List[str]] = {}
    for d in reports:
        clusters.setdefault(_digest_of(d), []).append(d.get("work_id", "?"))
    # Identical source fingerprint => the same artifact imported several
    # times, not a failure to separate different works.
    same_source: Dict[str, List[str]] = {}
    dup: Dict[str, List[str]] = {}
    by_wid = {d.get("work_id", "?"): d for d in reports}
    for k, wids in clusters.items():
        if len(wids) < 2:
            continue
        fps = {_fingerprint_of(by_wid[w]) for w in wids}
        if len(fps) == 1 and "" not in fps:
            same_source[k] = wids
        else:
            dup[k] = wids

    spread = {}
    for i, k in enumerate(DIM_KEYS):
        vals = [_vector(d)[i] for d in reports]
        spread[k] = {
            "min": round(min(vals), 2) if vals else 0,
            "max": round(max(vals), 2) if vals else 0,
            "std": round(statistics.pstdev(vals), 2) if len(vals) > 1 else 0,
        }

    distances = []
    for i, a in enumerate(reports):
        for b in reports[i + 1:]:
            va, vb = _vector(a), _vector(b)
            distances.append(sum(abs(x - y) for x, y in zip(va, vb)) / len(va))

    builtin = [d for d in reports if d.get("sample_kind") == "builtin"]
    submitted = [d for d in reports
                 if d.get("sample_kind") != "builtin" and not _is_legacy(d)]
    legacy = [d for d in reports if _is_legacy(d)]
    # Legacy zeroed reports would distort the "did the evaluator favour its
    # own demo" comparison; compare accepted built-ins only.
    b_ok = [d for d in builtin if d.get("status") in ("accepted", "flagged")]
    s_ok = [d for d in submitted if d.get("status") in ("accepted", "flagged")]
    b_scores = [float(d.get("weighted_score", 0)) for d in b_ok]
    s_scores = [float(d.get("weighted_score", 0)) for d in s_ok]

    gated = []
    for d in reports:
        if d.get("status") not in ("gated", "flagged"):
            continue
        failed = [g for g in d.get("gates", []) if not g.get("passed")]
        gated.append({
            "work": d.get("work_id", "?"),
            "status": d.get("status"),
            "raw_score": d.get("raw_weighted_score", d.get("weighted_score", 0)),
            "observed_score": d.get("observed_score", 0),
            "failed_gates": [
                {"name": g.get("name"), "reason": g.get("reason", ""),
                 "evidence_ids": g.get("evidence_ids", [])}
                for g in failed],
            "explanation": d.get("gate_explanation", []),
        })

    avg_cov = statistics.fmean(
        [float(d.get("coverage", 0)) for d in reports]) if reports else 0
    verdict: List[str] = []
    if dup:
        verdict.append(
            "发现 %d 组源码不同、维度向量却完全相同的作品（%s），说明评分由共用规则决定、缺乏区分度。"
            % (len(dup), "、".join("/".join(v) for v in dup.values())))
    else:
        verdict.append("没有发现源码不同却得到完全相同维度向量的作品，评分具备基本区分度。")
    if same_source:
        verdict.append(
            "另有 %d 组相同的维度向量来自同一份源码的重复导入（%s），"
            "这是重复提交，不属于区分度缺陷。"
            % (len(same_source), "、".join("/".join(v) for v in same_source.values())))
    if b_scores and s_scores:
        gap = statistics.fmean(b_scores) - statistics.fmean(s_scores)
        verdict.append(
            "系统自带校准样例 %d 份（通过评测的平均 %.1f 分），外部提交作品 %d 份（平均 %.1f 分），"
            "差 %+.1f 分；自带样例按探针与任务清单构造，其高分不代表泛化质量，"
            "只用于校准，不参与横向排名。"
            % (len(b_ok), statistics.fmean(b_scores), len(s_ok),
               statistics.fmean(s_scores), gap))
    if legacy:
        verdict.append(
            "有 %d 份历史报告缺新版证据覆盖口径（%s，源作品目录已不在），"
            "仅保留原始结果，不参与上述均值。"
            % (len(legacy), "、".join(d.get("work_id", "?") for d in legacy)))
    verdict.append(
        "平均证据覆盖率 %.0f%%；分数采用「覆盖率×实测分 + 剩余×未观测保守分」的收缩口径，"
        "避免把没测过的维度默认为优秀。" % (avg_cov * 100))
    if gated:
        verdict.append(
            "有 %d 份报告带风险标注（新版不再归零）；原始加权分与逐条中文原因"
            "已保留在报告中，风险项可逐条复核。" % len(gated))

    return {
        "n_reports": len(reports),
        "duplicate_clusters": dup,
        "same_source_clusters": same_source,
        "legacy_reports": [d.get("work_id") for d in legacy],
        "duplicate_ratio": round(
            sum(len(v) for v in dup.values()) / len(reports), 4) if reports else 0,
        "dimension_spread": spread,
        "mean_pairwise_distance": round(statistics.fmean(distances), 2)
        if distances else 0,
        "builtin": {"works": [d.get("work_id") for d in builtin],
                    "mean_score": round(statistics.fmean(b_scores), 2)
                    if b_scores else 0},
        "submitted": {"n": len(submitted),
                      "mean_score": round(statistics.fmean(s_scores), 2)
                      if s_scores else 0},
        "mean_coverage": round(avg_cov, 4),
        "gated": gated,
        "verdict": verdict,
        "works": [{"work_id": d.get("work_id"),
                   "legacy": _is_legacy(d),
                   "fingerprint": _fingerprint_of(d),
                   "score": d.get("weighted_score"),
                   "raw_score": d.get("raw_weighted_score"),
                   "observed_score": d.get("observed_score"),
                   "coverage": d.get("coverage"),
                   "sample_kind": d.get("sample_kind"),
                   "status": d.get("status"),
                   "signature": _digest_of(d)} for d in reports],
    }
