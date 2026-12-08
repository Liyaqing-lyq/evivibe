"""Data models for the human practice (code-completion training) module."""

from __future__ import annotations

import hashlib
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

DIFFICULTIES = ("easy", "medium", "hard")
DIFFICULTY_LABELS = {"easy": "简单", "medium": "中等", "hard": "困难"}


@dataclass
class Gap:
    """One code fragment the learner must complete."""
    marker: str                       # marker id used in starter's TODO comment
    instruction: str                  # what to implement
    func: str = ""                    # function whose body must be filled
    min_lines: int = 1                # scale of expected completion
    expected_patterns: List[str] = field(default_factory=list)  # optional regex


@dataclass
class TestCase:
    name: str
    call: str                         # Python expression evaluated in submission ns
    expect: Any = None
    expect_exc: str = ""              # expected exception class name, if any


@dataclass
class Challenge:
    id: str
    title: str
    difficulty: str
    category: str                     # security / bug / logic
    description: str
    starter: str                      # code with NotImplementedError gap bodies
    gaps: List[Gap]
    tests: List[TestCase]
    reference: str                    # reference solution (for hint / reveal)
    vulnerable: str = ""              # original code containing the real flaw
    hints: List[str] = field(default_factory=list)
    forbidden: List[str] = field(default_factory=list)  # regex that must be absent
    tags: List[str] = field(default_factory=list)
    est_minutes: int = 5

    @property
    def scale(self) -> int:
        """Completion scale = sum of expected lines across all gaps."""
        return sum(g.min_lines for g in self.gaps)

    def public_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["scale"] = self.scale
        d["difficulty_label"] = DIFFICULTY_LABELS.get(self.difficulty, self.difficulty)
        d.pop("reference", None)         # never leak reference before submission
        return d


@dataclass
class Breakdown:
    completeness: float = 0.0
    correctness: float = 0.0
    security: float = 0.0
    quality: float = 0.0
    total: float = 0.0


@dataclass
class Attempt:
    challenge_id: str
    score: float
    breakdown: Breakdown
    passed: bool
    detail: Dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)
    attempt_id: str = ""

    def __post_init__(self) -> None:
        if not self.attempt_id:
            raw = f"{self.challenge_id}{self.ts}{self.score}".encode()
            self.attempt_id = hashlib.sha256(raw).hexdigest()[:12]

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        return d


@dataclass
class Progress:
    attempts: List[Attempt] = field(default_factory=list)
    best: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Progress":
        atts = [Attempt(**{k: v for k, v in a.items() if k in
                           Attempt.__dataclass_fields__})
                for a in d.get("attempts", [])]
        return cls(attempts=atts, best=d.get("best", {}))

    def to_dict(self) -> Dict[str, Any]:
        return {"attempts": [a.to_dict() for a in self.attempts],
                "best": self.best}

    def record(self, attempt: Attempt) -> None:
        self.attempts.append(attempt)
        prev = self.best.get(attempt.challenge_id)
        if prev is None or attempt.score > prev.get("score", -1):
            self.best[attempt.challenge_id] = {
                "score": attempt.score, "passed": attempt.passed,
                "ts": attempt.ts, "attempt_id": attempt.attempt_id}

    def stats(self, challenges: List[Challenge]) -> Dict[str, Any]:
        by_id = {c.id: c for c in challenges}
        solved = [cid for cid, b in self.best.items() if b.get("passed")]
        per_diff = {}
        for diff in DIFFICULTIES:
            ids = [c.id for c in challenges if c.difficulty == diff]
            per_diff[diff] = {
                "solved": sum(1 for cid in solved if cid in ids),
                "total": len(ids),
            }
        return {
            "total_attempts": len(self.attempts),
            "solved": len(solved),
            "total_challenges": len(challenges),
            "by_difficulty": per_diff,
            "recent": [a.to_dict() for a in self.attempts[-5:]],
        }
