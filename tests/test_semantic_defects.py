"""Tests for the AST semantic defect probes."""

from evivibe.analyzers.semantic_defects import analyze_semantic


def _scan(tmp_path, code):
    f = tmp_path / "sample.py"
    f.write_text(code, encoding="utf-8")
    return analyze_semantic(str(tmp_path))


def test_mutable_default_detected(tmp_path):
    ev, fd = _scan(tmp_path, "def add(x, items=[]):\n    items.append(x)\n    return items\n")
    assert any("Mutable default" in f.title for f in fd)
    assert fd[0].evidence_ids[0] in {e.id for e in ev}


def test_bare_except_detected(tmp_path):
    ev, fd = _scan(tmp_path, "try:\n    x = 1\nexcept:\n    pass\n")
    assert any("swallowed exception" in f.title.lower() for f in fd)


def test_none_comparison_detected(tmp_path):
    ev, fd = _scan(tmp_path, "def f(x):\n    return x == None\n")
    assert any("None" in f.title for f in fd)


def test_syntax_error_is_critical(tmp_path):
    ev, fd = _scan(tmp_path, "def broken(:\n    pass\n")
    assert any(f.severity == "critical" for f in fd)
    assert any(e.payload.get("code") == "syntax-error" for e in ev)


def test_clean_code_no_findings(tmp_path):
    ev, fd = _scan(tmp_path,
                   "def add(a, b):\n    return a + b\n")
    assert fd == []


def test_locations_carry_file_and_line(tmp_path):
    ev, fd = _scan(tmp_path,
                   "import os\n\ndef f(x=None):\n    if x == None:\n        return 0\n")
    located = [e for e in ev if e.payload.get("locations")]
    assert located
    assert all(":" in loc for e in located for loc in e.payload["locations"])
