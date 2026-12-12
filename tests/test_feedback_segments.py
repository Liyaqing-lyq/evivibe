"""Feedback paragraphs are derived from saved reports, never typed by hand."""

import json

import pytest

from evivibe import gui
from evivibe.schema import (EvaluationReport, Finding, GateResult)


@pytest.fixture
def isolated(tmp_path):
    saved = dict(gui._STATE)
    gui._setup(str(tmp_path), None, None)
    yield tmp_path
    gui._STATE.clear()
    gui._STATE.update(saved)


def _report(out, wid="sample"):
    rep = EvaluationReport(work_id=wid, weighted_score=0.0,
                           raw_weighted_score=77.9, coverage=0.85,
                           status="gated")
    rep.gates = [GateResult(name="core_tasks", passed=False,
                            reason="core task success rate 0.75 < 1.00")]
    rep.findings = [Finding(dimension="security", severity="critical",
                            title="eval() 动态执行", detail="外部输入被直接执行",
                            id="fd-1", evidence_ids=["ev-1", "ev-2"])]
    rep.gate_explanation = [{
        "gate": "core_tasks", "label": "核心操作是否都能完成",
        "reason": "core task success rate 0.75 < 1.00",
        "what": "T2-edit 编辑条目", "why_zero": "一票否决",
        "raw_score": "77.9", "fix": "补齐运行记录"}]
    out.mkdir(parents=True, exist_ok=True)
    rep.save(str(out / (wid + ".json")))
    return rep


def test_segments_cover_findings_gates_and_overall(isolated):
    _report(isolated / "evivibe-gui-output")
    d = gui._feedback_segments()
    kinds = [s["kind"] for s in d["segments"]]
    assert sorted(kinds) == ["finding", "gate", "report"]
    assert d["count"] == 3
    assert d["works"][0]["id"] == "sample"
    assert all(s["work_id"] == "sample" for s in d["segments"])


def test_finding_segment_presets_are_derived_from_evidence(isolated):
    _report(isolated / "evivibe-gui-output")
    s = next(x for x in gui._feedback_segments()["segments"]
             if x["kind"] == "finding")
    assert s["finding_id"] == "fd-1"
    assert s["title"] == "eval() 动态执行"
    assert s["severity"] == "critical" and s["dimension"] == "security"
    assert s["evidence"] == "ev-1, ev-2"
    assert s["expected"] == "这一条应当撤销或降级"
    assert s["hint"] == "外部输入被直接执行"


def test_gate_segment_uses_chinese_explanation(isolated):
    _report(isolated / "evivibe-gui-output")
    s = next(x for x in gui._feedback_segments()["segments"]
             if x["kind"] == "gate")
    assert s["finding_id"] == "gate:core_tasks"
    assert "核心操作是否都能完成" in s["title"]
    assert "T2-edit" in s["evidence"]
    assert "复核这条风险标注" in s["expected"]


def test_report_segment_exposes_coverage_and_raw_score(isolated):
    _report(isolated / "evivibe-gui-output")
    s = next(x for x in gui._feedback_segments()["segments"]
             if x["kind"] == "report")
    assert s["finding_id"] == "report:sample"
    assert "85%" in s["evidence"] and "77.9" in s["evidence"]
    assert "覆盖率" in s["expected"]


def test_broken_and_unrelated_files_are_ignored(isolated):
    out = isolated / "evivibe-gui-output"
    _report(out)
    (out / "broken.json").write_text("{not json", encoding="utf-8")
    (out / "notes.md").write_text("markdown", encoding="utf-8")
    d = gui._feedback_segments()
    assert d["count"] == 3
    assert len(d["works"]) == 1


def test_empty_output_dir_is_safe(isolated):
    assert gui._feedback_segments() == {"works": [], "segments": [], "count": 0}


def test_page_uses_segment_picker_instead_of_free_text_ids():
    for token in ('id="fb-segment"', 'id="fb-seg-list"', 'id="fb-preset"',
                  'id="fb-finding-title"', 'id="fb-quick"',
                  "/api/feedback/segments", "selectFeedbackSegment",
                  "preselectFeedbackSegment", "openFeedbackByIdx"):
        assert token in gui._PAGE
