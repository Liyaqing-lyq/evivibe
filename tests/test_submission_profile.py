"""Input triage: the review scope must be identified, stored and disclosed.

A compiled build used to lose seven of eight dimensions without anything in
the UI or the report saying which input convention was assumed.  These tests
pin the triage layer and the visible contract (import reply, work.json,
report JSON / Markdown / HTML, plain-language notes).
"""
import io
import json
import os
import zipfile

import pytest

from evivibe import client_notes, config, gui, pipeline
from evivibe.analyzers import submission_profile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASKS = os.path.join(REPO, "data", "tasks")


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


@pytest.fixture
def isolated(tmp_path):
    saved = dict(gui._STATE)
    gui._setup(str(tmp_path), None, TASKS)
    yield tmp_path
    gui._STATE.clear()
    gui._STATE.update(saved)


def _compiled(tmp_path):
    d = tmp_path / "compiled"
    d.mkdir()
    (d / "EviVibe.exe").write_bytes(b"MZ\x00binary")
    (d / "_internal").mkdir()
    (d / "_internal" / "runtime.pyc").write_bytes(b"\x00\x01")
    (d / "bundle").mkdir()
    (d / "bundle" / "demo.html").write_text("<html></html>", encoding="utf-8")
    (d / "work.json").write_text(json.dumps({
        "work_id": "compiled", "title": "Compiled", "requirement": "a tool",
    }), encoding="utf-8")
    return str(d)


def test_compiled_bundle_is_detected(tmp_path):
    p = submission_profile.describe(_compiled(tmp_path))
    assert p["submission_kind"] == "compiled_bundle"
    assert p["n_in_scope_source_files"] == 0
    assert p["comparable"] is False
    assert "_internal" in p["bundled_dirs"]
    assert p["top_level_executables"] == ["EviVibe.exe"]
    assert "运行实测" in p["review_scope"]


def test_source_tree_is_detected(tmp_path):
    d = tmp_path / "src"
    d.mkdir()
    for name in ("a.py", "b.py", "c.py"):
        (d / name).write_text("def f():\n    return 1\n", encoding="utf-8")
    (d / "README.md").write_text("a project", encoding="utf-8")
    p = submission_profile.describe(str(d))
    assert p["submission_kind"] == "source_tree"
    assert p["comparable"] is True
    assert p["n_in_scope_source_files"] == 3


def test_single_page_and_asset_only(tmp_path):
    d = tmp_path / "page"
    d.mkdir()
    (d / "index.html").write_text("<html><body>hi</body></html>", encoding="utf-8")
    assert submission_profile.describe(str(d))["submission_kind"] == "single_page"

    a = tmp_path / "assets"
    a.mkdir()
    (a / "photo.png").write_bytes(b"\x89PNG")
    (a / "notes.md").write_text("notes", encoding="utf-8")
    p = submission_profile.describe(str(a))
    assert p["submission_kind"] == "asset_only"
    assert p["comparable"] is False


def test_scope_statement_discloses_the_convention(tmp_path):
    p = submission_profile.describe(_compiled(tmp_path))
    text = submission_profile.scope_statement(p)
    assert "编译产物" in text and "不可直接横向比较" in text
    assert "源码" in text
    assert "补充" in submission_profile.short_hint(p)


def test_import_replies_with_the_scope(isolated):
    payload = _zip({
        "EviVibe.exe": "MZbinary",
        "_internal/runtime.pyc": "\x00\x01",
        "bundle/demo.html": "<html></html>",
    })
    info = gui._import_work("trial.zip", payload)
    assert info["submission_profile"]["submission_kind"] == "compiled_bundle"
    assert info["comparable"] is False
    assert "运行实测" in info["scope_label"]
    assert "补充源码" in info["scope_hint"]

    meta = json.loads((isolated / "works" / info["work_id"] / "work.json")
                      .read_text(encoding="utf-8"))
    assert meta["submission_profile"]["submission_kind"] == "compiled_bundle"

    again = gui._import_work("trial.zip", payload)
    assert again["existing"] is True
    assert again["submission_profile"]["submission_kind"] == "compiled_bundle"


def test_report_carries_and_discloses_the_scope(tmp_path):
    cfg = config.load_config()
    cfg["reviewer_backend"] = "mock"
    work_dir = _compiled(tmp_path)
    out = str(tmp_path / "out")
    report, json_path, md_path, html_path = pipeline.evaluate_and_write(
        work_dir, TASKS, out, cfg)

    assert report.submission_profile["submission_kind"] == "compiled_bundle"
    assert report.coverage_detail["review_scope"]
    assert report.coverage_detail["comparable"] is False

    data = json.loads(open(json_path, encoding="utf-8").read())
    assert data["submission_profile"]["submission_kind"] == "compiled_bundle"

    md = open(md_path, encoding="utf-8").read()
    assert "本次评测口径" in md
    assert "保守下界" in md

    html = open(html_path, encoding="utf-8").read()
    assert "本次评测口径" in html
    assert "保守下界" in html
    assert "不可直接横向比较" in html

    notes = client_notes.build_notes(
        report, background="x",
        scope_note=submission_profile.scope_statement(report.submission_profile))
    assert "编译产物" in notes["scope_note"]


def test_old_reports_without_profile_still_load(tmp_path):
    """Triage fields are additive: legacy JSON must remain readable."""
    from evivibe.schema import EvaluationReport
    legacy = {"work_id": "old", "status": "accepted", "weighted_score": 80.0}
    rep = EvaluationReport.from_dict(legacy)
    assert rep.submission_profile == {}
    assert "submission_profile" in rep.to_dict()
