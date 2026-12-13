"""Objective interaction-accessibility probe over the submitted UI sources.

The ``ux`` dimension used to be observable only when a work happened to ship
``runtime_trace.json`` with screenshots and DOM snapshots.  Its evidence kinds
(``task_log`` / ``dom`` / ``screenshot``) describe *paperwork*, not interaction
quality, and a clean-run placeholder then awarded 100 for merely having that
paperwork.  A work with no trace got no ux score at all, even when its markup
was plainly inspectable.

This analyzer derives verifiable signals from the UI sources themselves and
emits ordinary evidence-bound findings, so ux is scored from what the code
actually provides: accessible names, form labels, viewport declaration,
keyboard support and status feedback.  Checks are structural (HTMLParser over
tags/attributes, plus a small masked-token scan for keyboard listeners), so a
mention of "aria-label" inside a string or a comment is not mistaken for one.

The evidence kind ``interaction_scan`` is *material*, not behavioural: it says
what the submitted code makes available, not that a human found the interface
pleasant to use.  No dimension is inflated by inventing an observation.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from html.parser import HTMLParser
from typing import Dict, List, Tuple

from ..schema import Evidence, Finding
from . import scope

_UI_EXT = {".html", ".htm", ".vue", ".jsx", ".tsx", ".js", ".ts", ".py"}
_MAX_FILES = 400
_MAX_BYTES = 1_500_000

_INTERACTIVE = {"button", "input", "select", "textarea", "a"}
_NAMED_BY_ATTR = ("aria-label", "aria-labelledby", "title", "placeholder",
                  "alt")
_FEEDBACK_RE = re.compile(
    r"(?:aria-live|aria-busy|role\s*=\s*[\"']?(?:alert|status)|"
    r"\bdisabled\b)", re.I)
_KEY_LISTENER_RE = re.compile(
    r"addEventListener\s*\(\s*[\"'](?:key(?:down|up|press))[\"']|"
    r"onkey(?:down|up|press)\s*=", re.I)


class _TagCollector(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags: List[Tuple[str, Dict[str, str]]] = []
        self.text_stack: List[str] = []
        self.named_by_text = 0

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        self.tags.append((tag.lower(), a))
        if tag.lower() in _INTERACTIVE:
            self.text_stack.append("")

    def handle_endtag(self, tag):
        if tag.lower() in _INTERACTIVE and self.text_stack:
            text = self.text_stack.pop().strip()
            if text:
                self.named_by_text += 1

    def handle_data(self, data):
        if self.text_stack:
            self.text_stack[-1] += data


def _ui_files(work_dir: str) -> List[str]:
    out: List[str] = []
    total = 0
    for root, dirs, files in os.walk(work_dir):
        dirs[:] = scope.prune(dirs)
        for name in sorted(files):
            if os.path.splitext(name)[1].lower() not in _UI_EXT:
                continue
            path = os.path.join(root, name)
            if not scope.in_scope(work_dir, path):
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            if total + size > _MAX_BYTES or len(out) >= _MAX_FILES:
                return out
            total += size
            out.append(path)
    return out


def _mask_js(line: str) -> str:
    """Blank string literals and // comments before looking for listeners."""
    buf = list(line)
    n = len(line)
    i = 0
    while i < n:
        c = line[i]
        if c in "\"'`":
            q = c
            j = i + 1
            while j < n:
                if line[j] == "\\":
                    j += 2
                    continue
                if line[j] in (q, "\n"):
                    break
                j += 1
            for k in range(i, min(j + 1, n)):
                if buf[k] != "\n":
                    buf[k] = " "
            i = min(j + 1, n)
            continue
        if c == "/" and i + 1 < n and line[i + 1] == "/":
            for k in range(i, n):
                if buf[k] != "\n":
                    buf[k] = " "
            break
        i += 1
    return "".join(buf)


def _py_html_fragments(text: str) -> List[str]:
    """HTML templates embedded in Python string literals (e.g. Flask pages)."""
    import io
    import tokenize
    names = {v: k for k, v in vars(tokenize).items()
             if k.isupper() and isinstance(v, int)}
    out: List[str] = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if (tok.type == tokenize.STRING
                    or names.get(tok.type, "").startswith("FSTRING")):
                s = tok.string
                if "<" in s and ">" in s:
                    out.append(s)
    except (tokenize.TokenError, IndentationError, SyntaxError,
            ValueError, IndexError):
        return out
    return out


def _collect(paths: List[str]) -> Dict:
    tags: List[Tuple[str, Dict[str, str]]] = []
    labelled_for = set()
    named_by_text = 0
    feedback_hits = 0
    key_listener_hits = 0
    files_with_ui = 0
    ui_text: List[str] = []

    for path in paths:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        ext = os.path.splitext(path)[1].lower()
        fragments = (_py_html_fragments(text) if ext == ".py" else [text])
        for frag in fragments:
            ui_text.append(frag)
            parser = _TagCollector()
            try:
                parser.feed(frag)
            except Exception:
                pass
            if parser.tags:
                files_with_ui += 1
            tags.extend(parser.tags)
            named_by_text += parser.named_by_text
            for tag, attrs in parser.tags:
                if tag == "label" and attrs.get("for"):
                    labelled_for.add(attrs["for"])
        if ext in {".js", ".ts", ".jsx", ".tsx"}:
            for line in text.splitlines():
                if _KEY_LISTENER_RE.search(_mask_js(line)):
                    key_listener_hits += 1

    feedback_hits = len(_FEEDBACK_RE.findall("\n".join(ui_text)))

    interactive = [(t, a) for t, a in tags if t in _INTERACTIVE
                   and not (t == "input" and a.get("type", "").lower()
                            in {"hidden", "submit"})]
    named = 0
    for tag, attrs in interactive:
        if any(attrs.get(k) for k in _NAMED_BY_ATTR):
            named += 1
        elif attrs.get("id") and attrs["id"] in labelled_for:
            named += 1
    named = min(named + named_by_text, len(interactive))

    inputs = [(t, a) for t, a in interactive if t == "input"]
    labelled_inputs = sum(
        1 for _t, a in inputs
        if any(a.get(k) for k in ("aria-label", "aria-labelledby"))
        or (a.get("id") and a["id"] in labelled_for))
    has_viewport = any(t == "meta" and a.get("name", "").lower() == "viewport"
                       for t, a in tags)
    has_button = any(t == "button" for t, _a in interactive)
    has_keyboard = bool(key_listener_hits) or has_button or any(
        a.get("tabindex") for _t, a in interactive)

    return {
        "ui_files": files_with_ui,
        "interactive_controls": len(interactive),
        "named_controls": named,
        "inputs": len(inputs),
        "labelled_inputs": labelled_inputs,
        "has_viewport": has_viewport,
        "has_keyboard": has_keyboard,
        "has_feedback": bool(feedback_hits),
        "key_listener_hits": key_listener_hits,
        "tag_counts": dict(Counter(t for t, _a in tags).most_common(12)),
    }


def probe_interaction(work_dir: str,
                      cfg: Dict | None = None) -> Tuple[List[Evidence], List[Finding]]:
    """Return evidence and evidence-bound findings for the ux dimension."""
    paths = _ui_files(work_dir)
    if not paths:
        return [], []
    stats = _collect(paths)
    if stats["interactive_controls"] == 0:
        return [], []

    checks = []

    def check(name: str, passed: bool, severity: str, title: str,
              detail: str) -> None:
        checks.append((name, passed, severity, title, detail))

    n = stats["interactive_controls"]
    ratio = stats["named_controls"] / n if n else 0.0
    check("accessible_names", ratio >= 0.5, "minor",
          "部分交互控件缺少可访问名称",
          f"{n} 个交互控件中只有 {stats['named_controls']} 个带 aria-label、"
          "关联 label 或可见文本；屏幕阅读器与键盘用户难以分辨用途。")
    if stats["inputs"]:
        check("form_labels",
              stats["labelled_inputs"] >= stats["inputs"] * 0.5, "major",
              "表单输入缺少标签关联",
              f"{stats['inputs']} 个输入控件中只有 {stats['labelled_inputs']} 个"
              "带 label for 或 aria-label。")
    check("viewport", stats["has_viewport"], "minor",
          "未声明移动端 viewport",
          "源码中没有 meta name=viewport，移动宽度下布局无法自适应。")
    check("keyboard", stats["has_keyboard"], "minor",
          "缺少键盘操作支持",
          "未发现原生 button、tabindex 或 keydown/keyup 监听，"
          "交互可能只能靠鼠标完成。")
    check("status_feedback", stats["has_feedback"], "minor",
          "缺少状态反馈机制",
          "未发现 aria-live、role=alert、aria-busy 或 disabled 状态，"
          "加载与出错时用户得不到明确提示。")

    evidence: List[Evidence] = []
    findings: List[Finding] = []
    ev = Evidence(
        kind="interaction_scan", source="interaction_probe",
        summary=f"交互可及性检查：{stats['ui_files']} 个界面文件、"
                f"{n} 个交互控件、{sum(1 for c in checks if c[1])}/{len(checks)} 项通过",
        payload={"probe": "interaction_accessibility", **stats,
                 "checks": [{"name": c[0], "passed": c[1]} for c in checks]})
    evidence.append(ev)

    failed = [c for c in checks if not c[1]]
    if failed:
        for name, _passed, severity, title, detail in failed:
            findings.append(Finding(
                dimension="ux", severity=severity, title=title,
                detail=detail, evidence_ids=[ev.id],
                confidence=0.75, reviewer="interaction_probe"))
    else:
        # A completed check with no missing signal is worth recording; the
        # info-level penalty keeps it from masquerading as a perfect ux score.
        findings.append(Finding(
            dimension="ux", severity="info",
            title=f"交互可及性检查完成：{len(checks)} 项均有对应实现",
            detail="检查覆盖可访问名称、表单标签、viewport、键盘操作与状态反馈；"
                   "这是源码材料层面的检查，不等同于真人试用体验。",
            evidence_ids=[ev.id], confidence=0.6,
            reviewer="interaction_probe"))
    return evidence, findings
