"""Regression tests for the embedded GUI page."""

import re
import shutil
import subprocess

from evivibe.gui import _PAGE, _should_auto_static


def _inline_js():
    blocks = re.findall(r"<script>(.*?)</script>", _PAGE, re.S)
    assert blocks, "GUI page has no <script> block"
    return "\n".join(blocks)


def _has_raw_newline_in_js_string(js):
    """Detect a literal newline inside a single/double quoted JS string."""
    state = "code"
    i = 0
    while i < len(js):
        ch = js[i]
        nxt = js[i + 1] if i + 1 < len(js) else ""
        if state == "code":
            if ch == "/" and nxt == "/":
                state, i = "line_comment", i + 2
                continue
            if ch == "/" and nxt == "*":
                state, i = "block_comment", i + 2
                continue
            if ch == "'":
                state = "single"
            elif ch == '"':
                state = "double"
            elif ch == "`":
                state = "template"
        elif state == "line_comment":
            if ch == "\n":
                state = "code"
        elif state == "block_comment":
            if ch == "*" and nxt == "/":
                state, i = "code", i + 2
                continue
        else:
            if ch == "\\":
                i += 2
                continue
            closing = {"single": "'", "double": '"', "template": "`"}[state]
            if ch == closing:
                state = "code"
            elif ch == "\n" and state != "template":
                return True
        i += 1
    return False


def test_inline_javascript_has_no_raw_newline_inside_quotes():
    js = _inline_js()
    assert not _has_raw_newline_in_js_string(js), (
        "raw newline inside JS string literal"
    )


def test_inline_javascript_passes_node_check(tmp_path):
    js = _inline_js()
    node = shutil.which("node")
    if not node:
        return
    path = tmp_path / "evivibe-page.js"
    path.write_text(js, encoding="utf-8")
    result = subprocess.run(
        [node, "--check", str(path)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_auto_static_without_runtime_trace(tmp_path):
    assert _should_auto_static(str(tmp_path), False) is True
    assert _should_auto_static(str(tmp_path), True) is False
    (tmp_path / "runtime_trace.json").write_text("{}", encoding="utf-8")
    # An empty / differently-shaped trace carries no runtime evidence; it must
    # not force full mode and zero the work for missing boot records.
    assert _should_auto_static(str(tmp_path), False) is True
    (tmp_path / "runtime_trace.json").write_text(
        '{"boot": {"ok": true}, "tasks": []}', encoding="utf-8")
    assert _should_auto_static(str(tmp_path), False) is False


def test_page_has_dark_theme_toggle_and_glass_brand():
    assert 'data-theme="dark"' in _PAGE
    assert 'id="theme-toggle"' in _PAGE
    assert "brand-mark" in _PAGE
    assert "toggleTheme" in _inline_js()


def test_page_has_oj_editor_controls():
    for token in ("pl-gutter", "pl-highlight", "pl-active-line", "pl-caret",
                  "insertIndentNewline", "indentSelection", "autoPair",
                  "highlightPython", "Ctrl"):
        assert token in _PAGE, "missing OJ editor control: %s" % token


def test_challenge_bank_expanded_to_24():
    from evivibe.practice import challenges

    items = challenges.all_challenges()
    assert len(items) >= 24
    ids = [c.id for c in items]
    assert len(ids) == len(set(ids)), "duplicate challenge id"
    for c in items:
        assert c.vulnerable.strip(), "%s has no vulnerable original" % c.id
