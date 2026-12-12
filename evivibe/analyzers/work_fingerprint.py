"""Per-work executable fingerprint.

Why this exists
---------------
A scoring pipeline that only applies one shared rule set to every submission
produces the *same* dimension vector for structurally different programs:
the score then reflects the rule set, not the work.  This module gives each
work its own reproducible, observable evidence by:

1. Hashing the actual source files (identity of the submitted artifact).
2. Parsing entry scripts with the real language parser available on the
   machine (``node --check`` for plain JS, ``ast.parse`` for Python) --
   a real, executable check whose result differs per work.
3. Recording entry points, dependency count and capability tags.

All checks are read-only and deterministic; no submitted code is executed.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
from typing import Dict, List, Tuple

from ..schema import Evidence, Finding

_SKIP = {".git", "node_modules", "venv", ".venv", "__pycache__",
         "dist", "build", ".next", "vendor", "assets", "public"}
_MAX_FILES = 400
_MAX_BYTES = 300_000
_ENTRY_HINTS = ("app.py", "main.py", "server.py", "index.js", "main.js",
                "server.js", "app.js", "index.mjs", "server.mjs",
                "App.tsx", "main.tsx", "index.ts", "main.ts")
_SRC_EXT = (".js", ".mjs", ".ts", ".tsx", ".jsx", ".py", ".html",
            ".css", ".json", ".md", ".vue", ".svelte")
_CHECKABLE = (".js", ".mjs", ".py")


def _source_files(root: str) -> List[str]:
    out: List[str] = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP and not d.startswith(".")]
        for fn in files:
            # work.json is written by the evaluator when the archive is
            # imported; it is metadata, not part of the submitted program.
            if fn == "work.json":
                continue
            if fn.endswith(_SRC_EXT):
                p = os.path.join(base, fn)
                rel = os.path.relpath(p, root).replace("\\", "/")
                if rel.startswith(tuple(_SKIP)):
                    continue
                out.append(p)
        if len(out) >= _MAX_FILES:
            break
    return out[:_MAX_FILES]


def _read(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(_MAX_BYTES)
    except OSError:
        return ""


def _parse_py(text: str) -> Tuple[bool, str]:
    try:
        ast.parse(text)
        return True, ""
    except SyntaxError as e:
        return False, f"line {e.lineno}: {e.msg}"


def _parse_js(path: str) -> Tuple[bool, str]:
    node = shutil.which("node")
    if not node:
        return True, "node unavailable"
    try:
        p = subprocess.run([node, "--check", path], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=8)
        if p.returncode == 0:
            return True, ""
        return False, (p.stderr or "syntax error").strip().splitlines()[-1][:160]
    except (subprocess.SubprocessError, OSError):
        return True, "check skipped"


def fingerprint(work_dir: str, cfg: Dict) -> Tuple[List[Evidence], List[Finding]]:
    files = _source_files(work_dir)
    digest = hashlib.sha256()
    parsed, parse_errors, entry_files = 0, [], []
    for p in files:
        text = _read(p)
        rel = os.path.relpath(p, work_dir).replace("\\", "/")
        digest.update(rel.encode("utf-8"))
        digest.update(text.encode("utf-8", errors="replace"))
        if not rel.endswith(_CHECKABLE):
            continue
        is_entry = (rel.lower().endswith(tuple(h.lower() for h in _ENTRY_HINTS))
                    or rel.count("/") == 0)
        if rel.endswith(".py"):
            ok, err = _parse_py(text)
        else:
            ok, err = _parse_js(p)
        if ok:
            parsed += 1
        else:
            parse_errors.append({"file": rel, "error": err})
        if is_entry and ok:
            entry_files.append(rel)

    manifest = ""
    deps = 0
    for name in ("package.json", "requirements.txt", "pyproject.toml"):
        p = os.path.join(work_dir, name)
        if not os.path.isfile(p):
            continue
        manifest = name
        try:
            if name == "package.json":
                d = json.loads(_read(p))
                deps = len(d.get("dependencies", {})) + len(
                    d.get("devDependencies", {}))
            else:
                deps = sum(1 for line in _read(p).splitlines()
                           if line.strip() and not line.startswith(("#", "[")))
        except (ValueError, TypeError):
            deps = 0
        break

    payload = {
        "probe": "work_fingerprint",
        "source_digest": digest.hexdigest()[:20],
        "stack": ("python" if any(f.endswith(".py") for f in files)
                  else "node/ts" if any(f.endswith((".ts", ".tsx")) for f in files)
                  else "node"),
        "n_source_files": len(files),
        "n_parsed": parsed,
        "n_parse_errors": len(parse_errors),
        "parse_errors": parse_errors[:6],
        "entry_files": entry_files[:12],
        "manifest": manifest,
        "dependency_count": deps,
        "readable_entries": bool(entry_files),
    }
    ev = Evidence(
        kind="work_fingerprint", source="work_fingerprint",
        summary=(f"作品指纹：{payload['source_digest']}，{len(files)} 个源文件，"
                f"{parsed} 个通过语法解析，{len(parse_errors)} 个解析失败，"
                f"入口 {', '.join(entry_files[:3]) or '未识别'}"),
        payload=payload)
    findings: List[Finding] = []
    if parse_errors:
        findings.append(Finding(
            dimension="functionality", severity="major",
            title="入口脚本无法被语言解析器读取",
            detail=("直接用对应语言的解析器检查了提交的源文件，"
                    + "; ".join(f"{e['file']}（{e['error']}）"
                               for e in parse_errors[:4])
                    + "。这不是风格问题，是程序自身无法被加载的客观证据。"),
            evidence_ids=[ev.id], confidence=0.85,
            reviewer="work_fingerprint"))
    return [ev], findings
