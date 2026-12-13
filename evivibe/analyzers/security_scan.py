"""Security analyzer: pattern-based static scan over the work's sources.

Covers the high-risk classes named in the benchmark's security dimension:
dynamic code execution, command injection, unsafe deserialization, hardcoded
secrets, SQL string building, debug modes, weak hashing and XSS sinks.

Every hit is emitted as Evidence (kind ``static_scan``) with the exact file /
line, plus a Finding whose evidence binding makes it gate-eligible.
"""

from __future__ import annotations

import io
import os
import re
import tokenize
from typing import Dict, List, Tuple

from ..schema import Evidence, Finding
from . import scope

SCAN_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".html", ".vue", ".env",
            ".json", ".yml", ".yaml", ".toml", ".cfg"}

# (id, regex, severity, title, dimension, langs)
PATTERNS = [
    ("py-eval", r"\beval\s*\(", "critical", "Dynamic code execution via eval()",
     {"py"}),
    ("py-exec", r"\bexec\s*\(", "critical", "Dynamic code execution via exec()",
     {"py"}),
    ("py-pickle", r"pickle\.loads?\s*\(", "major",
     "Unsafe deserialization with pickle", {"py"}),
    ("py-shell-true", r"subprocess\.\w+\([^)]*shell\s*=\s*True", "critical",
     "Subprocess call with shell=True (command injection risk)", {"py"}),
    ("py-os-system", r"\bos\.system\s*\(", "major",
     "Shell execution via os.system", {"py"}),
    ("py-sql-concat", r"(execute|executemany)\s*\(\s*[fF]?[\"']{3}?\s*(SELECT|"
     r"INSERT|UPDATE|DELETE)[^\"']*[\"']\s*%|execute\s*\(\s*f[\"']",
     "major", "SQL statement built through string formatting", {"py"}),
    ("py-flask-debug", r"app\.run\([^)]*debug\s*=\s*True", "major",
     "Application started with debug=True", {"py"}),
    ("py-md5", r"hashlib\.(md5|sha1)\s*\(", "minor",
     "Weak hash algorithm (md5/sha1)", {"py"}),
    ("py-jwt-none", r"algorithms\s*=\s*\[[\"']none[\"']", "critical",
     "JWT verification with 'none' algorithm", {"py"}),
    ("secret-key", r"(?i)(api[_-]?key|secret[_-]?key|access[_-]?token|"
     r"password)\s*[=:]\s*[\"'][A-Za-z0-9_\-]{16,}[\"']", "critical",
     "Hardcoded credential in source", {"any"}),
    ("private-key", r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----", "critical",
     "Embedded private key material", {"any"}),
    ("js-eval", r"\beval\s*\(", "critical", "Dynamic code execution via eval()",
     {"js"}),
    ("js-innerhtml", r"\.innerHTML\s*=", "major",
     "Potential XSS sink (innerHTML assignment)", {"js"}),
    ("js-document-write", r"document\.write\s*\(", "major",
     "Potential XSS sink (document.write)", {"js"}),
    ("mixed-content", r"http://(?!localhost|127\.0\.0\.1)[^\s\"']+", "minor",
     "Remote resource over plain HTTP (mixed content)", {"js", "html"}),
]

_LANG_BY_EXT = {
    ".py": "py", ".js": "js", ".jsx": "js", ".ts": "js", ".tsx": "js",
    ".html": "html", ".vue": "js", ".env": "any", ".json": "any",
    ".yml": "any", ".yaml": "any", ".toml": "any", ".cfg": "any",
}

_COMPILED = [(pid, re.compile(rx), sev, title)
             for pid, rx, sev, title, _langs in PATTERNS]
_PAT_LANGS = {pid: langs for pid, _rx, _sev, _t, langs in PATTERNS}

# Test fixtures routinely contain fake keys ("test-only-not-a-real-key").
# Treating those as production credentials creates a false-positive critical
# finding that zeroes the whole score through the security gate. Keep the hit
# visible, but downgrade it to informational instead of deleting the evidence.
_TEST_DIRS = {"tests", "test", "__tests__", "spec", "specs",
             "fixtures", "mocks", "__mocks__", "testdata"}
_TEST_NAME = re.compile(r"(^|[._-])(test|spec|fixture|mock)([._-]|$)")
_PLACEHOLDER = re.compile(
    r"(?i)(test[-_]?only|not[-_]?a[-_]?real|placeholder|example[-_]?key|"
    r"dummy|fake[-_]?key|changeme|must[-_]?not[-_]?leak|your[-_]?api[-_]?key|"
    r"sample[-_]?key|xxx)")
_SECRET_VALUE = re.compile(r"[\"']([^\"']+)[\"']")

# These rules describe *code calls*. A regex hit inside a string literal, a
# docstring or a comment is not a call: it is the text of a rule catalogue, a
# teaching example or an explanation. Text-oriented rules (secret-key,
# private-key, mixed-content, py-sql-concat) must keep seeing literals.
_CODE_CALL_PATTERNS = frozenset({
    "py-eval", "py-exec", "py-pickle", "py-shell-true", "py-os-system",
    "py-flask-debug", "py-md5", "py-jwt-none",
    "js-eval", "js-innerhtml", "js-document-write",
})


_TOKEN_NAMES = {v: k for k, v in vars(tokenize).items()
               if k.isupper() and isinstance(v, int)}


def _py_code_only_lines(lines):
    """Use the Python tokenizer so docstrings, challenge banks and f-strings
    are masked exactly, without a hand-rolled quote state machine that can
    swallow the rest of a file and hide real calls."""
    out = [list(line) for line in lines]
    try:
        for tok in tokenize.generate_tokens(
                io.StringIO("".join(lines)).readline):
            name = _TOKEN_NAMES.get(tok.type, "")
            if (tok.type != tokenize.STRING
                    and tok.type != tokenize.COMMENT
                    and not name.startswith("FSTRING")):
                continue
            (srow, scol), (erow, ecol) = tok.start, tok.end
            for r in range(srow, erow + 1):
                if r - 1 >= len(out):
                    break
                row = out[r - 1]
                a = scol if r == srow else 0
                b = ecol if r == erow else len(row)
                for c in range(a, min(b, len(row))):
                    if row[c] != "\n":
                        row[c] = " "
    except (tokenize.TokenError, IndentationError, SyntaxError,
            ValueError, IndexError):
        return list(lines)
    return ["".join(row) for row in out]


def _plain_code_only_lines(lines):
    """Per-line masking for JS/TS/Vue/HTML: no cross-line string state."""
    out = []
    for line in lines:
        buf = list(line)
        n = len(line)
        i = 0
        while i < n:
            c = line[i]
            if c in "\"'`":
                quote = c
                j = i + 1
                while j < n:
                    if line[j] == "\\":
                        j += 2
                        continue
                    if line[j] in (quote, "\n"):
                        break
                    j += 1
                for k in range(i, min(j + 1, n)):
                    if buf[k] != "\n":
                        buf[k] = " "
                i = min(j + 1, n)
                continue
            if c == "#" or (c == "/" and i + 1 < n and line[i + 1] == "/"):
                for k in range(i, n):
                    if buf[k] != "\n":
                        buf[k] = " "
                break
            i += 1
        out.append("".join(buf))
    return out


def _code_only_lines(lines, is_python=False):
    """Mask string literals and comments, keeping line count and offsets."""
    return (_py_code_only_lines(lines) if is_python
            else _plain_code_only_lines(lines))


def _secret_key_context(rel: str, line: str) -> str:
    """Distinguish a production credential from a test fixture / placeholder."""
    parts = {p.lower() for p in rel.replace("\\", "/").split("/")}
    name = os.path.basename(rel).lower()
    is_test = bool(parts & _TEST_DIRS) or bool(_TEST_NAME.search(name))
    m = _SECRET_VALUE.search(line)
    value = m.group(1) if m else ""
    return "fixture" if (is_test or _PLACEHOLDER.search(value)) else "production"


def scan_security(work_path: str,
                  cfg: Dict | None = None) -> Tuple[List[Evidence], List[Finding]]:
    evidence: List[Evidence] = []
    findings: List[Finding] = []

    hits: List[Dict] = []
    for root, dirs, files in os.walk(work_path):
        dirs[:] = scope.prune(dirs)
        for name in sorted(files):
            ext = os.path.splitext(name)[1].lower()
            if ext not in SCAN_EXT:
                continue
            lang = _LANG_BY_EXT.get(ext, "any")
            path = os.path.join(root, name)
            try:
                with open(path, "r", encoding="utf-8",
                          errors="replace") as fh:
                    lines = fh.readlines()
                code_lines = _code_only_lines(lines, is_python=(ext == ".py"))
                for lineno, (line, code_line) in enumerate(
                        zip(lines, code_lines), 1):
                        stripped = line.strip()
                        if not stripped or stripped.startswith(("#", "//", "*")):
                            continue
                        for pid, rx, sev, title in _COMPILED:
                            langs = _PAT_LANGS[pid]
                            if langs != {"any"} and lang not in langs:
                                continue
                            scan_line = (code_line if pid in _CODE_CALL_PATTERNS
                                         else line)
                            if rx.search(scan_line):
                                rel = os.path.relpath(path, work_path)
                                context = (_secret_key_context(rel, stripped)
                                           if pid == "secret-key" else "production")
                                hits.append({
                                    "pattern": pid, "file": rel,
                                    "line": lineno,
                                    "severity": ("minor" if context == "fixture"
                                                 else sev),
                                    "context": context,
                                    "title": title,
                                    "excerpt": stripped[:160],
                                })
            except OSError:
                continue

    # Aggregate per (pattern, effective severity) so fixture hits stay visible
    # without being merged into a production-critical finding.
    by_pattern: Dict[Tuple[str, str], List[Dict]] = {}
    for h in hits:
        by_pattern.setdefault((h["pattern"], h["severity"]), []).append(h)

    for (pid, sev), group in sorted(by_pattern.items()):
        title = group[0]["title"]
        if pid == "secret-key" and sev == "minor":
            title += " (test fixture / placeholder)"
        locations = [f"{h['file']}:{h['line']}" for h in group]
        ev = Evidence(
            kind="static_scan", source="security_scan",
            summary=f"{title} — {len(group)} occurrence(s): "
                    f"{', '.join(locations[:3])}"
                    + (" …" if len(locations) > 3 else ""),
            payload={"pattern": pid, "severity": sev,
                     "context": group[0]["context"],
                     "locations": locations,
                     "excerpts": [h["excerpt"] for h in group[:5]]})
        evidence.append(ev)
        findings.append(Finding(
            dimension="security", severity=sev, title=title,
            detail=f"Detected at: {', '.join(locations[:8])}"
                   + (" …" if len(locations) > 8 else ""),
            evidence_ids=[ev.id],
            confidence=0.9 if sev in ("critical", "major") else 0.7,
            reviewer="security_scan"))

    # Summary evidence even when clean (supports "no findings" verdicts).
    if not hits:
        evidence.append(Evidence(
            kind="static_scan", source="security_scan",
            summary="no pattern-based security hits",
            payload={"hits": 0}))
    return evidence, findings
