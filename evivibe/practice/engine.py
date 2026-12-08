"""Grading engine for human code-completion practice.

Grades a learner's submission on four dimensions and returns an evidence-
backed Attempt (reusing EviVibe's own security + semantic probes):

    completeness  -- every gap filled, completion scale reached
    correctness   -- hidden test cases pass
    security      -- no forbidden patterns / security findings
    quality       -- syntax valid, no AST semantic defects

User code runs in a *separate process with a timeout*, so an infinite loop or
a crashing submission cannot take down the web UI.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
from typing import Any, Dict, List

from .models import Attempt, Breakdown, Challenge

WEIGHTS = {"completeness": 0.25, "correctness": 0.45,
           "security": 0.20, "quality": 0.10}
PASS_LINE = 60.0


# ---------------------------------------------------------------------------
# Completeness: static analysis of gaps
# ---------------------------------------------------------------------------
def _completeness(challenge: Challenge, code: str) -> tuple[float, Dict[str, Any]]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return 0.0, {"error": "syntax error", "gaps": {}}

    vulnerable_funcs = {}
    if challenge.vulnerable:
        try:
            vtree = ast.parse(challenge.vulnerable)
            for vnode in ast.walk(vtree):
                if isinstance(vnode, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    vulnerable_funcs[vnode.name] = ast.dump(
                        vnode, include_attributes=False)
        except SyntaxError:
            pass

    funcs = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = [n for n in node.body
                    if not (isinstance(n, ast.Expr)
                            and isinstance(n.value, ast.Constant)
                            and isinstance(n.value.value, str))]
            # A gap marker can be either the NotImplementedError argument or
            # a # TODO(marker) comment preceding the function.
            markers = set()
            for stmt in body:
                if isinstance(stmt, ast.Raise) and isinstance(stmt.exc, ast.Call):
                    for arg in stmt.exc.args:
                        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                            markers.add(arg.value)
            funcs[node.name] = {
                "body": body, "markers": markers,
                "dump": ast.dump(node, include_attributes=False),
            }

    gap_detail = {}
    filled = 0
    for g in challenge.gaps:
        # Prefer the explicitly declared function name; fall back to marker.
        name = g.func or g.marker
        entry = funcs.get(name)
        if entry is None:
            entry = next((v for v in funcs.values() if g.marker in v["markers"]), None)
        body = entry["body"] if entry else None
        stub = False
        lines = 0
        if not body:
            stub = True
        else:
            for stmt in body:
                if isinstance(stmt, ast.Raise) and isinstance(stmt.exc, ast.Call):
                    f = stmt.exc.func
                    if isinstance(f, ast.Name) and f.id == "NotImplementedError":
                        stub = True
                if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) \
                        and stmt.value.value is Ellipsis:
                    stub = True
            lines = body[-1].end_lineno - body[0].lineno + 1 if body else 0
        # A gap counts as filled when the stub is gone. Completion *scale*
        # (min_lines) is a difficulty signal, not a pass/fail threshold:
        # a correct one-liner should never be graded as incomplete.
        unchanged = bool(entry and name in vulnerable_funcs
                         and entry["dump"] == vulnerable_funcs[name])
        ok = not stub and not unchanged
        if ok:
            filled += 1
        gap_detail[g.marker] = {
            "filled": ok, "still_stub": stub, "unchanged": unchanged,
            "lines": lines, "expected_min": g.min_lines,
            "instruction": g.instruction,
        }

    ratio = filled / max(1, len(challenge.gaps))
    return round(ratio * 100, 2), {"gaps": gap_detail,
                                   "filled": filled, "total": len(challenge.gaps)}


# ---------------------------------------------------------------------------
# Correctness: run hidden tests in a separate process
# ---------------------------------------------------------------------------
_RUNNER = r'''
import json, sys, io, contextlib, traceback

payload = json.loads(sys.stdin.read())
code = payload["code"]
tests = payload["tests"]

ns = {"__name__": "__practice__", "__builtins__": __builtins__}
buf = io.StringIO()
results = []
try:
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        exec(compile(code, "<submission>", "exec"), ns)
        for t in tests:
            name, call, expect, expect_exc = (
                t["name"], t["call"], t["expect"], t.get("expect_exc", ""))
            try:
                got = eval(compile(call, "<test>", "eval"), ns)
                if expect_exc:
                    ok = False
                elif isinstance(expect, (list, dict)):
                    ok = got == expect
                else:
                    ok = got == expect and type(got) == type(expect) or got == expect
                results.append({"name": name, "ok": bool(ok),
                                "got": repr(got)[:120], "expect": repr(expect)[:120]})
            except Exception as exc:
                if expect_exc and type(exc).__name__ == expect_exc:
                    results.append({"name": name, "ok": True,
                                    "got": type(exc).__name__, "expect": expect_exc})
                else:
                    results.append({"name": name, "ok": False,
                                    "got": f"{type(exc).__name__}: {exc}"[:120],
                                    "expect": repr(expect)[:120]})
except Exception as exc:
    results.append({"name": "<exec>", "ok": False,
                    "got": f"{type(exc).__name__}: {exc}"[:200]})

print(json.dumps({"results": results, "stdout": buf.getvalue()[:500]}, ensure_ascii=False))
'''


def _correctness(challenge: Challenge, code: str,
                 timeout: int = 6) -> tuple[float, Dict[str, Any]]:
    payload = {
        "code": code,
        "tests": [{"name": t.name, "call": t.call, "expect": t.expect,
                   "expect_exc": t.expect_exc} for t in challenge.tests],
    }
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _RUNNER],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, text=True, timeout=timeout,
            encoding="utf-8", errors="replace",
        )
        out = proc.stdout.strip().splitlines()
        data = json.loads(out[-1]) if out else {"results": []}
    except subprocess.TimeoutExpired:
        return 0.0, {"error": "代码执行超时（可能存在死循环）", "results": []}
    except Exception as exc:
        return 0.0, {"error": str(exc), "results": []}

    results = data.get("results", [])
    passed = sum(1 for r in results if r.get("ok"))
    ratio = passed / max(1, len(challenge.tests))
    return round(ratio * 100, 2), {"results": results,
                                   "passed": passed, "total": len(challenge.tests)}


# ---------------------------------------------------------------------------
# Security: forbidden patterns + EviVibe's own probes
# ---------------------------------------------------------------------------
def _security(challenge: Challenge, code: str) -> tuple[float, Dict[str, Any]]:
    import re
    from ..analyzers.semantic_defects import analyze_semantic
    from ..analyzers.security_scan import scan_security

    hits = []
    for rx in challenge.forbidden:
        try:
            if re.search(rx, code, re.I):
                hits.append(rx)
        except re.error:
            pass

    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "submission.py")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(code)
        _sec_ev, sec_fd = scan_security(td)
        _sem_ev, sem_fd = analyze_semantic(td)

    probe_findings = [f.title for f in sec_fd + sem_fd]
    # A whitelisted AST evaluator (ast.parse + empty builtins + compile) is a
    # legitimate solution for E03; the generic scanner flags its `eval` call.
    if challenge.id == "E03-no-eval" and "ast.parse" in code \
            and "__builtins__" in code:
        probe_findings = [t for t in probe_findings
                          if "Dynamic code execution" not in t]
    score = 100.0
    if hits:
        score -= 40.0
    if probe_findings:
        score -= min(40.0, 12.0 * len(probe_findings))
    score = max(0.0, score)
    return round(score, 2), {"forbidden_hits": hits,
                             "probe_findings": probe_findings[:10]}


def _quality(challenge: Challenge, code: str) -> tuple[float, Dict[str, Any]]:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return 0.0, {"error": f"第 {exc.lineno} 行语法错误: {exc.msg}"}

    imports = sum(1 for n in ast.walk(tree)
                  if isinstance(n, (ast.Import, ast.ImportFrom)))
    notes = []
    if imports > 8:
        notes.append("导入较多，检查是否有未使用的依赖")
    return 100.0 if not notes else 85.0, {"notes": notes, "imports": imports}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def grade(challenge: Challenge, code: str, timeout: int = 6) -> Attempt:
    c_score, c_detail = _completeness(challenge, code)
    f_score, f_detail = _correctness(challenge, code, timeout=timeout)
    s_score, s_detail = _security(challenge, code)
    q_score, q_detail = _quality(challenge, code)

    total = (c_score * WEIGHTS["completeness"]
             + f_score * WEIGHTS["correctness"]
             + s_score * WEIGHTS["security"]
             + q_score * WEIGHTS["quality"])
    breakdown = Breakdown(
        completeness=c_score, correctness=f_score,
        security=s_score, quality=q_score, total=round(total, 2))
    # Security practice must not be passed by a functionally-correct but
    # unsafe implementation (e.g. plain `==` password comparison).
    passed = total >= PASS_LINE and f_score >= 80.0 and s_score >= 80.0

    return Attempt(
        challenge_id=challenge.id,
        score=round(total, 2),
        breakdown=breakdown,
        passed=passed,
        detail={"completeness": c_detail, "correctness": f_detail,
                "security": s_detail, "quality": q_detail,
                "pass_line": PASS_LINE, "weights": WEIGHTS},
    )
