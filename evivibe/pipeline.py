"""End-to-end evaluation pipeline.

Wires together every stage for one work:

    work dir ──► analyzers (code metrics, security, process features)
                runners  (replay / playwright standard tasks)
                reviewers (mock or LLM ensemble)   ── all produce Evidence
                gates    (boot / core tasks / critical security / persistence)
                aggregator (evidence binding → dimension scores → weighted Q)

Everything the reviewers cite is collected by the deterministic stages
first, which is what makes LLM verdicts auditable.
"""

from __future__ import annotations

import os
from typing import Dict, List, Optional, Tuple

from . import config as config_mod
from .analyzers import (code_metrics, interaction_probe, process_features,
                        runtime_probe, security_scan, semantic_defects,
                        submission_profile, work_fingerprint)
from .aggregate import aggregate
from .gates import evaluate_gates
from .io import load_runtime_trace, load_tasks, load_work
from .report import render_markdown
from .reviewers.base import ReviewContext
from .reviewers.llm import build_llm_ensemble
from .reviewers.mock import build_mock_ensemble
from .runners.replay import ReplayRunner
from .schema import EvaluationReport, Evidence, Finding


def _scope_note(work_dir: str,
                profile: Optional[Dict] = None) -> Tuple[List[Evidence], List[Finding]]:
    """Say plainly when there is nothing of the work's own to review.

    A compiled trial build contains PyInstaller DLLs, seed examples and PR
    records, but no source of its own.  Scoring those borrowed files as the
    work itself produced both the false ``eval()`` block and another work's
    Chinese-paper mojibake in the conclusion.
    """
    if work_fingerprint._source_files(work_dir):
        return [], []
    ev = Evidence(
        kind="static_scan", source="scope",
        summary="未找到作品自身的源码文件（导入包为编译产物或只含随包资源）",
        payload={"in_scope_source_files": 0,
                 "note": "bundle/seed/_internal 等随包示例与运行时不计入作品源码"})
    fd = Finding(
        dimension="functionality", severity="info",
        title="这是编译后的程序包，未找到可评审源码",
        detail=("包里只有可执行文件和随包附带的示例、运行库与数据，"
                "没有属于作品本身的源码。系统不会拿示例作品的问题来代评，"
                "因此本次证据覆盖率偏低，分数按「未观测保守值」给出，"
                "是证据受限下的保守下界，不能当作对这个程序的质量结论；"
                + ("本次按" + str((profile or {}).get("review_scope", "运行实测口径"))
                   + "评测，与源码目录口径的分数不直接可比；" if profile else "")
                + "要正式评测请提交源码包。"),
        evidence_ids=[ev.id], confidence=0.4, reviewer="scope")
    return [ev], [fd]


def evaluate_work(
    work_dir: str,
    tasks_path: str,
    cfg: Optional[Dict] = None,
    base_url: Optional[str] = None,
) -> EvaluationReport:
    """Run the full pipeline over one work directory."""
    cfg = cfg or config_mod.load_config()
    work = load_work(work_dir)
    tasks = load_tasks(tasks_path)

    # ---- input triage ---------------------------------------------------------
    # Describe the submission shape before any analyzer applies its own
    # convention about what counts as source. The profile travels with the
    # report so the review scope is auditable instead of implicit.
    profile = submission_profile.describe(work_dir)

    # ---- deterministic probes ------------------------------------------------
    code_ev, code_fd = code_metrics.analyze_code(work_dir, cfg)
    sec_ev, sec_fd = security_scan.scan_security(work_dir, cfg)
    if cfg.get("modalities", {}).get("semantic", True):
        sem_ev, sem_fd = semantic_defects.analyze_semantic(work_dir, cfg)
    else:
        sem_ev, sem_fd = [], []
    proc_ev, proc_fd = process_features.extract_process_features(work)
    analyzer_findings = code_fd + sec_fd + proc_fd + sem_fd

    # ---- standard user tasks ----------------------------------------------------
    runner = _make_runner(work_dir, work, cfg, base_url)
    task_results, task_ev = runner.run(work, tasks)

    # ---- executable "try the program" probes -------------------------------------
    # These replay the submitted code's own decode expressions and check the
    # capabilities it claims.  Unlike task traces / screenshots, they do not
    # depend on paperwork the author happened to attach.
    if cfg.get("modalities", {}).get("runtime_probe", True):
        probe_ev, probe_fd = runtime_probe.probe_work(work_dir, cfg, task_results)
        analyzer_findings += probe_fd
    else:
        probe_ev = []

    # Per-work identity + real parser checks.  A shared rule set applied to
    # every submission otherwise yields identical scores for different works.
    if cfg.get("modalities", {}).get("work_fingerprint", True):
        fp_ev, fp_fd = work_fingerprint.fingerprint(work_dir, cfg)
        analyzer_findings += fp_fd
    else:
        fp_ev = []

    # Structural interaction checks give ux a real observation channel that
    # does not depend on the author attaching screenshots or a runtime trace.
    if cfg.get("modalities", {}).get("interaction_probe", True):
        inter_ev, inter_fd = interaction_probe.probe_interaction(work_dir, cfg)
        analyzer_findings += inter_fd
    else:
        inter_ev = []

    scope_ev, scope_fd = _scope_note(work_dir, profile)
    if scope_ev:
        # With no source of its own, "no dependency manifest" / "low comment
        # ratio" are statements about an empty tree, not defects of this
        # compiled artifact.  Keep their evidence (which records the scope)
        # but do not turn them into user-facing claims.
        analyzer_findings = [f for f in analyzer_findings
                             if f.reviewer not in ("code_metrics",
                                                   "semantic_defects",
                                                   "security_scan")]
    analyzer_findings += scope_fd

    evidence = (code_ev + sec_ev + sem_ev + probe_ev + fp_ev + inter_ev
                + scope_ev + [proc_ev] + task_ev)

    # ---- reviewer ensemble -------------------------------------------------------
    ctx = ReviewContext(work=work, evidence=evidence,
                        task_results=task_results,
                        analyzer_findings=analyzer_findings,
                        modalities=cfg.get("modalities", {}))
    if cfg.get("reviewer_backend") == "llm":
        reviewers = build_llm_ensemble(cfg)
    else:
        reviewers = build_mock_ensemble(cfg)
    reviews = [r.review(ctx) for r in reviewers]

    # ---- gates use security findings (evidence-bound only) ------------------------
    pre_findings: List[Finding] = [f for r in reviews for f in r.findings]
    gates = evaluate_gates(task_results, evidence, pre_findings, cfg)

    # ---- aggregate -------------------------------------------------------------------
    report = aggregate(
        work_id=work.work_id, reviews=reviews, evidence=evidence,
        task_results=task_results, gates=gates, cfg=cfg,
        reviewers=[r.name for r in reviewers],
        submission_profile=profile)
    return report


def _make_runner(work_dir: str, work, cfg: Dict,
                 base_url: Optional[str]):
    if base_url:
        from .runners.playwright_runner import PlaywrightRunner
        return PlaywrightRunner(base_url)
    trace = load_runtime_trace(work_dir)
    return ReplayRunner(trace)


def evaluate_and_write(
    work_dir: str,
    tasks_path: str,
    out_dir: str,
    cfg: Optional[Dict] = None,
    base_url: Optional[str] = None,
) -> Tuple[EvaluationReport, str, str, str]:
    """Evaluate one work and write report.json + report.md + report.html
    into out_dir. Returns (report, json_path, md_path, html_path)."""
    from .report_html import write_html
    from .client_notes import (background_from_work, build_notes,
                                render_addendum_md)
    report = evaluate_work(work_dir, tasks_path, cfg, base_url)
    os.makedirs(out_dir, exist_ok=True)
    json_path = os.path.join(out_dir, f"{report.work_id}.json")
    md_path = os.path.join(out_dir, f"{report.work_id}.md")
    html_path = os.path.join(out_dir, f"{report.work_id}.html")
    report.save(json_path)
    bg = background_from_work(work_dir)
    scope_note = submission_profile.scope_statement(report.submission_profile)
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(render_markdown(report))
        fh.write(render_addendum_md(build_notes(
            report, background=bg, scope_note=scope_note)))
    write_html(report, html_path, work_dir=work_dir, scope_note=scope_note)
    return report, json_path, md_path, html_path


def evaluate_batch(
    works_root: str,
    tasks_path: str,
    out_dir: str,
    cfg: Optional[Dict] = None,
) -> Dict:
    """Evaluate every work directory under works_root.

    Also computes agreement with expert labels when the works carry them
    (``expert_labels.overall``), producing the Spearman / Kendall / MAE
    block used in the paper's validation experiments.
    """
    from . import metrics as M
    from .report import comparison_table

    cfg = cfg or config_mod.load_config()
    results = []
    auto_scores, expert_scores, ids = [], [], []
    for name in sorted(os.listdir(works_root)):
        work_dir = os.path.join(works_root, name)
        # Skip hidden dirs and "_"-prefixed dirs (e.g. works/_template).
        if not os.path.isdir(work_dir) or name.startswith((".", "_")):
            continue
        report, _j, _m, _h = evaluate_and_write(work_dir, tasks_path, out_dir, cfg)
        results.append(report.to_dict())
        # expert labels live in work.json -- reload them here
        from .io import load_work
        w = load_work(work_dir)
        exp = w.expert_labels.get("overall")
        if exp is not None:
            auto_scores.append(report.weighted_score
                               if report.status == "accepted" else 0.0)
            expert_scores.append(float(exp))
            ids.append(report.work_id)

    summary = {"works": results}
    if len(auto_scores) >= 2:
        summary["expert_agreement"] = M.agreement_summary(
            auto_scores, expert_scores)
    summary["comparison_table"] = comparison_table(results)

    import json as _json
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "batch_summary.json"), "w",
              encoding="utf-8") as fh:
        _json.dump(summary, fh, ensure_ascii=False, indent=2)
    return summary
