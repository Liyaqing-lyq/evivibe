"""Contestable evidence-bound review.

Every finding in EviVibe is a *claim* bound to evidence ids. A claim can be
wrong: the evidence may be misread, the probe may be noisy, or the reviewer may
hallucinate. This module gives the evaluated user a first-class way to push
back instead of silently accepting a score.

Design rules
------------
1. A dispute is attached to a specific ``(work_id, finding_id)`` pair, so the
   object being challenged is unambiguous.
2. A dispute records a reason and an optional counter-evidence reference; it
   is never a free-form "I disagree" vote that silently changes the score.
3. Submitted disputes persist locally and are rendered back into the report,
   making the disagreement auditable alongside the original evidence.
4. A dispute can later be marked ``accepted`` or ``rejected`` with a written
   resolution, which closes the review loop.

Nothing here mutates an EvaluationReport: the report stays a deterministic
snapshot. Disputes live in a separate store and are joined at presentation
time, so re-running an evaluation never destroys user feedback.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

STATUSES = ("open", "accepted", "rejected")


def _uid() -> str:
    return "ds-" + uuid.uuid4().hex[:10]


@dataclass
class Dispute:
    """A user challenge against one reviewer finding."""

    work_id: str
    finding_id: str
    finding_title: str
    reason: str
    counter_evidence: str = ""
    status: str = "open"                 # open | accepted | rejected
    resolution: str = ""
    id: str = field(default_factory=_uid)
    created_at: float = field(default_factory=time.time)
    resolved_at: float = 0.0

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"unknown dispute status: {self.status!r}")
        self.reason = str(self.reason).strip()
        if not self.reason:
            raise ValueError("质疑理由不能为空")
        if len(self.reason) > 2000:
            raise ValueError("质疑理由不能超过 2000 字")

    def to_dict(self) -> Dict:
        d = asdict(self)
        d["created_at"] = round(self.created_at, 3)
        if self.resolved_at:
            d["resolved_at"] = round(self.resolved_at, 3)
        return d

    @classmethod
    def from_dict(cls, d: Dict) -> "Dispute":
        return cls(**{k: v for k, v in d.items()
                      if k in cls.__dataclass_fields__})


class ContestStore:
    """JSON-backed local store for disputes."""

    def __init__(self, path: str):
        self.path = path

    def _load(self) -> List[Dict]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data.get("disputes", []) if isinstance(data, dict) else []
        except (OSError, ValueError):
            return []

    def _save(self, rows: List[Dict]) -> None:
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"disputes": rows}, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def add(self, *, work_id: str, finding_id: str,
            finding_title: str, reason: str,
            counter_evidence: str = "") -> Dispute:
        d = Dispute(work_id=work_id, finding_id=finding_id,
                    finding_title=finding_title, reason=reason,
                    counter_evidence=counter_evidence)
        rows = self._load()
        # One active dispute per finding: additional challenges update the
        # existing record instead of spawning duplicates.
        for i, row in enumerate(rows):
            if (row.get("work_id") == work_id
                    and row.get("finding_id") == finding_id
                    and row.get("status") == "open"):
                d.id = row.get("id", d.id)
                d.created_at = row.get("created_at", d.created_at)
                rows[i] = d.to_dict()
                break
        else:
            rows.append(d.to_dict())
        self._save(rows)
        return d

    def by_work(self, work_id: str) -> List[Dispute]:
        return [Dispute.from_dict(r) for r in self._load()
                if r.get("work_id") == work_id]

    def index_by_finding(self, work_id: str) -> Dict[str, Dispute]:
        out: Dict[str, Dispute] = {}
        for d in self.by_work(work_id):
            out[d.finding_id] = d
        return out

    def decide(self, dispute_id: str, *, accepted: bool,
               resolution: str = "") -> Optional[Dispute]:
        rows = self._load()
        for i, row in enumerate(rows):
            if row.get("id") == dispute_id:
                row["status"] = "accepted" if accepted else "rejected"
                row["resolution"] = resolution[:1000]
                row["resolved_at"] = time.time()
                rows[i] = row
                self._save(rows)
                return Dispute.from_dict(row)
        return None

    def summary(self, work_id: str) -> Dict[str, int]:
        counts = {"total": 0, "open": 0, "accepted": 0, "rejected": 0}
        for d in self.by_work(work_id):
            counts["total"] += 1
            counts[d.status] = counts.get(d.status, 0) + 1
        return counts


def default_path(base: str) -> str:
    return os.path.join(base, "data", "disputes.json")
