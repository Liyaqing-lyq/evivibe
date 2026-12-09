"""Regression tests for the four post-evaluation optimisations."""

from __future__ import annotations

from evivibe.pr_review import (
    SYSTEM_V2, build_review_prompt, calibrate_findings, interval_hit,
    parse_findings, parse_window_text, scope_stats, verify_binding,
)


def _window_text(start, end, body="const x = 1;"):
    return "\n".join(f"{n:5d}| {body} // line {n}"
                     for n in range(start, end + 1))


def _file(path, start, removed_at, n_hunks=1):
    return {
        "path": path, "is_test": False, "fetch_ok": True,
        "hunks": [{"old_start": removed_at + i * 3, "old_len": 2,
                   "removed": ["old();"], "added": ["new();"]}
                  for i in range(n_hunks)],
        "chunks": [{"start": start, "end": start + 90,
                    "text": _window_text(start, start + 90)}],
    }


def _case(n_files=3):
    return {
        "issue": {"title": "bug: clicking X does nothing", "body": "steps to reproduce"},
        "files": [_file(f"src/f{i}.ts", 100 + i * 100, 120 + i * 100)
                  for i in range(n_files)],
    }


# --- S1: coverage ---------------------------------------------------------

def test_scope_shows_more_than_two_files():
    """The original channel stopped at idx >= 2; the optimised one must not."""
    case = _case(4)
    prompt, windows = build_review_prompt(case, char_budget=100000, max_files=8)
    paths = {w.path for w in windows}
    assert len(paths) == 4
    stats = scope_stats(case, windows)
    assert stats["covered_all"] is True
    assert "src/f3.ts" in prompt


def test_scope_ranks_by_change_coverage():
    case = _case(3)
    case["files"][0]["hunks"] = []           # least changed -> should go last
    _, windows = build_review_prompt(case, char_budget=100000, max_files=8)
    assert windows[0].path != "src/f0.ts"


def test_char_budget_degrades_instead_of_dropping_a_file():
    """A tight budget must shrink windows, not discard whole files."""
    case = _case(3)
    _, windows = build_review_prompt(case, char_budget=2600, max_files=8,
                                     degrade_pad=15)
    assert windows, "no window survived the budget"
    assert any(w.degraded for w in windows)
    assert sum(len(w.text) for w in windows) < 2600 + 1000


def test_parse_window_text_recovers_source():
    text = _window_text(10, 12)
    raw = parse_window_text(text)
    assert raw[11] == "const x = 1; // line 11"


# --- S2: real evidence binding -------------------------------------------

def _windows():
    case = _case(1)
    _, windows = build_review_prompt(case, char_budget=100000, max_files=8)
    return windows


def test_verbatim_snippet_binds():
    w = _windows()[0]
    f = {"file": w.path, "evidence": f"{w.tag}:110",
         "evidence_snippet": "const x = 1; // line 110"}
    ok, reason = verify_binding(f, [w])
    assert ok and reason == "ok"


def test_fabricated_snippet_is_unbound():
    w = _windows()[0]
    f = {"file": w.path, "evidence": f"{w.tag}:110",
         "evidence_snippet": "this line never existed in the source"}
    ok, reason = verify_binding(f, [w])
    assert not ok and reason == "snippet_mismatch"


def test_missing_snippet_is_unbound():
    w = _windows()[0]
    f = {"file": w.path, "evidence": f"{w.tag}:110", "evidence_snippet": ""}
    ok, reason = verify_binding(f, [w])
    assert not ok and reason == "missing_snippet"


def test_out_of_window_citation_is_unbound():
    w = _windows()[0]
    f = {"file": w.path, "evidence": f"{w.tag}:9999",
         "evidence_snippet": "const x = 1; // line 110"}
    ok, reason = verify_binding(f, [w])
    assert not ok and reason == "line_out_of_window"


def test_citation_only_is_no_longer_enough():
    """Regression guard for the 0.52% unbound rate in the original channel."""
    w = _windows()[0]
    f = {"file": w.path, "evidence": f"{w.tag}:110"}
    ok, _ = verify_binding(f, [w])
    assert not ok


# --- S3: spans ------------------------------------------------------------

def test_parse_findings_keeps_span_and_downweights_unbound():
    w = _windows()[0]
    parsed = {"findings": [
        {"file": w.path, "line_start": 110, "line_end": 113,
         "anchor": "handleClick", "category": "logic", "severity": "major",
         "title": "missing guard", "detail": "x", "suggestion": "add guard",
         "evidence": f"{w.tag}:110",
         "evidence_snippet": "const x = 1; // line 110", "confidence": 0.9},
        {"file": w.path, "line": 111, "category": "other",
         "evidence": f"{w.tag}:111", "evidence_snippet": "invented text here",
         "confidence": 0.8},
    ]}
    fs = parse_findings(parsed, [w])
    assert fs[0]["line_start"] == 110 and fs[0]["line_end"] == 113
    assert fs[0]["anchor"] == "handleClick"
    assert fs[0]["bound"] and abs(fs[0]["confidence"] - 0.9) < 1e-9
    assert not fs[1]["bound"]
    assert abs(fs[1]["confidence"] - 0.2) < 1e-9
    assert fs[1]["confidence_raw"] == 0.8


def test_interval_hit_covers_multiline_defect():
    assert interval_hit(110, 113, {115})
    assert interval_hit(110, 113, {108})
    assert not interval_hit(110, 113, {130})


def test_prompt_requires_snippet_and_span():
    assert "evidence_snippet" in SYSTEM_V2
    assert "line_start" in SYSTEM_V2
    assert "VERBATIM" in SYSTEM_V2


# --- S4: calibration glue -------------------------------------------------

def test_calibrate_findings_overlay():
    class Fixed:
        def transform(self, c):
            return c * 0.5

    fs = [{"confidence": 0.8}]
    out = calibrate_findings(fs, Fixed())
    assert out[0]["calibrated_confidence"] == 0.4
