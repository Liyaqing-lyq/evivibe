"""Regression tests for evidence coverage, shrinkage and validity self-check.

These pin the fix for the three validity failures found by inspecting real
reports: identical dimension vectors for different works, a demo artifact
scoring high by matching the harness, and unexplained gate-zeroed scores.
"""

import json
import os

from evivibe import aggregate, config
from evivibe.discrimination import audit_reports
from evivibe.schema import (DimensionScore, EvaluationReport, Evidence,
                            Finding, GateResult, ReviewResult, TaskResult)


def _cfg():
    c = config.load_config()
    c["reviewer_backend"] = "mock"
    c["scoring"] = {"unknown_dimension_prior": 70.0}
    return c


def _review(findings):
    return ReviewResult("mock", findings, {}, "")


def test_unbound_placeholder_does_not_move_a_score():
    """A 'core task failed' claim with zero evidence ids must not deduct points."""
    cfg = _cfg()
    ev = [Evidence(kind="metric", source="code_metrics",
                   summary="LOC 100", payload={"loc": 100})]
    placeholder = Finding(dimension="functionality", severity="critical",
                          title="Core task failed: T1-create",
                          confidence=0.9)
    report = aggregate.aggregate("w", [_review([placeholder])], ev, [], [], cfg)
    ds = report.dimension_scores["functionality"]
    # No bound finding -> no penalty, and the dimension is honestly labelled
    # untested (85 baseline filler, excluded from the observed score).
    assert ds.score == 85.0
    assert ds.finding_count == 0
    assert not placeholder.evidence_bound
    assert ds.score_kind == "baseline"
    assert not ds.measured


def test_uncovered_dimensions_shrink_toward_conservative_prior():
    cfg = _cfg()
    ev = [Evidence(kind="task_log", source="replay",
                   summary="[core] create a todo entry - success",
                   payload={"ok": True})]
    f = Finding(dimension="functionality", severity="minor",
                title="minor issue", evidence_ids=[ev[0].id], confidence=0.5)
    report = aggregate.aggregate("w", [_review([f])], ev, [], [], cfg)
    assert 0 < report.coverage < 1
    # Untested weight is filled with 70, not 85.
    expected = (report.coverage * report.observed_score
                + (1 - report.coverage) * 70.0)
    assert abs(report.weighted_score - expected) < 1e-6
    assert report.raw_weighted_score >= report.weighted_score
    assert "uncovered_dimensions" in report.coverage_detail


def test_gate_explanation_is_readable_and_keeps_raw_score():
    cfg = _cfg()
    task = TaskResult("T2-edit", "edit an existing entry", "core",
                      success=False, failure_reason="button missing")
    gates = [GateResult("core_tasks", False,
                       "core task success rate 0.75 < 1.00; failed: T2-edit")]
    report = aggregate.aggregate("w", [], [], [task], gates, cfg)
    assert report.status == "flagged"
    assert report.weighted_score > 0  # no zeroing: risk is a flag, not a veto
    assert report.raw_weighted_score > 0
    exps = report.gate_explanation
    assert exps and exps[0]["label"] == "核心操作是否都能完成"
    assert "T2-edit" in exps[0]["what"]
    assert exps[0]["raw_score"]
    assert exps[0]["fix"]


def test_builtin_sample_marked():
    cfg = _cfg()
    r = aggregate.aggregate("demo-todo", [], [], [], [], cfg)
    assert r.sample_kind == "builtin"
    assert aggregate.aggregate("some-app", [], [], [], [], cfg).sample_kind == "submitted"


def test_audit_separates_duplicate_submission_from_real_collision(tmp_path):
    def write(name, sig, fp, kind="submitted"):
        d = {
            "work_id": name, "status": "accepted", "weighted_score": 80.0,
            "raw_weighted_score": 85.0, "observed_score": 90.0,
            "coverage": 0.5, "sample_kind": kind,
            "dimension_scores": {}, "gates": [],
            "discrimination": {"signature_digest": sig},
            "evidence": ([{"kind": "work_fingerprint",
                           "payload": {"source_digest": fp}}] if fp else []),
        }
        with open(os.path.join(tmp_path, name + ".json"), "w",
                  encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False)

    write("a", "sig1", "fpA")
    write("b", "sig1", "fpA")     # same source, repeated import
    write("c", "sig2", "fpC", "builtin")
    d = audit_reports(str(tmp_path))
    assert d["duplicate_clusters"] == {}
    assert len(d["same_source_clusters"]) == 1
    assert d["builtin"]["works"] == ["c"]
    assert any("重复提交" in v for v in d["verdict"])


def test_fingerprint_differs_by_source(tmp_path):
    from evivibe.analyzers.work_fingerprint import fingerprint
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    (a / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (b / "app.py").write_text("print('different')\n", encoding="utf-8")
    ea, _ = fingerprint(str(a), {})
    eb, _ = fingerprint(str(b), {})
    assert ea[0].payload["source_digest"] != eb[0].payload["source_digest"]
    assert ea[0].payload["n_parsed"] == 1
