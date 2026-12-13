"""A low-evidence or heavily penalised work must not receive an opaque 0."""
from evivibe import aggregate, config
from evivibe.schema import Evidence, Finding, ReviewResult


def _cfg():
    c = config.load_config()
    c["reviewer_backend"] = "mock"
    c["scoring"] = {"unknown_dimension_prior": 70.0, "score_floor": 40.0}
    return c


def test_fully_penalised_work_gets_declared_baseline_not_zero():
    cfg = _cfg()
    # Make every dimension observed and drive its penalty score to 0.
    cfg["severity_penalty"] = {"critical": 200}
    from evivibe import DIMENSIONS
    ev, findings = [], []
    for dim in DIMENSIONS:
        e = Evidence(kind="metric", source="probe",
                     summary=f"{dim} inspected", payload={})
        ev.append(e)
        findings.append(Finding(dimension=dim, severity="critical",
                                title=f"{dim} issue",
                                evidence_ids=[e.id], confidence=1.0))
    report = aggregate.aggregate("w", [ReviewResult("mock", findings, {}, "")],
                                 ev, [], [], cfg)
    assert report.coverage == 1.0
    assert report.observed_score == 0.0
    assert report.weighted_score >= 40.0
    assert report.coverage_detail["score_floor"] == 40.0
    assert report.coverage_detail["score_floor_applied"] is True
    assert "保守基线分" in report.coverage_detail["score_formula"]
    # Deductions stay visible instead of being hidden behind the baseline.
    assert all(report.dimension_scores[d].score == 0.0 for d in DIMENSIONS)
    assert len(report.findings) == len(DIMENSIONS)


def test_normal_report_keeps_its_shrunk_score():
    cfg = _cfg()
    e = Evidence(kind="task_log", source="replay",
                 summary="[core] create a todo entry - success",
                 payload={"ok": True})
    f = Finding(dimension="functionality", severity="minor",
                title="minor issue", evidence_ids=[e.id], confidence=0.5)
    report = aggregate.aggregate("w", [ReviewResult("mock", [f], {}, "")],
                                 [e], [], [], cfg)
    expected = (report.coverage * report.observed_score
                + (1 - report.coverage) * 70.0)
    assert abs(report.weighted_score - expected) < 1e-6
    assert report.coverage_detail["score_floor_applied"] is False
    assert report.weighted_score > 40.0


def test_risk_flags_still_explained_when_baseline_applies():
    cfg = _cfg()
    cfg["severity_penalty"] = {"critical": 200}
    from evivibe import DIMENSIONS
    from evivibe.schema import GateResult
    ev = [Evidence(kind="metric", source="probe", summary="inspected")]
    findings = [Finding(dimension=d, severity="critical", title="issue",
                        evidence_ids=[ev[0].id], confidence=1.0)
                for d in DIMENSIONS]
    gates = [GateResult("security", False, "critical finding present")]
    report = aggregate.aggregate("w", [ReviewResult("mock", findings, {}, "")],
                                 ev, [], gates, cfg)
    assert report.status == "flagged"
    assert report.weighted_score >= 40.0
    assert report.gate_explanation
    assert report.gate_explanation[0]["fix"]
    assert report.gate_explanation[0]["raw_score"]
