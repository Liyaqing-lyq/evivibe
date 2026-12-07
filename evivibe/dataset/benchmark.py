"""Git-history benchmark: measure whether EviVibe detects real pre-fix defects."""

from __future__ import annotations

import json
import os
from typing import Dict, List, Optional, Tuple

from .. import config as config_mod
from ..pipeline import evaluate_work

HUNK_TOLERANCE = 4  # a line within N lines of a fixed line counts as a hit


def _defect_locations(truth: dict) -> Tuple[set, Dict[str, List[int]]]:
    """Return (set of defective files, file -> pre-fix defect line numbers)."""
    files, lines = set(), {}
    for f in truth.get("files", []):
        files.add(f["path"].replace("\\", "/"))
        nums = [x["line"] for x in f.get("removed_lines", [])
                if isinstance(x.get("line"), int)]
        lines.setdefault(f["path"].replace("\\", "/"), []).extend(nums)
    return files, lines


def _parse_loc(locs) -> Tuple[set, Dict[str, List[int]]]:
    files, lines = set(), {}
    for loc in locs or []:
        if not isinstance(loc, str) or ":" not in loc:
            continue
        path, _, lineno = loc.rpartition(":")
        path = path.replace("\\", "/").lstrip("./")
        if not lineno.isdigit():
            continue
        files.add(path)
        lines.setdefault(path, []).append(int(lineno))
    return files, lines


def _evidence_locations(report, finding_only: bool = True):
    """Locations cited by real findings (default) or by all evidence.

    ``finding_only=True`` removes the false 100% file-recall caused by generic
    metrics evidence (file counts, LOC) that mention a file without claiming
    any defect in it.
    """
    ev_by_id = {ev.id: ev for ev in report.evidence}
    sources = []
    if finding_only:
        for f in report.findings:
            for eid in f.evidence_ids:
                if eid in ev_by_id:
                    sources.append(ev_by_id[eid])
    else:
        sources = list(report.evidence)

    files, lines = set(), {}
    for ev in sources:
        payload = ev.payload or {}
        f, l = _parse_loc(payload.get("locations"))
        files |= f
        for k, v in l.items():
            lines.setdefault(k, []).extend(v)
        # Complexity evidence uses "file.py:func=3" form.
        fns = payload.get("functions")
        if isinstance(fns, list):
            for fn, _cx in fns:
                if isinstance(fn, str) and ":" in fn:
                    files.add(fn.split(":")[0].replace("\\", "/"))
    return files, lines


def _near(a: int, bs: List[int], tol: int = HUNK_TOLERANCE) -> bool:
    return any(abs(a - b) <= tol for b in bs)


def score_item(report, truth: dict) -> dict:
    defect_files, defect_lines = _defect_locations(truth)
    # Strict: only locations actually cited by a finding count as a detection.
    ev_files, ev_lines = _evidence_locations(report, finding_only=True)

    file_hits = defect_files & ev_files
    line_hits = 0
    line_total = 0
    for path, nums in defect_lines.items():
        evidence_here = ev_lines.get(path, [])
        for n in nums:
            line_total += 1
            # A defect line is recalled if some evidence line lies within the
            # tolerance of THIS line (not merely near any other defect line).
            if any(_near(x, [n]) for x in evidence_here):
                line_hits += 1

    severity_by_dim = {}
    for f in report.findings:
        severity_by_dim.setdefault(f.dimension, []).append(f.severity)

    return {
        "work_id": report.work_id,
        "status": report.status,
        "weighted_score": round(report.weighted_score, 2),
        "defect_files": sorted(defect_files),
        "evidence_files": sorted(ev_files),
        "file_recall": round(len(file_hits) / max(1, len(defect_files)), 3),
        "line_recall": round(line_hits / max(1, line_total), 3),
        "line_hits": line_hits,
        "line_total": line_total,
        "findings": len(report.findings),
        "semantic_findings": sum(1 for f in report.findings
                                 if f.reviewer == "semantic_defects"),
        "severity_by_dimension": severity_by_dim,
        "detected": bool(file_hits),
    }


def run_benchmark(dataset_dir: str,
                  cfg: Optional[Dict] = None,
                  limit: Optional[int] = None) -> dict:
    """Evaluate every harvested defect sample in *static preview* mode."""
    index_path = os.path.join(dataset_dir, "index.json")
    if not os.path.isfile(index_path):
        raise FileNotFoundError(index_path)
    with open(index_path, encoding="utf-8") as fh:
        index = json.load(fh)

    tasks = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "..", "data", "tasks")
    tasks = os.path.normpath(tasks)

    conf = config_mod.load_config()
    conf["reviewer_backend"] = "mock"
    conf.setdefault("gates", {})["require_boot"] = False
    conf["gates"]["require_core_tasks"] = False
    if cfg:
        conf.update(cfg)

    items = index["items"][:limit] if limit else index["items"]
    results = []
    for item in items:
        truth_path = os.path.join(item["dir"], "ground_truth.json")
        if not os.path.isfile(truth_path):
            continue
        with open(truth_path, encoding="utf-8") as fh:
            truth = json.load(fh)
        try:
            report = evaluate_work(item["dir"], tasks, conf)
        except Exception as exc:
            results.append({"work_id": item["id"], "error": str(exc),
                            "detected": False})
            continue
        row = score_item(report, truth)
        row["repo"] = item.get("repo")
        row["message"] = item.get("message")
        row["risk_score"] = item.get("risk_score", 0)
        results.append(row)

    n = len(results) or 1
    summary = {
        "items": len(results),
        "file_level_detections": sum(1 for r in results if r.get("detected")),
        "file_level_recall": round(
            sum(1 for r in results if r.get("detected")) / n, 3),
        "mean_line_recall": round(
            sum(r.get("line_recall", 0) for r in results) / n, 3),
        "mean_score": round(
            sum(r.get("weighted_score", 0) for r in results) / n, 2),
        "findings_total": sum(r.get("findings", 0) for r in results),
    }
    # Split by risk score of the fix -- high-risk fixes should be easier.
    for lo, hi, name in ((3, 10**6, "high_risk"), (1, 3, "medium_risk"),
                         (0, 1, "other")):
        group = [r for r in results if lo <= r.get("risk_score", 0) < hi]
        if group:
            summary[name] = {
                "count": len(group),
                "detections": sum(1 for r in group if r.get("detected")),
                "detection_rate": round(
                    sum(1 for r in group if r.get("detected")) / len(group), 3),
            }
    out = {"dataset": dataset_dir, "summary": summary, "results": results}
    return out


def write_report(result: dict, out_path: str) -> str:
    s = result["summary"]
    lines = [
        "# EviVibe 真实缺陷检出报告",
        "",
        f"数据集：`{result['dataset']}`",
        "",
        "## 汇总",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 样本数 | {s['items']} |",
        f"| 文件级检出 | {s['file_level_detections']}/{s['items']} "
        f"({s['file_level_recall']:.1%}) |",
        f"| 平均行级召回 | {s['mean_line_recall']:.1%} |",
        f"| 平均评测分 | {s['mean_score']} |",
        f"| 总缺陷条目 | {s['findings_total']} |",
        "",
        "## 逐样本",
        "",
        "| 项目 | 提交 | 风险 | 检出 | 文件召回 | 行召回 | 分数 | 说明 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in result["results"]:
        if r.get("error"):
            lines.append(f"| {r.get('repo','')} | {r['work_id']} | - | "
                         f"ERROR | - | - | - | {r['error'][:60]} |")
            continue
        msg = (r.get("message") or "")[:48].replace("|", "/")
        lines.append(
            f"| {r.get('repo','')} | {r['work_id'].split('-')[-1]} | "
            f"{r.get('risk_score', 0)} | "
            f"{'✓' if r['detected'] else '✗'} | "
            f"{r['file_recall']:.2f} | {r['line_recall']:.2f} | "
            f"{r['weighted_score']} | {msg} |")
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return out_path


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(prog="evivibe-benchmark")
    ap.add_argument("--dataset", default="data/gitbench")
    ap.add_argument("--out", default="data/gitbench/benchmark.md")
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()
    r = run_benchmark(a.dataset, limit=a.limit)
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    write_report(r, a.out)
    print(json.dumps(r["summary"], ensure_ascii=False, indent=2))
