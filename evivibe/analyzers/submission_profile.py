"""Identify the shape of a submission before any analyzer assumes a source tree.

The evaluation pipeline was originally written against one input convention: a
directory of readable source files plus ``work.json``, a README and an optional
``runtime_trace.json``.  Real vibe-coding submissions are much more varied --
single-file HTML pages, exported low-code bundles, compiled executables, asset
packs.  When nothing says out loud which convention is in force, a compiled
build silently loses seven of eight dimensions and the resulting conservative
score looks like a quality judgement.

This module adds the missing triage step.  It is descriptive only: it never
changes the skip rules in :mod:`scope` and never touches a score.  Its output is
stored in ``work.json`` and in the report so the chosen review scope is visible
to the submitter, the reviewer and anyone auditing the number later.
"""
from __future__ import annotations

import os
from collections import Counter
from typing import Any, Dict, List

from . import scope
from .code_metrics import CODE_EXT

_EXEC_EXT = frozenset({".exe", ".dll", ".pyd", ".so", ".dylib",
                       ".pyc", ".bin", ".app", ".msi"})
_ENTRY_NAMES = ("index.html", "package.json", "requirements.txt",
                "pyproject.toml", "work.json", "runtime_trace.json",
                "README.md", "readme.md", "说明.md")

KIND_LABELS = {
    "source_tree": "源码目录",
    "single_page": "单页应用",
    "compiled_bundle": "编译产物",
    "asset_only": "资源包",
}

SCOPE_LABELS = {
    "source_tree": "源码目录口径（静态分析 + 运行实测）",
    "single_page": "单页应用口径（静态分析 + 运行实测）",
    "compiled_bundle": "编译产物口径（运行实测为主）",
    "asset_only": "资源包口径（声明式证据为主）",
}

# Asset packs and compiled builds do not observe the same dimensions as a
# source tree, so their totals must not be ranked against the source-tree ones.
_COMPARABLE = {"source_tree": True, "single_page": True,
               "compiled_bundle": False, "asset_only": False}

_ADVICE = {
    "source_tree": "材料齐全；补上作品需求描述与运行记录，可进一步提高证据覆盖率。",
    "single_page": "这是单文件形态，静态分析能看到的维度有限；补充运行记录或截图可获得更完整的维度评分。",
    "compiled_bundle": "这是编译后的程序包，随包的示例、运行库与数据不计入作品源码；补充源码包可获得完整维度评分。",
    "asset_only": "包里没有可评审的源码；补充源码、需求描述与运行记录后再评测，结论才完整。",
}


def describe(work_dir: str, max_files: int = 20000) -> Dict[str, Any]:
    """Return a compact, serializable description of the submission shape."""
    ext_counts: Counter = Counter()
    bundled_dirs: set = set()
    top_names: set = set()
    total = 0
    in_scope_source = 0
    executable = 0
    html = 0

    for base, dirs, files in os.walk(work_dir):
        rel_base = os.path.relpath(base, work_dir).replace("\\", "/")
        parts = [] if rel_base == "." else rel_base.split("/")
        for p in parts:
            if p in scope.BUNDLED_DIRS:
                bundled_dirs.add(p)
        if base == work_dir:
            top_names = set(files)
        for name in files:
            total += 1
            if total > max_files:
                break
            ext = os.path.splitext(name)[1].lower()
            ext_counts[ext or "(no extension)"] += 1
            path = os.path.join(base, name)
            if ext in _EXEC_EXT:
                executable += 1
            if ext in CODE_EXT and scope.in_scope(work_dir, path):
                in_scope_source += 1
                if ext == ".html":
                    html += 1
        if total > max_files:
            break

    entry_candidates = sorted(n for n in _ENTRY_NAMES if n in top_names)
    top_executables = sorted(n for n in top_names
                             if os.path.splitext(n)[1].lower() == ".exe")

    if in_scope_source == 0 and (executable or bundled_dirs or top_executables):
        kind = "compiled_bundle"
    elif in_scope_source == 0:
        kind = "asset_only"
    elif in_scope_source <= 2 and ("index.html" in top_names or html == in_scope_source):
        kind = "single_page"
    else:
        kind = "source_tree"

    return {
        "submission_kind": kind,
        "kind_label": KIND_LABELS[kind],
        "review_scope": SCOPE_LABELS[kind],
        "comparable": _COMPARABLE[kind],
        "n_files": total,
        "n_in_scope_source_files": in_scope_source,
        "n_executable_files": executable,
        "top_level_executables": top_executables,
        "bundled_dirs": sorted(bundled_dirs),
        "entry_candidates": entry_candidates,
        "extension_counts": dict(ext_counts.most_common(12)),
        "advice": _ADVICE[kind],
    }


def scope_statement(profile: Dict[str, Any]) -> str:
    """One sentence that makes the hidden input convention explicit."""
    if not profile:
        return ""
    label = profile.get("kind_label", "")
    scope_label = profile.get("review_scope", "")
    n = profile.get("n_in_scope_source_files", 0)
    head = f"检测到{label}，本次按{scope_label}评测；可评审源码 {n} 个。"
    if profile.get("comparable") is False:
        head += "该口径与源码目录口径的分数不可直接横向比较。"
    return head + " " + profile.get("advice", "")


def short_hint(profile: Dict[str, Any]) -> str:
    """Compact form for the import status line."""
    if not profile:
        return ""
    if profile.get("comparable") is False:
        return ("检测到" + profile.get("kind_label", "")
                + "，本次采用" + profile.get("review_scope", "")
                + "；补充源码包可获得完整维度评分")
    return "本次按" + profile.get("review_scope", "") + "评测"


def load_from_manifest(work_dir: str) -> Dict[str, Any]:
    """Read a stored profile, recomputing one when the archive predates triage."""
    import json
    path = os.path.join(work_dir, "work.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return describe(work_dir)
    value = data.get("submission_profile") if isinstance(data, dict) else None
    return value if isinstance(value, dict) and value else describe(work_dir)
