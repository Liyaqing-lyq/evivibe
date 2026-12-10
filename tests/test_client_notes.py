"""Regression tests for the additive client-facing reading aid.

The key invariant: enabling client notes must not change a single byte of
the original report.  Everything here is additive and deterministic.
"""

import html
import json
import os

from evivibe.client_notes import (background_from_work, build_notes,
                                   render_addendum_html, render_addendum_md)
from evivibe.report_html import render_html, write_html
from evivibe.schema import (DimensionScore, EvaluationReport, Evidence,
                            Finding, GateResult)


def _report(static=True):
    findings = [
        Finding(dimension="functionality", severity="critical",
                title="Core task failed: T1-create (create a todo entry)",
                detail="no recorded trace for this task", evidence_ids=[]),
        Finding(dimension="reliability", severity="major",
                title="Robustness tasks failed (3/3)",
                detail="Abnormal-input scenarios (empty data, duplicate "
                       "submits, illegal characters) not handled",
                evidence_ids=["ev-2"]),
        Finding(dimension="maintainability", severity="minor",
                title="Very low comment ratio (0%)",
                detail="For AI-generated works, near-zero documentation "
                       "hampers handover", evidence_ids=["ev-1"]),
    ]
    ev = [
        Evidence(id="ev-1", kind="metric", source="code_metrics",
                 summary="comments 0 (0%)", digest="abc"),
        Evidence(id="ev-2", kind="task_log", source="task:T7",
                 summary="duplicate submit failed", digest="def"),
    ]
    if static:
        ev = [
            Evidence(id="ev-1", kind="metric", source="code_metrics",
                     summary="comments 0 (0%)", digest="abc"),
            Evidence(id="ev-2", kind="build_log", source="replay:boot",
                     summary="boot FAILED", digest="def"),
            Evidence(id="ev-3", kind="prompt_trace", source="process_features",
                     summary="0 user prompts, 0 versions", digest="ghi"),
        ]
    return EvaluationReport(
        work_id="sample-work",
        status="gated" if False else "accepted",
        weighted_score=76.05,
        dimension_scores={
            k: DimensionScore(dimension=k, score=v, confidence=0.8)
            for k, v in {"functionality": 41.6, "ux": 85.0,
                         "visual": 96.2, "reliability": 95.3,
                         "security": 85.0, "maintainability": 84.8,
                         "innovation": 85.0, "collaboration": 77.5}.items()},
        gates=[GateResult(name="security", passed=True, reason="")],
        findings=findings,
        evidence=ev,
        reviewers=["functional", "ui"],
        config={"title": "示例作品"},
        created_at=1700000000.0,
    )


def test_addendum_is_strictly_additive():
    r = _report()
    base = render_html(r, client_notes=False)
    full = render_html(r, client_notes=True)
    frag = render_addendum_html(build_notes(r))
    assert full.count(frag) == 1
    assert full.replace(frag, "") == base, "original report must be byte-identical"
    # Every original result still present, in the same order.
    for f in r.findings:
        assert html.escape(f.title) in full
    for e in r.evidence:
        assert e.id in full
    assert f"{r.weighted_score:.1f}" in full
    assert "缺陷清单 · 3 项" in full
    # Original defect list ends before the addendum starts.
    assert full.index("证据池 · 3 条") < full.index('id="client-notes"')


def test_every_machine_result_gets_three_plain_parts():
    r = _report()
    n = build_notes(r)
    assert len(n["dimensions"]) == 8
    for d in n["dimensions"]:
        assert d["explain"] and d["impact"] and d["action"]
    assert len(n["gates"]) == len(r.gates)
    for g in n["gates"]:
        assert g["explain"] and g["impact"] and g["action"]
    assert len(n["findings"]) == len(r.findings)
    for f in n["findings"]:
        assert f["explain"] and f["impact"] and f["action"]
        assert f["plain"] and f["level"]
    assert all(n["overall"][k] for k in ("explain", "impact", "action"))
    assert all(n["evidence"][k] for k in ("explain", "impact", "action"))

    h = render_addendum_html(n)
    assert h.count('class="cv-k">这是说') >= 8 + len(r.gates) + len(r.findings)
    assert h.count('class="cv-k">实际影响') >= 8 + len(r.gates) + len(r.findings)
    assert h.count('class="cv-k">建议') >= 8 + len(r.gates) + len(r.findings)


def test_original_findings_are_quoted_verbatim():
    r = _report()
    n = build_notes(r)
    h, m = render_addendum_html(n), render_addendum_md(n)
    for f in r.findings:
        assert f.title == n["findings"][[x["title"] for x in n["findings"]]
                                       .index(f.title)]["title"]
        assert f.title in h and f.detail in h
        assert f.title in m and f.detail in m
    assert "原样保留" in h


def test_static_scope_detection():
    n = build_notes(_report(static=True))
    assert n["scope"]["static_only"] is True
    assert n["scope"]["boot_failed"] is True
    assert "静态体检" in n["scope"]["mode"]
    assert "0 轮对话" in n["scope"]["missing"]
    assert any("没能成功打开" in x for x in n["main_findings"])

    n2 = build_notes(_report(static=False))
    assert n2["scope"]["static_only"] is False
    assert n2["scope"]["boot_failed"] is False
    assert "完整评测" in n2["scope"]["mode"]


def test_background_from_work(tmp_path):
    (tmp_path / "work.json").write_text(json.dumps({
        "work_id": "w", "title": "圣诞树网页",
        "requirement": "（请补充：这个作品要解决什么问题…）"}), encoding="utf-8")
    (tmp_path / "README.md").write_text(
        "# 圣诞树\n\n这是一个 3D 交互式圣诞树网页项目。\n"
        "在线预览: https://example.com/preview\n"
        "你可以通过多种方式修改和参与该项目的开发：\n", encoding="utf-8")
    bg = background_from_work(str(tmp_path))
    assert "圣诞树网页" in bg
    assert "3D 交互式圣诞树网页项目" in bg
    assert "请补充" not in bg
    assert "https://" not in bg
    assert "多种方式" not in bg


def test_markdown_has_the_six_required_parts():
    n = build_notes(_report())
    m = render_addendum_md(n)
    for word in ("项目背景", "评测范围", "主要发现", "问题等级",
                 "影响说明", "结论"):
        assert word in m, word


def test_write_html_respects_the_switch(tmp_path):
    r = _report()
    p1, p2 = tmp_path / "with.html", tmp_path / "plain.html"
    write_html(r, str(p1))
    write_html(r, str(p2), client_notes=False)
    with_ = p1.read_text(encoding="utf-8")
    plain = p2.read_text(encoding="utf-8")
    assert 'id="client-notes"' in with_
    assert 'id="client-notes"' not in plain
    assert with_.replace(render_addendum_html(build_notes(r)), "") == plain


def test_notes_are_deterministic():
    r = _report()
    assert render_addendum_html(build_notes(r)) == \
           render_addendum_html(build_notes(r))
    assert render_addendum_md(build_notes(r)) == \
           render_addendum_md(build_notes(r))
