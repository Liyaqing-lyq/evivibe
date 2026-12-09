"""Tests for the isotonic confidence calibrator shipped with the package."""

from __future__ import annotations

import json

from evivibe.calibration import (
    ConfidenceCalibrator, apply_table, cross_validated, ece, pav,
)


def _overconfident_pairs():
    """A deliberately mis-calibrated reviewer: high confidence, ~55% correct."""
    pairs = []
    for i in range(200):
        conf = 0.9 if i < 150 else 0.4
        # 55% correct in the high bin, 50% in the low bin
        y = 1 if (i % 20) < 11 else 0
        pairs.append((conf, y))
    return pairs


def test_pav_is_monotone():
    table = pav(_overconfident_pairs())
    vals = [r["value"] for r in table]
    assert vals == sorted(vals)
    ups = [r["upto"] for r in table]
    assert ups == sorted(ups)


def test_apply_table_clamps_and_is_stepwise():
    table = [{"upto": 0.5, "value": 0.3}, {"upto": 1.0, "value": 0.8}]
    assert apply_table(table, 0.2) == 0.3
    assert apply_table(table, 0.5) == 0.3
    assert apply_table(table, 0.7) == 0.8
    assert apply_table([], 0.7) == 0.7


def test_cross_validated_reduces_ece():
    pairs = _overconfident_pairs()
    raw, cv, preds = cross_validated(pairs, folds=5)
    assert len(preds) == len(pairs)
    assert cv < raw * 0.5, (raw, cv)
    assert ece(pairs)[0] > 0.2


def test_fit_save_load_roundtrip(tmp_path):
    pairs = _overconfident_pairs()
    cal = ConfidenceCalibrator.fit(pairs, source="unit-test")
    p = cal.save(str(tmp_path / "table.json"))
    d = json.load(open(p, encoding="utf-8"))
    assert d["method"].startswith("isotonic")
    assert d["n_samples"] == len(pairs)
    assert d["breakpoints"]
    loaded = ConfidenceCalibrator.load(p)
    assert loaded.table == cal.table
    assert abs(loaded.transform(0.9) - cal.transform(0.9)) < 1e-9


def test_missing_table_degrades_to_identity(tmp_path):
    cal = ConfidenceCalibrator.load(str(tmp_path / "nope.json"))
    assert cal.table == []
    assert cal.transform(0.73) == 0.73
