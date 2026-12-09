"""PR / patch-level review channel.

This module is the *productised* version of the review channel used in the
human-PR comparison experiment (1004 PRs / 492 usable cases).  The experiment
found four concrete defects in the original channel; all four are fixed here:

S1  Scope selection.  The old channel hard-capped the prompt at 2 files
    (``idx >= 2: break``).  On the 158 multi-file cases that cost 10.1
    percentage points of line-level hit rate.  Files are now ranked by change
    coverage and admitted under a character budget, with per-hunk window
    degradation instead of dropping a whole file.

S2  Real evidence binding.  The old channel only checked that a cited line
    number was inside a supplied window -- which the model can satisfy by
    copying a number printed in the left margin (unbound rate was just 0.52%).
    A finding must now quote 1-3 lines of verbatim source (``evidence_snippet``)
    and that quote is string-matched against the actual window text.

S3  Span output.  A single line number cannot express a defect spanning three
    lines.  Findings now carry ``line_start`` / ``line_end`` / ``anchor`` and
    scoring uses interval overlap.

S4  Calibration lives in :mod:`evivibe.calibration`; ``calibrate_findings``
    below is the glue used by the PR channel.

No network calls happen here -- the caller supplies the LLM response, which
keeps this module unit-testable and usable offline.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

CATEGORIES = [
    "null-guard", "boundary", "type", "async-race", "resource-cleanup",
    "error-handling", "security", "perf", "a11y", "ui-visual",
    "api-contract", "state-management", "input-validation", "i18n",
    "logic", "other",
]

SYSTEM_V2 = """You are the code reviewer inside EviVibe, an evidence-bound review
system. You are shown a bug report (the requirement) and the OLD version of the
source files that the report is about. Your job: identify the defect(s) in that
old code that explain the report, and state the fix.

Rules:
1. Only report defects that are visible in the code you were given. Do not
   speculate about code you cannot see.
2. Every finding MUST cite one exact line using the format "F<window>:<line>"
   where <line> is the line number printed in the left margin of a window.
3. Every finding MUST include "evidence_snippet": copy VERBATIM 1-3 lines of
   source from the cited window (without the line-number prefix). Do not
   paraphrase, do not invent. This quote is checked against the source text;
   a mismatch invalidates the finding.
4. Give "line_start" and "line_end" for the full range the defect spans (they
   may be equal), and "anchor" = the function/variable/component name.
5. Categorise each finding with exactly one label from:
   null-guard, boundary, type, async-race, resource-cleanup, error-handling,
   security, perf, a11y, ui-visual, api-contract, state-management,
   input-validation, i18n, logic, other
6. confidence is your own probability (0-1) that a maintainer would accept
   this finding as the cause of the reported behaviour.
7. Output ONLY JSON:
{"findings":[{"file":"<path>","line_start":<int>,"line_end":<int>,
  "anchor":"<symbol>","category":"<label>","severity":"info|minor|major|critical",
  "title":"<short>","detail":"<why the old code is wrong>",
  "suggestion":"<what to change>","evidence":"F1:137",
  "evidence_snippet":"<verbatim source line(s)>","confidence":0.0}],
 "rationale":"<one short paragraph>"}
Report at most 4 findings, most likely first. If the old code looks correct,
return {"findings":[],"rationale":"..."}.
"""

# Legacy prompt, kept so the pre-optimisation baseline stays reproducible.
SYSTEM_V1 = """You are the code reviewer inside EviVibe, an evidence-bound review
system. You are shown a bug report (the requirement) and the OLD version of the
source files that the report is about. Your job: identify the defect(s) in that
old code that explain the report, and state the fix.

Rules:
1. Only report defects that are visible in the code you were given.
2. Every finding MUST cite one exact line using the format "F<window>:<line>".
3. Categorise with exactly one label from: null-guard, boundary, type,
   async-race, resource-cleanup, error-handling, security, perf, a11y,
   ui-visual, api-contract, state-management, input-validation, i18n,
   logic, other
4. confidence is your own calibrated probability (0-1) that a maintainer would
   accept this finding as the cause of the reported behaviour.
5. Output ONLY JSON:
{"findings":[{"file":"<path>","line":<int>,"category":"<label>",
  "severity":"info|minor|major|critical","title":"<short>",
  "detail":"<why the old code is wrong>","suggestion":"<what to change>",
  "evidence":"F1:137","confidence":0.0}],
 "rationale":"<one short paragraph>"}
Report at most 4 findings, most likely first. If the old code looks correct,
return {"findings":[],"rationale":"..."}.
"""

LINE_PREFIX = re.compile(r"^\s*(\d+)\|\s?(.*)$")
CITE = re.compile(r"F(\d+):(\d+)")
CONF_FACTOR = 0.25


@dataclass
class Window:
    tag: str
    path: str
    start: int
    end: int
    text: str
    raw_lines: dict[int, str] = field(default_factory=dict)
    degraded: bool = False

    @property
    def n_lines(self) -> int:
        return self.end - self.start + 1


def parse_window_text(text: str) -> dict[int, str]:
    """Recover ``{line_no: source}`` from the numbered window rendering."""
    out: dict[int, str] = {}
    for ln in (text or "").splitlines():
        m = LINE_PREFIX.match(ln)
        if m:
            out[int(m.group(1))] = m.group(2)
    return out


def _norm(s: str) -> str:
    """Whitespace-insensitive, case-insensitive comparison for verbatim quotes."""
    s = re.sub(r"^\s*\d+\|\s?", "", s or "", flags=re.M)
    return re.sub(r"\s+", "", s).lower()


def _file_weight(f: dict) -> tuple[int, int]:
    """Change coverage: removed lines first, then number of hunks."""
    removed = sum(len(h.get("removed") or []) for h in f.get("hunks") or [])
    return removed, len(f.get("hunks") or [])


def _render(raw_lines: dict[int, str], numbers: Iterable[int]) -> str:
    return "\n".join(f"{n:5d}| {raw_lines[n]}" for n in numbers if n in raw_lines)


def _merge_spans(spans: list[tuple[int, int]], gap: int = 4) -> list[tuple[int, int]]:
    spans = sorted(spans)
    out: list[tuple[int, int]] = []
    for s, e in spans:
        if out and s <= out[-1][1] + gap:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def _degrade(f: dict, ch: dict, pad: int) -> tuple[str, dict[int, str], int, int]:
    """Shrink a +/-45-line window to the changed hunks +/- ``pad`` lines."""
    raw = parse_window_text(ch["text"])
    lo, hi = ch["start"], ch["end"]
    spans = []
    for h in f.get("hunks") or []:
        s = max(lo, h["old_start"] - pad)
        e = min(hi, h["old_start"] + max(h.get("old_len") or 1, 1) + pad)
        if s <= e:
            spans.append((s, e))
    if not spans:
        return ch["text"], raw, lo, hi
    spans = _merge_spans(spans)
    numbers = [n for s, e in spans for n in range(s, e + 1)]
    return _render(raw, numbers), raw, numbers[0], numbers[-1]


def build_review_prompt(case: dict, char_budget: int = 24000,
                        max_files: int = 8, degrade_pad: int = 15,
                        issue_chars: int = 1500) -> tuple[str, list[Window]]:
    """Compose the reviewer prompt under a *character budget*, not a file cap.

    Files are ranked by change coverage so that when the budget runs out the
    most-edited files are still present.  A file is never dropped wholesale:
    oversized windows are degraded to hunk +/- ``degrade_pad`` lines first.
    """
    lines = [f"BUG REPORT: {case.get('issue', {}).get('title', '')}"]
    body = (case.get("issue", {}).get("body") or "").strip()
    if body:
        lines.append(body[:issue_chars])
    lines.append("")
    lines.append("OLD SOURCE (this is the version that still has the problem):")

    files = [f for f in case.get("files", [])
             if not f.get("is_test") and f.get("fetch_ok")]
    files.sort(key=_file_weight, reverse=True)

    used = len("\n".join(lines))
    windows: list[Window] = []
    for f in files[:max_files]:
        for ch in f.get("chunks") or []:
            if used >= char_budget:
                break
            text = ch["text"]
            raw = parse_window_text(text)
            s, e = ch["start"], ch["end"]
            degraded = False
            if used + len(text) + 120 > char_budget:
                text, raw, s, e = _degrade(f, ch, degrade_pad)
                degraded = True
            if used + len(text) + 120 > char_budget:
                # last resort: truncate the window itself, keep the head
                room = max(400, char_budget - used - 120)
                kept = [n for n in sorted(raw) if n <= s + max(1, room // 55)]
                text = _render(raw, kept)
                e = kept[-1] if kept else e
                degraded = True
            if not text.strip():
                continue
            tag = f"F{len(windows) + 1}"
            lines.append("")
            lines.append(f"--- {f['path']}  [{tag} lines {s}-{e}]"
                         + ("  [degraded]" if degraded else ""))
            lines.append(text)
            windows.append(Window(tag=tag, path=f["path"], start=s, end=e,
                                  text=text, raw_lines=raw, degraded=degraded))
            used += len(text) + 120
    return "\n".join(lines), windows


def verify_binding(finding: dict, windows: list[Window]) -> tuple[bool, str]:
    """A finding is bound only if its citation resolves AND its quoted source
    text actually appears near the cited line in the supplied window."""
    ev = str(finding.get("evidence") or "")
    m = CITE.search(ev)
    if not m:
        return False, "no_citation"
    tag, ln = "F" + m.group(1), int(m.group(2))
    w = next((x for x in windows if x.tag == tag), None)
    if w is None:
        return False, "unknown_window"
    if not (w.start <= ln <= w.end):
        return False, "line_out_of_window"
    if str(finding.get("file") or "") and not _path_compatible(
            str(finding["file"]), w.path):
        return False, "file_mismatch"
    snippet = finding.get("evidence_snippet") or ""
    if len(_norm(snippet)) < 4:
        return False, "missing_snippet"
    near = "\n".join(w.raw_lines.get(n, "")
                     for n in range(max(w.start, ln - 3), min(w.end, ln + 3) + 1))
    if _norm(snippet) not in _norm(near):
        return False, "snippet_mismatch"
    return True, "ok"


def _path_compatible(a: str, b: str) -> bool:
    a, b = a.replace("\\", "/"), b.replace("\\", "/")
    return a == b or a.endswith("/" + b) or b.endswith("/" + a) or \
        a.split("/")[-1] == b.split("/")[-1]


def interval_hit(start: int, end: int, removed_lines: Iterable[int],
                 slack: int = 3) -> bool:
    """True if a removed line falls inside [start-slack, end+slack]."""
    lo, hi = min(start, end) - slack, max(start, end) + slack
    return any(lo <= ln <= hi for ln in removed_lines)


def parse_findings(parsed: dict, windows: list[Window],
                   conf_factor: float = CONF_FACTOR) -> list[dict]:
    """Normalise an LLM response into findings, applying S2 + S3."""
    out: list[dict] = []
    for f in (parsed.get("findings") or [])[:4]:
        try:
            start = int(f.get("line_start") or f.get("line") or 0)
            end = int(f.get("line_end") or start or 0)
        except (TypeError, ValueError):
            start = end = 0
        if end < start:
            start, end = end, start
        cat = str(f.get("category") or "other")
        if cat not in CATEGORIES:
            cat = "other"
        item = {
            "file": str(f.get("file") or ""),
            "line": start,                 # backwards-compatible with the aligner
            "line_start": start,
            "line_end": end,
            "anchor": str(f.get("anchor") or "")[:80],
            "category": cat,
            "severity": str(f.get("severity") or "minor"),
            "title": str(f.get("title") or "")[:160],
            "detail": str(f.get("detail") or "")[:600],
            "suggestion": str(f.get("suggestion") or "")[:600],
            "evidence": str(f.get("evidence") or ""),
            "evidence_snippet": str(f.get("evidence_snippet") or "")[:400],
        }
        bound, reason = verify_binding(item, windows)
        conf = max(0.0, min(1.0, float(f.get("confidence") or 0.0)))
        item.update({
            "bound": bound,
            "bind_reason": reason,
            "confidence_raw": conf,
            "confidence": conf if bound else conf * conf_factor,
        })
        out.append(item)
    return out


def calibrate_findings(findings: list[dict], calibrator: Any) -> list[dict]:
    """Attach ``calibrated_confidence`` using a fitted ConfidenceCalibrator."""
    for f in findings:
        try:
            f["calibrated_confidence"] = round(
                float(calibrator.transform(f["confidence"])), 4)
        except Exception:  # noqa: BLE001 - calibration is an optional overlay
            f["calibrated_confidence"] = f["confidence"]
    return findings


def scope_stats(case: dict, windows: list[Window]) -> dict:
    """Audit helper: how much of the changed surface the reviewer actually saw."""
    all_files = [f for f in case.get("files", [])
                 if not f.get("is_test") and f.get("fetch_ok")]
    covered = {w.path for w in windows}
    return {
        "n_source_files": len(all_files),
        "n_files_shown": len(covered),
        "n_windows": len(windows),
        "n_degraded": sum(1 for w in windows if w.degraded),
        "n_lines_shown": sum(w.n_lines for w in windows),
        "covered_all": len(covered) == len(all_files),
    }
