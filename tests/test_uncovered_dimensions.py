"""Unobserved dimensions must not be presented as if they were graded.

The legacy 85 "assume good" filler still exists in the report JSON for audit,
but displaying it as a score -- and generating a "performed well" verdict from
it -- contradicts the conservative-prior wording in the same report.  These
tests pin the honest presentation across every reading surface.
"""
import json
import os

import pytest

from evivibe import client_notes, config, gui, pipeline
from evivibe.analyzers import submission_profile
from evivibe.report import render_markdown
from evivibe.report_html import render_html
from evivibe.schema import EvaluationReport

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASKS = os.path.join(REPO, "data", "tasks")


@pytest.fixture
def compiled_report(tmp_path):
    d = tmp_path / "compiled"
    d.mkdir()
    (d / "EviVibe.exe").write_bytes(b"MZbinary")
    (d / "_internal").mkdir()
    (d / "_internal" / "runtime.pyc").write_bytes(b"\x00\x01")
    (d / "bundle").mkdir()
    (d / "bundle" / "demo.html").write_text("<html></html>", encoding="utf-8")
    (d / "work.json").write_text(json.dumps({
        "work_id": "compiled", "title": "Compiled", "requirement": "a tool",
    }), encoding="utf-8")
    cfg = config.load_config()
    cfg["reviewer_backend"] = "mock"
    report, _, md_path, html_path = pipeline.evaluate_and_write(
        str(d), TASKS, str(tmp_path / "out"), cfg)
    return report, str(d), md_path, html_path


def test_audit_value_does_not_change_the_score(compiled_report):
    """Honest presentation must not silently move the number."""
    report = compiled_report[0]
    assert round(report.weighted_score, 1) == 77.1
    assert report.coverage == 0.25
    assert report.observed_score == 98.4
    uncovered = [k for k, v in report.dimension_scores.items()
                 if v.score_kind == "baseline"]
    assert len(uncovered) == 7
    assert all(v.score == 85.0 for k, v in report.dimension_scores.items()
               if k in uncovered)
    assert report.coverage_detail["baseline_note"]


def test_html_report_shows_no_fake_scores(compiled_report):
    report, work_dir, _, html_path = compiled_report
    html = open(html_path, encoding="utf-8").read()
    assert "85.0" not in html
    assert '<span class="uncov">未覆盖</span>' in html
    assert 'width:0.0%' in html
    assert "旧口径对照" in html
    assert "维度分口径" in html
    assert "保守先验" in html
    assert "不是这些维度的得分" in html
    assert "仅连接已观测维度" in html
    assert html.count('r="4" fill="none"') == 7


def test_markdown_report_marks_uncovered(compiled_report):
    report, _, md_path, _ = compiled_report
    md = open(md_path, encoding="utf-8").read()
    assert "—（未覆盖）" in md
    assert "没有证据的维度不单独给分" in md
    assert "本次评测口径" in md
    # The addendum must not praise a dimension that was never observed.
    assert "未覆盖（没有证据）" in md
    assert "本次没有拿到能评价这一方面的证据" in md


def test_plain_notes_do_not_invent_praise(compiled_report):
    report, work_dir, _, _ = compiled_report
    notes = client_notes.build_notes(
        report, background="x",
        scope_note=submission_profile.scope_statement(report.submission_profile))
    uncovered = [d for d in notes["dimensions"] if not d["covered"]]
    assert len(uncovered) == 7
    assert all(d["score"] is None and d["score_text"] == "未覆盖"
               for d in uncovered)
    assert all(d["band"] == "uncovered" for d in uncovered)
    assert all("表现较好" not in d["explain"] for d in uncovered)
    assert "没有实际证据的维度" not in notes["overall"]["note"]
    addendum = client_notes.render_addendum_html(notes)
    assert "85.0 分" not in addendum
    assert "未覆盖" in addendum


def test_gui_result_omits_uncovered_scores(compiled_report, tmp_path):
    report, work_dir, _, _ = compiled_report
    saved = dict(gui._STATE)
    gui._setup(str(tmp_path), str(tmp_path / "out"), TASKS)
    try:
        result = gui._eval_one(work_dir, static_only=False)
    finally:
        gui._STATE.clear()
        gui._STATE.update(saved)
    dims = result["dimension_scores"]
    assert dims["functionality"] == 98.4
    assert all(dims[k] is None for k in dims if k != "functionality")
    assert round(result["weighted_score"], 1) == 77.1


def test_legacy_report_without_profile_still_renders(tmp_path):
    """Old JSON keeps its numbers but gains no invented verdicts."""
    rep = EvaluationReport.from_dict({
        "work_id": "old", "status": "accepted", "weighted_score": 80.0,
        "dimension_scores": {
            "ux": {"dimension": "ux", "score": 85.0, "confidence": 0.0,
                   "finding_count": 0, "measured": False,
                   "score_kind": "baseline", "evidence_ids": []},
        },
    })
    html = render_html(rep, client_notes=False)
    assert "85.0" not in html
    assert "—" in html
