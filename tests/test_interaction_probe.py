"""ux must be observable from the submitted code, not only from paperwork.

Before this probe, ux evidence kinds were task_log / dom / screenshot, all
produced by ReplayRunner from a submitted runtime_trace.json.  A work with no
trace got no ux score; a work with one got 100 from the clean-run placeholder.
These tests pin the structural observation channel and its honesty rules.
"""
import json
import os

from evivibe import config, pipeline
from evivibe.analyzers import interaction_probe

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASKS = os.path.join(REPO, "data", "tasks")

_GOOD_HTML = """<!doctype html>
<html><head><meta name="viewport" content="width=device-width"></head>
<body>
  <label for="q">Search</label><input id="q" aria-label="query">
  <button aria-label="submit" onkeydown="handle(event)">Go</button>
  <div role="alert" aria-live="polite" disabled>status</div>
</body></html>
"""

_POOR_HTML = """<html><body>
  <input id="a"><input id="b">
  <div onclick="go()">next</div>
</body></html>
"""


def _write(tmp_path, name, text):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _work(tmp_path):
    d = tmp_path / "work"
    d.mkdir(exist_ok=True)
    (d / "work.json").write_text(json.dumps({
        "title": "ux probe fixture", "requirement": "an interactive page",
    }), encoding="utf-8")
    return d


def test_good_ui_produces_material_evidence_and_no_defect(tmp_path):
    d = _work(tmp_path)
    _write(d, "index.html", _GOOD_HTML)
    ev, fd = interaction_probe.probe_interaction(str(d), {})
    assert len(ev) == 1 and ev[0].kind == "interaction_scan"
    assert len(fd) == 1 and fd[0].severity == "info"
    assert all(f.evidence_ids == [ev[0].id] for f in fd)
    assert ev[0].payload["checks"] and all(
        c["passed"] for c in ev[0].payload["checks"])


def test_missing_signals_produce_bound_findings(tmp_path):
    d = _work(tmp_path)
    _write(d, "index.html", _POOR_HTML)
    ev, fd = interaction_probe.probe_interaction(str(d), {})
    assert len(ev) == 1
    titles = " ".join(f.title for f in fd)
    assert "表单输入缺少标签关联" in titles
    assert "未声明移动端 viewport" in titles
    assert all(f.dimension == "ux" for f in fd)
    assert all(f.evidence_ids == [ev[0].id] for f in fd)
    assert ev[0].payload["interactive_controls"] >= 2


def test_string_mention_is_not_a_signal(tmp_path):
    d = _work(tmp_path)
    _write(d, "app.js",
           'const hint = "aria-label and viewport are important";\n'
           '// addEventListener("keydown", handler)\n'
           'function noop() { return 1; }\n')
    ev, fd = interaction_probe.probe_interaction(str(d), {})
    assert ev == [] and fd == []


def test_python_embedded_template_is_inspected(tmp_path):
    d = _work(tmp_path)
    _write(d, "gui.py",
           'PAGE = """\n<html><head><meta name="viewport" content="width=device-width"></head>'
           '<body><button aria-label="go">Go</button><div role="alert"></div></body></html>\n"""\n')
    ev, fd = interaction_probe.probe_interaction(str(d), {})
    assert len(ev) == 1
    assert ev[0].payload["has_viewport"] is True
    assert ev[0].payload["interactive_controls"] >= 1


def test_no_ui_source_yields_no_claim(tmp_path):
    d = _work(tmp_path)
    _write(d, "main.py", "def add(a, b):\n    return a + b\n")
    assert interaction_probe.probe_interaction(str(d), {}) == ([], [])


def test_pipeline_scores_ux_without_runtime_trace(tmp_path):
    d = _work(tmp_path)
    _write(d, "index.html", _GOOD_HTML)
    cfg = config.load_config()
    cfg["reviewer_backend"] = "mock"
    rep = pipeline.evaluate_work(str(d), TASKS, cfg)
    ux = rep.dimension_scores["ux"]
    assert ux.score_kind == "material"
    assert ux.measured is True
    assert ux.score > 0
    assert "interaction_scan" in {e.kind for e in rep.evidence}


def test_modality_switch_disables_probe(tmp_path):
    d = _work(tmp_path)
    _write(d, "index.html", _GOOD_HTML)
    cfg = config.ablate(config.load_config(), "interaction_probe")
    cfg["reviewer_backend"] = "mock"
    rep = pipeline.evaluate_work(str(d), TASKS, cfg)
    assert "interaction_scan" not in {e.kind for e in rep.evidence}
