"""Confidence calibration for LLM review findings.

The human-PR experiment measured ECE = 0.158 on 1148 findings: the model says
0.88 in its top confidence bin but is right only 0.66 of the time (+21.7pp
over-confidence).  A raw self-reported confidence therefore cannot gate any
automatic decision.

This module fits an isotonic (pool-adjacent-violators) monotone mapping from
raw confidence to observed hit rate and ships the fitted table inside the
package, so calibration works offline.  The mapping is deliberately
task-specific: it was fitted on *patch-localisation* findings, not on the
holistic work-scoring reviewers, hence ``DEFAULT_CONFIG`` limits its scope to
``pr_review`` (see :mod:`evivibe.aggregate`).

CLI:
    python -m evivibe.calibration --fit pairs.json --out table.json
where pairs.json is ``[[confidence, 0|1], ...]``.
"""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import dataclass, field
from typing import Iterable, Sequence

DEFAULT_TABLE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "data", "confidence_calibration.json")


def ece(pairs: Sequence[tuple[float, int]], bins: int = 5
        ) -> tuple[float, list[dict]]:
    """Expected calibration error plus per-bin diagnostics."""
    if not pairs:
        return 0.0, []
    rows, total, err = [], len(pairs), 0.0
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        sel = [(c, y) for c, y in pairs
               if (lo <= c < hi) or (i == bins - 1 and c == 1.0)]
        if not sel:
            continue
        acc = sum(y for _, y in sel) / len(sel)
        conf = sum(c for c, _ in sel) / len(sel)
        err += len(sel) / total * abs(acc - conf)
        rows.append({"bin": f"{lo:.1f}-{hi:.1f}", "n": len(sel),
                     "conf": round(conf, 3), "acc": round(acc, 3)})
    return err, rows


def pav(pairs: Iterable[tuple[float, int]]) -> list[dict]:
    """Pool-adjacent-violators: monotone non-decreasing step function.

    Observations sharing the same confidence MUST be aggregated first.  A
    naive per-observation PAV leaves them as separate blocks (all y=0 sorted
    before all y=1), which produces a non-monotone table that oscillates
    between 0 and 1.  Weighted blocks fix this.
    """
    agg: dict[float, list[float]] = {}
    for c, y in pairs:
        c = round(float(c), 6)
        a = agg.setdefault(c, [0.0, 0.0])   # [sum_y, count]
        a[0] += int(y)
        a[1] += 1.0
    pts = sorted((c, a[0], a[1]) for c, a in agg.items())
    blocks: list[list[float]] = []           # [sum_y, count, max_conf]
    for c, sy, n in pts:
        blocks.append([sy, n, c])
        while len(blocks) > 1 and \
                blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            y2, n2, c2 = blocks.pop()
            blocks[-1][0] += y2
            blocks[-1][1] += n2
            blocks[-1][2] = c2
    return [{"upto": round(c, 4), "value": round(sy / n, 4)}
            for sy, n, c in blocks]


def apply_table(table: Sequence[dict], conf: float) -> float:
    """Map a raw confidence through a fitted breakpoint table."""
    if not table:
        return max(0.0, min(1.0, float(conf)))
    for row in table:
        if conf <= float(row["upto"]) + 1e-9:
            return max(0.0, min(1.0, float(row["value"])))
    return max(0.0, min(1.0, float(table[-1]["value"])))


def cross_validated(pairs: Sequence[tuple[float, int]], folds: int = 5,
                    groups: Sequence[str] | None = None
                    ) -> tuple[float, float, list[tuple[float, int]]]:
    """Genuinely out-of-sample ECE.  Returns (raw_ece, cv_ece, preds).

    ``groups`` must identify the unit of independence -- typically the PR /
    work id.  Splitting individual findings at random leaks the answer:
    hundreds of findings share the same confidence value, so the training
    fold memorises exactly the value being predicted and CV-ECE collapses to
    ~0.  When no groups are given we group by identical confidence, which is
    the strictest available fallback.
    """
    ps = [(float(c), int(y)) for c, y in pairs]
    if not ps:
        return 0.0, 0.0, []
    if groups is None:
        keys = [round(c, 6) for c, _ in ps]
    else:
        keys = list(groups)
    uniq = sorted(set(keys), key=str)
    fold_of = {g: i % folds for i, g in enumerate(uniq)}
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(folds)]
    for (c, y), g in zip(ps, keys):
        buckets[fold_of[g]].append((c, y))
    preds: list[tuple[float, int]] = []
    for k in range(folds):
        train = [p for j, b in enumerate(buckets) if j != k for p in b]
        table = pav(train)
        for c, y in buckets[k]:
            preds.append((apply_table(table, c), y))
    return ece(ps)[0], ece(preds)[0], preds


@dataclass
class ConfidenceCalibrator:
    """Fitted monotone confidence mapping, with an offline default table."""

    table: list[dict] = field(default_factory=list)
    source: str = ""
    ece_raw: float = 0.0
    ece_cv: float = 0.0
    n_samples: int = 0

    @classmethod
    def fit(cls, pairs: Sequence[tuple[float, int]], source: str = "",
            folds: int = 5, groups: Sequence[str] | None = None
            ) -> "ConfidenceCalibrator":
        e_raw, e_cv, _ = cross_validated(pairs, folds, groups)
        return cls(table=pav(pairs), source=source,
                   ece_raw=round(e_raw, 4), ece_cv=round(e_cv, 4),
                   n_samples=len(pairs))

    @classmethod
    def load(cls, path: str | None = None) -> "ConfidenceCalibrator":
        p = path or DEFAULT_TABLE
        if not os.path.exists(p):
            # Missing table degrades to identity, so the package stays usable
            # offline / on a fresh clone before the first fit.
            return cls(source="identity")
        with open(p, "r", encoding="utf-8") as fh:
            d = json.load(fh)
        return cls(table=d.get("breakpoints") or [],
                   source=d.get("source", os.path.basename(p)),
                   ece_raw=float(d.get("ece_raw") or 0),
                   ece_cv=float(d.get("ece_cv") or 0),
                   n_samples=int(d.get("n_samples") or 0))

    def transform(self, conf: float) -> float:
        return apply_table(self.table, conf)

    def to_dict(self) -> dict:
        return {
            "source": self.source,
            "method": "isotonic regression (pool-adjacent-violators)",
            "n_samples": self.n_samples,
            "ece_raw": self.ece_raw,
            "ece_cv": self.ece_cv,
            "breakpoints": self.table,
        }

    def save(self, path: str | None = None) -> str:
        p = path or DEFAULT_TABLE
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2)
        return p


def main() -> None:
    ap = argparse.ArgumentParser(description="Fit an isotonic confidence table")
    ap.add_argument("--fit", help="JSON file with [[confidence, 0|1], ...]")
    ap.add_argument("--out", default=DEFAULT_TABLE)
    ap.add_argument("--source", default="human-PR localisation findings")
    args = ap.parse_args()
    if not args.fit:
        cal = ConfidenceCalibrator.load()
        print(json.dumps(cal.to_dict(), ensure_ascii=False, indent=2))
        return
    with open(args.fit, "r", encoding="utf-8") as fh:
        pairs = [(float(c), int(y)) for c, y in json.load(fh)]
    cal = ConfidenceCalibrator.fit(pairs, source=args.source)
    path = cal.save(args.out)
    print(f"saved {path}: ECE {cal.ece_raw} -> {cal.ece_cv}, "
          f"{len(cal.table)} breakpoints, n={cal.n_samples}")


if __name__ == "__main__":
    main()
