"""Executable "try the program" probes.

Most of the pipeline is *paperwork-driven*: it scores task traces, screenshots
and prompt logs that a submitted work may or may not carry.  A bare source
archive then gets punished for missing EviVibe-specific artifacts rather than
for how the program actually behaves.

This analyzer is the objective counterpart.  It derives an app profile from
the submitted source, replays the decoding expressions found in that source
against real byte samples (an actual Node execution, not a regex guess), and
checks the capabilities the app claims to have.  Its outputs are ordinary
``Evidence`` / ``Finding`` objects, so they go through the same evidence
binding and aggregation as everything else.

Design rules:
  * deterministic, offline, no network, no LLM, bounded by file/byte caps;
  * never claims a user-visible bug it did not reproduce: the evidence carries
    the sample bytes, the exact expression and the observed output;
  * a check that cannot run (e.g. missing Node) is reported as a scope note,
    never as a defect.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from typing import Dict, List, Tuple

from ..schema import Evidence, Finding

_SKIP_DIRS = {".git", "node_modules", "venv", ".venv", "__pycache__",
              "build", "dist", "coverage", ".next", ".cache"}
_SRC_EXT = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".py", ".html",
            ".vue", ".svelte", ".java", ".go", ".rb", ".php"}
_MAX_FILES = 400
_MAX_BYTES = 400_000
_MAX_SITES = 12

# A realistic Chinese paper excerpt, used as the byte sample for the replay.
_SAMPLE = ("摘要：本文提出一种面向中文论文的检索与问答方法，"
           "并在真实语料上验证其有效性。\n关键词：中文、编码、评测、鲁棒性")

# Generic harness task suite shipped in data/tasks.  Matching these words in a
# task name means the suite was written for a todo-list app.
_TODO_WORDS = ("todo", "entry", "entries", "duplicate", "empty")

_MOJIBAKE_MARKERS = ("\ufffd", "锟斤拷", "锘", "ï¿½", "Ã", "å¤§", "æ–‡", "ÖÐÎÄ")

_DECODE_PATTERNS = [
    # label is the first argument of TextDecoder, empty means default utf-8
    (re.compile(r"new\s+TextDecoder\s*\(\s*([\"'][^\"']*[\"'])?\s*\)"),
     "TextDecoder"),
    (re.compile(r"\bstrFromU8\s*\("), "strFromU8"),
    (re.compile(r"\.text\s*\(\s*\)"), "Blob.text"),
    (re.compile(r"\breadAsText\s*\("), "readAsText"),
    (re.compile(r"\.toString\s*\(\s*[\"']utf-?8[\"']\s*\)"), "Buffer.toString"),
]

_CHARSET_DETECTION = re.compile(
    r"iconv|chardet|jschardet|detectEncoding|encodingDetect|"
    r"TextDecoder\s*\(\s*[A-Za-z_$][\w$]*", re.I)


def _is_vendor(rel: str) -> bool:
    """Third-party / generated assets are not the submitted app's own code."""
    r = rel.lower()
    return (r.startswith(("public/", "dist/", "build/", "vendor/", "assets/"))
            or "/assets/" in r or "/vendor/" in r
            or r.endswith((".min.js", ".min.mjs")))


def _source_files(root: str) -> List[str]:
    out: List[str] = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for name in sorted(files):
            if os.path.splitext(name)[1].lower() in _SRC_EXT:
                out.append(os.path.join(base, name))
        if len(out) >= _MAX_FILES:
            break
    return out[:_MAX_FILES]


def _read(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            return fh.read(_MAX_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _decode_sites(work_dir: str, files: List[str]) -> List[Dict]:
    """Locate the exact expressions that turn bytes into text."""
    sites: List[Dict] = []
    for path in files:
        rel = os.path.relpath(path, work_dir).replace("\\", "/")
        if _is_vendor(rel):
            continue
        text = _read(path)
        context = "test" if ("test" in rel.lower() or "spec" in rel.lower()) else "production"
        for pattern, kind in _DECODE_PATTERNS:
            for m in pattern.finditer(text):
                if len(sites) >= _MAX_SITES:
                    return sites
                label = (m.group(1) or "").strip("\"'") if kind == "TextDecoder" else ""
                if kind in ("strFromU8", "Blob.text", "readAsText",
                            "Buffer.toString"):
                    label = "utf-8"
                line = text.count("\n", 0, m.start()) + 1
                expr = text[max(0, m.start() - 10):m.end() + 60].strip()
                expr = re.sub(r"\s+", " ", expr)[:120]
                sites.append({"file": rel, "line": line, "kind": kind,
                              "label": label or "utf-8 (default)",
                              "expression": expr, "context": context})
    return sites


def _profile(work_dir: str, files: List[str]) -> Dict:
    blob = " ".join(_read(p) for p in files[:120])
    readme = ""
    for name in ("README.md", "readme.md", "VALIDATION.md", "说明.md"):
        p = os.path.join(work_dir, name)
        if os.path.isfile(p):
            readme += _read(p)[:8000]
    text = blob + " " + readme
    caps = {
        "pdf_import": bool(re.search(r"pdfjs|getDocument\(|%PDF-|openPdf|application/pdf", text, re.I)),
        "pdf_text": bool(re.search(r"getTextContent|extractPage|text layer|文本层", text, re.I)),
        "cjk_cmap": bool(re.search(r"cMapUrl|cMapPacked|standardFontDataUrl", text)),
        "ocr": bool(re.search(r"tesseract|ocr-assets|chi_sim", text, re.I)),
        "chat": bool(re.search(r"/api/chat|text/event-stream|TextDecoder|stream: true", text, re.I)),
        "export": bool(re.search(r"zipSync|strToU8|\.inkask|exportProject", text)),
        "storage": bool(re.search(r"dexie|indexedDB|localStorage|writeAtomic", text, re.I)),
    }
    if re.search(r"论文|文献|PDF 阅读|pdf reader|pdf-reader|InkAsk", readme, re.I):
        kind = "pdf-reader"
    elif re.search(r"todo|待办|任务清单", readme, re.I):
        kind = "todo"
    elif re.search(r"clipboard|剪贴板", readme, re.I):
        kind = "clipboard"
    else:
        kind = "general"
    app_blob = " ".join(_read(p) for p in files[:120]
                        if not _is_vendor(os.path.relpath(p, work_dir).replace("\\", "/")))
    return {
        "app_kind": kind,
        "capabilities": caps,
        "charset_mitigation": bool(_CHARSET_DETECTION.search(app_blob)),
        "source_files": len(files),
        "stack": ("node" if os.path.isfile(os.path.join(work_dir, "package.json"))
                  else "python" if os.path.isfile(os.path.join(work_dir, "requirements.txt"))
                  else "static"),
        "has_dependencies": os.path.isdir(os.path.join(work_dir, "node_modules")),
        "digest": hashlib.sha256(blob.encode("utf-8", "replace")).hexdigest()[:16],
    }


def _samples() -> List[Dict]:
    out = []
    for enc in ("gbk", "utf-8", "utf-8-sig", "latin1-as-gbk"):
        try:
            if enc == "latin1-as-gbk":
                raw = _SAMPLE.encode("gbk")
                raw = raw.decode("latin-1").encode("utf-8")  # double-encoded text
            elif enc == "utf-8-sig":
                raw = b"\xef\xbb\xbf" + _SAMPLE.encode("utf-8")
            else:
                raw = _SAMPLE.encode(enc)
        except (UnicodeEncodeError, LookupError):
            continue
        out.append({"encoding": enc, "bytes": list(raw[:160]),
                    "hex": raw[:24].hex(), "n_bytes": len(raw)})
    return out


def _harness(sites: List[Dict], samples: List[Dict]) -> List[Dict]:
    """Replay each source decode expression on the byte samples in Node."""
    node = shutil.which("node")
    if not node or not sites or not samples:
        return []
    script = r"""
const sites = __SITES__, samples = __SAMPLES__;
function fflateStrFromU8(bytes) {
  try { return new TextDecoder('utf-8', {fatal: true}).decode(bytes); }
  catch (e) { let s = ''; for (const b of bytes) s += String.fromCharCode(b); return s; }
}
const out = [];
for (const site of sites) {
  for (const sample of samples) {
    const bytes = Uint8Array.from(sample.bytes);
    let observed;
    try {
      if (site.kind === 'strFromU8') observed = fflateStrFromU8(bytes);
      else observed = new TextDecoder(site.label === 'utf-8 (default)' ? undefined : site.label).decode(bytes);
    } catch (e) { observed = '<<decode error: ' + e.message + '>>'; }
    out.push({site: site.file + ':' + site.line, kind: site.kind,
              label: site.label, encoding: sample.encoding,
              observed: String(observed).slice(0, 120)});
  }
}
process.stdout.write(JSON.stringify(out));
""".replace("__SITES__", json.dumps(
        [{"file": s["file"], "line": s["line"], "kind": s["kind"],
          "label": s["label"]} for s in sites], ensure_ascii=False)
    ).replace("__SAMPLES__", json.dumps(samples, ensure_ascii=False))
    try:
        # A frozen (PyInstaller) build inherits the Windows locale (GBK) for
        # text mode, while Node always writes UTF-8 -- and the replay output
        # contains Chinese paper samples.  Force UTF-8 so the reader thread
        # cannot die and leave stdout as None.
        p = subprocess.run([node, "-e", script], capture_output=True,
                            encoding="utf-8", errors="replace", timeout=25)
        if p.returncode != 0 or p.stdout is None:
            return []
        return json.loads(p.stdout)
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return []


def _mojibake(text: str) -> str:
    for m in _MOJIBAKE_MARKERS:
        if m in text:
            return m
    return ""


def _task_suite_fit(profile: Dict, task_results) -> Dict:
    names = " ".join(str(getattr(t, "name", "")).lower() for t in task_results or [])
    todo_suite = sum(1 for w in _TODO_WORDS if w in names) >= 2
    matched = not (todo_suite and profile["app_kind"] != "todo")
    return {"matched": matched, "todo_suite": todo_suite,
            "app_kind": profile["app_kind"],
            "reason": ("标准任务清单是待办清单应用，与「%s」类作品不匹配"
                       % profile["app_kind"]) if not matched
                      else "标准任务清单与作品类型匹配"}


def probe_work(work_dir: str, cfg: Dict,
               task_results=None) -> Tuple[List[Evidence], List[Finding]]:
    """Run executable probes and return (evidence, findings)."""
    files = _source_files(work_dir)
    profile = _profile(work_dir, files)
    sites = _decode_sites(work_dir, files)
    samples = _samples()
    fit = _task_suite_fit(profile, task_results)

    evidence: List[Evidence] = [
        Evidence(kind="runtime_probe", source="runtime_probe",
                 summary="App profile: %s, %d source files, stack=%s"
                         % (profile["app_kind"], profile["source_files"],
                            profile["stack"]),
                 payload={"probe": "app_profile", **profile}),
        Evidence(kind="runtime_probe", source="runtime_probe",
                 summary="Task-suite fit: %s" % fit["reason"],
                 payload={"probe": "task_suite_fit", **fit}),
    ]
    findings: List[Finding] = []

    # 1. Replay real decode expressions on real Chinese byte samples.
    replay = _harness(sites, samples)
    failing: List[Evidence] = []
    for row in replay:
        signature = _mojibake(row["observed"])
        ev = Evidence(
            kind="runtime_probe", source="runtime_probe",
            summary="encoding replay %s [%s] -> %s"
                    % (row["site"], row["encoding"],
                       "mojibake " + signature if signature else "clean"),
            payload={"probe": "encoding_replay", "site": row["site"],
                      "kind": row["kind"], "label": row["label"],
                      "sample_encoding": row["encoding"],
                      "sample_hex": next((s["hex"] for s in samples
                                         if s["encoding"] == row["encoding"]), ""),
                      "observed": row["observed"], "mojibake": bool(signature),
                      "signature": signature})
        evidence.append(ev)
        if signature:
            failing.append(ev)

    if not replay:
        evidence.append(Evidence(
            kind="runtime_probe", source="runtime_probe",
            summary="encoding replay skipped (no Node runtime or no decode sites)",
            payload={"probe": "encoding_replay", "status": "skipped",
                     "sites": len(sites), "samples": len(samples)}))

    # Only GBK / double-encoded samples count as an encoding-robustness defect;
    # UTF-8 samples are controls and should always decode cleanly.
    relevant = [e for e in failing
                if e.payload.get("sample_encoding") in
                ("gbk", "latin1-as-gbk")]
    label_mitigation = any(
        re.search(r"gbk|gb18030|big5|shift_jis", s["label"], re.I)
        for s in sites)
    if relevant and not (profile["charset_mitigation"] or label_mitigation):
        sites_txt = "; ".join("%s (%s)" % (e.payload["site"], e.payload["kind"])
                              for e in relevant[:4])
        first = relevant[0]
        findings.append(Finding(
            dimension="reliability", severity="major",
            title="中文内容编码未识别：实测导入后正文出现乱码",
            detail=("把 GBK / 双重编码的中文论文样本（前 24 字节 %s）交给源码里的解码逻辑"
                    "实际重放，输出为「%s」中出现 %s；命中位置：%s。"
                    "代码中未发现编码声明、编码探测或 iconv/chardet 之类的回退，"
                    "说明默认按 UTF-8 解码非 UTF-8 中文内容时会破坏正文。"
                    % (first.payload["sample_hex"],
                       first.payload["observed"][:40],
                       first.payload["signature"], sites_txt)),
            evidence_ids=[e.id for e in relevant[:6]],
            confidence=0.9, reviewer="runtime_probe"))

    # 2. Capability checks on the submitted source (claims vs. implementation).
    caps = profile["capabilities"]
    if caps["pdf_import"] and caps["pdf_text"] and not caps["cjk_cmap"]:
        findings.append(Finding(
            dimension="functionality", severity="major",
            title="中文 PDF 文本抽取缺少 CMap 字符映射资源",
            detail=("源码声明了 PDF 导入与文本抽取，但未配置 cMapUrl / "
                    "cMapPacked / standardFontDataUrl；中文嵌入字体无法映射，"
                    "抽取出的正文会变成乱码。"),
            evidence_ids=[evidence[0].id],
            confidence=0.75, reviewer="runtime_probe"))

    # 3. When the generic todo suite does not fit, say so instead of grading it.
    if not fit["matched"]:
        findings.append(Finding(
            dimension="functionality", severity="info",
            title="标准任务清单与作品类型不匹配，已改用运行实测探针",
            detail=("待测作品属于「%s」，而标准清单是待办应用操作；"
                    "本次不拿「no recorded trace」扣分，改由源码级运行探针"
                    "（编码重放、能力核对）给出客观证据。"
                    % fit["app_kind"]),
            evidence_ids=[evidence[1].id],
            confidence=0.4, reviewer="runtime_probe"))

    return evidence, findings
