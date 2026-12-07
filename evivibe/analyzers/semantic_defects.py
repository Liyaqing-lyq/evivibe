"""AST-based semantic defect probes.

Complements the regex-based security scan and the code-metrics analyzer by
finding *structural* bug patterns that real human projects hit in their
bug-fix commits: mutable defaults, swallowed exceptions, identity-comparison
mistakes, late-binding closures, unmanaged resources, and more.

Every finding carries a precise file:line location, which is what lets the
git-history benchmark measure line-level recall at all.
"""

from __future__ import annotations

import ast
import os
from typing import Dict, List, Tuple

from ..schema import Evidence, Finding

_SOURCE_EXT = {".py"}
_SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__",
              "build", "dist", "migrations"}


def _source_files(work_path: str) -> List[str]:
    out: List[str] = []
    for root, dirs, files in os.walk(work_path):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for name in sorted(files):
            if os.path.splitext(name)[1].lower() in _SOURCE_EXT:
                out.append(os.path.join(root, name))
    return out


class _Visitor(ast.NodeVisitor):
    def __init__(self, rel: str):
        self.rel = rel
        self.hits: List[Tuple[str, int, str, str]] = []  # code,line,title,detail

    def _add(self, node: ast.AST, code: str, title: str, detail: str) -> None:
        self.hits.append((code, getattr(node, "lineno", 0), title, detail))

    # -- mutable default arguments ----------------------------------------
    def visit_FunctionDef(self, node):
        self._check_defaults(node)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node):
        self._check_defaults(node)
        self.generic_visit(node)

    def _check_defaults(self, node) -> None:
        args = list(node.args.args) + list(node.args.kwonlyargs)
        defaults = list(node.args.defaults) + list(node.args.kw_defaults)
        # positional defaults align to the tail of positional args
        pos = list(node.args.args)
        pos_defaults = list(node.args.defaults)
        if pos_defaults:
            for arg, default in zip(pos[-len(pos_defaults):], pos_defaults):
                if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                    self._add(default, "mutable-default",
                              f"Mutable default argument `{arg.arg}`",
                              f"`{arg.arg}={type(default).__name__}()` is "
                              "shared across all calls; use None + a local.")
                elif isinstance(default, ast.Call):
                    pass
        # keyword-only defaults are positional-aligned
        for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults):
            if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                self._add(default, "mutable-default",
                          f"Mutable default argument `{arg.arg}`",
                          "`None` + local copy is safer.")

    # -- swallowed exceptions ---------------------------------------------
    def visit_ExceptHandler(self, node):
        body = node.body
        if len(body) == 1 and isinstance(body[0], ast.Pass):
            label = "bare-except" if node.type is None else "swallowed-exception"
            exc = "bare except" if node.type is None else "except ..."
            self._add(node, label, f"Silently swallowed exception ({exc})",
                      "An empty except body hides failures and makes "
                      "debugging production issues very hard.")
        self.generic_visit(node)

    # -- identity vs equality ---------------------------------------------
    def visit_Compare(self, node):
        for op, comp in zip(node.ops, node.comparators):
            if isinstance(op, (ast.Eq, ast.NotEq)):
                neg = isinstance(op, ast.NotEq)
                if isinstance(comp, ast.Constant) and comp.value is None:
                    self._add(node, "none-comparison",
                              "Use `is` / `is not` for None",
                              "`%s None` should be `%s None`."
                              % ("!=" if neg else "==",
                                 "is not" if neg else "is"))
                elif isinstance(comp, ast.Constant) and isinstance(comp.value, bool):
                    self._add(node, "bool-comparison",
                              "Redundant comparison to bool literal",
                              "Comparing directly to True/False is usually "
                              "a logic mistake; use the value directly.")
                elif isinstance(comp, ast.Call) and isinstance(comp.func, ast.Name) \
                        and comp.func.id == "type" and len(node.comparators) == 1:
                    self._add(node, "type-comparison",
                              "Use `isinstance()` instead of `type() ==`",
                              "Direct type equality ignores subclasses.")
        self.generic_visit(node)

    # -- assert used for runtime validation --------------------------------
    def visit_Assert(self, node):
        self._add(node, "runtime-assert",
                  "`assert` used for runtime validation",
                  "Assertions are removed with `python -O`; validate inputs "
                  "with an explicit check and exception.")
        self.generic_visit(node)

    # -- late-binding closure ---------------------------------------------
    def visit_For(self, node):
        for child in ast.walk(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                free = set()
                for sub in ast.walk(child):
                    if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                        free.add(sub.id)
                bound = {t.id for t in ([node.target] if isinstance(node.target, ast.Name)
                                        else [])}
                if bound & free:
                    self._add(child, "late-binding",
                              "Loop variable captured by nested function",
                              "The closure will see the loop's final value; "
                              "bind it with a default argument.")
                break
        self.generic_visit(node)

    # -- open() without context manager ------------------------------------
    def visit_Call(self, node):
        if isinstance(node.func, ast.Name) and node.func.id == "open":
            parent = getattr(node, "_parent", None)
            # heuristic: report unless directly inside a `with`
            # (we compute containment in analyze_code below)
            self._add(node, "open-no-with",
                      "`open()` outside a context manager",
                      "Files may stay unclosed on exceptions; prefer `with`.")
        self.generic_visit(node)


def analyze_semantic(work_path: str, cfg: Dict | None = None) -> Tuple[List[Evidence], List[Finding]]:
    evidence: List[Evidence] = []
    findings: List[Finding] = []
    by_code: Dict[str, List[dict]] = {}

    for path in _source_files(work_path):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                tree = ast.parse(fh.read())
        except (OSError, SyntaxError, ValueError) as exc:
            rel = os.path.relpath(path, work_path).replace("\\", "/")
            if isinstance(exc, SyntaxError):
                ev = Evidence(
                    kind="semantic_scan", source="semantic_defects",
                    summary=f"Syntax error in {rel} line {exc.lineno}: {exc.msg}",
                    payload={"code": "syntax-error",
                             "locations": [f"{rel}:{exc.lineno}"]})
                evidence.append(ev)
                findings.append(Finding(
                    dimension="reliability", severity="critical",
                    title=f"Syntax error in {rel}",
                    detail=exc.msg, evidence_ids=[ev.id], confidence=0.95,
                    reviewer="semantic_defects"))
            continue

        rel = os.path.relpath(path, work_path).replace("\\", "/")
        visitor = _Visitor(rel)
        visitor.visit(tree)

        # suppress open()-no-with when the call is the context expression
        with_calls = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if isinstance(item.context_expr, ast.Call):
                        with_calls.add(id(item.context_expr))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == "open" and id(node) in with_calls:
                for i, hit in enumerate(visitor.hits):
                    if hit[0] == "open-no-with" and abs(hit[1] - node.lineno) <= 1:
                        visitor.hits.pop(i)
                        break

        for code, line, title, detail in visitor.hits:
            by_code.setdefault(code, []).append({
                "file": rel, "line": line, "title": title, "detail": detail})

    severity = {
        "syntax-error": "critical", "mutable-default": "major",
        "bare-except": "major", "swallowed-exception": "major",
        "late-binding": "major", "open-no-with": "minor",
        "none-comparison": "minor", "bool-comparison": "minor",
        "type-comparison": "minor", "runtime-assert": "minor",
    }
    dimensions = {
        "syntax-error": "reliability", "mutable-default": "reliability",
        "late-binding": "reliability", "bare-except": "maintainability",
        "swallowed-exception": "maintainability", "open-no-with": "reliability",
        "none-comparison": "reliability", "bool-comparison": "reliability",
        "type-comparison": "reliability", "runtime-assert": "reliability",
    }
    for code, hits in sorted(by_code.items()):
        locations = [f"{h['file']}:{h['line']}" for h in hits]
        ev = Evidence(
            kind="semantic_scan", source="semantic_defects",
            summary=f"{code}: {len(hits)} occurrence(s): "
                    + ", ".join(locations[:3]),
            payload={"code": code, "count": len(hits),
                     "locations": locations,
                     "hits": hits[:20]})
        evidence.append(ev)
        findings.append(Finding(
            dimension=dimensions.get(code, "reliability"),
            severity=severity.get(code, "minor"),
            title=hits[0]["title"],
            detail=hits[0]["detail"] + " Locations: " + ", ".join(locations[:8]),
            evidence_ids=[ev.id],
            confidence=0.85 if severity.get(code) in ("critical", "major") else 0.65,
            reviewer="semantic_defects"))
    return evidence, findings
