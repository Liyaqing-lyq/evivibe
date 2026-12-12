"""Risk checks evaluated alongside the evidence-bound soft scoring.

A failed check marks the report ``flagged`` (risk annotation) but does NOT
zero the weighted total.  The two-stage protocol is now: evidence-bound
scoring first, then an explicit, evidence-linked risk annotation on top.
Zeroing a total duplicates the deduction already applied to the relevant
dimension and collapses unrelated works into an opaque 0.

A gate must be decided by evidence of failure, not by the absence of a
particular file or field name.  An entry point called ``start.sh``, ``main.py``
or anything else is still a working entry point; requiring ``boot.ok`` in a
harness-specific trace would zero perfectly runnable submissions.  Missing
runtime records are therefore treated as *unobserved* and never as a failed
gate.
"""

from __future__ import annotations

import re
from typing import Dict, List

from .schema import Evidence, Finding, GateResult, TaskResult

_TRACELESS = re.compile(
    r"no recorded trace|no boot evidence|no runtime (trace|evidence|record)",
    re.IGNORECASE)


def _boot_evidence(evidence: List[Evidence]) -> List[Evidence]:
    return [e for e in evidence
            if e.kind in ("build_log", "runtime_log")]


def _boot_signals(evidence: List[Evidence],
                  task_results: List[TaskResult]) -> List[str]:
    """Positive signs that the app really started, independent of naming.

    The harness' ``boot_ok`` flag is only one way to record this.  A build /
    runtime log written without that flag, or any successfully recorded user
    interaction, also proves the program was reachable.
    """
    signals: List[str] = []
    for e in _boot_evidence(evidence):
        flag = e.payload.get("boot_ok")
        if flag is True:
            signals.append("启动记录中明确标记成功")
        elif flag is None:
            signals.append("存在启动/运行日志，只是未写 boot_ok 标记")
    if any(t.success for t in task_results):
        signals.append("有成功的操作记录，说明程序确实跑起来了")
    return signals


def _is_traceless(task: TaskResult) -> bool:
    """A task that failed only because no runtime record was supplied."""
    return (not task.success
            and bool(_TRACELESS.search(task.failure_reason or "")))


def evaluate_gates(
    task_results: List[TaskResult],
    evidence: List[Evidence],
    findings: List[Finding],
    cfg: Dict,
) -> List[GateResult]:
    """Evaluate all hard gates from harness outputs.

    Returns the list of GateResult (one per gate). ``all(g.passed)`` decides
    whether the report carries a risk flag; scoring always proceeds.
    """
    gates: List[GateResult] = []
    gcfg = cfg.get("gates", {})

    # ---- G1: boot / build ------------------------------------------------
    # Only an explicit, uncontradicted failure record blocks the gate.  A
    # missing boot.ok field, a differently named trace, or a bare source
    # archive is "unobserved", which must not be confused with "broken".
    if gcfg.get("require_boot", True):
        boot_related = _boot_evidence(evidence)
        explicit_fail = [e for e in boot_related
                         if e.payload.get("boot_ok") is False]
        signals = _boot_signals(evidence, task_results)
        if explicit_fail and not signals:
            first = explicit_fail[0]
            gates.append(GateResult("boot", False,
                                    "启动记录明确显示失败：" + (first.summary or "boot failed"),
                                    [first.id]))
        else:
            marked = [e for e in boot_related
                      if e.payload.get("boot_ok") is True]
            ids = [e.id for e in (marked or boot_related)[:1]]
            reason = ("；".join(signals) if signals
                      else "未找到可核验的启动记录（按未观测处理，不拦截）")
            gates.append(GateResult("boot", True, reason, ids))

    # ---- G2: core task success --------------------------------------------
    # Static-only preview (GUI import of a bare source archive) has no runtime
    # harness at all; this flag lets it skip the runtime gates while still
    # keeping the security gate. Full evaluation always keeps it on.
    if gcfg.get("require_core_tasks", True):
        threshold = float(gcfg.get("core_task_success_threshold", 1.0))
        core = [t for t in task_results if t.category == "core"]
        # Tasks that only say "no recorded trace" say nothing about the work.
        # Exclude them from the denominator instead of counting them as
        # failures -- an inapplicable task list must not zero a submission.
        observed = [t for t in core if not _is_traceless(t)]
        if not observed:
            gates.append(GateResult(
                "core_tasks", True,
                "核心操作没有留下可核验的运行记录（任务清单可能不适配，按未观测处理，不拦截）"))
        else:
            rate = sum(1 for t in observed if t.success) / len(observed)
            ok = rate >= threshold
            failed = [t.task_id for t in observed if not t.success]
            reason = "" if ok else (
                f"core task success rate {rate:.2f} < {threshold:.2f}; "
                f"failed: {', '.join(failed) or 'none'}")
            gates.append(GateResult(
                "core_tasks", ok, reason,
                [eid for t in observed for eid in t.evidence_ids]))

    # ---- G3: critical security findings ------------------------------------
    if gcfg.get("block_critical_security", True):
        ev_ids = {e.id for e in evidence}
        crit = [f for f in findings
                if f.dimension == "security" and f.severity == "critical"]
        # Only critical findings whose cited evidence actually resolves
        # block the gate (evidence-bound gate).
        blocked = [f for f in crit
                   if f.evidence_ids and set(f.evidence_ids) <= ev_ids]
        ok = not blocked
        reason = "" if ok else (
            f"{len(blocked)} evidence-bound critical security finding(s): "
            + "; ".join(f.title for f in blocked[:3]))
        gates.append(GateResult("security", ok, reason,
                                [eid for f in blocked for eid in f.evidence_ids]))

    # ---- G4: data persistence (optional) -----------------------------------
    if gcfg.get("require_persistence", False):
        pers = [t for t in task_results if t.category == "persistence"]
        ok = bool(pers) and all(t.success for t in pers)
        reason = "" if ok else "data persistence check failed or missing"
        gates.append(GateResult("persistence", ok, reason,
                                [eid for t in pers for eid in t.evidence_ids]))

    return gates
