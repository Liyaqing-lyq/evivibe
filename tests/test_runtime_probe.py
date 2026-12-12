"""Executable "try the program" probes: objective evidence over paperwork."""

import json
import os

from evivibe import config as config_mod
from evivibe.analyzers import runtime_probe
from evivibe.pipeline import evaluate_work
from evivibe.schema import TaskResult

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASKS = os.path.join(REPO, "data", "tasks")


def _fixture(tmp_path, extra=""):
    d = tmp_path / "paper-reader"
    d.mkdir()
    (d / "work.json").write_text(json.dumps({
        "work_id": "paper-reader", "title": "中文论文阅读器",
        "requirement": "导入中文论文并回答提问", "expert_labels": {}}),
        encoding="utf-8")
    (d / "README.md").write_text(
        "# 中文论文阅读器\n导入 PDF 论文后抽取正文并提问。\n", encoding="utf-8")
    (d / "package.json").write_text('{"name":"paper-reader"}', encoding="utf-8")
    (d / "app.ts").write_text(
        "const d = new TextDecoder();\n"
        "const text = d.decode(bytes);\n"
        "const first = new TextDecoder().decode(await file.slice(0, 1024).arrayBuffer());\n"
        + extra, encoding="utf-8")
    return str(d)


def test_harness_survives_missing_stdout(monkeypatch):
    """A frozen build with a non-UTF-8 locale can lose stdout; never crash."""
    from types import SimpleNamespace
    monkeypatch.setattr(runtime_probe.shutil, "which", lambda _: "node")
    monkeypatch.setattr(runtime_probe.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=0,
                                                        stdout=None))
    assert runtime_probe._harness(
        [{"file": "app.ts", "line": 2, "kind": "decode", "label": "d"}],
        [{"encoding": "utf-8", "bytes": [228, 184, 173]}]) == []


def test_encoding_replay_reproduces_mojibake(tmp_path):
    d = _fixture(tmp_path)
    ev, findings = runtime_probe.probe_work(d, {}, task_results=[])
    replays = [e for e in ev if e.payload.get("probe") == "encoding_replay"]
    assert replays, "decode expressions were not replayed"
    gbk = [e for e in replays if e.payload["sample_encoding"] == "gbk"]
    assert gbk and any(e.payload["mojibake"] for e in gbk)
    utf8 = [e for e in replays if e.payload["sample_encoding"] == "utf-8"]
    assert utf8 and not any(e.payload["mojibake"] for e in utf8)
    enc = [f for f in findings if "乱码" in f.title]
    assert len(enc) == 1
    assert enc[0].severity == "major" and enc[0].dimension == "reliability"
    assert set(enc[0].evidence_ids) <= {e.id for e in ev}
    assert all(e.payload.get("sample_hex") for e in ev
               if e.id in enc[0].evidence_ids)


def test_charset_detection_suppresses_false_positive(tmp_path):
    d = _fixture(tmp_path, extra="import iconv from 'iconv-lite';\n")
    _ev, findings = runtime_probe.probe_work(d, {}, task_results=[])
    assert not any("乱码" in f.title for f in findings)


def test_vendor_assets_are_not_scored_as_app_code(tmp_path):
    d = _fixture(tmp_path)
    os.makedirs(os.path.join(d, "public", "ocr-assets"), exist_ok=True)
    with open(os.path.join(d, "public", "ocr-assets", "core.js"), "w",
              encoding="utf-8") as fh:
        fh.write("var x = new TextDecoder();\n")
    _ev, findings = runtime_probe.probe_work(d, {}, task_results=[])
    enc = [f for f in findings if "乱码" in f.title][0]
    assert all("public/" not in str(e.payload.get("site", ""))
               for e in _ev if e.id in enc.evidence_ids)


def test_todo_suite_mismatch_is_detected():
    tasks = [TaskResult("T1-create", "create a todo entry", "core"),
             TaskResult("T2-edit", "edit an existing entry", "core")]
    assert runtime_probe._task_suite_fit({"app_kind": "pdf-reader"}, tasks)["matched"] is False
    assert runtime_probe._task_suite_fit({"app_kind": "todo"}, tasks)["matched"] is True


def test_pipeline_replaces_paperwork_penalties_with_probe_evidence(tmp_path):
    d = _fixture(tmp_path)
    cfg = config_mod.load_config()
    cfg["reviewer_backend"] = "mock"
    cfg["gates"]["require_boot"] = False
    cfg["gates"]["require_core_tasks"] = False
    report = evaluate_work(d, TASKS, cfg)
    assert any(e.kind == "runtime_probe" for e in report.evidence)
    assert any("乱码" in f.title for f in report.findings)
    # The generic todo suite cannot say anything about a paper reader.
    assert not any("Core task failed" in f.title for f in report.findings)
    assert not any("No screenshots captured" in f.title for f in report.findings)
    ids = {e.id for e in report.evidence}
    assert all(set(f.evidence_ids) <= ids for f in report.findings
               if f.evidence_ids)
