"""Pin the two fixes for the self-evaluation incident.

A redistributable trial build was evaluated as if its bundled example works
were its own source: a demo app's ``eval()`` triggered the security risk
check (and the old zeroing rule), while another work's Chinese-paper mojibake
appeared in the conclusion.  The work boundary and the no-zeroing rule are
both regression-tested here.
"""
import itertools
import json
import os

import pytest

from evivibe import client_notes, config, pipeline
from evivibe.analyzers import (code_metrics, runtime_probe, scope,
                               security_scan, semantic_defects,
                               work_fingerprint)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASKS = os.path.join(REPO, "data", "tasks")


def _cfg():
    c = config.load_config()
    c["reviewer_backend"] = "mock"
    return c


_seq = itertools.count()


def _work(tmp_path, with_own_source=True):
    d = tmp_path / ("compiled-package-%d" % next(_seq))
    d.mkdir()
    (d / "work.json").write_text(json.dumps({
        "work_id": "compiled-package",
        "title": "编译后的程序包",
        "requirement": "一个可运行的工具",
    }), encoding="utf-8")
    # Resources shipped with the build, NOT the work's own source.
    bundled = d / "bundle" / "data" / "works" / "demo-clipboard"
    bundled.mkdir(parents=True)
    (bundled / "app.py").write_text(
        "def run(expr):\n    return eval(expr)\n", encoding="utf-8")
    (d / "_internal").mkdir()
    (d / "_internal" / "runtime.py").write_text(
        "eval('1+1')\n", encoding="utf-8")
    if with_own_source:
        (d / "src").mkdir()
        (d / "src" / "main.py").write_text(
            "def main():\n    return 200\n", encoding="utf-8")
    return str(d)


@pytest.mark.parametrize("loader", [
    code_metrics._source_files, runtime_probe._source_files,
    semantic_defects._source_files, work_fingerprint._source_files,
])
def test_analyzers_ignore_bundled_resources(tmp_path, loader):
    path = _work(tmp_path)
    files = [f.replace("\\", "/") for f in loader(path)]
    assert files, "own source must still be scanned"
    assert all("/bundle/" not in f and "/_internal/" not in f for f in files)
    assert all(scope.in_scope(path, f) for f in files)
    assert "bundle" in scope.SKIP_DIRS and "_internal" in scope.SKIP_DIRS


def test_security_scan_does_not_report_bundled_eval(tmp_path):
    ev, findings = security_scan.scan_security(_work(tmp_path), _cfg())
    blob = json.dumps([e.to_dict() for e in ev], ensure_ascii=False)
    assert "eval()" not in blob
    assert not any("eval()" in f.title for f in findings)


def test_scope_note_only_when_no_own_source(tmp_path):
    ev, fd = pipeline._scope_note(_work(tmp_path, with_own_source=False))
    assert len(ev) == 1 and len(fd) == 1
    assert "编译后的程序包" in fd[0].title or "源码" in fd[0].title
    assert pipeline._scope_note(_work(tmp_path)) == ([], [])


def test_compiled_package_is_not_zeroed_and_has_no_borrowed_story(tmp_path):
    path = _work(tmp_path, with_own_source=False)
    report = pipeline.evaluate_work(path, TASKS, _cfg())
    assert report.status != "gated"
    assert report.weighted_score > 0
    titles = " ".join(f.title for f in report.findings)
    assert "eval()" not in titles
    assert "乱码" not in titles

    notes = client_notes.build_notes(report)
    text = notes["conclusion"] + " " + " ".join(notes["main_findings"])
    text += " " + json.dumps(notes["findings"], ensure_ascii=False)
    assert "中文论文导入乱码" not in text
    assert "总分归零" not in text
    # Generic examples must not borrow imagery from a different sample work.
    assert "中文论文" not in text
    assert "驾驶执照" not in text
    # Notes should state what the system does, not defend a past rule change.
    for word in ("不再", "归零", "旧版", "一票否决", "分数照常", "不会额外"):
        assert word not in text, word
    assert not notes["scope"]["probe_mode"]
    assert notes["scope"]["static_only"]
    assert any("编译后的程序包" in f["title"] for f in notes["findings"])


def test_failed_risk_check_is_a_flag_not_a_zero():
    """Re-check the no-zeroing rule from the scoring side."""
    from evivibe import aggregate
    from evivibe.schema import GateResult
    cfg = _cfg()
    gates = [GateResult("security", False, "evidence-bound critical finding")]
    rep = aggregate.aggregate("w", [], [], [], gates, cfg)
    assert rep.status == "flagged"
    assert rep.weighted_score > 0
    assert rep.weighted_score == pytest.approx(rep.coverage * rep.observed_score
                                              + (1 - rep.coverage) * 70.0)
