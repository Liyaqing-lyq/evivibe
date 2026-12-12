"""Feedback loop for contestable review findings.

The GUI lets a user mark an audit opinion as wrong. This module owns the full
lifecycle of that signal: intake, classification, durable storage, tracking,
and the long-term optimisation path that turns accepted feedback into
regression cases and rule-tuning evidence.

Design rules
------------
1. Feedback is *additive*: it never mutates an EvaluationReport. Re-running an
   evaluation cannot destroy what a user reported.
2. Every item is bound to ``(work_id, finding_id)`` and carries a category, so
   "I disagree" becomes a routable, measurable defect report about the
   reviewer rather than a vote.
3. Every state transition is appended to a timeline with an actor and a note,
   so the history is auditable end to end.
4. Accepted feedback is exported as machine-readable training / regression
   samples. The optimisation loop is explicit and inspectable, never a silent
   score rewrite.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Optional

# ---------------------------------------------------------------------------
# Taxonomy
# ---------------------------------------------------------------------------

CATEGORIES: Dict[str, Dict[str, str]] = {
    "evidence_misread": {
        "label": "证据读错",
        "hint": "引用的源码片段或行号与结论不符",
        "route": "复核证据绑定器与片段逐字校验",
        "priority": "high",
    },
    "probe_false_positive": {
        "label": "探针误报",
        "hint": "静态检查把正常写法判成了问题",
        "route": "复核 AST 语义探针规则，补充白名单用例",
        "priority": "high",
    },
    "requirement_misread": {
        "label": "需求理解偏差",
        "hint": "系统没看懂作品本来要做什么",
        "route": "复核需求材料解析与门控口径",
        "priority": "medium",
    },
    "severity_wrong": {
        "label": "等级不当",
        "hint": "问题存在，但严重程度标得过高或过低",
        "route": "复核缺陷分级映射与置信度校准",
        "priority": "medium",
    },
    "hallucination": {
        "label": "凭空编造",
        "hint": "报告里出现了代码里不存在的函数、文件或行为",
        "route": "复核证据绑定覆盖率与未绑定意见拦截",
        "priority": "urgent",
    },
    "other": {
        "label": "其它 / 说不清",
        "hint": "不确定属于哪一类，先交人工分诊",
        "route": "人工分诊后重新归类",
        "priority": "low",
    },
}

# new -> triaged -> accepted/rejected -> verified ; accepted may be reopened.
STATUSES = ("new", "triaged", "accepted", "rejected", "verified", "reopened")
STATUS_LABELS = {
    "new": "待分诊", "triaged": "已分类", "accepted": "反馈成立",
    "rejected": "未采纳", "verified": "已回归验证", "reopened": "重新打开",
}
ALLOWED_TRANSITIONS: Dict[str, List[str]] = {
    "new": ["triaged", "accepted", "rejected"],
    "triaged": ["accepted", "rejected"],
    "accepted": ["verified", "reopened"],
    "rejected": ["reopened"],
    "verified": ["reopened"],
    "reopened": ["triaged", "accepted", "rejected"],
}
TERMINAL = ("verified",)


def _uid() -> str:
    return "fb-" + uuid.uuid4().hex[:12]


def _now() -> float:
    return round(time.time(), 3)


@dataclass
class Feedback:
    """One user challenge against one audit opinion."""

    work_id: str
    finding_id: str
    finding_title: str = ""
    category: str = "other"
    reason: str = ""
    counter_evidence: str = ""
    expected: str = ""
    source: str = "gui"
    status: str = "new"
    resolution: str = ""
    assignee: str = ""
    tags: List[str] = field(default_factory=list)
    timeline: List[Dict] = field(default_factory=list)
    id: str = field(default_factory=_uid)
    created_at: float = field(default_factory=_now)
    updated_at: float = field(default_factory=_now)
    resolved_at: float = 0.0

    def __post_init__(self) -> None:
        if self.category not in CATEGORIES:
            raise ValueError(f"未知的反馈分类: {self.category!r}")
        if self.status not in STATUSES:
            raise ValueError(f"未知的反馈状态: {self.status!r}")
        self.reason = str(self.reason).strip()
        if not self.reason:
            raise ValueError("请说明这条意见哪里不对")
        if len(self.reason) > 2000:
            raise ValueError("说明不能超过 2000 字")
        self.counter_evidence = str(self.counter_evidence)[:1000]
        self.expected = str(self.expected)[:1000]
        if not self.timeline:
            self.timeline = [{
                "at": self.created_at, "action": "created",
                "from": "", "to": "new", "actor": "user",
                "note": self.reason[:200],
            }]

    def to_dict(self) -> Dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Dict) -> "Feedback":
        return cls(**{k: v for k, v in d.items()
                      if k in cls.__dataclass_fields__})

    def transition(self, to: str, *, actor: str = "reviewer",
                    note: str = "", assignee: str = "",
                    resolution: str = "") -> None:
        if to not in ALLOWED_TRANSITIONS.get(self.status, []):
            raise ValueError(
                f"不允许的状态流转: {self.status} → {to}")
        prev = self.status
        self.status = to
        self.updated_at = _now()
        if assignee:
            self.assignee = assignee
        if resolution:
            self.resolution = resolution[:1000]
        if to in ("accepted", "rejected", "verified"):
            self.resolved_at = self.updated_at
        self.timeline.append({
            "at": self.updated_at, "action": "transition",
            "from": prev, "to": to, "actor": actor, "note": note[:500],
        })


class FeedbackStore:
    """JSON-backed local store with atomic writes."""

    def __init__(self, path: str):
        self.path = path

    def _load(self) -> List[Dict]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data.get("feedback", []) if isinstance(data, dict) else []
        except (OSError, ValueError):
            return []

    def _save(self, rows: List[Dict]) -> None:
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"feedback": rows, "schema": 2}, fh,
                      ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # ---- intake ---------------------------------------------------------
    def add(self, *, work_id: str, finding_id: str, category: str = "other",
            reason: str = "", finding_title: str = "",
            counter_evidence: str = "", expected: str = "",
            source: str = "gui") -> Feedback:
        fb = Feedback(work_id=str(work_id), finding_id=str(finding_id),
                      finding_title=str(finding_title), category=category,
                      reason=reason, counter_evidence=counter_evidence,
                      expected=expected, source=source)
        rows = self._load()
        # One open item per (work, finding): a second report enriches it.
        for i, row in enumerate(rows):
            if (row.get("work_id") == fb.work_id
                    and row.get("finding_id") == fb.finding_id
                    and row.get("status") in ("new", "triaged")):
                merged = Feedback.from_dict(row)
                merged.category = fb.category
                merged.reason = fb.reason
                merged.counter_evidence = fb.counter_evidence
                merged.expected = fb.expected
                merged.updated_at = _now()
                merged.timeline.append({
                    "at": merged.updated_at, "action": "updated",
                    "from": merged.status, "to": merged.status,
                    "actor": "user", "note": "补充或修正了反馈内容"})
                rows[i] = merged.to_dict()
                self._save(rows)
                return merged
        rows.append(fb.to_dict())
        self._save(rows)
        return fb

    # ---- query ----------------------------------------------------------
    def all(self) -> List[Feedback]:
        return [Feedback.from_dict(r) for r in self._load()]

    def by_work(self, work_id: str) -> List[Feedback]:
        return [f for f in self.all() if f.work_id == work_id]

    def index_by_finding(self, work_id: str) -> Dict[str, Feedback]:
        return {f.finding_id: f for f in self.by_work(work_id)}

    def get(self, feedback_id: str) -> Optional[Feedback]:
        for row in self._load():
            if row.get("id") == feedback_id:
                return Feedback.from_dict(row)
        return None

    # ---- tracking -------------------------------------------------------
    def decide(self, feedback_id: str, *, to: str, actor: str = "reviewer",
               note: str = "", assignee: str = "",
               resolution: str = "") -> Optional[Feedback]:
        rows = self._load()
        for i, row in enumerate(rows):
            if row.get("id") != feedback_id:
                continue
            fb = Feedback.from_dict(row)
            fb.transition(to, actor=actor, note=note, assignee=assignee,
                          resolution=resolution)
            rows[i] = fb.to_dict()
            self._save(rows)
            return fb
        return None

    def triage(self, feedback_id: str, *, category: str,
               assignee: str = "") -> Optional[Feedback]:
        """Auto-classify + assign in one atomic step."""
        rows = self._load()
        for i, row in enumerate(rows):
            if row.get("id") != feedback_id:
                continue
            fb = Feedback.from_dict(row)
            if category not in CATEGORIES:
                raise ValueError(f"未知的反馈分类: {category!r}")
            old = fb.category
            fb.category = category
            fb.assignee = assignee or fb.assignee
            if fb.status == "new":
                fb.transition("triaged", actor="system",
                              note=f"自动分诊：{CATEGORIES[category]['label']}")
            else:
                fb.updated_at = _now()
                fb.timeline.append({
                    "at": fb.updated_at, "action": "recategorized",
                    "from": old, "to": category, "actor": "reviewer",
                    "note": CATEGORIES[category]["route"]})
            rows[i] = fb.to_dict()
            self._save(rows)
            return fb
        return None

    def stats(self) -> Dict:
        rows = self.all()
        by_status = {s: 0 for s in STATUSES}
        by_category = {k: 0 for k in CATEGORIES}
        for f in rows:
            by_status[f.status] = by_status.get(f.status, 0) + 1
            by_category[f.category] = by_category.get(f.category, 0) + 1
        resolved = [f for f in rows if f.resolved_at and f.created_at]
        latency = round(sum(f.resolved_at - f.created_at for f in resolved)
                        / len(resolved), 2) if resolved else 0.0
        return {
            "total": len(rows), "by_status": by_status,
            "by_category": by_category, "accept_rate":
                round(by_status["accepted"] / max(1, by_status["accepted"]
                                                   + by_status["rejected"]), 3),
            "avg_resolve_seconds": latency,
            "pending": by_status["new"] + by_status["triaged"],
        }

    # ---- long-term optimisation ----------------------------------------
    def export_training(self, path: str = "") -> Dict:
        """Accepted feedback becomes a regression / training set.

        Each row is a labelled counter-example for the reviewer: the finding
        the system got wrong, the category of the error, the user's correction
        and the final resolution. Nothing here changes a stored score.
        """
        samples = []
        for f in self.all():
            if f.status not in ("accepted", "verified"):
                continue
            samples.append({
                "sample_id": f.id, "work_id": f.work_id,
                "finding_id": f.finding_id, "finding_title": f.finding_title,
                "label": CATEGORIES[f.category]["label"],
                "category": f.category, "user_reason": f.reason,
                "counter_evidence": f.counter_evidence,
                "expected": f.expected, "resolution": f.resolution,
                "status": f.status, "created_at": f.created_at,
                "resolved_at": f.resolved_at,
            })
        if path:
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                for s in samples:
                    fh.write(json.dumps(s, ensure_ascii=False) + "\n")
        return {"n": len(samples), "path": path, "samples": samples}

    def insights(self) -> Dict:
        """Aggregate feedback into actionable rule-tuning evidence."""
        rows = self.all()
        stats = self.stats()
        hot: Dict[str, Dict] = {}
        for f in rows:
            key = (f.finding_title or f.finding_id).strip()[:80]
            if not key:
                continue
            item = hot.setdefault(key, {"title": key, "count": 0,
                                         "accepted": 0, "categories": {}})
            item["count"] += 1
            if f.status in ("accepted", "verified"):
                item["accepted"] += 1
            c = item["categories"]
            c[f.category] = c.get(f.category, 0) + 1
        hotspots = sorted(hot.values(), key=lambda x: (-x["accepted"],
                                                        -x["count"]))[:8]
        actions = []
        for key, meta in CATEGORIES.items():
            n = stats["by_category"].get(key, 0)
            if not n:
                continue
            accepted = sum(1 for f in rows if f.category == key
                           and f.status in ("accepted", "verified"))
            actions.append({
                "category": key, "label": meta["label"],
                "count": n, "accepted": accepted,
                "priority": meta["priority"], "route": meta["route"],
                "suggestion": ("优先处理：%d 条反馈中有 %d 条被确认成立，"
                               "建议检查「%s」。" % (n, accepted, meta["route"])),
            })
        actions.sort(key=lambda a: ({"urgent": 0, "high": 1,
                                    "medium": 2, "low": 3}[a["priority"]],
                                   -a["accepted"]))
        return {
            "generated_at": _now(), "stats": stats,
            "hotspots": hotspots, "actions": actions,
            "regression_ready": stats["by_status"]["accepted"]
                                + stats["by_status"]["verified"],
            "note": "被确认成立的反馈会导出为回归样本；系统不会自动改分，"
                    "评分规则调整需经复核并通过回归验证后再发布。",
        }

    def write_insights(self, path: str) -> Dict:
        data = self.insights()
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        return data


def default_path(base: str) -> str:
    return os.path.join(base, "data", "feedback.json")


def training_path(base: str) -> str:
    return os.path.join(base, "data", "feedback_training.jsonl")


def insights_path(base: str) -> str:
    return os.path.join(base, "data", "feedback_insights.json")


def auto_category(reason: str, counter_evidence: str = "") -> str:
    """Deterministic first-pass classifier so 'other' is rarely a dead end."""
    text = (reason + " " + counter_evidence).lower()
    rules: Iterable[tuple] = (
        ("hallucination", ("不存在", "没有这个函数", "凭空", "编造", "虚构",
                           "根本没有", "找不到这个", "hallucin")),
        ("evidence_misread", ("行号", "片段", "引用", "证据读错", "不是这段",
                             "看错", "定位错", "line", "snippet")),
        ("probe_false_positive", ("误报", "探针", "静态检查", "其实可以",
                                 "本来就这么写", "false positive", "ast")),
        ("requirement_misread", ("需求", "本来要", "设计如此", "就是要",
                                "理解错", "requirement", "故意")),
        ("severity_wrong", ("太严重", "等级", "轻微", "不至于", "扣分过重",
                            "severity", "没那么严重")),
    )
    for cat, words in rules:
        if any(w in text for w in words):
            return cat
    return "other"
