"""Tests for the contestable-review (user dispute) layer."""

import pytest

from evivibe import contest
from evivibe.report_html import render_html, write_html
from evivibe.schema import EvaluationReport, Finding


def test_dispute_requires_reason():
    with pytest.raises(ValueError):
        contest.Dispute(work_id="w", finding_id="f",
                        finding_title="t", reason="   ")


def test_store_roundtrip_and_decision(tmp_path):
    store = contest.ContestStore(str(tmp_path / "nested" / "disputes.json"))
    d = store.add(work_id="w1", finding_id="fd-1", finding_title="缺陷一",
                  reason="证据读错了", counter_evidence="ev-abc main.py:12")
    assert d.status == "open"
    assert store.summary("w1") == {"total": 1, "open": 1,
                                   "accepted": 0, "rejected": 0}

    again = store.add(work_id="w1", finding_id="fd-1",
                      finding_title="缺陷一", reason="补充：实际有 try/finally")
    assert again.id == d.id
    assert store.summary("w1")["total"] == 1

    idx = store.index_by_finding("w1")
    assert set(idx) == {"fd-1"}
    assert "finally" in idx["fd-1"].reason

    decided = store.decide(d.id, accepted=True, resolution="复核后确认误报")
    assert decided.status == "accepted"
    assert decided.resolved_at > 0
    assert store.summary("w1")["accepted"] == 1
    assert store.by_work("other") == []


def test_report_shows_dispute_badge_and_section(tmp_path):
    f = Finding(dimension="reliability", severity="major",
                title="连点创建重复数据", detail="detail",
                evidence_ids=["ev-1"])
    report = EvaluationReport(work_id="w1", findings=[f])
    d = contest.Dispute(work_id="w1", finding_id=f.id,
                        finding_title=f.title, reason="无法复现")

    out = render_html(report, [d])
    assert "已质疑" in out
    assert "无法复现" in out
    assert "用户质疑" in out
    assert f.id in out

    path = str(tmp_path / "r.html")
    write_html(report, path, [d])
    assert "已质疑" in open(path, encoding="utf-8").read()

    # Without disputes the report is unchanged in shape.
    plain = render_html(report)
    assert "用户质疑" not in plain


def test_gui_page_exposes_dispute_endpoint():
    from evivibe.gui import _PAGE
    assert "/api/disputes" in _PAGE
    assert "function submitDispute" in _PAGE
    assert "质疑" in _PAGE
