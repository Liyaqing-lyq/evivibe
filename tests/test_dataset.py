"""Tests for git-history dataset harvesting and benchmark scoring."""

from evivibe.dataset import github, benchmark
from evivibe.schema import Evidence, EvaluationReport, Finding, GateResult


def test_parse_patch_extracts_pre_fix_lines():
    patch = '''diff --git a/src/x.py b/src/x.py
index 123..456 100644
--- a/src/x.py
+++ b/src/x.py
@@ -10,3 +10,3 @@ def f():
-    return x == None
+    return x is None
 context line
'''
    files = github.parse_patch(patch)
    assert len(files) == 1
    assert files[0]["path"] == "src/x.py"
    assert len(files[0]["removed_lines"]) == 1
    assert files[0]["removed_lines"][0]["line"] == 10
    assert "== None" in files[0]["removed_lines"][0]["text"]


def test_parse_patch_ignores_non_python():
    patch = '''diff --git a/README.md b/README.md
--- a/README.md
+++ b/README.md
@@ -1 +1 @@
-old
+new
'''
    assert github.parse_patch(patch) == []


def test_noise_commit_rejected():
    files = [{"path": "a.py", "removed_lines": [
        {"line": 1, "text": "from typing import Optional"},
        {"line": 2, "text": "x: Optional[int] = None"},
    ], "added_lines": [], "hunks": []}]
    assert not github._is_source_change(files)


def test_real_change_accepted():
    files = [{"path": "a.py", "removed_lines": [
        {"line": 5, "text": "    return a / b"},
    ], "added_lines": [], "hunks": []}]
    assert github._is_source_change(files)


def test_defect_locations_from_truth():
    truth = {"files": [{"path": "src/x.py", "removed_lines": [
        {"line": 10, "text": "old"}, {"line": 20, "text": "old2"}]}]}
    files, lines = benchmark._defect_locations(truth)
    assert files == {"src/x.py"}
    assert lines["src/x.py"] == [10, 20]


def test_evidence_locations_finding_only_filters_noise():
    ev_bad = Evidence(kind="metric", source="code_metrics", summary="1 file",
                      payload={"file_count": 1})
    ev_good = Evidence(kind="semantic_scan", source="semantic_defects",
                       summary="bug", payload={"locations": ["src/x.py:10"]})
    finding = Finding(dimension="reliability", severity="major", title="bug",
                      detail="", evidence_ids=[ev_good.id])
    report = EvaluationReport(
        work_id="w", evidence=[ev_bad, ev_good],
        findings=[finding], gates=[], reviewers=[])
    all_files, _ = benchmark._evidence_locations(report, finding_only=False)
    found_files, found_lines = benchmark._evidence_locations(
        report, finding_only=True)
    assert "src/x.py" in all_files  # metrics evidence still has file_count
    assert found_files == {"src/x.py"}  # strict mode only cited locations
    assert found_lines["src/x.py"] == [10]


def test_score_item_line_recall():
    truth = {"files": [{"path": "src/x.py", "removed_lines": [
        {"line": 10, "text": "old"}, {"line": 50, "text": "old2"}]}]}
    ev = Evidence(kind="semantic_scan", source="semantic_defects", summary="b",
                  payload={"locations": ["src/x.py:11"]})
    finding = Finding(dimension="reliability", severity="major", title="b",
                      detail="", evidence_ids=[ev.id])
    report = EvaluationReport(
        work_id="w", evidence=[ev], findings=[finding],
        gates=[GateResult("boot", True)], reviewers=[])
    row = benchmark.score_item(report, truth)
    assert row["line_hits"] == 1
    assert row["line_total"] == 2
    assert row["line_recall"] == 0.5
    assert row["detected"]
