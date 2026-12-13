"""EviVibe local web GUI.

A zero-dependency (stdlib only) local web interface so users never have to
type CLI commands: start it, pick a work, click "evaluate".

    python -m evivibe.gui            # opens browser automatically
    evivibe gui --port 8400

Runs a small local HTTP server; everything stays on this machine.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import threading
import time
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote, unquote

from . import (__version__, client_notes, config as config_mod, contest,
              feedback as feedback_mod)
from .pipeline import evaluate_and_write

_EVAL_LOCK = threading.Lock()
_MAX_UPLOAD = 80 * 1024 * 1024  # 80 MB per archive
_SKIP_DIRS = {"__pycache__", "node_modules", ".git", ".venv", "venv",
              ".pytest_cache", "dist", "build", ".idea", ".vscode"}
_STATE = {
    "base": os.getcwd(),
    "out_dir": None,
    "tasks": None,
}
_PR_SOURCES = {"data": None}          # lazily loaded 11 MB snapshot
_PR_RECORDS = {"data": None}          # lazily loaded records index


def _setup(base: str, out_dir: str | None, tasks: str | None) -> None:
    _STATE["base"] = base
    _STATE["out_dir"] = out_dir or os.path.join(base, "evivibe-gui-output")
    _STATE["tasks"] = tasks or os.path.join(base, "data", "tasks")
    os.makedirs(_STATE["out_dir"], exist_ok=True)


def _discover_works() -> list[dict]:
    """Scan the conventional work roots; same skip rules as batch mode."""
    base = _STATE["base"]
    works: list[dict] = []
    for root_name in ("data/works", "works"):
        root = os.path.join(base, root_name)
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            if name.startswith(".") or name.startswith("_"):
                continue
            wdir = os.path.join(root, name)
            if not os.path.isdir(wdir):
                continue
            meta = {}
            try:
                with open(os.path.join(wdir, "work.json"),
                          encoding="utf-8") as fh:
                    meta = json.load(fh)
            except (OSError, ValueError):
                continue  # not a valid work; skip
            works.append({
                "id": meta.get("work_id", name),
                "title": meta.get("title", name),
                "dir": wdir.replace("\\", "/"),
                "root": root_name,
                "requirement": (meta.get("requirement") or "")[:120],
                "has_trace": os.path.isfile(os.path.join(wdir,
                                                          "runtime_trace.json")),
            })
    return works


def _count_works() -> int:
    """How many imported works are stored on disk (no cap, no auto-delete)."""
    try:
        return len(_discover_works())
    except OSError:
        return 0


def _import_work(filename: str, payload: bytes) -> dict:
    """Extract an uploaded .zip into works/<name> and add a work.json stub.

    Zero-dependency multipart is avoided: the browser posts the raw bytes and
    puts the filename in the X-Filename header.
    """
    if not payload:
        raise ValueError("空文件")
    if len(payload) > _MAX_UPLOAD:
        raise ValueError("压缩包超过 80 MB 限制")
    stem = os.path.splitext(os.path.basename(filename))[0].strip()
    stem = "".join(c for c in stem if c.isalnum() or c in "-_ .").strip()
    if not stem:
        stem = time.strftime("imported-%Y%m%d-%H%M%S")
    works_root = os.path.join(_STATE["base"], "works")
    os.makedirs(works_root, exist_ok=True)

    # Re-importing the same archive used to append -2, -3, ... forever.  Keep
    # one copy per unique archive instead: the works list is a set of works,
    # not an import history.
    digest = hashlib.sha256(payload).hexdigest()
    for name in sorted(os.listdir(works_root)):
        manifest = os.path.join(works_root, name, "work.json")
        if not os.path.isfile(manifest):
            continue
        try:
            with open(manifest, encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            continue
        if meta.get("import_sha256") == digest:
            from .analyzers import submission_profile
            existing_dir = os.path.join(works_root, name)
            profile = submission_profile.load_from_manifest(existing_dir)
            return {
                "work_id": meta.get("work_id", name),
                "title": meta.get("title", name),
                "dir": existing_dir.replace("\\", "/"),
                "root": "works",
                "requirement": meta.get("requirement", ""),
                "created_manifest": False,
                "existing": True,
                "work_count": _count_works(),
                "submission_profile": profile,
                "scope_label": profile.get("review_scope", ""),
                "scope_hint": submission_profile.short_hint(profile),
                "comparable": profile.get("comparable", True),
            }

    target = os.path.join(works_root, stem)
    n = 1
    while os.path.exists(target):
        n += 1
        target = os.path.join(works_root, f"{stem}-{n}")

    try:
        zf = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile:
        raise ValueError("不是有效的 zip 压缩包（请把文件夹右键压缩成 .zip）")

    members = []
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        if name.endswith("/"):
            continue
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if not parts or ".." in parts:
            continue
        if any(p in _SKIP_DIRS for p in parts[:-1]):
            continue
        members.append((info, "/".join(parts)))

    # Flatten a single wrapping folder (common when zipping a project dir).
    tops = {m[1].split("/")[0] for m in members}
    strip = len(tops) == 1 and all("/" in m[1] for m in members)

    os.makedirs(target, exist_ok=True)
    extracted = 0
    for info, rel in members:
        if strip and "/" in rel:
            rel = rel.split("/", 1)[1]
        dest = os.path.join(target, *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with zf.open(info) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out)
        extracted += 1
    if not extracted:
        shutil.rmtree(target, ignore_errors=True)
        raise ValueError("压缩包里没有可用的源文件")

    # Triage the submission shape right after extraction: the analyzers
    # downstream assume a readable source tree, so record which review scope
    # applies and make that assumption visible to the submitter.
    from .analyzers import submission_profile
    profile = submission_profile.describe(target)

    manifest = os.path.join(target, "work.json")
    created_manifest = not os.path.exists(manifest)
    if created_manifest:
        work_id = os.path.basename(target)
        stub = {
            "work_id": work_id,
            "title": stem,
            "author": "imported",
            "ai_tools": [],
            "requirement": "（请补充：这个作品要解决什么问题、有哪些功能要求和约束。"
                           "需求写得越具体，功能维度的评分越准确。）",
            "expert_labels": {"overall": 0, "dimensions": {}, "severe_defects": []},
            "import_sha256": digest,
        }
    else:
        # Archive shipped its own work.json: keep it intact, just record the
        # archive identity so a later re-import is recognised.
        try:
            with open(manifest, encoding="utf-8") as fh:
                stub = json.load(fh)
        except (OSError, ValueError):
            stub = None
        if not isinstance(stub, dict):
            stub = None
        else:
            stub["import_sha256"] = digest
    if stub is not None:
        stub["submission_profile"] = profile
        with open(manifest, "w", encoding="utf-8") as fh:
            json.dump(stub, fh, ensure_ascii=False, indent=2)

    return {
        "work_id": os.path.basename(target),
        "title": stem,
        "dir": target.replace("\\", "/"),
        "root": "works",
        "requirement": "已导入 %d 个文件" % extracted,
        "created_manifest": created_manifest,
        "existing": False,
        "work_count": _count_works(),
        "submission_profile": profile,
        "scope_label": profile.get("review_scope", ""),
        "scope_hint": submission_profile.short_hint(profile),
        "comparable": profile.get("comparable", True),
    }


def _has_runtime_evidence(work_dir: str) -> bool:
    """Only a trace that actually carries records counts as runtime evidence.

    An empty ``{}`` trace, a file with different field names, or a corrupt
    JSON must not push the work into full mode and zero it for missing boot /
    task records.  The harness format is a convention, not a requirement on
    how an author names their start script.
    """
    path = os.path.join(work_dir, "runtime_trace.json")
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as fh:
            trace = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(trace, dict):
        return False
    return any(trace.get(k) for k in
               ("boot", "tasks", "logs", "screenshots", "dom"))


def _should_auto_static(work_dir: str, static_only: bool) -> bool:
    """A bare source archive has no runtime evidence; don't score it as 0."""
    return (not static_only) and not _has_runtime_evidence(work_dir)


def _eval_one(work_dir: str, static_only: bool = False) -> dict:
    cfg = config_mod.load_config()
    cfg["reviewer_backend"] = "mock"
    auto_static = _should_auto_static(work_dir, static_only)
    if auto_static:
        static_only = True
    if static_only:
        gcfg = cfg.setdefault("gates", {})
        gcfg["require_boot"] = False
        gcfg["require_core_tasks"] = False
    with _EVAL_LOCK:
        report, _j, _m, _h = evaluate_and_write(
            work_dir, _STATE["tasks"], _STATE["out_dir"], cfg)
    result = {
        "mode": ("static-auto" if auto_static
                 else "static" if static_only else "full"),
        "work_id": report.work_id,
        "status": report.status,
        "weighted_score": round(report.weighted_score, 2),
        "findings": [
            {"id": f.id, "severity": f.severity, "dimension": f.dimension,
             "title": f.title, "detail": f.detail,
             "evidence_ids": f.evidence_ids}
            for f in report.findings
        ],
        "disputes": [
            d.to_dict() for d in
            contest.ContestStore(contest.default_path(_STATE["base"]))
            .by_work(report.work_id)
        ],
        "gates": [{"name": g.name, "passed": g.passed,
                   "reason": g.reason} for g in report.gates],
        "dimension_scores": {
            k: (round(v.score, 1)
                if getattr(v, "score_kind", "measured") != "baseline" else None)
            for k, v in report.dimension_scores.items()},
        "html_url": f"/report/{report.work_id}.html",
    }
    if auto_static:
        result["note"] = (
            "未找到 runtime_trace.json，已自动改用运行实测探针："
            "把中文论文样本按多种编码交给源码实际重放，并核对作品自身能力；"
            "评分以探针得到的证据为准。"
        )
    return result


def _refresh_report_with_disputes(work_id: str) -> None:
    """Re-render the offline report so a submitted dispute is visible there."""
    from .report_html import write_html
    from .schema import EvaluationReport
    json_path = os.path.join(_STATE["out_dir"], f"{work_id}.json")
    if not os.path.isfile(json_path):
        return
    try:
        with open(json_path, encoding="utf-8") as fh:
            report = EvaluationReport.from_dict(json.load(fh))
        store = contest.ContestStore(contest.default_path(_STATE["base"]))
        work_dir = ""
        for root in ("works", os.path.join("data", "works")):
            candidate = os.path.join(_STATE["base"], root, work_id)
            if os.path.isdir(candidate):
                work_dir = candidate
                break
        from .analyzers import submission_profile
        write_html(report, os.path.join(_STATE["out_dir"], f"{work_id}.html"),
                   store.by_work(work_id), work_dir=work_dir,
                   scope_note=submission_profile.scope_statement(
                       report.submission_profile))
    except (OSError, ValueError, KeyError):
        return


# ---------------------------------------------------------------------------
# Data helpers for the IP console
# ---------------------------------------------------------------------------

def _load_pr_sources() -> dict:
    if _PR_SOURCES["data"] is None:
        p = os.path.join(_STATE["base"], "data", "human_pr_sources.json")
        try:
            with open(p, encoding="utf-8") as fh:
                _PR_SOURCES["data"] = json.load(fh)
        except (OSError, ValueError):
            _PR_SOURCES["data"] = {"cases": {}}
    return _PR_SOURCES["data"]


def _load_pr_record_index() -> dict:
    if _PR_RECORDS["data"] is None:
        p = os.path.join(_STATE["base"], "data", "human_pr_records.json")
        try:
            with open(p, encoding="utf-8") as fh:
                _PR_RECORDS["data"] = {
                    r["id"]: r for r in json.load(fh).get("records", [])}
        except (OSError, ValueError):
            _PR_RECORDS["data"] = {}
    return _PR_RECORDS["data"]


def _plain_notes(work_id: str) -> dict:
    """Plain-language notes for one evaluated work, as IP dialogue messages.

    Returns an empty dict when there is no saved report yet. This is a
    deterministic rule mapping (client_notes); no LLM is called here.
    """
    from .schema import EvaluationReport
    path = os.path.join(_STATE["out_dir"], f"{work_id}.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            report = EvaluationReport.from_dict(json.load(fh))
        work_dir = ""
        for root in ("works", os.path.join("data", "works")):
            cand = os.path.join(_STATE["base"], root, work_id)
            if os.path.isdir(cand):
                work_dir = cand
                break
        from .analyzers import submission_profile
        notes = client_notes.build_notes(
            report, background=client_notes.background_from_work(work_dir),
            scope_note=submission_profile.scope_statement(
                report.submission_profile))
        messages = []
        messages.append({
            "kind": "intro", "title": "这次评测说明了什么",
            "text": notes["conclusion"],
            "bullets": notes["main_findings"][:3],
            "compare_url": "", "finding_id": "",
        })
        for f in notes["findings"]:
            messages.append({
                "kind": "finding", "title": f["title"],
                "level": f["level"], "text": f["plain"],
                "explain": f["explain"], "impact": f["impact"],
                "example": f.get("example", ""), "action": f["action"],
                "severity": f["severity"], "dimension": f["dimension"],
                "finding_id": f["id"],
                "compare_url": "/compare?work=" + quote(work_id)
                               + "&finding=" + quote(f["id"]),
            })
        messages.append({
            "kind": "outro", "title": "整体影响与下一步",
            "text": notes["impact_summary"][0] if notes["impact_summary"] else "",
            "bullets": notes["impact_summary"],
            "compare_url": "", "finding_id": "",
        })
        return {"work_id": work_id, "title": notes["title"],
                "messages": messages,
                "dispute_tip": notes["dispute_tip"],
                "counts": notes["counts"]}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def _feedback_segments() -> dict:
    """Selectable feedback targets derived from saved evaluation reports.

    Picking a paragraph is what fills the form: work id, finding id, title,
    cited evidence and a sensible expected outcome are all derived from the
    report instead of being typed by the user.
    """
    from .schema import EvaluationReport
    out_dir = _STATE["out_dir"]
    works: list[dict] = []
    segments: list[dict] = []
    if os.path.isdir(out_dir):
        for name in sorted(os.listdir(out_dir)):
            if not name.endswith(".json") or name.startswith("."):
                continue
            try:
                with open(os.path.join(out_dir, name), encoding="utf-8") as fh:
                    rep = EvaluationReport.from_dict(json.load(fh))
            except (OSError, ValueError, KeyError, TypeError):
                continue
            wid = rep.work_id or os.path.splitext(name)[0]
            works.append({"id": wid, "score": round(rep.weighted_score, 1),
                          "status": rep.status})
            coverage = round((rep.coverage or 0) * 100)
            segments.append({
                "id": wid + "|report|" + wid,
                "work_id": wid, "kind": "report",
                "finding_id": "report:" + wid,
                "title": "整体结论与评分口径",
                "label": "整体结论与评分口径",
                "severity": "", "dimension": "",
                "hint": "总分 %.1f · 证据覆盖率 %d%% · 旧口径对照分 %.1f" % (
                    rep.weighted_score, coverage, rep.raw_weighted_score),
                "evidence": "证据覆盖率 %d%% · 旧口径对照分 %.1f" % (
                    coverage, rep.raw_weighted_score),
                "expected": "复核整体评分口径与证据覆盖率",
            })
            for g in rep.gates:
                if g.passed:
                    continue
                explanation = next((x for x in (rep.gate_explanation or [])
                                    if isinstance(x, dict)
                                    and x.get("gate") == g.name), {})
                why = " · ".join(
                    str(x) for x in (explanation.get("label"),
                                     explanation.get("what")) if x) or g.reason
                gname = str(explanation.get("label") or g.name)
                segments.append({
                    "id": wid + "|gate|" + g.name,
                    "work_id": wid, "kind": "gate",
                    "finding_id": "gate:" + g.name,
                    "title": "风险检查项：" + gname,
                    "label": "风险检查项：" + gname,
                    "severity": "", "dimension": "",
                    "hint": why[:120],
                    "evidence": ("；".join(g.evidence_ids) if g.evidence_ids
                                 else str(explanation.get("what") or g.reason)[:120]),
                    "expected": "复核这条风险标注是否成立",
                })
            for f in rep.findings:
                loc = ", ".join(f.evidence_ids)
                if not loc and (f.line_start or f.line_end):
                    loc = "第 %s–%s 行" % (f.line_start, f.line_end)
                if not loc and f.evidence_snippet:
                    loc = f.evidence_snippet[:80]
                segments.append({
                    "id": wid + "|finding|" + f.id,
                    "work_id": wid, "kind": "finding",
                    "finding_id": f.id, "title": f.title,
                    "label": f.title, "severity": f.severity,
                    "dimension": f.dimension,
                    "hint": (f.detail or "")[:120],
                    "evidence": loc,
                    "expected": "这一条应当撤销或降级",
                })
    return {"works": works, "segments": segments,
            "count": len(segments)}


_WAIT_QUESTIONS = [
    {"q": "分数偏低，多半是哪里没做到位？",
     "a": "常见原因是证据不够。跑不起来、缺少运行记录这类情况会在对应维度扣分，"
          "并单独列为需优先处理的风险；分数反映的是现有证据支持到什么程度。"
          "补齐源码或运行记录再评一次，会更接近真实水平。",
     "tag": "分数和证据"},
    {"q": "每条扣分后面都跟着一小段源码，是顺手贴上去的吗？",
     "a": "不是装饰。那条意见必须能点回它引用的那一行，逐字对不上就作废——"
          "宁可少写一条，也不写没有出处的判断。",
     "tag": "意见要有出处"},
    {"q": "同一份代码交给模型评两次，结论不一样怎么办？",
     "a": "所以判分主体是确定性规则，模型只做圈定范围的小任务，输入版本也锁死。"
          "这样换个时间、换台机器重跑，拿到的还是同一份结论。",
     "tag": "结果要能复现"},
    {"q": "模型说「我有 90% 把握」，这个数字能直接当概率用吗？",
     "a": "不能直接信。拿人工评审过的真实改动逐条对照后，发现它普遍偏自信；"
          "把这份把握度重新映射一遍，偏差从约 0.158 降到 0.031，"
          "它说九成把握时才真的接近九成。",
     "tag": "把握度要校准"},
    {"q": "要是觉得某条意见评错了，能反驳吗？",
     "a": "能。点那条意见下面的「标记有误」，写清理由和反证；反馈会分类、复核，"
          "确认是误报后会变成下次的回归用例，避免同一个错误再犯。",
     "tag": "评错了怎么办"},
    {"q": "评审还要一会儿，来改一段有漏洞的代码？",
     "a": "练习场里放了 24 道由易到难的题。判分看的不是答案长得像不像，"
          "而是你有没有真的把那段危险写法改掉。",
     "tag": "练习场", "practice": True},
]


def _wait_tips(seed: int = 0) -> dict:
    start = seed % len(_WAIT_QUESTIONS)
    ordered = _WAIT_QUESTIONS[start:] + _WAIT_QUESTIONS[:start]
    return {"tips": ordered, "interval_ms": 5200,
            "practice_url": "/?tab=practice"}


def _parse_chunk_lines(text: str) -> list[tuple[int, str]]:
    out = []
    for line in (text or "").splitlines():
        head, sep, rest = line.partition("|")
        if not sep:
            continue
        try:
            n = int(head.strip())
        except ValueError:
            continue
        if rest.startswith(" "):
            rest = rest[1:]
        out.append((n, rest))
    return out


def _build_file_compare(src_file: dict) -> dict:
    """Rebuild the full before/after source within the reviewer's input scope."""
    line_map: dict[int, str] = {}
    ranges = []
    for ch in src_file.get("chunks", []):
        rows = _parse_chunk_lines(ch.get("text", ""))
        if not rows:
            continue
        for n, text in rows:
            line_map[n] = text
        ranges.append([ch.get("start") or rows[0][0],
                       ch.get("end") or rows[-1][0]])
    ordered = sorted(line_map.items())
    before = [{"n": n, "text": t} for n, t in ordered]

    # Apply the human patch onto the reconstructed old source.
    hunks = sorted(src_file.get("hunks", []),
                   key=lambda h: h.get("old_start") or 0)
    after_lines = list(ordered)
    applied = 0
    for h in hunks:
        start = h.get("old_start") or 0
        removed = h.get("removed") or []
        added = h.get("added") or []
        idx = next((i for i, (n, _) in enumerate(after_lines)
                    if n >= start), None)
        if idx is None:
            continue
        n_del = len(removed) or (h.get("old_len") or 0)
        # Only delete when the reconstructed text matches the removed lines,
        # otherwise keep the original and annotate the hunk as out of scope.
        window = [t for _, t in after_lines[idx:idx + n_del]]
        if removed and [x.rstrip() for x in window] != [
                x.rstrip() for x in removed[:n_del]]:
            continue
        for _ in range(min(n_del, len(after_lines) - idx)):
            after_lines.pop(idx)
        for j, text in enumerate(added):
            after_lines.insert(idx + j, (start + j, text))
        applied += 1

    after = [{"n": start + i, "text": t}
             for i, (_, t) in enumerate(after_lines)]
    # Unified diff rows for the side-by-side view.
    del_set = set()
    for h in hunks:
        s = h.get("old_start") or 0
        for k in range(len(h.get("removed") or [])):
            del_set.add(s + k)
    rows = []
    for n, t in ordered:
        if n in del_set:
            rows.append({"type": "del", "n": n, "text": t})
        else:
            rows.append({"type": "ctx", "n": n, "text": t})
    for h in hunks:
        s = h.get("old_start") or 0
        for j, t in enumerate(h.get("added") or []):
            rows.append({"type": "add", "n": s + j, "text": t})
    return {
        "path": src_file.get("path", ""),
        "is_test": bool(src_file.get("is_test")),
        "fetch_ok": bool(src_file.get("fetch_ok")),
        "n_lines": src_file.get("n_lines", 0),
        "ranges": ranges,
        "before": before, "after": after, "rows": rows,
        "hunks_applied": applied, "n_hunks": len(hunks),
        "n_del": sum(len(h.get("removed") or []) for h in hunks),
        "n_add": sum(len(h.get("added") or []) for h in hunks),
    }


def _compare_data(case_id: str = "", work_id: str = "") -> dict:
    """Data for the full before/after source comparison page."""
    if case_id:
        sources = _load_pr_sources().get("cases", {}).get(case_id)
        if not sources:
            return {"error": "找不到该评测记录", "status": "not_found"}
        rec = _load_pr_record_index().get(case_id, {})
        files = [_build_file_compare(f) for f in sources.get("files", [])]
        return {
            "status": "ok", "kind": "human-pr", "case_id": case_id,
            "repo": sources.get("repo", ""), "pr": sources.get("pr"),
            "title": sources.get("title", ""), "sha": sources.get("sha", ""),
            "files": files, "findings": rec.get("findings", []),
            "align": rec.get("align", {}), "scope": rec.get("scope", {}),
            "issue_title": rec.get("issue_title", ""),
            "issue_body": rec.get("issue_body", ""),
        }
    # Local work: show the real source, never fabricate a "fixed" version.
    files = []
    work_dir = ""
    for root in ("works", os.path.join("data", "works")):
        cand = os.path.join(_STATE["base"], root, work_id)
        if os.path.isdir(cand):
            work_dir = cand
            break
    if work_dir:
        for dirpath, dirnames, filenames in os.walk(work_dir):
            dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
            for name in sorted(filenames):
                if not name.endswith((".py", ".js", ".jsx", ".ts", ".tsx",
                                     ".html", ".css", ".json", ".md")):
                    continue
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, work_dir).replace("\\", "/")
                try:
                    with open(full, encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    continue
                lines = text.splitlines()[:400]
                files.append({
                    "path": rel, "is_test": False, "fetch_ok": True,
                    "n_lines": len(lines), "ranges": [[1, len(lines)]],
                    "before": [{"n": i + 1, "text": t}
                               for i, t in enumerate(lines)],
                    "after": [], "rows": [], "hunks_applied": 0,
                    "n_hunks": 0, "n_del": 0, "n_add": 0,
                })
                if len(files) >= 20:
                    break
            if len(files) >= 20:
                break
    notes = _plain_notes(work_id)
    return {
        "status": "ok", "kind": "local-work", "work_id": work_id,
        "title": notes.get("title", work_id), "files": files,
        "findings": [], "align": {}, "scope": {},
        "messages": notes.get("messages", []),
        "note": "本地作品没有人工改动基准，右侧不展示「改后源码」，"
                "以免虚构结论；左侧是真实提交的源码，右侧给出逐条修改建议。",
    }


class _Handler(BaseHTTPRequestHandler):

    # HTTP/1.1 lets the client wait for "100 Continue" before streaming a
    # large body, so an early error reply cannot reset an upload mid-flight.
    protocol_version = "HTTP/1.1"

    # ---- helpers -------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def log_message(self, *args) -> None:  # quiet default access log
        pass

    # ---- GET -----------------------------------------------------------
    def do_GET(self) -> None:
        from urllib.parse import parse_qs, urlsplit
        parts = urlsplit(self.path)
        path = parts.path
        query = parse_qs(parts.query)
        if path == "/" or path.startswith("/index"):
            self._send(200, _PAGE.encode("utf-8"),
                       "text/html; charset=utf-8")
        elif path.startswith("/assets/"):
            name = os.path.basename(path[len("/assets/"):])
            asset = os.path.join(os.path.dirname(__file__), "assets", name)
            types = {".png": "image/png", ".jpg": "image/jpeg",
                     ".svg": "image/svg+xml", ".webp": "image/webp"}
            ext = os.path.splitext(name)[1].lower()
            if ext in types and os.path.isfile(asset):
                with open(asset, "rb") as fh:
                    self._send(200, fh.read(), types[ext])
            else:
                self._json({"error": "asset not found"}, 404)
        elif path == "/compare":
            from .compare_html import render_compare_page
            self._send(200, render_compare_page(
                case_id=query.get("case", [""])[0],
                work_id=query.get("work", [""])[0],
                finding_id=query.get("finding", [""])[0],
                theme=query.get("theme", ["dark"])[0]).encode("utf-8"),
                "text/html; charset=utf-8")
        elif path == "/api/works":
            self._json({"works": _discover_works(),
                        "tasks": _STATE["tasks"].replace("\\", "/")})
        elif path == "/api/trash":
            from . import trash as trash_mod
            self._json(trash_mod.list_items(_STATE["base"]))
        elif path == "/api/compare":
            self._json(_compare_data(
                case_id=query.get("case", [""])[0],
                work_id=query.get("work", [""])[0]))
        elif path == "/api/plain-notes":
            wid = query.get("work_id", [""])[0]
            self._json(_plain_notes(wid) if wid else {"messages": []})
        elif path == "/api/wait-tips":
            self._json(_wait_tips(int(query.get("seed", ["0"])[0]) or 0))
        elif path == "/api/discrimination":
            # Internal research/CLI audit endpoint.  The product UI deliberately
            # does not surface these validation statistics to end users; use
            # `python -m evivibe.discrimination` or the standalone audit report
            # instead when investigating scoring behaviour.
            from .discrimination import audit_reports
            self._json(audit_reports(
                os.path.join(_STATE["base"], "evivibe-gui-output")))
        elif path == "/api/feedback":
            store = feedback_mod.FeedbackStore(
                feedback_mod.default_path(_STATE["base"]))
            wid = query.get("work_id", [""])[0]
            rows = store.by_work(wid) if wid else store.all()
            self._json({"feedback": [f.to_dict() for f in rows],
                        "stats": store.stats(),
                        "insights": store.insights(),
                        "categories": feedback_mod.CATEGORIES,
                        "status_labels": feedback_mod.STATUS_LABELS,
                        "transitions": feedback_mod.ALLOWED_TRANSITIONS})
        elif path == "/api/feedback/segments":
            self._json(_feedback_segments())
        elif path == "/api/feedback/export":
            self._json(feedback_mod.FeedbackStore(
                feedback_mod.default_path(_STATE["base"])).export_training(
                    feedback_mod.training_path(_STATE["base"])))
        elif path == "/api/human-pr/records":
            p = os.path.join(_STATE["base"], "data", "human_pr_records.json")
            if os.path.isfile(p):
                with open(p, "rb") as fh:
                    self._send(200, fh.read(),
                               "application/json; charset=utf-8")
            else:
                self._json({"error": "human PR records not found"}, 404)
        elif path.startswith("/api/practice/challenges"):
            from .practice import challenges as _ch
            diff = query.get("difficulty", [None])[0]
            items = _ch.all_challenges()
            if diff:
                items = [c for c in items if c.difficulty == diff]
            self._json({"challenges": [c.public_dict() for c in items]})
        elif path.startswith("/api/practice/challenge/"):
            from .practice import challenges as _ch
            cid = path.split("/")[-1]
            c = _ch.by_id(cid)
            self._json(c.public_dict() if c else {"error": "not found"},
                       200 if c else 404)
        elif path == "/api/practice/progress":
            from .practice import challenges as _ch, storage as _st
            prog = _st.load(_st.default_path(_STATE["base"]))
            self._json(prog.stats(_ch.all_challenges()))
        elif path == "/api/disputes":
            work_id = query.get("work_id", [""])[0]
            store = contest.ContestStore(contest.default_path(_STATE["base"]))
            rows = store.by_work(work_id) if work_id else []
            self._json({"disputes": [d.to_dict() for d in rows],
                        "summary": store.summary(work_id)})
        elif path.startswith("/api/report/"):
            from .practice import challenges as _ch
            cid = path.split("/")[-1]
            c = _ch.by_id(cid)
            self._json({"reference": c.reference} if c
                       else {"error": "not found"}, 200 if c else 404)
        elif path.startswith("/api/probe"):
            wdir = query.get("dir", [""])[0]
            self._json({"static_recommended":
                        bool(wdir) and os.path.isdir(wdir)
                        and not _has_runtime_evidence(wdir)})
        elif path.startswith("/report/"):
            raw = path[len("/report/"):]
            name = unquote(os.path.basename(raw))
            report_path = os.path.join(_STATE["out_dir"], name)
            if not os.path.isfile(report_path):
                # BaseHTTPRequestHandler decodes the request line as latin-1;
                # some clients send raw UTF-8 path bytes instead of %-encoding.
                try:
                    alt = os.path.join(_STATE["out_dir"],
                                       os.path.basename(raw).encode("latin-1").decode("utf-8"))
                    if os.path.isfile(alt):
                        report_path = alt
                except (UnicodeEncodeError, UnicodeDecodeError):
                    pass
            if os.path.isfile(report_path):
                with open(report_path, "rb") as fh:
                    self._send(200, fh.read(),
                               "text/html; charset=utf-8")
            else:
                self._json({"error": "report not found"}, 404)
        else:
            self._json({"error": "not found"}, 404)

    # ---- POST ----------------------------------------------------------
    def do_POST(self) -> None:
        if self.path.startswith("/api/trash/"):
            self._handle_trash_api()
            return
        if self.path == "/api/import":
            self._handle_import()
            return
        if self.path == "/api/practice/submit":
            self._handle_practice_submit()
            return
        if self.path == "/api/disputes":
            self._handle_dispute_submit()
            return
        if self.path == "/api/feedback":
            self._handle_feedback_submit()
            return
        if self.path == "/api/feedback/decide":
            self._handle_feedback_decide()
            return
        if self.path != "/api/evaluate":
            self._json({"error": "not found"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            work_dir = body.get("dir", "")
            static_only = bool(body.get("static_only", False))
        except (ValueError, OSError):
            self._json({"error": "bad request"}, 400)
            return
        if not os.path.isdir(work_dir):
            self._json({"error": f"work dir not found: {work_dir}"}, 400)
            return
        try:
            self._json(_eval_one(work_dir, static_only))
        except Exception as exc:  # surface pipeline errors to the UI
            import traceback
            traceback.print_exc()
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def _handle_trash_api(self) -> None:
        """Cleanup gestures: move to bin, restore, or purge permanently."""
        from . import trash as trash_mod
        base, out_dir = _STATE["base"], _STATE["out_dir"]
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except (ValueError, OSError, TypeError):
            self._json({"error": "请求格式不正确"}, 400)
            return
        action = self.path.rsplit("/", 1)[-1]
        try:
            if action == "trash":
                # Resolve against the scanned works rather than trusting a
                # client-supplied path: only known work folders are movable.
                match = next((w for w in _discover_works()
                              if w["dir"] == body.get("dir")), None)
                if not match:
                    raise ValueError("这份作品已不在列表中，请刷新页面后再试")
                item = trash_mod.trash_work(
                    base, out_dir, match["id"], match["dir"], match["title"])
                self._json({"item": item,
                            "count": trash_mod.list_items(base)["count"],
                            "work_count": _count_works()})
            elif action == "restore":
                result = trash_mod.restore(base, out_dir,
                                          str(body.get("id", "")))
                self._json({"result": result, "bin": trash_mod.list_items(base),
                            "work_count": _count_works()})
            elif action == "purge":
                result = trash_mod.purge(base, str(body.get("id", "")) or None)
                self._json({"result": result, "bin": trash_mod.list_items(base)})
            else:
                self._json({"error": "not found"}, 404)
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
        except OSError as exc:
            self._json({"error": "文件操作失败：%s" % exc}, 500)

    def _handle_dispute_submit(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            d = contest.Dispute(
                work_id=str(body.get("work_id", "")),
                finding_id=str(body.get("finding_id", "")),
                finding_title=str(body.get("finding_title", "")),
                reason=str(body.get("reason", "")),
                counter_evidence=str(body.get("counter_evidence", ""))[:1000],
            )
        except (ValueError, OSError, TypeError):
            self._json({"error": "请求格式不正确"}, 400)
            return
        if not d.work_id or not d.finding_id:
            self._json({"error": "缺少作品或缺陷标识"}, 400)
            return
        store = contest.ContestStore(contest.default_path(_STATE["base"]))
        try:
            saved = store.add(
                work_id=d.work_id, finding_id=d.finding_id,
                finding_title=d.finding_title, reason=d.reason,
                counter_evidence=d.counter_evidence)
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
            return
        _refresh_report_with_disputes(d.work_id)
        self._json({"dispute": saved.to_dict(),
                    "summary": store.summary(d.work_id)})

    def _handle_feedback_submit(self) -> None:
        """Intake: classify, persist, and immediately expose tracking state."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, OSError):
            self._json({"error": "请求格式不正确"}, 400)
            return
        work_id = str(body.get("work_id", "")).strip()
        finding_id = str(body.get("finding_id", "")).strip()
        if not work_id or not finding_id:
            self._json({"error": "缺少作品或审计意见标识"}, 400)
            return
        reason = str(body.get("reason", ""))
        counter = str(body.get("counter_evidence", ""))
        category = str(body.get("category", "") or
                       feedback_mod.auto_category(reason, counter))
        if category not in feedback_mod.CATEGORIES:
            category = "other"
        store = feedback_mod.FeedbackStore(
            feedback_mod.default_path(_STATE["base"]))
        try:
            fb = store.add(
                work_id=work_id, finding_id=finding_id,
                finding_title=str(body.get("finding_title", "")),
                category=category, reason=reason,
                counter_evidence=counter,
                expected=str(body.get("expected", "")),
                source=str(body.get("source", "gui")))
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
            return
        # Auto-triage deterministic categories; 'other' waits for a human.
        if category != "other" and fb.status == "new":
            fb = store.triage(fb.id, category=category) or fb
        store.write_insights(feedback_mod.insights_path(_STATE["base"]))
        self._json({"feedback": fb.to_dict(), "stats": store.stats(),
                    "insights": store.insights()})

    def _handle_feedback_decide(self) -> None:
        """Tracking: state transition, recategorisation and regression export."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, OSError):
            self._json({"error": "请求格式不正确"}, 400)
            return
        store = feedback_mod.FeedbackStore(
            feedback_mod.default_path(_STATE["base"]))
        fid = str(body.get("id", ""))
        category = str(body.get("category", ""))
        try:
            if category and category in feedback_mod.CATEGORIES:
                fb = store.triage(fid, category=category,
                                  assignee=str(body.get("assignee", "")))
                if not fb:
                    self._json({"error": "反馈不存在"}, 404)
                    return
            to = str(body.get("to", ""))
            if to:
                fb = store.decide(
                    fid, to=to, note=str(body.get("note", "")),
                    actor=str(body.get("actor", "reviewer")),
                    assignee=str(body.get("assignee", "")),
                    resolution=str(body.get("resolution", "")))
                if not fb:
                    self._json({"error": "反馈不存在或状态流转不合法"}, 400)
                    return
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
            return
        export = store.export_training(
            feedback_mod.training_path(_STATE["base"]))
        store.write_insights(feedback_mod.insights_path(_STATE["base"]))
        _refresh_report_with_disputes(fb.work_id)
        self._json({"feedback": fb.to_dict(), "stats": store.stats(),
                    "insights": store.insights(),
                    "regression_samples": export["n"]})

    def _handle_practice_submit(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            cid, code = body.get("id", ""), body.get("code", "")
        except (ValueError, OSError):
            self._json({"error": "bad request"}, 400)
            return
        from .practice import challenges as _ch, engine as _en, storage as _st
        ch = _ch.by_id(cid)
        if not ch:
            self._json({"error": "题目不存在"}, 404)
            return
        attempt = _en.grade(ch, code)
        _st.record(attempt, _st.default_path(_STATE["base"]))
        self._json({
            "score": attempt.score, "passed": attempt.passed,
            "breakdown": {k: getattr(attempt.breakdown, k) for k in
                          ("completeness", "correctness", "security",
                           "quality", "total")},
            "detail": attempt.detail,
        })

    def _handle_import(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        filename = unquote(self.headers.get("X-Filename", "upload.zip"))

        # Always consume the whole request body before replying. Replying while
        # the browser is still streaming makes Chrome/Edge abort with
        # "TypeError: Failed to fetch" and hides the real error message.
        too_large = length > _MAX_UPLOAD
        payload = b""
        if 0 < length <= _MAX_UPLOAD:
            payload = self.rfile.read(length)
        elif too_large:
            remaining = length
            chunk = b""
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
            self._json({"error": "压缩包超过 80 MB 限制，请删掉依赖目录后重新压缩"}, 400)
            return
        if not payload:
            self._json({"error": "文件为空或请求体读取失败"}, 400)
            return
        try:
            info = _import_work(filename, payload)
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
            return
        except OSError as exc:
            self._json({"error": f"写入失败: {exc}"}, 500)
            return
        except Exception as exc:  # never drop the connection without a JSON reply
            self._json({"error": f"导入失败: {type(exc).__name__}: {exc}"}, 500)
            return
        self._json(info)


# ---------------------------------------------------------------------------
_PAGE = r"""<!DOCTYPE html>
<html lang="zh" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>EviVibe · __VERSION__</title>
<style>
  :root, html[data-theme="dark"] {
    color-scheme: dark;
    --bg: #060c18;
    --bg-grad: radial-gradient(1100px 520px at 14% -10%, rgba(29,123,255,.19), transparent 70%),
               radial-gradient(840px 440px at 94% 2%, rgba(57,198,255,.09), transparent 72%);
    --surface: #0c1728;
    --surface-2: #111f34;
    --surface-3: #172a44;
    --ink: #e8f4ff;
    --muted: #8aa6c4;
    --faint: #5f7f9e;
    --brand: #39c6ff;
    --brand-hover: #6fd8ff;
    --brand-soft: rgba(57,198,255,.12);
    --line: rgba(96,178,255,.16);
    --line-soft: rgba(96,178,255,.08);
    --dash: rgba(96,178,255,.30);
    --ok: #5ee6a8; --bad: #ff7c86; --warn: #f3c674;
    --shadow: 0 2px 22px rgba(0,0,0,.34);
    --shadow-hover: 0 12px 38px rgba(0,0,0,.48);
    --header-bg: rgba(6,12,24,.78);
    --glass: blur(22px) saturate(140%);
    --glow: 0 0 26px rgba(57,198,255,.32);
    --ease: cubic-bezier(.22,.68,.24,1);
    --spring: cubic-bezier(.2,.9,.3,1.06);
  }
  html[data-theme="light"] {
    color-scheme: light;
    --bg: #eef5fc;
    --bg-grad: radial-gradient(1000px 480px at 14% -10%, rgba(29,123,255,.12), transparent 70%),
               radial-gradient(760px 400px at 92% 2%, rgba(57,198,255,.10), transparent 72%);
    --surface: #ffffff;
    --surface-2: #eaf2fb;
    --surface-3: #dde9f7;
    --ink: #10263f;
    --muted: #5a7590;
    --faint: #839bb3;
    --brand: #1279d8;
    --brand-hover: #0a5fae;
    --brand-soft: rgba(18,121,216,.10);
    --line: rgba(18,84,150,.14);
    --line-soft: rgba(18,84,150,.07);
    --dash: rgba(18,84,150,.24);
    --ok: #2f7d5b; --bad: #b3493f; --warn: #8a6d3b;
    --shadow: 0 2px 20px rgba(18,84,150,.09);
    --shadow-hover: 0 10px 30px rgba(18,84,150,.16);
    --header-bg: rgba(238,245,252,.80);
    --glass: blur(22px) saturate(140%);
    --glow: 0 0 20px rgba(18,121,216,.18);
    --ease: cubic-bezier(.22,.68,.24,1);
    --spring: cubic-bezier(.2,.9,.3,1.06);
  }
  * { box-sizing: border-box; }
  html { -webkit-font-smoothing: antialiased; scroll-behavior: smooth; }
  body { font-family: -apple-system, BlinkMacSystemFont, system-ui, "PingFang SC", "Microsoft YaHei", sans-serif;
         margin: 0; min-height: 100vh; background: var(--bg-grad), var(--bg);
         background-attachment: fixed; color: var(--ink); font-size: 14px; line-height: 1.6;
         transition: background-color 280ms var(--ease), color 280ms var(--ease); }
  ::selection { background: rgba(10,132,255,.28); }
  ::-webkit-scrollbar { width: 10px; height: 10px; }
  ::-webkit-scrollbar-thumb { background: rgba(140,140,150,.30); border-radius: 999px;
       border: 3px solid transparent; background-clip: content-box; }
  ::-webkit-scrollbar-track { background: transparent; }
  button, input, textarea { font-family: inherit; }
  button:focus-visible, input:focus-visible, textarea:focus-visible {
      outline: 2px solid var(--brand); outline-offset: 2px; }
  .hint { color: var(--muted); font-size: 12px; }
  .err { color: var(--bad); }
  .ok { color: var(--ok); }

  /* ---------- header & glass brand ---------- */
  header { position: sticky; top: 0; z-index: 30; background: var(--header-bg);
           backdrop-filter: saturate(180%) blur(20px); -webkit-backdrop-filter: saturate(180%) blur(20px);
           transition: background 280ms var(--ease); }
  header .bar { max-width: 1160px; margin: 0 auto; padding: 14px 24px;
                display: flex; align-items: center; gap: 16px; }
  .brand { display: flex; align-items: center; gap: 12px; flex: 0 0 auto; }
  .brand-mark { position: relative; width: 42px; height: 42px; border-radius: 13px; flex: 0 0 auto;
        display: grid; place-items: center; overflow: hidden;
        background: linear-gradient(150deg, rgba(255,255,255,.24) 0%, rgba(255,255,255,.06) 44%, rgba(10,132,255,.24) 100%);
        border: 1px solid rgba(255,255,255,.28);
        backdrop-filter: blur(16px) saturate(190%); -webkit-backdrop-filter: blur(16px) saturate(190%);
        box-shadow: inset 0 1px 0 rgba(255,255,255,.42), inset 0 -1px 0 rgba(0,0,0,.22),
                    0 6px 20px rgba(0,0,0,.32), 0 0 0 1px rgba(255,255,255,.05);
        transition: transform 280ms var(--spring), box-shadow 280ms var(--ease); }
  .brand:hover .brand-mark { transform: translateY(-1px) scale(1.035);
        box-shadow: inset 0 1px 0 rgba(255,255,255,.5), inset 0 -1px 0 rgba(0,0,0,.22),
                    0 10px 26px rgba(0,0,0,.38), 0 0 0 1px rgba(255,255,255,.07); }
  .brand-mark::before { content: ''; position: absolute; inset: 0; pointer-events: none;
        background: linear-gradient(122deg, rgba(255,255,255,.32), rgba(255,255,255,0) 46%); }
  .brand-mark svg { position: relative; z-index: 1; display: block; }
  .brand-name { display: block; font-size: 20px; font-weight: 600; letter-spacing: -.035em;
                color: var(--ink); line-height: 1.05; }
  .brand-sub { display: block; margin-top: 5px; font-size: 9px; font-weight: 500;
               letter-spacing: .19em; text-transform: uppercase; color: var(--faint); line-height: 1; }
  html[data-theme="light"] .brand-mark { border-color: rgba(255,255,255,.9);
        background: linear-gradient(150deg, rgba(255,255,255,.92), rgba(213,232,255,.62) 46%, rgba(0,122,255,.30));
        box-shadow: inset 0 1px 0 rgba(255,255,255,.95), inset 0 -1px 0 rgba(0,0,0,.08),
                    0 6px 18px rgba(0,64,150,.18); }
  html[data-theme="light"] .brand-mark::before {
        background: linear-gradient(122deg, rgba(255,255,255,.8), rgba(255,255,255,0) 50%); }
  html[data-theme="light"] .brand-mark path { stroke: #007aff; }

  .tabs { position: relative; display: flex; gap: 2px; margin-left: auto; padding: 3px;
          background: var(--surface-2); border-radius: 11px;
          transition: background 280ms var(--ease); }
  .tabs-ind { position: absolute; top: 3px; left: 0; height: calc(100% - 6px);
        border-radius: 8px; background: var(--surface);
        box-shadow: 0 1px 5px rgba(0,0,0,.20);
        transition: transform 280ms var(--spring), width 280ms var(--spring), background 280ms var(--ease);
        pointer-events: none; }
  html[data-theme="light"] .tabs-ind { box-shadow: 0 1px 4px rgba(0,0,0,.10); }
  .tabs button { position: relative; z-index: 1; border: 0; background: transparent;
        color: var(--muted); padding: 6px 16px; border-radius: 8px; font-size: 12px;
        font-weight: 400; cursor: pointer;
        transition: color 260ms var(--ease); }
  .tabs button:hover { color: var(--ink); }
  .tabs button.active { color: var(--ink); font-weight: 500; }
  .theme-toggle { position: relative; width: 36px; height: 36px; flex: 0 0 auto;
        border-radius: 10px; border: 1px solid var(--line); background: var(--surface);
        cursor: pointer; color: var(--muted);
        transition: background 280ms var(--ease), border-color 260ms var(--ease), transform 220ms var(--ease); }
  .theme-toggle:hover { color: var(--ink); border-color: var(--brand); }
  .theme-toggle:active { transform: scale(.94); }
  .theme-toggle svg { position: absolute; top: 9px; left: 9px; width: 16px; height: 16px;
        transition: opacity 260ms var(--ease), transform 280ms var(--spring); }
  html[data-theme="dark"] .i-sun { opacity: 1; transform: rotate(0) scale(1); }
  html[data-theme="dark"] .i-moon { opacity: 0; transform: rotate(-50deg) scale(.55); }
  html[data-theme="light"] .i-sun { opacity: 0; transform: rotate(50deg) scale(.55); }
  html[data-theme="light"] .i-moon { opacity: 1; transform: rotate(0) scale(1); }

  /* ---------- layout ---------- */
  main { max-width: 1160px; margin: 52px auto 96px; padding: 0 24px; }
  .view { display: none; }
  .view.active { display: block; animation: viewIn 280ms var(--ease); }
  @keyframes viewIn { from { opacity: 0; transform: translateY(5px); } to { opacity: 1; transform: none; } }
  .enter { animation: cardIn 280ms var(--ease) both; animation-delay: var(--d, 0ms); }
  @keyframes cardIn { from { opacity: 0; transform: translateY(7px); } to { opacity: 1; transform: none; } }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { animation-duration: .01ms !important; transition-duration: .01ms !important; }
    .enter { animation: none !important; opacity: 1 !important; }
  }

  /* ---------- drop ---------- */
  .drop { min-height: 224px; display: flex; flex-direction: column; align-items: center;
          justify-content: center; gap: 12px; text-align: center; background: var(--surface);
          border: 1.5px dashed var(--dash); border-radius: 14px; padding: 32px 24px;
          box-shadow: var(--shadow);
          transition: border-color 260ms var(--ease), background 260ms var(--ease), transform 280ms var(--spring); }
  .drop.over { border-color: var(--brand); background: var(--brand-soft); transform: scale(1.006); }
  .drop-mark { width: 40px; height: 40px; border-radius: 12px; background: var(--brand-soft);
               color: var(--brand); display: grid; place-items: center;
               transition: transform 280ms var(--spring), background 260ms var(--ease); }
  .drop-mark svg { width: 20px; height: 20px; display: block; }
  .drop.over .drop-mark { transform: translateY(-3px) scale(1.08); }
  .drop-title { font-size: 17px; font-weight: 500; letter-spacing: -.015em;
                transition: color 260ms var(--ease); }
  .drop.over .drop-title { color: var(--brand); }
  .drop-sub { color: var(--muted); font-size: 12px; margin-top: 2px; }
  .drop-actions { display: flex; align-items: center; justify-content: center;
                  gap: 8px; flex-wrap: wrap; margin-top: 4px; }
  .drop button, .btn-main, .btn-ghost, .card button { padding: 8px 16px; border-radius: 8px;
      font-size: 12.5px; font-weight: 500; cursor: pointer; border: 1px solid transparent;
      transition: background 260ms var(--ease), color 260ms var(--ease),
                  border-color 260ms var(--ease), transform 220ms var(--ease); }
  .drop button:active, .btn-main:active, .btn-ghost:active, .card button:active { transform: scale(.97); }
  .drop button, .btn-main, .card button { background: var(--brand); color: #fff; }
  .drop button:hover, .btn-main:hover, .card button:hover { background: var(--brand-hover); }
  .drop button:disabled, .btn-main:disabled, .card button:disabled { opacity: .55; cursor: wait; transform: none; }
  .drop button.ghost, .btn-ghost { background: var(--surface); color: var(--ink); border-color: var(--line); }
  .drop button.ghost:hover, .btn-ghost:hover { background: var(--surface-2); }
  .inline-check { display: inline-flex; align-items: center; gap: 6px; color: var(--muted);
                  font-size: 12px; margin-left: 4px; white-space: nowrap; cursor: pointer;
                  transition: color 260ms var(--ease); }
  .inline-check:hover { color: var(--ink); }
  .inline-check input { accent-color: var(--brand); width: 14px; height: 14px; }
  .status { font-size: 12px; margin-top: 4px; min-height: 18px; color: var(--muted); }
  .spinner { display: inline-block; width: 11px; height: 11px; margin-right: 6px; vertical-align: -1px;
             border-radius: 50%; border: 1.5px solid rgba(255,255,255,.35);
             border-top-color: #fff; animation: spin .7s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }

  /* ---------- cleanup shelf + trash bin ---------- */
  .shelf { display: flex; align-items: center; justify-content: space-between;
           flex-wrap: wrap; gap: 14px; margin-top: 26px; }
  .shelf-copy { display: flex; align-items: baseline; gap: 10px; }
  .shelf-copy b { font-size: 14px; font-weight: 500; letter-spacing: -.01em; }
  .trash-bin { display: flex; align-items: center; gap: 11px; padding: 9px 13px;
       border: 1px dashed var(--dash); border-radius: 12px; background: var(--surface);
       cursor: pointer; transition: transform 240ms var(--spring),
                  border-color 240ms var(--ease), background 240ms var(--ease); }
  .trash-bin:hover { border-color: var(--brand); }
  .trash-bin > svg { width: 20px; height: 20px; flex: 0 0 auto; color: var(--muted);
       transition: color 240ms var(--ease); }
  .trash-bin .tb-copy { display: flex; flex-direction: column; line-height: 1.35; }
  .trash-bin .tb-copy b { font-size: 12.5px; font-weight: 500; }
  .trash-bin .tb-copy span { font-size: 11px; color: var(--muted); }
  .trash-bin.hot { border-color: var(--bad); background: rgba(255,124,134,.10);
       transform: scale(1.03); }
  .trash-bin.hot > svg, .trash-bin.hot .tb-copy b { color: var(--bad); }
  .trash-bin.busy { opacity: .6; pointer-events: none; }
  .tb-open { border: 1px solid var(--line); background: var(--surface-2);
       color: var(--ink); border-radius: 8px; padding: 6px 10px;
       font-size: 11.5px; cursor: pointer; white-space: nowrap; }
  .tb-open:hover { border-color: var(--brand); }
  .cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
           gap: 16px; margin-top: 14px; }
  .card[draggable="true"] { cursor: grab; }
  .card.dragging { opacity: .4; transform: scale(.98); }

  /* ---------- bin drawer ---------- */
  .tb-overlay { position: fixed; inset: 0; z-index: 65; background: rgba(0,0,0,.55);
       backdrop-filter: blur(6px); -webkit-backdrop-filter: blur(6px);
       display: flex; justify-content: flex-end; }
  .tb-overlay[hidden] { display: none; }
  .tb-panel { width: min(520px, 100%); height: 100%; overflow-y: auto;
       background: var(--surface); border-left: 1px solid var(--line);
       padding: 28px 26px 50px; box-shadow: -20px 0 60px rgba(0,0,0,.35);
       animation: drawerIn 300ms var(--spring); }
  .tb-panel-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; }
  .tb-panel h3 { margin: 0; font-size: 18px; font-weight: 500; letter-spacing: -.02em; }
  .tb-panel-head p { margin: 6px 0 0; }
  .tb-close { border: 1px solid var(--line); background: var(--surface-2);
       color: var(--ink); border-radius: 9px; width: 32px; height: 32px;
       cursor: pointer; font-size: 16px; line-height: 1; flex: 0 0 auto; }
  .tb-list { margin-top: 24px; }
  .tb-empty { border: 1px dashed var(--dash); border-radius: 12px; padding: 26px 18px;
       color: var(--muted); font-size: 12.5px; line-height: 1.8; text-align: center; }
  .tb-row { display: flex; align-items: center; justify-content: space-between;
       gap: 12px; border: 1px solid var(--line); border-radius: 12px;
       background: var(--surface-2); padding: 13px 14px; margin-bottom: 10px; }
  .tb-row-main { min-width: 0; display: flex; flex-direction: column; gap: 3px; }
  .tb-row-main b { font-size: 13px; font-weight: 500; overflow: hidden;
       text-overflow: ellipsis; white-space: nowrap; }
  .tb-row-btns { display: flex; gap: 6px; flex: 0 0 auto; }
  .tb-row-btns button { border: 1px solid var(--line); background: var(--surface);
       color: var(--ink); border-radius: 8px; padding: 6px 10px;
       font-size: 11.5px; cursor: pointer; white-space: nowrap; }
  .tb-row-btns button:hover { border-color: var(--brand); }
  .tb-row-btns button.danger { color: var(--bad); }
  .tb-row-btns button.danger.armed { background: var(--bad); color: #fff; border-color: transparent; }
  .tb-foot { display: flex; align-items: center; gap: 12px; flex-wrap: wrap;
       margin-top: 22px; padding-top: 18px; border-top: 1px solid var(--line); }
  .tb-foot button { border: 1px solid var(--line); background: var(--surface-2);
       color: var(--bad); border-radius: 8px; padding: 7px 12px;
       font-size: 12px; cursor: pointer; }
  .tb-foot button.armed { background: var(--bad); color: #fff; border-color: transparent; }

  /* ---------- work cards ---------- */
  .card { position: relative; background: var(--surface); border-radius: 12px; padding: 20px;
          box-shadow: var(--shadow);
          transition: transform 280ms var(--spring), box-shadow 280ms var(--ease), background 280ms var(--ease); }
  .card:hover { transform: translateY(-3px); box-shadow: var(--shadow-hover); }
  .card h3 { margin: 0; padding-right: 76px; font-size: 15px; font-weight: 500; letter-spacing: -.015em; }
  .card .meta { color: var(--muted); font-size: 11.5px; margin-top: 5px; }
  .card .req { color: var(--muted); font-size: 12px; line-height: 1.65; margin-top: 12px;
               display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .card button { position: absolute; top: 18px; right: 20px; padding: 6px 14px; font-size: 12px; }

  /* ---------- result ---------- */
  /* ---------- human PR records ---------- */
  .hp { margin-top: 56px; }
  .hp-head { display: flex; align-items: flex-end; justify-content: space-between;
             gap: 20px; margin-bottom: 18px; }
  .hp-head h2 { margin: 0; font-size: 17px; font-weight: 500; letter-spacing: -.02em; color: var(--ink); }
  .hp-head p { margin: 6px 0 0; }
  .hp-count { flex: 0 0 auto; font-size: 12px; color: var(--brand); background: var(--brand-soft);
              border: 1px solid var(--line); border-radius: 980px; padding: 5px 12px;
              font-variant-numeric: tabular-nums; }
  .hp-tools { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 16px; }
  .hp-tools input, .hp-tools select { height: 36px; border-radius: 9px; border: 1px solid var(--line);
       background: var(--surface); color: var(--ink); padding: 0 12px; font-size: 12.5px;
       transition: border-color 220ms var(--ease), background 280ms var(--ease); }
  .hp-tools input { flex: 1 1 260px; min-width: 180px; }
  .hp-tools input::placeholder { color: var(--faint); }
  .hp-tools input:focus, .hp-tools select:focus { border-color: var(--brand); outline: none; }
  .hp-chips { display: flex; gap: 2px; padding: 3px; background: var(--surface-2); border-radius: 10px; }
  .hp-chips button { border: 0; background: transparent; color: var(--muted); font-size: 12px;
       padding: 6px 12px; border-radius: 8px; cursor: pointer;
       transition: color 220ms var(--ease), background 220ms var(--ease); }
  .hp-chips button.active { background: var(--surface); color: var(--ink); box-shadow: 0 1px 5px rgba(0,0,0,.18); }
  .hp-list { display: grid; gap: 8px; }
  .hp-row { display: grid; grid-template-columns: 1fr auto; gap: 4px 18px; align-items: center;
       background: var(--surface); border: 1px solid var(--line); border-radius: 12px;
       padding: 14px 18px; cursor: pointer;
       transition: transform 240ms var(--spring), border-color 240ms var(--ease), box-shadow 240ms var(--ease); }
  .hp-row:hover { transform: translateY(-2px); border-color: var(--brand); box-shadow: var(--shadow-hover); }
  .hp-row .t { font-size: 13.5px; font-weight: 500; color: var(--ink);
       overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .hp-row .m { font-size: 11.5px; color: var(--muted); margin-top: 3px;
       overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .hp-row .side { text-align: right; display: flex; flex-direction: column; align-items: flex-end; gap: 5px; }
  .hp-tag { font-size: 11px; border-radius: 980px; padding: 3px 10px;
       border: 1px solid var(--line); color: var(--muted); white-space: nowrap; }
  .hp-tag.hit { color: var(--ok); background: rgba(74,222,155,.10); border-color: transparent; }
  .hp-tag.miss { color: var(--bad); background: rgba(255,122,110,.10); border-color: transparent; }
  .hp-metrics { font-size: 11px; color: var(--faint); font-variant-numeric: tabular-nums; white-space: nowrap; }
  .hp-pager { display: flex; justify-content: center; align-items: center; gap: 10px; margin-top: 18px; }
  .hp-pager button { border: 1px solid var(--line); background: var(--surface); color: var(--ink);
       border-radius: 9px; padding: 7px 14px; font-size: 12px; cursor: pointer; }
  .hp-pager button:disabled { opacity: .4; cursor: default; }
  .hp-pager span { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
  .hp-overlay { position: fixed; inset: 0; z-index: 60; background: rgba(0,0,0,.55);
       backdrop-filter: blur(6px); -webkit-backdrop-filter: blur(6px);
       display: flex; justify-content: flex-end; }
  .hp-overlay[hidden] { display: none; }
  .hp-drawer { width: min(640px, 100%); height: 100%; overflow-y: auto; background: var(--surface);
       border-left: 1px solid var(--line); padding: 28px 30px 60px;
       box-shadow: -20px 0 60px rgba(0,0,0,.35); animation: drawerIn 300ms var(--spring); }
  @keyframes drawerIn { from { transform: translateX(28px); opacity: .6; } to { transform: none; opacity: 1; } }
  .hp-drawer h3 { margin: 0; font-size: 18px; font-weight: 500; letter-spacing: -.02em; line-height: 1.4; }
  .hp-drawer .close { float: right; border: 1px solid var(--line); background: var(--surface-2);
       color: var(--ink); border-radius: 9px; width: 32px; height: 32px;
       cursor: pointer; font-size: 16px; line-height: 1; }
  .hp-sec { margin-top: 26px; }
  .hp-sec > h4 { margin: 0 0 10px; font-size: 12px; font-weight: 500; color: var(--muted);
       letter-spacing: .06em; text-transform: uppercase; }
  .hp-kv { display: grid; grid-template-columns: 104px 1fr; gap: 6px 12px; font-size: 12.5px; }
  .hp-kv dt { color: var(--muted); } .hp-kv dd { margin: 0; color: var(--ink); word-break: break-word; }
  .hp-finding { border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px;
       margin-bottom: 10px; background: var(--surface-2); }
  .hp-finding .ft { font-size: 13px; font-weight: 500; color: var(--ink); }
  .hp-finding .fm { font-size: 11.5px; color: var(--muted); margin-top: 4px; }
  .hp-finding .fd { font-size: 12.5px; margin-top: 9px; line-height: 1.7; }
  .hp-code { font-family: ui-monospace, Consolas, monospace; font-size: 11.5px; color: var(--muted);
       background: var(--bg); border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px;
       margin-top: 8px; white-space: pre-wrap; word-break: break-word; }
  .hp-diff { font-family: ui-monospace, Consolas, monospace; font-size: 11.5px; white-space: pre-wrap;
       word-break: break-word; border-radius: 8px; padding: 10px 12px; margin-top: 8px;
       border: 1px solid var(--line); background: var(--bg); }
  .hp-diff .del { color: var(--bad); } .hp-diff .add { color: var(--ok); }
  .hp-badges { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
  @media (max-width: 620px) {
    .hp-drawer { padding: 22px 18px 50px; }
    .hp-row { grid-template-columns: 1fr; }
    .hp-row .side { align-items: flex-start; flex-direction: row; }
  }

  .result { margin-top: 52px; min-height: 160px; scroll-margin-top: 90px; }
  .result-head { display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap;
    margin: 0 0 22px; padding-bottom: 14px; border-bottom: 1px solid var(--line); }
  .result-head b { font-size: 17px; font-weight: 640; letter-spacing: -.01em; }
  .result-head .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--brand);
    box-shadow: 0 0 12px var(--brand); align-self: center; }
  .result-head .hint { margin-left: auto; }
  .scorebox { display: flex; align-items: center; gap: 16px; flex-wrap: wrap;
              animation: viewIn 300ms var(--ease); }
  .big { font-size: 66px; font-weight: 500; line-height: 1; letter-spacing: -.045em;
         font-variant-numeric: tabular-nums; }
  .big.ok { color: var(--ok); } .big.gated { color: var(--bad); }
  .badge { padding: 4px 12px; border-radius: 8px; font-size: 11.5px; font-weight: 500; align-self: center; }
  .badge.ok { background: rgba(74,222,155,.12); color: var(--ok); }
  .badge.gated { background: rgba(255,122,110,.12); color: var(--bad); }
  .badge.err { background: rgba(226,189,107,.12); color: var(--warn); }
  html[data-theme="light"] .badge.ok { background: rgba(47,125,91,.10); }
  html[data-theme="light"] .badge.gated { background: rgba(179,73,63,.10); }
  html[data-theme="light"] .badge.err { background: rgba(138,109,59,.10); }
  .gates, .dims { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 20px; }
  .gate, .dim { font-size: 11.5px; padding: 5px 10px; border-radius: 8px;
                background: var(--surface-2); color: var(--muted); }
  .gate.pass { background: rgba(74,222,155,.10); color: var(--ok); }
  .gate.fail { background: rgba(255,122,110,.10); color: var(--bad); }
  html[data-theme="light"] .gate.pass { background: rgba(47,125,91,.08); }
  html[data-theme="light"] .gate.fail { background: rgba(179,73,63,.08); }
  .dim b { color: var(--ink); margin-left: 5px; font-weight: 500; font-variant-numeric: tabular-nums; }
  .findings { list-style: none; margin: 24px 0 0; padding: 0; }
  .findings li { display: flex; align-items: flex-start; gap: 16px; padding: 10px 0; }
  .finding-main { flex: 1; min-width: 0; }
  .finding-title { font-size: 13px; font-weight: 500; }
  .sev { display: inline-block; width: 7px; height: 7px; border-radius: 50%;
         margin-right: 8px; vertical-align: 2px; }
  .sev.blocker { background: #ff7a6e; } .sev.critical { background: #e8a06a; }
  .sev.major { background: #c7bb72; } .sev.minor { background: #7ea6cc; }
  .dispute-btn { border: 0; background: transparent; color: var(--brand);
                 font-size: 12px; cursor: pointer; padding: 1px 0; white-space: nowrap; }
  .dispute-btn:hover { text-decoration: underline; }
  .finding-ops { display: flex; gap: 12px; flex: 0 0 auto; padding-top: 10px; }
  .dispute-badge { display: inline-block; margin-top: 8px; padding: 3px 10px;
                   border-radius: 8px; background: rgba(226,189,107,.12); color: var(--warn);
                   font-size: 11.5px; }
  .dispute-badge.accepted { background: rgba(255,122,110,.12); color: var(--bad); }
  .dispute-badge.rejected { background: var(--surface-2); color: var(--muted); }
  .dispute-form { margin-top: 12px; display: flex; flex-direction: column; gap: 8px; max-width: 620px; }
  .dispute-form textarea, .dispute-form input { width: 100%; padding: 10px 12px;
      border: 1px solid var(--line); border-radius: 8px; font: inherit; font-size: 12px;
      background: var(--surface); color: var(--ink); }
  .dispute-form textarea { min-height: 68px; resize: vertical; }
  .dispute-form .row { display: flex; gap: 8px; }
  .dispute-form .row button { padding: 7px 14px; font-size: 11.5px; }
  .report-link { display: flex; align-items: center; gap: 16px; margin-top: 30px;
    padding: 18px 20px; border-radius: 14px; text-decoration: none; color: var(--ink);
    background: var(--surface); border: 1px solid var(--line);
    box-shadow: var(--shadow); transition: border-color 200ms var(--ease),
      box-shadow 200ms var(--ease), transform 200ms var(--ease); }
  .report-link:hover { border-color: var(--brand); box-shadow: var(--glow);
    transform: translateY(-1px); }
  .report-link .rl-icon { width: 38px; height: 38px; flex: 0 0 auto; border-radius: 10px;
    display: grid; place-items: center; background: var(--brand-soft); color: var(--brand); }
  .report-link .rl-icon svg { width: 19px; height: 19px; }
  .report-link .rl-body { display: flex; flex-direction: column; gap: 2px; }
  .report-link .rl-body b { font-size: 13.5px; font-weight: 620; }
  .report-link .rl-body .hint { font-size: 11.5px; }
  .report-link .rl-go { margin-left: auto; font-size: 18px; color: var(--brand); }

  /* ---------- practice list ---------- */
  .practice-top { display: flex; align-items: center; justify-content: space-between;
                  gap: 24px; margin-bottom: 28px; flex-wrap: wrap; }
  .stat-row { display: flex; gap: 36px; flex-wrap: wrap; }
  .stat { min-width: 0; }
  .stat b { display: block; font-size: 29px; font-weight: 500; letter-spacing: -.035em;
            color: var(--ink); font-variant-numeric: tabular-nums; line-height: 1.15; }
  .stat span { font-size: 11.5px; color: var(--muted); }
  .pl-filter { position: relative; display: flex; gap: 2px; padding: 4px;
               background: var(--surface-2); border-radius: 999px; }
  .filter-ind { position: absolute; top: 4px; left: 0; height: calc(100% - 8px);
        border-radius: 999px; background: var(--surface);
        box-shadow: 0 1px 5px rgba(0,0,0,.20);
        transition: transform 280ms var(--spring), width 280ms var(--spring), background 280ms var(--ease);
        pointer-events: none; }
  html[data-theme="light"] .filter-ind { box-shadow: 0 1px 4px rgba(0,0,0,.10); }
  .pl-filter button { position: relative; z-index: 1; padding: 5px 15px; border: 0;
        background: transparent; border-radius: 999px; cursor: pointer;
        font-size: 11.5px; color: var(--muted);
        transition: color 260ms var(--ease); }
  .pl-filter button:hover { color: var(--ink); }
  .pl-filter button.active { color: var(--ink); font-weight: 500; }
  .pl-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(262px, 1fr)); gap: 16px; }
  .pl-card { background: var(--surface); border-radius: 12px; padding: 20px; cursor: pointer;
             box-shadow: var(--shadow);
             transition: transform 280ms var(--spring), box-shadow 280ms var(--ease), background 280ms var(--ease); }
  .pl-card:hover { transform: translateY(-3px); box-shadow: var(--shadow-hover); }
  .pl-card h4 { margin: 0; font-size: 15px; font-weight: 500; letter-spacing: -.015em; }
  .pl-card .tags { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 12px; }
  .pl-card .hint { margin-top: 12px; }
  .tag { font-size: 11px; padding: 3px 9px; border-radius: 8px;
         background: var(--surface-2); color: var(--muted); }
  .tag.easy { background: rgba(74,222,155,.12); color: var(--ok); }
  .tag.medium { background: rgba(226,189,107,.13); color: var(--warn); }
  .tag.hard { background: rgba(255,122,110,.12); color: var(--bad); }
  .tag.solved { background: rgba(74,222,155,.16); color: var(--ok); }
  html[data-theme="light"] .tag.easy { background: #eaf4ee; color: #2f7d5b; }
  html[data-theme="light"] .tag.medium { background: #f7f2e7; color: #8a6d3b; }
  html[data-theme="light"] .tag.hard { background: #fbedeb; color: #b3493f; }
  html[data-theme="light"] .tag.solved { background: rgba(47,125,91,.12); }

  /* ---------- challenge detail ---------- */
  .detail-head { display: flex; align-items: flex-start; gap: 16px; margin-bottom: 32px; }
  .back { border: 1px solid var(--line); background: var(--surface); width: 34px; height: 34px;
          border-radius: 9px; color: var(--muted); font-size: 17px; cursor: pointer;
          box-shadow: var(--shadow);
          transition: color 260ms var(--ease), transform 220ms var(--ease); }
  .back:hover { color: var(--ink); }
  .back:active { transform: scale(.94); }
  .detail-head h1 { margin: 0; font-size: 28px; font-weight: 500; letter-spacing: -.03em; }
  .detail-head .hint { margin-top: 4px; }
  .detail-actions { margin-left: auto; display: flex; gap: 8px; align-items: center; }
  .detail-actions .btn-ghost { margin-left: 0; }
  .detail-desc { color: var(--ink); font-size: 14px; line-height: 1.8;
                 max-width: 800px; margin: 32px 0 12px; }
  .detail-desc code { background: var(--surface-2); padding: 2px 6px; border-radius: 5px; }
  .rewrite-note { display: inline-flex; align-items: center; gap: 8px; margin: 8px 0 16px;
        color: var(--muted); font-size: 12px; }
  .rewrite-note::before { content: ''; width: 5px; height: 5px; border-radius: 50%;
        background: var(--warn); flex: 0 0 auto; }
  pre.hintbox { background: var(--surface); border-radius: 10px; padding: 16px;
        font-size: 12px; white-space: pre-wrap; color: var(--ink); box-shadow: var(--shadow); }

  /* ---------- OJ editor ---------- */
  .code-shell { background: var(--surface); border: 1px solid var(--line);
        border-radius: 12px; overflow: hidden; box-shadow: var(--shadow);
        transition: border-color 260ms var(--ease), box-shadow 260ms var(--ease); }
  .code-shell:focus-within { border-color: rgba(10,132,255,.42);
        box-shadow: var(--shadow), 0 0 0 3px rgba(10,132,255,.09); }
  .code-topbar { display: flex; align-items: center; gap: 10px; padding: 10px 14px;
        border-bottom: 1px solid var(--line-soft); background: var(--surface-2); }
  .code-file { font-size: 12px; font-weight: 500; color: var(--ink);
        font-family: "SF Mono", ui-monospace, Consolas, monospace; }
  .code-file::before { content: ''; display: inline-block; width: 7px; height: 7px;
        border-radius: 50%; background: var(--warn); margin-right: 8px; vertical-align: 1px; }
  .code-lang { font-size: 10.5px; color: var(--muted); padding: 2px 8px;
        border-radius: 6px; background: var(--surface-3); letter-spacing: .02em; }
  .code-topbar .grow { flex: 1; }
  .code-topbar button { border: 0; background: transparent; color: var(--muted);
        font-size: 11.5px; cursor: pointer; padding: 2px 4px; }
  .code-topbar button:hover { color: var(--ink); }
  .code-body { display: flex; height: 420px; position: relative; background: var(--surface); }
  .code-gutter { flex: 0 0 52px; width: 52px; padding: 16px 10px 16px 0; text-align: right;
        overflow: hidden; user-select: none; color: var(--faint);
        font: 13px/22px "SF Mono", ui-monospace, Consolas, monospace; }
  .code-gutter div { height: 22px; }
  .code-field { position: relative; flex: 1; min-width: 0; }
  .code-active-line { position: absolute; left: 0; right: 0; top: 16px; height: 22px;
        background: var(--line-soft); z-index: 0; pointer-events: none;
        transition: transform 90ms linear; }
  .code-highlight, .code-input {
        position: absolute; inset: 0; margin: 0; padding: 16px 18px;
        font: 13px/22px "SF Mono", ui-monospace, Consolas, monospace;
        tab-size: 4; white-space: pre; overflow: auto; border: 0; background: transparent; }
  .code-highlight { z-index: 1; color: var(--ink); pointer-events: none; }
  .code-input { z-index: 2; color: transparent; caret-color: var(--brand);
        resize: none; outline: none; -webkit-text-fill-color: transparent; }
  .code-input:focus-visible { outline: none; }
  .code-input::selection { background: rgba(10,132,255,.30); }
  .code-status { display: flex; align-items: center; gap: 18px; padding: 8px 14px;
        border-top: 1px solid var(--line-soft); background: var(--surface-2);
        color: var(--muted); font-size: 10.5px; letter-spacing: .01em; }
  .code-status .grow { flex: 1; }
  .code-status kbd { font: inherit; padding: 1px 5px; border-radius: 4px;
        border: 1px solid var(--line); background: var(--surface); color: var(--ink); }
  .tk-k { color: #c792ea; } .tk-b { color: #82aaff; }
  .tk-s { color: #a5d6a7; } .tk-c { color: #6c7086; font-style: italic; }
  .tk-n { color: #f7c67f; }
  html[data-theme="light"] .tk-k { color: #8b45b5; }
  html[data-theme="light"] .tk-b { color: #1663a8; }
  html[data-theme="light"] .tk-s { color: #237a4b; }
  html[data-theme="light"] .tk-c { color: #9a9aa2; }
  html[data-theme="light"] .tk-n { color: #9a6209; }

  /* ---------- grading result ---------- */
  .score-bars { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin: 24px 0; }
  .sbar { background: var(--surface); border-radius: 12px; padding: 16px; box-shadow: var(--shadow); }
  .sbar span { font-size: 11px; color: var(--muted); }
  .sbar b { display: block; font-size: 24px; font-weight: 500; letter-spacing: -.03em;
            margin-top: 4px; font-variant-numeric: tabular-nums; }
  .sbar .track { height: 4px; background: var(--surface-3); border-radius: 2px;
                 margin-top: 12px; overflow: hidden; }
  .sbar .fill { height: 100%; background: var(--brand); border-radius: 2px;
                transition: width 300ms var(--ease); }
  .test-row { font-size: 12px; padding: 8px 12px; border-radius: 8px; margin: 4px 0;
              background: rgba(74,222,155,.09); color: var(--ok); }
  .test-row.fail { background: rgba(255,122,110,.09); color: var(--bad); }
  html[data-theme="light"] .test-row { background: rgba(47,125,91,.08); }
  html[data-theme="light"] .test-row.fail { background: rgba(179,73,63,.08); }

  @media (max-width: 720px) {
    header .bar { padding: 12px 16px; gap: 10px; }
    .brand-sub { display: none; }
    .tabs button { padding: 6px 10px; }
    main { margin: 32px auto 64px; padding: 0 16px; }
    .stat-row { gap: 20px; }
    .score-bars { grid-template-columns: repeat(2, 1fr); }
    .detail-head { flex-wrap: wrap; }
    .detail-actions { margin-left: 0; }
  }

  /* ================= IP design system ================= */
  :root { --side: 0px; }
  header { background: var(--header-bg);
           backdrop-filter: var(--glass); -webkit-backdrop-filter: var(--glass);
           border-bottom: 1px solid var(--line); }
  header .bar { max-width: none; padding: 12px 34px; }
  main { max-width: 1240px; margin: 42px auto 110px; padding: 0 34px; }
  .brand-mark { border-radius: 15px; overflow: hidden;
    background: linear-gradient(145deg, rgba(57,198,255,.20), rgba(29,123,255,.06));
    border: 1px solid rgba(96,178,255,.34);
    box-shadow: inset 0 1px 0 rgba(255,255,255,.22), var(--glow); }
  .brand-mark::before { background: linear-gradient(135deg, rgba(255,255,255,.24), transparent 46%);
    z-index: 2; }
  .brand-mark img { position: relative; z-index: 1; width: 100%; height: 100%;
    object-fit: contain; transform: scale(1.18); }
  .tabs { display: none; }
  .brand-name { background: linear-gradient(100deg, var(--ink) 12%, var(--brand) 92%);
    -webkit-background-clip: text; background-clip: text; -webkit-text-fill-color: transparent; }
  html[data-theme="light"] .brand-name { background: linear-gradient(100deg, #10263f, #1279d8);
    -webkit-background-clip: text; background-clip: text; -webkit-text-fill-color: transparent; }
  .brand-sub { color: var(--brand); letter-spacing: .10em; text-transform: uppercase; }

  /* --- IP robot avatar (pure SVG, mirrors the mascot) --- */
  .ip-face { display: block; filter: drop-shadow(0 0 14px rgba(57,198,255,.45)); }
  .ip-face .screen { animation: ipScreen 5.5s ease-in-out infinite; }
  .ip-face .eye { animation: ipBlink 6s steps(1,end) infinite; transform-origin: center; }
  @keyframes ipScreen { 0%,100% { opacity: .92 } 50% { opacity: 1 } }
  @keyframes ipBlink { 0%,92%,100% { transform: scaleY(1) } 95% { transform: scaleY(.12) } }
  @media (prefers-reduced-motion: reduce) {
    .ip-face .screen, .ip-face .eye { animation: none; }
  }

  /* --- sidebar --- */
  .ip-sidebar { position: fixed; inset: 0 auto 0 0; width: var(--side); z-index: 40;
    display: flex; flex-direction: column; padding: 24px 16px 18px;
    background: linear-gradient(180deg, rgba(10,22,40,.96), rgba(6,12,24,.98));
    border-right: 1px solid var(--line); backdrop-filter: var(--glass);
    -webkit-backdrop-filter: var(--glass); }
  html[data-theme="light"] .ip-sidebar {
    background: linear-gradient(180deg, rgba(255,255,255,.94), rgba(233,243,253,.96)); }
  .ip-sidebar::before { content: ''; position: absolute; inset: 0; pointer-events: none;
    background: radial-gradient(300px 220px at 50% 0, rgba(57,198,255,.14), transparent 72%); }
  .sb-brand { display: flex; align-items: center; gap: 11px; padding: 0 8px 22px;
    position: relative; z-index: 1; }
  .sb-brand .sb-mark { width: 38px; height: 38px; flex: 0 0 auto; border-radius: 13px;
    display: grid; place-items: center;
    background: linear-gradient(145deg, rgba(57,198,255,.20), rgba(29,123,255,.06));
    border: 1px solid rgba(96,178,255,.34);
    box-shadow: inset 0 1px 0 rgba(255,255,255,.22), var(--glow); }
  .sb-name { font-size: 19px; font-weight: 650; letter-spacing: -.035em; line-height: 1.1; }
  .sb-sub { font-size: 9px; color: var(--brand); letter-spacing: .13em;
    text-transform: uppercase; margin-top: 4px; }
  .ip-hero { position: relative; z-index: 1; margin: 0 2px 18px; padding: 16px 14px 14px;
    border: 1px solid var(--line); border-radius: 18px;
    background: linear-gradient(160deg, rgba(57,198,255,.10), rgba(29,123,255,.03));
    text-align: center; overflow: hidden; }
  .ip-hero::after { content: ''; position: absolute; inset: 0; pointer-events: none;
    background-image: radial-gradient(rgba(96,178,255,.16) 1px, transparent 1px);
    background-size: 14px 14px; opacity: .35; }
  .ip-hero .ip-face { width: 96px; height: 96px; margin: 0 auto; position: relative; z-index: 1; }
  .ip-hero .ip-name { font-size: 12px; font-weight: 600; margin-top: 8px; position: relative; z-index: 1; }
  .ip-hero .ip-line { font-size: 10.5px; color: var(--muted); margin-top: 3px;
    line-height: 1.6; position: relative; z-index: 1; }
  .sb-label { font-size: 9.5px; letter-spacing: .14em; text-transform: uppercase;
    color: var(--faint); padding: 0 12px; margin: 8px 0 9px; position: relative; z-index: 1; }
  .sb-nav { display: flex; flex-direction: column; gap: 3px; position: relative; z-index: 1; }
  .nav-item { display: flex; align-items: center; gap: 11px; padding: 10px 12px;
    border: 1px solid transparent; border-radius: 11px; background: transparent;
    color: var(--muted); font-size: 12.5px; text-align: left; cursor: pointer;
    transition: .22s var(--ease); font-family: inherit; }
  .nav-item svg { width: 17px; height: 17px; flex: 0 0 auto; opacity: .85; }
  .nav-item:hover { color: var(--ink); background: var(--brand-soft); }
  .nav-item.active { color: var(--ink); background: var(--brand-soft);
    border-color: rgba(96,178,255,.28); box-shadow: inset 2px 0 0 var(--brand); }
  .nav-item .nb { margin-left: auto; font-size: 10.5px; font-variant-numeric: tabular-nums;
    background: var(--surface-3); border-radius: 980px; padding: 2px 8px; color: var(--muted); }
  .nav-item.active .nb { background: rgba(57,198,255,.18); color: var(--brand); }
  .sb-foot { margin-top: auto; position: relative; z-index: 1; padding: 14px 10px 0;
    border-top: 1px solid var(--line); }
  .sb-status { display: flex; align-items: center; gap: 8px; font-size: 11px;
    color: var(--muted); }
  .sb-status .led { width: 7px; height: 7px; border-radius: 50%;
    background: var(--ok); box-shadow: 0 0 10px var(--ok); }
  .sb-foot .mini { font-size: 10px; color: var(--faint); margin-top: 6px; line-height: 1.6; }

  /* --- section shell --- */
  .sec-head { display: flex; align-items: flex-end; justify-content: space-between;
    gap: 16px; margin-bottom: 18px; }
  .sec-head h2 { margin: 0; font-size: 20px; font-weight: 600; letter-spacing: -.025em; }
  .sec-head .sub { color: var(--muted); font-size: 12px; margin-top: 5px; }
  .hex-tag { font-size: 10.5px; color: var(--brand); padding: 5px 11px;
    border: 1px solid rgba(96,178,255,.32); border-radius: 6px;
    clip-path: polygon(8px 0, 100% 0, 100% calc(100% - 8px), calc(100% - 8px) 100%, 0 100%, 0 8px);
    background: var(--brand-soft); letter-spacing: .04em; }

  /* --- IP dialogue --- */
  .ip-chat { display: flex; flex-direction: column; gap: 18px; }
  .ip-msg { display: flex; gap: 13px; align-items: flex-start;
    animation: ipIn 380ms var(--ease) both; }
  @keyframes ipIn { from { opacity: 0; transform: translateY(9px) } to { opacity: 1; transform: none } }
  .ip-msg .face { width: 38px; height: 38px; flex: 0 0 auto;
    border-radius: 12px; display: grid; place-items: center;
    background: linear-gradient(145deg, rgba(57,198,255,.16), rgba(29,123,255,.05));
    border: 1px solid var(--line); }
  .ip-msg .face .ip-head { width: 34px; height: 34px; object-fit: contain;
    filter: drop-shadow(0 0 7px rgba(57,198,255,.35)); }
  .ip-bubble { flex: 1; min-width: 0; position: relative; padding: 15px 18px;
    border: 1px solid var(--line); border-radius: 4px 16px 16px 16px;
    background: var(--surface); box-shadow: var(--shadow); }
  .ip-bubble::before { content: ''; position: absolute; left: -6px; top: 0;
    width: 10px; height: 10px; background: var(--surface);
    border-left: 1px solid var(--line); border-top: 1px solid var(--line);
    transform: rotate(-45deg) translate(3px, 3px); }
  .ip-bubble .who { font-size: 10.5px; color: var(--brand);
    letter-spacing: .05em; margin-bottom: 6px; }
  .ip-bubble .say { font-size: 13.5px; line-height: 1.85; color: var(--ink); }
  .ip-bubble .sub { font-size: 12px; color: var(--muted); line-height: 1.8; margin-top: 8px; }
  .ip-bubble ul { margin: 9px 0 0; padding-left: 18px; }
  .ip-bubble li { font-size: 12.5px; color: var(--muted); line-height: 1.8; margin: 3px 0; }
  .ip-bubble .kv { display: grid; grid-template-columns: 82px 1fr; gap: 4px 12px;
    margin-top: 10px; font-size: 12px; }
  .ip-bubble .kv dt { color: var(--faint); }
  .ip-bubble .kv dd { margin: 0; color: var(--muted); }
  .ip-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 13px; }
  .ip-chip { display: inline-flex; align-items: center; gap: 7px; padding: 7px 13px;
    border: 1px solid rgba(96,178,255,.30); border-radius: 9px;
    background: var(--brand-soft); color: var(--brand); font-size: 11.5px;
    cursor: pointer; transition: .2s var(--ease); text-decoration: none; }
  .ip-chip:hover { background: rgba(57,198,255,.20); border-color: var(--brand);
    transform: translateY(-1px); }
  .ip-chip.primary { background: linear-gradient(135deg,#2688ff,#39c6ff);
    color: #04101f; border-color: transparent; font-weight: 600; }
  .ip-chip.ghost { background: transparent; color: var(--muted); border-color: var(--line); }
  .ip-chip svg { width: 13px; height: 13px; }
  .ip-tag { display: inline-block; font-size: 10.5px; padding: 2px 9px;
    border-radius: 980px; background: var(--surface-2); color: var(--muted);
    margin-left: 8px; vertical-align: 1px; }
  .ip-tag.urgent { background: rgba(255,124,134,.13); color: var(--bad); }
  .ip-tag.high { background: rgba(243,198,116,.13); color: var(--warn); }
  .ip-tag.ok { background: rgba(94,230,168,.13); color: var(--ok); }

  /* --- waiting interaction --- */
  .wait-card { border: 1px solid rgba(96,178,255,.28); border-radius: 18px;
    background: linear-gradient(150deg, rgba(57,198,255,.10), rgba(29,123,255,.02));
    padding: 20px 22px; box-shadow: var(--glow); }
  .wait-q { font-size: 15px; font-weight: 550; line-height: 1.7; margin: 8px 0 0; }
  .wait-a { font-size: 12.5px; color: var(--muted); line-height: 1.85;
    margin-top: 10px; padding-left: 12px; border-left: 2px solid var(--brand); }
  .wait-dots { display: inline-flex; gap: 4px; vertical-align: middle; margin-left: 5px; }
  .wait-dots i { width: 5px; height: 5px; border-radius: 50%; background: var(--brand);
    animation: dot 1.1s infinite ease-in-out; }
  .wait-dots i:nth-child(2) { animation-delay: .16s }
  .wait-dots i:nth-child(3) { animation-delay: .32s }
  @keyframes dot { 0%,80%,100% { opacity: .28; transform: translateY(0) }
                   40% { opacity: 1; transform: translateY(-3px) } }
  .wait-meta { display: flex; align-items: center; gap: 12px; margin-top: 14px;
    font-size: 11px; color: var(--faint); }
  .wait-bar { flex: 1; height: 3px; background: var(--surface-3); border-radius: 2px; overflow: hidden; }
  .wait-bar i { display: block; height: 100%; width: 0; background: var(--brand);
    animation: waitFill 5.2s linear infinite; }
  @keyframes waitFill { from { width: 0 } to { width: 100% } }

  /* --- feedback view --- */
  .fb-grid { display: grid; grid-template-columns: repeat(auto-fit,minmax(150px,1fr)); gap: 12px; }
  .fb-stat { border: 1px solid var(--line); border-radius: 14px; padding: 16px;
    background: var(--surface); }
  .fb-stat b { display: block; font-size: 26px; font-weight: 600; letter-spacing: -.03em; }
  .fb-stat span { font-size: 11px; color: var(--muted); }
  .fb-cols { display: grid; grid-template-columns: 340px 1fr; gap: 18px; align-items: start; }
  .fb-panel { border: 1px solid var(--line); border-radius: 16px; padding: 20px;
    background: var(--surface); }
  .fb-panel h3 { margin: 0 0 14px; font-size: 14px; font-weight: 600; }
  .fb-field { margin-bottom: 13px; }
  .fb-field label { display: block; font-size: 11.5px; color: var(--muted); margin-bottom: 6px; }
  .fb-field input, .fb-field select, .fb-field textarea {
    width: 100%; padding: 9px 11px; border-radius: 9px; border: 1px solid var(--line);
    background: var(--surface-2); color: var(--ink); font: inherit; font-size: 12.5px; }
  .fb-field textarea { min-height: 84px; resize: vertical; }
  .fb-field input:focus, .fb-field select:focus, .fb-field textarea:focus {
    outline: none; border-color: var(--brand); }
  /* pick a paragraph first, the rest of the form fills itself */
  .fb-seg-list { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 9px; }
  .fb-seg-chip { border: 1px solid var(--line); background: var(--surface-2);
    color: var(--muted); border-radius: 980px; padding: 5px 11px;
    font-size: 11px; cursor: pointer; font-family: inherit;
    transition: border-color .2s, color .2s, background .2s; }
  .fb-seg-chip:hover { border-color: var(--brand); color: var(--ink); }
  .fb-seg-chip.active { border-color: transparent; background: var(--brand-soft);
    color: var(--brand); }
  .fb-seg-chip b { font-weight: 500; margin-right: 4px; }
  .fb-preset { border: 1px solid var(--line); border-left: 3px solid var(--brand);
    border-radius: 11px; background: var(--surface-2); padding: 11px 13px;
    margin: 0 0 14px; font-size: 11.5px; line-height: 1.75; }
  .fb-preset .pt { font-size: 12.5px; color: var(--ink); font-weight: 500; }
  .fb-preset .pk { color: var(--brand); }
  .fb-preset .pm { color: var(--muted); }
  .fb-quick { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 8px; }
  .fb-quick button { border: 1px solid var(--line); background: var(--surface-2);
    color: var(--muted); border-radius: 980px; padding: 4px 10px;
    font-size: 11px; cursor: pointer; font-family: inherit; }
  .fb-quick button:hover { border-color: var(--brand); color: var(--ink); }
  .fb-item { border: 1px solid var(--line); border-radius: 14px; padding: 16px 18px;
    background: var(--surface); margin-bottom: 10px; }
  .fb-item .r1 { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .fb-item .ttl { font-size: 13px; font-weight: 550; }
  .fb-item .reason { font-size: 12px; color: var(--muted); line-height: 1.8; margin-top: 8px; }
  .fb-item .meta { font-size: 10.5px; color: var(--faint); margin-top: 8px; }
  .fb-item .ops { display: flex; gap: 7px; margin-top: 12px; flex-wrap: wrap; }
  .fb-item .ops button { border: 1px solid var(--line); background: var(--surface-2);
    color: var(--muted); padding: 5px 11px; border-radius: 8px; font-size: 11px;
    cursor: pointer; font-family: inherit; }
  .fb-item .ops button:hover { color: var(--ink); border-color: var(--brand); }
  .fb-item .ops button.go { color: var(--ok); border-color: rgba(94,230,168,.3); }
  .fb-item .ops button.no { color: var(--bad); border-color: rgba(255,124,134,.3); }
  .tl { list-style: none; margin: 12px 0 0; padding: 0 0 0 14px;
    border-left: 1px solid var(--line); }
  .tl li { position: relative; font-size: 11px; color: var(--muted);
    line-height: 1.7; padding: 2px 0 8px; }
  .tl li::before { content: ''; position: absolute; left: -18px; top: 8px;
    width: 7px; height: 7px; border-radius: 50%; background: var(--brand); }
  .act-row { display: flex; gap: 10px; align-items: flex-start; padding: 11px 0;
    border-bottom: 1px solid var(--line-soft); font-size: 12px; }
  .act-row:last-child { border: 0; }
  .act-row .pri { font-size: 10px; padding: 2px 8px; border-radius: 980px;
    background: var(--brand-soft); color: var(--brand); flex: 0 0 auto; }
  .act-row .tx { color: var(--muted); line-height: 1.7; }
  /* --- the movable IP speaks through its own dialogue bubble --- */
  #ip-say { position: absolute; right: -8px; bottom: calc(100% + 14px);
    width: 306px; max-width: calc(100vw - 24px); display: none;
    padding: 15px 16px 13px; border: 1px solid rgba(96,178,255,.26);
    border-radius: 16px 16px 5px 16px;
    background: var(--surface); box-shadow: var(--shadow-hover), var(--glow);
    cursor: default; user-select: text; -webkit-user-select: text; touch-action: auto; }
  #ip-say.open { display: block; animation: sayIn 260ms var(--spring) both; }
  @keyframes sayIn { from { opacity: 0; transform: translateY(8px) scale(.98) }
                      to { opacity: 1; transform: none } }
  #ip-say::after { content: ''; position: absolute; right: 100px; bottom: -7px;
    width: 12px; height: 12px; background: var(--surface);
    border-right: 1px solid rgba(96,178,255,.26);
    border-bottom: 1px solid rgba(96,178,255,.26);
    transform: rotate(45deg); }
  #ip-say-scroll { max-height: min(52vh, 430px); overflow-y: auto;
    scrollbar-width: thin; scrollbar-color: var(--surface-3) transparent; }
  .ip-say-close { position: absolute; top: 8px; right: 9px; width: 22px; height: 22px;
    display: grid; place-items: center; border: 0; border-radius: 7px;
    background: transparent; color: var(--faint); font-size: 15px; cursor: pointer; }
  .ip-say-close:hover { background: var(--brand-soft); color: var(--brand); }
  #ip-say .ip-chat { gap: 13px; }
  #ip-say .ip-msg { gap: 0; }
  #ip-say .ip-msg .face, #ip-say .ip-bubble::before { display: none; }
  #ip-say .ip-bubble { padding: 0; border: 0; border-radius: 0;
    background: transparent; box-shadow: none; }
  #ip-say .ip-bubble .who { padding-right: 22px; }
  #ip-say .ip-msg + .ip-msg { border-top: 1px solid var(--line-soft); padding-top: 13px; }
  #ip-say .wait-card { padding: 0; border: 0; border-radius: 0;
    background: transparent; box-shadow: none; }
  #ip-say .ip-actions { margin-top: 11px; gap: 6px; }
  #ip-say .ip-chip { padding: 6px 10px; font-size: 11px; }

  /* --- detached IP subject + its function rail: one natural draggable group --- */
  #ip-float { position: fixed; left: auto; right: 34px; top: auto; bottom: 30px;
    width: 196px; z-index: 80; cursor: grab;
    touch-action: none; user-select: none; -webkit-user-select: none; }
  #ip-float.dragging { cursor: grabbing; }
  .ip-mascot { display: block; width: 126px; height: 126px; margin: 0 auto 8px;
    object-fit: contain; cursor: pointer;
    filter: drop-shadow(0 8px 22px rgba(23,110,220,.42)); }
  #ip-float .sb-nav { display: flex; flex-direction: column; gap: 2px; }
  #ip-float .nav-item { padding: 7px 10px; font-size: 11.5px; border-radius: 9px;
    border: 1px solid transparent; }
  #ip-float .nav-item:hover { background: var(--brand-soft); }
  #ip-float .nav-item.active { background: var(--brand-soft);
    border-color: rgba(96,178,255,.24); box-shadow: inset 2px 0 0 var(--brand); }
  #ip-float .nav-item svg { width: 15px; height: 15px; }
  #ip-float .nb { font-size: 10px; padding: 1px 7px; }
  #ip-float .led { display: block; width: 6px; height: 6px; border-radius: 50%;
    margin: 10px auto 0; background: var(--ok); box-shadow: 0 0 9px var(--ok); }
  @media (max-width: 1080px) {
    .fb-cols { grid-template-columns: 1fr; }
    #ip-float { width: 168px; right: 14px; bottom: 14px; }
    .ip-mascot { width: 96px; height: 96px; }
    #ip-say { width: 272px; }
    #ip-say::after { right: 86px; }
  }
</style>
</head>
<body>
<div id="ip-float" aria-label="Vibe · 功能入口">
  <div class="ip-say" id="ip-say">
    <button class="ip-say-close" title="收起对话框" onclick="dismissSay();return false">×</button>
    <div id="ip-say-scroll"><section class="ip-chat" id="ip-chat"></section></div>
  </div>
  <img class="ip-mascot" src="/assets/ip-mascot.png" alt="" draggable="false"
       title="点我说话 / 拖动我换个位置">
  <nav class="sb-nav" id="sb-nav">
    <button class="nav-item active" data-nav="eval" onclick="goto('eval')">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>
      审计结果 <span class="nb" id="nb-works">—</span></button>
    <button class="nav-item" data-nav="compare" onclick="goto('compare')">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M8 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h3M16 3h3a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-3M12 3v18"/></svg>
      源码对照 <span class="nb" id="nb-compare">492</span></button>
    <button class="nav-item" data-nav="practice" onclick="goto('practice')">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="M9 12l2 2 4-4"/></svg>
      安全练习场 <span class="nb" id="nb-practice">24</span></button>
    <button class="nav-item" data-nav="feedback" onclick="goto('feedback')">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/><path d="M12 8v4M12 15h.01"/></svg>
      反馈入口 <span class="nb" id="nb-feedback">0</span></button>
    <button class="nav-item" data-nav="humanpr" onclick="goto('humanpr')">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/></svg>
      人工 PR 记录 <span class="nb" id="nb-hp">492</span></button>
  </nav>
  <span class="led" title="本地服务运行中"></span>
</div>
<header>
  <div class="bar">
    <div class="brand">
      <span class="brand-mark" aria-hidden="true">
        <img src="/assets/ip-mascot.png" alt="">
      </span>
      <span>
        <span class="brand-name">EviVibe</span>
        <span class="brand-sub">Evidence-bound review</span>
      </span>
    </div>
    <div class="tabs" id="tabs">
      <span class="tabs-ind" id="tabs-ind"></span>
      <button id="tab-eval" class="active" onclick="switchTab('eval')">作品评测</button>
      <button id="tab-practice" onclick="switchTab('practice')">安全练习场</button>
    </div>
    <button class="theme-toggle" id="theme-toggle" onclick="toggleTheme()" title="切换外观" aria-label="切换外观">
      <svg class="i-sun" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round">
        <circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>
      </svg>
      <svg class="i-moon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
        <path d="M20 14.5A8.5 8.5 0 0 1 9.5 4a8.5 8.5 0 1 0 10.5 10.5z"/>
      </svg>
    </button>
  </div>
</header>
<main>
<div id="view-eval" class="view active">
  <div class="drop" id="drop">
    <input type="file" id="file" accept=".zip" hidden>
    <div class="drop-mark" aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
        <path d="M12 16V4M8 8l4-4 4 4M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/>
      </svg>
    </div>
    <div class="drop-copy">
      <div class="drop-title" id="drop-title">拖入作品 .zip</div>
      <div class="drop-sub">或选择文件导入 · 源码包、单页应用、编译产物均可 · 系统会注明本次评测口径 · 最大 80 MB</div>
    </div>
    <div class="drop-actions">
      <button id="pick">选择文件</button>
      <button class="ghost" id="pick-eval">导入并评测</button>
      <label class="inline-check"><input type="checkbox" id="static-only"> 静态体检</label>
    </div>
    <div class="status" id="status"></div>
  </div>

  <div class="shelf">
    <div class="shelf-copy"><b>作品清单</b><span class="hint" id="works-count"></span></div>
    <div class="trash-bin" id="trash-bin" title="把作品卡片拖进来清理，或点开查看回收站">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
        <path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v5M14 11v5"/>
      </svg>
      <div class="tb-copy"><b id="tb-title">拖到这里清理</b><span id="tb-sub">回收站 · 0 份</span></div>
      <button class="tb-open" id="tb-open">查看回收站</button>
    </div>
  </div>

  <div class="cards" id="cards"><div class="hint">正在扫描作品目录…</div></div>

  <section class="hp" id="hp">
    <div class="hp-head">
      <div>
        <h2>人工 PR 评测记录</h2>
        <p class="hint" id="hp-sub">正在载入…</p>
      </div>
      <span class="hp-count" id="hp-count"></span>
    </div>
    <div class="hp-tools">
      <input id="hp-q" type="search" placeholder="搜索仓库 / PR 号 / 标题 / 意见关键词">
      <select id="hp-repo"><option value="">全部仓库</option></select>
      <div class="hp-chips" id="hp-chips">
        <button data-hit="" class="active">全部</button>
        <button data-hit="hit">命中人工改动</button>
        <button data-hit="miss">未命中</button>
      </div>
    </div>
    <div class="hp-list" id="hp-list"></div>
    <div class="hp-pager" id="hp-pager"></div>
  </section>

  <div class="hp-overlay" id="hp-overlay" hidden>
    <div class="hp-drawer" id="hp-drawer" role="dialog" aria-modal="true"></div>
  </div>

  <div class="tb-overlay" id="tb-overlay" hidden>
    <div class="tb-panel" role="dialog" aria-modal="true">
      <div class="tb-panel-head">
        <div><h3>回收站</h3><p class="hint" id="tb-panel-sub">清理过的作品先收在这里，随时能放回去。</p></div>
        <button class="tb-close" onclick="closeTrashPanel()" aria-label="关闭">×</button>
      </div>
      <div class="tb-list" id="tb-list"></div>
      <div class="tb-foot">
        <button id="tb-purge-all">清空回收站</button>
        <span class="hint">彻底删除后无法恢复</span>
      </div>
    </div>
  </div>

  <div class="result" id="result">
    <div class="hint">选择作品后显示评测结果。</div>
  </div>

</div>

<div id="view-practice" class="view">
  <div id="pl-list">
    <div class="practice-top">
      <div class="stat-row" id="pl-stats"></div>
      <div class="pl-filter" id="pl-filter">
        <span class="filter-ind" id="filter-ind"></span>
        <button data-d="" class="active">全部</button>
        <button data-d="easy">简单</button>
        <button data-d="medium">中等</button>
        <button data-d="hard">困难</button>
      </div>
    </div>
    <div class="pl-grid" id="pl-grid"></div>
  </div>
  <div id="pl-detail" style="display:none">
    <div class="detail-head">
      <button class="back" onclick="plBack()" aria-label="返回">←</button>
      <div>
        <h1 id="pl-title"></h1>
        <div id="pl-meta" class="hint"></div>
      </div>
      <div class="detail-actions">
        <button class="btn-ghost" id="pl-hint-btn" onclick="plToggleHints()">提示</button>
        <button class="btn-ghost" onclick="plReset()">重置</button>
        <button class="btn-main" onclick="plSubmit()">提交评分</button>
      </div>
    </div>
    <pre id="pl-hints" class="hintbox" style="display:none"></pre>
    <div class="detail-desc" id="pl-desc"></div>
    <div class="rewrite-note">在下面的原始代码上直接改写，函数名与参数保持不变</div>

    <div class="code-shell">
      <div class="code-topbar">
        <span class="code-file">solution.py</span>
        <span class="code-lang">Python 3</span>
        <span class="grow"></span>
        <button onclick="plReset()">恢复原码</button>
      </div>
      <div class="code-body">
        <div class="code-gutter" id="pl-gutter"></div>
        <div class="code-field">
          <div class="code-active-line" id="pl-active-line"></div>
          <pre class="code-highlight" id="pl-highlight" aria-hidden="true"></pre>
          <textarea class="code-input" id="pl-code" spellcheck="false" wrap="off"
                    autocomplete="off" autocapitalize="off" autocorrect="off"></textarea>
        </div>
      </div>
      <div class="code-status">
        <span id="pl-caret">Ln 1, Col 1</span>
        <span id="pl-lines">1 行</span>
        <span>空格缩进 · 4</span>
        <span>UTF-8</span>
        <span class="grow"></span>
        <span><kbd>Ctrl</kbd> + <kbd>Enter</kbd> 提交</span>
      </div>
    </div>
    <div id="pl-result"></div>
  </div>
</div>

<div id="view-compare" class="view">
  <div class="sec-head">
    <div><h2>源码对照</h2>
      <div class="sub">选一条人工 PR 记录，打开完整改前 / 改后源码对照页</div></div>
    <span class="hex-tag">EVIDENCE · DIFF</span>
  </div>
  <div class="hp-tools">
    <input id="cmp-q" type="search" placeholder="搜索仓库 / PR 号 / 标题">
    <div class="hp-chips" id="cmp-chips">
      <button data-hit="" class="active">全部</button>
      <button data-hit="hit">命中人工改动</button>
      <button data-hit="miss">未命中</button>
    </div>
  </div>
  <div class="hp-list" id="cmp-list"></div>
  <div class="hp-pager" id="cmp-pager"></div>
</div>

<div id="view-feedback" class="view">
  <div class="sec-head">
    <div><h2>反馈入口</h2>
      <div class="sub">标记「这条审计意见有误」· 分类 · 复核 · 沉淀为回归样本</div></div>
    <span class="hex-tag">CLOSED LOOP</span>
  </div>
  <div class="fb-grid" id="fb-stats"></div>
  <div class="fb-cols" style="margin-top:22px">
    <div>
      <div class="fb-panel">
        <h3>提交一条反馈</h3>
        <div class="fb-field"><label>① 选择要反馈的段落</label>
          <select id="fb-segment"><option value="">请选择作品与段落…</option></select>
          <div class="fb-seg-list" id="fb-seg-list"></div>
          <div class="hint" id="fb-seg-empty" hidden>还没有可反馈的段落，先去「作品评测」跑一次评测。</div>
        </div>
        <input type="hidden" id="fb-work">
        <input type="hidden" id="fb-finding">
        <input type="hidden" id="fb-finding-title">
        <div class="fb-preset" id="fb-preset" hidden></div>
        <div class="fb-field"><label>② 问题分类</label>
          <select id="fb-cat"></select></div>
        <div class="fb-field"><label>③ 哪里不对</label>
          <textarea id="fb-reason" placeholder="例如：报告说找不到这个函数，但 utils/helper.py 第 42 行确实定义了它"></textarea>
          <div class="fb-quick" id="fb-quick">
            <button data-t="证据对不上">证据对不上</button>
            <button data-t="探针误报">探针误报</button>
            <button data-t="需求理解有偏差">需求理解有偏差</button>
          </div></div>
        <div class="fb-field"><label>反证 / 代码位置（已按段落填好，可改）</label>
          <input id="fb-counter" placeholder="文件路径、行号或证据 ID"></div>
        <div class="fb-field"><label>你期望的结论（已按段落填好，可改）</label>
          <input id="fb-expected" placeholder="例如：这一条应当撤销"></div>
        <button class="btn-main" id="fb-send" onclick="submitFeedback()" style="width:100%">提交反馈</button>
        <div class="hint" id="fb-send-note" style="margin-top:10px"></div>
      </div>
      <div class="fb-panel" style="margin-top:16px">
        <h3>长期优化线索</h3>
        <div id="fb-actions"></div>
        <div class="hint" style="margin-top:12px">确认成立的反馈会导出为回归样本
          <code>data/feedback_training.jsonl</code>，并生成
          <code>data/feedback_insights.json</code>；原始评分保留不变，反馈进入复核流程。</div>
        <button class="btn-ghost" onclick="exportFeedback()" style="margin-top:12px">导出回归样本</button>
        <span class="hint" id="fb-export-note" style="margin-left:8px"></span>
      </div>
    </div>
    <div class="fb-panel">
      <h3>反馈跟踪 <span class="hint" id="fb-count"></span></h3>
      <div id="fb-list"></div>
    </div>
  </div>
</div>
</main>
<script>
// ---------- theme ----------
function currentTheme() {
  return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
}
function initTheme() {
  let t = 'dark';
  try { t = localStorage.getItem('evivibe-theme') || 'dark'; } catch (e) {}
  const q = new URLSearchParams(location.search).get('theme');
  if (q === 'light' || q === 'dark') t = q;
  document.documentElement.setAttribute('data-theme', t === 'light' ? 'light' : 'dark');
}
function toggleTheme() {
  const next = currentTheme() === 'light' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', next);
  try { localStorage.setItem('evivibe-theme', next); } catch (e) {}
  document.querySelectorAll('#result .report-link').forEach(a => {
    const base = a.getAttribute('href').split('?')[0];
    a.href = base + '?theme=' + next;
  });
  setTimeout(moveTabIndicator, 60);
  setTimeout(moveFilterIndicator, 60);
}

// ---------- tabs ----------
function moveIndicator(indId, btnId) {
  const ind = document.getElementById(indId);
  const btn = document.getElementById(btnId);
  if (!ind || !btn || !btn.offsetWidth) return;
  ind.style.width = btn.offsetWidth + 'px';
  ind.style.transform = 'translateX(' + btn.offsetLeft + 'px)';
}
function moveTabIndicator() {
  const active = document.querySelector('#tabs button.active');
  if (active) moveIndicator('tabs-ind', active.id);
}
function moveFilterIndicator() {
  const active = document.querySelector('#pl-filter button.active');
  if (active) {
    const ind = document.getElementById('filter-ind');
    if (ind && active.offsetWidth) {
      ind.style.width = active.offsetWidth + 'px';
      ind.style.transform = 'translateX(' + active.offsetLeft + 'px)';
    }
  }
}
function switchTab(name) {
  ['eval','practice','compare','feedback'].forEach(v => {
    const el = document.getElementById('view-' + v);
    if (el) el.classList.toggle('active', v === name);
  });
  document.getElementById('tab-eval').classList.toggle('active', name === 'eval');
  document.getElementById('tab-practice').classList.toggle('active', name === 'practice');
  moveTabIndicator();
  if (name === 'practice') { loadProgress(); loadChallenges(''); }
  if (name === 'compare') renderCompareList();
  if (name === 'feedback') { loadFeedback(); loadFeedbackSegments(); }
}

// ---------- IP mascot + dialogue ----------
const IP_SVG = '<img class="ip-head" src="/assets/ip-mascot.png" alt="" draggable="false">';

// The mascot is a detached layer: dragging it must not touch any other content.
function initIPDrag() {
  const el = document.getElementById('ip-float');
  if (!el) return;
  const KEY = 'evivibe-ip-pos';
  let sx = 0, sy = 0, ox = 0, oy = 0, dragging = false;
  let moved = false, startTarget = null;
  const rect = () => el.getBoundingClientRect();
  window.__ipClamp = () => setPos(rect().left, rect().top);
  const setPos = (x, y) => {
    const r = rect();
    // The dialogue bubble sits above/left of the mascot; keep it on screen too.
    const say = document.getElementById('ip-say');
    let minX = 0, minY = 0;
    if (say && say.classList.contains('open')) {
      const s = say.getBoundingClientRect();
      minX = Math.max(0, s.width - r.width);
      minY = Math.max(0, s.height + 22);
    }
    const maxX = Math.max(minX, window.innerWidth - r.width);
    const maxY = Math.max(minY, window.innerHeight - r.height);
    const nx = Math.min(maxX, Math.max(minX, x));
    const ny = Math.min(maxY, Math.max(minY, y));
    el.style.left = nx + 'px'; el.style.top = ny + 'px';
    el.style.right = 'auto'; el.style.bottom = 'auto';
    return {x: nx, y: ny};
  };
  try {
    const saved = JSON.parse(localStorage.getItem(KEY) || 'null');
    if (saved && typeof saved.x === 'number' && typeof saved.y === 'number') {
      setPos(saved.x, saved.y);
    }
  } catch (e) {}
  // Keep it inside the viewport on first paint and on resize.
  setPos(rect().left, rect().top);
  el.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    // Let the rail buttons receive their click; dragging from a button would
    // capture the pointer and suppress the synthetic click event.
    if (e.target.closest('.nav-item, button, a, input, textarea, select, label, .ip-say')) return;
    const r = rect();
    dragging = true; moved = false; startTarget = e.target;
    sx = e.clientX; sy = e.clientY; ox = r.left; oy = r.top;
    setPos(ox, oy);
    el.classList.add('dragging');
    try { el.setPointerCapture(e.pointerId); } catch (err) {}
    e.preventDefault();
  });
  el.addEventListener('pointermove', e => {
    if (!dragging) return;
    if (Math.abs(e.clientX - sx) > 3 || Math.abs(e.clientY - sy) > 3) moved = true;
    setPos(ox + e.clientX - sx, oy + e.clientY - sy);
  });
  const end = e => {
    if (!dragging) return;
    dragging = false;
    el.classList.remove('dragging');
    // A stationary press on the mascot makes it speak; a real drag just moves it.
    if (!moved && startTarget && startTarget.closest &&
        startTarget.closest('.ip-mascot')) toggleSay();
    startTarget = null;
    try {
      localStorage.setItem(KEY, JSON.stringify({
        x: parseFloat(el.style.left), y: parseFloat(el.style.top)}));
    } catch (err) {}
    try { el.releasePointerCapture(e.pointerId); } catch (err) {}
  };
  el.addEventListener('pointerup', end);
  el.addEventListener('pointercancel', end);
  window.addEventListener('resize', () => { if (!dragging) setPos(rect().left, rect().top); });
}

function ipMsg(opts) {
  const who = opts.who || 'Vibe';
  const body = opts.body || '';
  return '<div class="ip-msg"><div class="face">' + IP_SVG + '</div>' +
    '<div class="ip-bubble"><div class="who">' + esc(who) + (opts.tag ? ' · ' + esc(opts.tag) : '') + '</div>' +
    body + '</div></div>';
}

function jsq(s) {
  const BS = String.fromCharCode(92), SQ = String.fromCharCode(39),
        DQ = String.fromCharCode(34), NL = String.fromCharCode(10),
        CR = String.fromCharCode(13);
  return SQ + String(s == null ? '' : s)
    .split(BS).join(BS + BS)
    .split(SQ).join(BS + SQ)
    .split(DQ).join('&quot;')
    .split(NL).join(' ').split(CR).join(' ') + SQ;
}
function ipActions(items) {
  return '<div class="ip-actions">' + items.map(a =>
    '<a class="ip-chip ' + (a.cls || '') + '" href="' + a.href + '"' +
    (a.blank ? ' target="_blank" rel="noopener"' : '') +
    (a.onclick ? ' onclick="' + a.onclick + '"' : '') + '>' + a.text + '</a>').join('') + '</div>';
}

function ipGreeting() {
  return ipMsg({tag:'评测向导在线',
    body:'<div class="say">我是 Vibe。选个作品点「评测」，我先把原始评分摆出来，' +
      '再逐条讲清哪儿扣了分、该动哪一行；想看代码可以直接点开改前 / 改后对照。</div>' +
      '<div class="sub">点我可以收起、再点开；拖动我换个位置。</div>' +
      ipActions([{text:'看看改前 / 改后', href:'javascript:void(0)',
                   onclick:"goto('compare');return false"},
                 {text:'去练习场', href:'javascript:void(0)',
                  onclick:"goto('practice');return false", cls:'primary'},
                 {text:'觉得评错了？', href:'javascript:void(0)',
                  onclick:"goto('feedback');return false", cls:'ghost'}])});
}

// The dialogue is a bubble emitted by the movable mascot, never a static
// section of the page. Any new message makes the IP speak again.
function initIPSay() {
  const say = document.getElementById('ip-say');
  const chat = document.getElementById('ip-chat');
  if (!say || !chat) return;
  const sync = () => {
    const has = chat.innerHTML.trim().length > 0;
    say.classList.toggle('open', has);
    if (!has) return;
    say.dataset.dismissed = '';
    const sc = document.getElementById('ip-say-scroll');
    if (sc) sc.scrollTop = 0;
    if (window.__ipClamp) window.__ipClamp();
  };
  try {
    new MutationObserver(sync).observe(chat, {childList: true, subtree: false});
  } catch (e) { sync(); }
}
function dismissSay() {
  const say = document.getElementById('ip-say');
  if (!say) return;
  say.classList.remove('open');
  say.dataset.dismissed = '1';
  if (window.__ipClamp) window.__ipClamp();
}
function toggleSay() {
  const say = document.getElementById('ip-say');
  const chat = document.getElementById('ip-chat');
  if (!say || !chat) return;
  if (say.classList.contains('open')) { dismissSay(); return; }
  if (!chat.innerHTML.trim()) { chat.innerHTML = ipGreeting(); return; }
  say.dataset.dismissed = '';
  say.classList.add('open');
  if (window.__ipClamp) window.__ipClamp();
}

function goto(name) {
  // "humanpr" is a section inside the eval view, not a standalone view.
  switchTab(name === 'humanpr' ? 'eval' : name);
  document.querySelectorAll('.nav-item').forEach(b =>
    b.classList.toggle('active', b.dataset.nav === name));
  const map = {eval:'eval',practice:'practice',compare:'compare',
               feedback:'feedback',humanpr:'eval'};
  if (name === 'humanpr') {
    const el = document.getElementById('hp');
    if (el) el.scrollIntoView({behavior:'smooth', block:'start'});
  } else if (name === 'eval' && window.__evivibeResult) {
    const el = document.getElementById('result-head') || document.getElementById('result');
    if (el) el.scrollIntoView({behavior:'smooth', block:'start'});
  } else {
    window.scrollTo({top:0, behavior:'smooth'});
  }
}

let WAIT_TIMER = null, WAIT_TIPS = [], WAIT_I = 0;
function waitCardHtml(tip) {
  return '<div class="wait-card"><div class="ip-msg"><div class="face">' + IP_SVG +
    '</div><div class="ip-bubble"><div class="who">Vibe · 趁审计跑着，聊两句</div>' +
    '<div class="wait-q">' + esc(tip.q) + '<span class="wait-dots"><i></i><i></i><i></i></span></div>' +
    '<div class="wait-a">' + esc(tip.a) + '</div>' +
    '<div class="wait-meta"><span>' + esc(tip.tag || '评测小知识') + '</span>' +
    '<span class="wait-bar"><i></i></span><span>下一问</span></div>' +
    ipActions([{text:'去练习场 →', href:'javascript:void(0)',
                onclick:"goto('practice');return false", cls:'primary'},
               {text:'看改前 / 改后', href:'javascript:void(0)',
                onclick:"goto('compare');return false", cls:'ghost'},
               {text:'提个反馈', href:'javascript:void(0)',
                onclick:"goto('feedback');return false", cls:'ghost'}]) +
    '</div></div></div>';
}
function showWait() {
  const chat = document.getElementById('ip-chat');
  chat.innerHTML = waitCardHtml({q:'正在一条条核对引用…',
    a:'先把每条意见对回它指的那行代码，再按维度汇总，稍等片刻。', tag:'评审进行中'});
  fetch('/api/wait-tips?seed=' + (Date.now() % 6)).then(r => r.json()).then(d => {
    WAIT_TIPS = d.tips || []; WAIT_I = 0;
    if (!WAIT_TIPS.length) return;
    chat.innerHTML = waitCardHtml(WAIT_TIPS[0]);
    WAIT_TIMER = setInterval(() => {
      WAIT_I = (WAIT_I + 1) % WAIT_TIPS.length;
      chat.innerHTML = waitCardHtml(WAIT_TIPS[WAIT_I]);
    }, d.interval_ms || 5200);
  }).catch(() => {});
}
function stopWait() {
  if (WAIT_TIMER) { clearInterval(WAIT_TIMER); WAIT_TIMER = null; }
}

async function renderIPChat(r) {
  stopWait();
  const chat = document.getElementById('ip-chat');
  const d = await (await fetch('/api/plain-notes?work_id=' +
                               encodeURIComponent(r.work_id))).json();
  const msgs = d.messages || [];
  if (!msgs.length) {
    chat.innerHTML = ipMsg({body:'<div class="say">这次还没有可生成的通俗说明。' +
      '先完成一次评测，我会把每条审计意见翻译成看得懂的话。</div>'});
    return;
  }
  let html = '';
  const intro = msgs[0];
  html += ipMsg({tag:'先说结论', body:'<div class="say">' + esc(intro.title) + '：' +
    esc(intro.text) + '</div>' +
    (intro.bullets && intro.bullets.length ? '<ul>' + intro.bullets.map(x =>
      '<li>' + esc(x) + '</li>').join('') + '</ul>' : '') +
    ipActions([{text:'查看完整改前 / 改后源码', href:'/compare?work=' +
      encodeURIComponent(r.work_id), cls:'primary'},
      {text:'打开独立报告', href:r.html_url + '?theme=' + currentTheme(), blank:true},
      {text:'这条意见有误？', href:'javascript:void(0)',
       onclick:"goto('feedback');return false", cls:'ghost'}])});
  const findings = msgs.filter(m => m.kind === 'finding');
  findings.forEach((m, i) => {
    const lvl = m.severity === 'critical' ? 'urgent' :
      (m.severity === 'major' ? 'high' : '');
    html += ipMsg({tag:'第 ' + (i + 1) + ' 条 · ' + (m.level || ''),
      body:'<div class="say">' + esc(m.title) +
        '<span class="ip-tag ' + lvl + '">' + esc(m.level || '') + '</span></div>' +
        '<div class="sub"><b>这是在说：</b>' + esc(m.text) +
        (m.explain ? '<br>' + esc(m.explain) : '') + '</div>' +
        (m.example ? '<div class="sub"><b>生活里的例子：</b>' + esc(m.example) + '</div>' : '') +
        '<dl class="kv"><dt>实际影响</dt><dd>' + esc(m.impact || '') + '</dd>' +
        '<dt>建议怎么做</dt><dd>' + esc(m.action || '') + '</dd></dl>' +
        ipActions([
          {text:'查看改前 / 改后源码 →', href:m.compare_url ||
            '/compare?work=' + encodeURIComponent(r.work_id), cls:'primary'},
          {text:'标记这条意见有误', href:'javascript:void(0)',
           onclick:'openFeedbackFor(' + jsq(m.title || '') + ',' +
             jsq(m.finding_id || '') + ');return false',
           cls:'ghost'}])});
  });
  const outro = msgs.find(m => m.kind === 'outro');
  if (outro) {
    html += ipMsg({tag:'下一步', body:'<div class="say">' + esc(outro.title) + '</div>' +
      '<ul>' + (outro.bullets || []).map(x => '<li>' + esc(x) + '</li>').join('') + '</ul>' +
      ipActions([{text:'动手改一道题', href:'javascript:void(0)',
                   onclick:"goto('practice');return false", cls:'primary'},
                 {text:'意见写错了？去反馈', href:'javascript:void(0)',
                  onclick:"goto('feedback');return false"}])});
  }
  chat.innerHTML = html;
}

async function openFeedbackFor(title, fid) {
  goto('feedback');
  if (!FB_SEG.loaded) await loadFeedbackSegments();
  const r = window.__evivibeResult;
  preselectFeedbackSegment(r ? r.work_id : '', fid || title || '');
  document.getElementById('fb-reason').focus();
}
function openFeedbackByIdx(i) {
  const r = window.__evivibeResult;
  if (!r || !r.findings[i]) return;
  openFeedbackFor(r.findings[i].title, r.findings[i].id);
}

// ---------- cleanup / trash bin ----------
let WORKS = [], DRAG_WORK = null, BIN = {items: [], count: 0, size_bytes: 0};
const trashBin = document.getElementById('trash-bin');
const tbOverlay = document.getElementById('tb-overlay');
let purgeArmed = null, purgeTimer = null;

function fmtSize(b) {
  b = Number(b) || 0;
  if (b < 1024) return b + ' B';
  if (b < 1048576) return (b / 1024).toFixed(1) + ' KB';
  return (b / 1048576).toFixed(1) + ' MB';
}
function ipNotice(tag, body, actions) {
  document.getElementById('ip-chat').innerHTML = ipMsg({tag: tag,
    body: '<div class="say">' + body + '</div>' +
      (actions ? ipActions(actions) : '')});
}
function openTrashPanel() { tbOverlay.hidden = false; loadBin(); }
function closeTrashPanel() {
  tbOverlay.hidden = true;
  if (purgeArmed) {
    purgeArmed.btn.classList.remove('armed');
    purgeArmed.btn.textContent = purgeArmed.text;
    purgeArmed = null;
  }
  clearTimeout(purgeTimer);
}
tbOverlay.addEventListener('click', e => { if (e.target === tbOverlay) closeTrashPanel(); });
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !tbOverlay.hidden) closeTrashPanel();
});
trashBin.addEventListener('click', () => openTrashPanel());

function isFileDrag(e) {
  const t = e.dataTransfer && e.dataTransfer.types;
  return !!t && Array.prototype.indexOf.call(t, 'Files') >= 0;
}
trashBin.addEventListener('dragover', e => {
  if (!DRAG_WORK) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = 'move';
  trashBin.classList.add('hot');
  document.getElementById('tb-title').textContent = '松手放进回收站';
});
trashBin.addEventListener('dragleave', e => {
  if (trashBin.contains(e.relatedTarget)) return;
  trashBin.classList.remove('hot');
  document.getElementById('tb-title').textContent = '拖到这里清理';
});
trashBin.addEventListener('drop', e => {
  e.preventDefault(); e.stopPropagation();
  let w = DRAG_WORK;
  if (!w) {
    const id = e.dataTransfer.getData('text/plain');
    w = WORKS.find(x => x.id === id);
  }
  DRAG_WORK = null;
  trashBin.classList.remove('hot');
  document.getElementById('tb-title').textContent = '拖到这里清理';
  if (w) doTrash(w);
});

async function loadBin() {
  try {
    BIN = await (await fetch('/api/trash', {cache: 'no-store'})).json();
  } catch (e) { BIN = {items: [], count: 0, size_bytes: 0}; }
  document.getElementById('tb-sub').textContent = '回收站 · ' + BIN.count + ' 份';
  document.getElementById('tb-panel-sub').textContent = BIN.count
    ? '共 ' + BIN.count + ' 份 · ' + fmtSize(BIN.size_bytes) +
      '；源码和报告都还留着，恢复即可放回原位。'
    : '清理过的作品先收在这里，随时能放回去。';
  renderTrashPanel();
}
function renderTrashPanel() {
  const el = document.getElementById('tb-list');
  if (!BIN.items.length) {
    el.innerHTML = '<div class="tb-empty">回收站是空的。<br>' +
      '把上面的作品卡片拖进垃圾桶，源码和它生成的报告会先收在这里，不会直接抹掉。</div>';
    return;
  }
  el.innerHTML = BIN.items.map(x =>
    '<div class="tb-row"><div class="tb-row-main"><b>' + esc(x.title) + '</b>' +
    '<span class="hint">' + esc(x.original_name) + ' · ' + esc(x.removed_at) +
    ' · ' + (x.reports || []).length + ' 份报告 · ' + fmtSize(x.size_bytes) + '</span></div>' +
    '<div class="tb-row-btns"><button data-act="restore" data-id="' + esc(x.id) + '">恢复</button>' +
    '<button class="danger" data-act="purge" data-id="' + esc(x.id) + '">彻底删除</button>' +
    '</div></div>').join('');
}
document.getElementById('tb-list').addEventListener('click', e => {
  const b = e.target.closest('button[data-act]');
  if (!b) return;
  if (b.dataset.act === 'restore') restoreTrash(b.dataset.id);
  else armPurge(b, b.dataset.id);
});
function armPurge(btn, id) {
  if (purgeArmed && purgeArmed.id === id && purgeArmed.btn === btn) {
    clearTimeout(purgeTimer); purgeArmed = null;
    purgeTrash(id);
    return;
  }
  if (purgeArmed) {
    purgeArmed.btn.classList.remove('armed');
    purgeArmed.btn.textContent = purgeArmed.text;
  }
  purgeArmed = {id: id, btn: btn, text: btn.textContent};
  btn.classList.add('armed');
  btn.textContent = id ? '再点一次，彻底删除' : '再点一次，清空回收站';
  clearTimeout(purgeTimer);
  purgeTimer = setTimeout(() => {
    if (!purgeArmed) return;
    purgeArmed.btn.classList.remove('armed');
    purgeArmed.btn.textContent = purgeArmed.text;
    purgeArmed = null;
  }, 5000);
}
document.getElementById('tb-purge-all').addEventListener('click', e => {
  if (BIN.count) armPurge(e.currentTarget, '');
});

async function trashPost(action, payload) {
  const r = await fetch('/api/trash/' + action, {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(payload)});
  const d = await r.json();
  if (d.error) throw new Error(d.error);
  return d;
}
async function doTrash(w) {
  trashBin.classList.add('busy');
  try {
    const d = await trashPost('trash', {dir: w.dir});
    await loadWorks();
    await loadBin();
    statusEl.className = 'status ok';
    statusEl.textContent = '「' + d.item.title + '」已放进回收站；源码和 ' +
      d.item.reports.length + ' 份报告都留着，随时可以恢复。';
    ipNotice('已收进回收站',
      '「' + esc(d.item.title) + '」和它的 ' + d.item.reports.length +
      ' 份报告一起挪进了回收站，没有直接抹掉。现在里面共 ' + d.count + ' 份。',
      [{text: '打开回收站', href: 'javascript:void(0)',
        onclick: 'openTrashPanel();return false', cls: 'primary'}]);
  } catch (e) {
    statusEl.className = 'status err';
    statusEl.textContent = '清理失败：' + e.message;
  } finally { trashBin.classList.remove('busy'); }
}
async function restoreTrash(id) {
  try {
    const d = await trashPost('restore', {id: id});
    await loadWorks();
    await loadBin();
    statusEl.className = 'status ok';
    statusEl.textContent = '「' + d.result.restored + '」已放回作品清单' +
      (d.result.report_conflicts ? '；同名的新报告保留，旧报告加了 -restored 后缀' : '') + '。';
    ipNotice('已放回原位', '「' + esc(d.result.restored) +
      '」回到作品清单了，可以直接再评测。', [{text: '去评测', href: 'javascript:void(0)',
      onclick: 'closeTrashPanel();goto(\'eval\');return false', cls: 'primary'}]);
  } catch (e) {
    statusEl.className = 'status err';
    statusEl.textContent = '恢复失败：' + e.message;
  }
}
async function purgeTrash(id) {
  try {
    const d = await trashPost('purge', id ? {id: id} : {});
    await loadBin();
    statusEl.className = 'status ok';
    statusEl.textContent = id ? '已彻底删除 1 份，无法恢复。'
      : '回收站已清空（' + d.result.purged + ' 份），无法恢复。';
    ipNotice('已彻底清理', id ? '这份作品的源码和报告已经从磁盘上删掉，没法再恢复。'
      : '回收站清空了，里面 ' + d.result.purged + ' 份作品的源码和报告都已从磁盘删掉。');
  } catch (e) {
    statusEl.className = 'status err';
    statusEl.textContent = '删除失败：' + e.message;
  }
}

// ---------- works ----------
async function loadWorks() {
  const d = await (await fetch('/api/works')).json();
  const el = document.getElementById('cards');
  WORKS = d.works || [];
  document.getElementById('works-count').textContent = WORKS.length + ' 份';
  const nb = document.getElementById('nb-works');
  if (nb) nb.textContent = WORKS.length;
  if (!WORKS.length) {
    el.innerHTML = '<div class="hint">没有发现作品。把作品目录放到 ' +
      '<code>data/works/</code> 或 <code>works/</code> 下（需含 work.json）。</div>';
    return;
  }
  el.innerHTML = '';
  let i = 0;
  for (const w of d.works) {
    const c = document.createElement('div');
    c.className = 'card enter';
    c.draggable = true;
    c.style.setProperty('--d', (i * 26) + 'ms');
    c.addEventListener('dragstart', e => {
      DRAG_WORK = w;
      try { e.dataTransfer.setData('text/plain', w.id); } catch (err) {}
      e.dataTransfer.effectAllowed = 'move';
      c.classList.add('dragging');
      document.getElementById('trash-bin').classList.add('hot');
      document.getElementById('tb-title').textContent = '松手放进回收站';
    });
    c.addEventListener('dragend', () => {
      DRAG_WORK = null;
      c.classList.remove('dragging');
      document.getElementById('trash-bin').classList.remove('hot');
      document.getElementById('tb-title').textContent = '拖到这里清理';
    });
    c.addEventListener('animationend', () => c.classList.remove('enter'), {once: true});
    c.innerHTML = '<h3></h3><div class="meta"></div>' +
      '<div class="req"></div><button>评测</button>';
    c.querySelector('h3').textContent = w.title;
    const meta = c.querySelector('.meta');
    meta.textContent = w.id + ' · ' + w.root + '/' + w.id;
    if (!w.has_trace) {
      const tag = document.createElement('div');
      tag.className = 'hint';
      tag.style.marginTop = '4px';
      tag.textContent = '无任务记录 · 改用运行实测探针评分';
      meta.insertAdjacentElement('afterend', tag);
    }
    const req = c.querySelector('.req');
    req.textContent = w.requirement || '';
    const btn = c.querySelector('button');
    btn.onclick = () => runEval(w, btn);
    el.appendChild(c);
    i++;
  }
}

// ---------- human PR records ----------
const HP = { all: [], view: [], page: 1, size: 12, q: '', repo: '', hit: '' };

async function loadHumanPR() {
  const sub = document.getElementById('hp-sub');
  try {
    const res = await fetch('/api/human-pr/records', {cache: 'no-store'});
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const d = await res.json();
    HP.all = d.records || [];
    const m = d.meta || {};
    sub.textContent = '按 base_sha 还原修改前源码后逐条评审 · ' + (m.repos || 0) +
      ' 个仓库 · ' + (m.n_findings || 0) + ' 条评审意见 · 与人工真实改动逐条对照';
    const sel = document.getElementById('hp-repo');
    (m.repo_list || []).forEach(r => {
      const o = document.createElement('option');
      o.value = r; o.textContent = r; sel.appendChild(o);
    });
    document.getElementById('hp-count').textContent = HP.all.length + ' 条记录';
    applyHP();
  } catch (e) {
    sub.textContent = '记录载入失败：' + e;
    document.getElementById('hp-list').innerHTML =
      '<div class="hint">无法读取 data/human_pr_records.json</div>';
  }
}

function applyHP() {
  const q = HP.q.trim().toLowerCase();
  HP.view = HP.all.filter(r => {
    const a = r.align || {};
    if (HP.repo && r.repo !== HP.repo) return false;
    if (HP.hit === 'hit' && !a.hit_removed) return false;
    if (HP.hit === 'miss' && a.hit_removed) return false;
    if (!q) return true;
    const hay = [r.repo, r.pr, r.title, r.issue_title, r.issue_body]
      .concat((r.findings || []).map(f => f.title + ' ' + f.category + ' ' + f.detail))
      .join(' ').toLowerCase();
    return hay.indexOf(q) >= 0;
  });
  HP.page = 1;
  renderHP();
}

function renderHP() {
  const list = document.getElementById('hp-list');
  const total = HP.view.length;
  const pages = Math.max(1, Math.ceil(total / HP.size));
  if (HP.page > pages) HP.page = pages;
  const start = (HP.page - 1) * HP.size;
  const rows = HP.view.slice(start, start + HP.size);
  list.innerHTML = '';
  if (!rows.length) list.innerHTML = '<div class="hint">没有符合条件的记录。</div>';
  rows.forEach((r, i) => {
    const a = r.align || {};
    const hit = !!a.hit_removed;
    const el = document.createElement('div');
    el.className = 'hp-row enter';
    el.style.setProperty('--d', (i * 18) + 'ms');
    el.addEventListener('animationend', () => el.classList.remove('enter'), {once: true});
    el.innerHTML = '<div><div class="t"></div><div class="m"></div></div>' +
      '<div class="side"><span class="hp-tag ' + (hit ? 'hit' : 'miss') + '"></span>' +
      '<div class="hp-metrics"></div></div>';
    el.querySelector('.t').textContent = r.title || (r.repo + ' #' + r.pr);
    el.querySelector('.m').textContent = r.repo + ' #' + r.pr + ' · ' +
      (r.findings || []).length + ' 条意见 · ' + (a.category_top1 || a.category_intent || '-');
    el.querySelector('.hp-tag').textContent = hit ? '命中人工改动' : '未命中';
    el.querySelector('.hp-metrics').textContent =
      '置信度 ' + (a.max_conf == null ? '-' : Number(a.max_conf).toFixed(2)) +
      ' · 相似度 ' + (a.sim == null ? '-' : Number(a.sim).toFixed(2));
    el.onclick = () => openHPDetail(r.id);
    list.appendChild(el);
  });
  const pager = document.getElementById('hp-pager');
  pager.innerHTML = '';
  const prev = document.createElement('button');
  prev.textContent = '上一页'; prev.disabled = HP.page <= 1;
  prev.onclick = () => { HP.page--; renderHP(); };
  const info = document.createElement('span');
  info.textContent = HP.page + ' / ' + pages + ' · 共 ' + total + ' 条';
  const next = document.createElement('button');
  next.textContent = '下一页'; next.disabled = HP.page >= pages;
  next.onclick = () => { HP.page++; renderHP(); };
  pager.append(prev, info, next);
}

function hpBadge(text, cls) {
  return '<span class="hp-tag ' + (cls || '') + '">' + esc(text) + '</span>';
}
function hpKV(rows) {
  return '<dl class="hp-kv">' + rows.map(p =>
    '<dt>' + esc(p[0]) + '</dt><dd>' + esc(p[1]) + '</dd>').join('') + '</dl>';
}

function openHPDetail(id) {
  const r = HP.all.find(x => x.id === id);
  if (!r) return;
  const a = r.align || {};
  const sc = r.scope || {};
  const H = [];
  H.push('<button class="close" onclick="closeHPDetail()">×</button>');
  H.push('<h3>' + esc(r.title || (r.repo + ' #' + r.pr)) + '</h3>');
  H.push('<div class="hint">' + esc(r.repo) + ' #' + esc(r.pr) + ' · ' + esc(r.reviewer || '') + '</div>');
  H.push('<div class="hp-badges">' +
    hpBadge(a.hit_removed ? '命中人工改动' : '未命中', a.hit_removed ? 'hit' : 'miss') +
    hpBadge('意见 ' + (r.findings || []).length + ' 条') +
    hpBadge('证据绑定 ' + (r.findings || []).filter(f => f.bound).length + '/' + (r.findings || []).length) +
    hpBadge('类别' + (a.category_match ? '匹配' : '不匹配'), a.category_match ? 'hit' : 'miss') +
    hpBadge('相似度 ' + (a.sim == null ? '-' : Number(a.sim).toFixed(2))) +
    '</div>');
  H.push('<div class="ip-actions" style="margin-top:14px">' +
    '<a class="ip-chip primary" href="/compare?case=' + encodeURIComponent(r.id) +
    '">打开完整改前 / 改后源码对照 →</a>' +
    '<a class="ip-chip ghost" href="/?feedback=1&finding=' +
    encodeURIComponent(r.title || '') + '">审计意见有误？</a></div>');

  H.push('<div class="hp-sec"><h4>PR 背景</h4>');
  H.push(hpKV([
    ['仓库', r.repo], ['PR', '#' + r.pr], ['旧版 SHA', (r.sha || '').slice(0, 12)],
    ['标题', r.title], ['问题', r.issue_title || '（无）']
  ]));
  if (r.issue_body) H.push('<div class="hp-code">' + esc(r.issue_body) + '</div>');
  H.push('</div>');

  H.push('<div class="hp-sec"><h4>EviVibe 评审意见（' + (r.findings || []).length + ' 条）</h4>');
  if (!(r.findings || []).length) H.push('<div class="hint">本次未产出评审意见。</div>');
  (r.findings || []).forEach((f, i) => {
    H.push('<div class="hp-finding">');
    H.push('<div class="ft">' + (i + 1) + '. ' + esc(f.title) + '</div>');
    H.push('<div class="fm">' + esc(f.severity) + ' · ' + esc(f.category) + ' · ' +
      esc(f.file) + ':' + esc(f.line_start == null ? f.line : f.line_start) +
      (f.line_end && f.line_end !== f.line_start ? '-' + esc(f.line_end) : '') +
      ' · 置信度 ' + (f.confidence == null ? '-' : Number(f.confidence).toFixed(2)) +
      ' · ' + (f.bound ? '证据已绑定' : '证据未绑定') + '</div>');
    if (f.detail) H.push('<div class="fd">' + esc(f.detail) + '</div>');
    if (f.evidence_snippet) H.push('<div class="hp-code">' + esc(f.evidence_snippet) + '</div>');
    if (f.suggestion) H.push('<div class="fd">建议：' + esc(f.suggestion) + '</div>');
    H.push('<div class="ip-actions" style="margin-top:10px">' +
      '<a class="ip-chip" href="/compare?case=' + encodeURIComponent(r.id) +
      '&finding=' + encodeURIComponent(f.line_start == null ? (f.line || '') : f.line_start) +
      '">查看改前 / 改后源码 →</a>' +
      '<a class="ip-chip ghost" href="/?feedback=1&finding=' +
      encodeURIComponent(f.title || '') + '">这条说错了</a></div>');
    H.push('</div>');
  });
  H.push('</div>');

  H.push('<div class="hp-sec"><h4>人工真实改动（对照基准）</h4>');
  let any = false;
  (r.files || []).forEach(f => {
    (f.hunks || []).forEach(h => {
      any = true;
      H.push('<div class="fm">' + esc(f.path) + ' · 旧代码第 ' + esc(h.old_start) + ' 行</div>');
      let s = '';
      (h.removed || []).forEach(l => { s += '<span class="del">- ' + esc(l) + '</span>\n'; });
      (h.added || []).forEach(l => { s += '<span class="add">+ ' + esc(l) + '</span>\n'; });
      H.push('<div class="hp-diff">' + s + '</div>');
    });
  });
  if (!any) H.push('<div class="hint">该条没有可还原的改动片段。</div>');
  H.push('</div>');

  H.push('<div class="hp-sec"><h4>对照结果与输入范围</h4>');
  H.push(hpKV([
    ['命中删除行', a.hit_removed ? '是' : '否'],
    ['命中改动区', a.hit_hunk ? '是' : '否'],
    ['首条即命中', a.top1_removed ? '是' : '否'],
    ['意图类别', a.category_intent || '-'],
    ['首条类别', a.category_top1 || '-'],
    ['类别匹配', a.category_match ? '是' : '否'],
    ['符号匹配', a.symbol_match ? '是' : '否'],
    ['相似度', a.sim == null ? '-' : Number(a.sim).toFixed(3)],
    ['最高置信度', a.max_conf == null ? '-' : Number(a.max_conf).toFixed(2)],
    ['未绑定证据', a.n_unbound == null ? '-' : String(a.n_unbound)],
    ['源文件 / 展示', (sc.n_source_files == null ? '-' : sc.n_source_files) + ' / ' + (sc.n_files_shown == null ? '-' : sc.n_files_shown)],
    ['展示行数', sc.n_lines_shown == null ? '-' : sc.n_lines_shown],
    ['降级窗口', sc.n_degraded == null ? '-' : sc.n_degraded]
  ]));
  if (r.rationale) H.push('<div class="hp-code">评审思路：' + esc(r.rationale) + '</div>');
  H.push('</div>');

  const drawer = document.getElementById('hp-drawer');
  drawer.innerHTML = H.join('');
  drawer.scrollTop = 0;
  document.getElementById('hp-overlay').hidden = false;
  document.body.style.overflow = 'hidden';
}

function closeHPDetail() {
  document.getElementById('hp-overlay').hidden = true;
  document.body.style.overflow = '';
}

function bindHumanPR() {
  document.getElementById('hp-q').addEventListener('input', e => { HP.q = e.target.value; applyHP(); });
  document.getElementById('hp-repo').addEventListener('change', e => { HP.repo = e.target.value; applyHP(); });
  document.getElementById('hp-chips').addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    document.querySelectorAll('#hp-chips button').forEach(x => x.classList.remove('active'));
    b.classList.add('active'); HP.hit = b.dataset.hit; applyHP();
  });
  document.getElementById('hp-overlay').addEventListener('click', e => {
    if (e.target.id === 'hp-overlay') closeHPDetail();
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !document.getElementById('hp-overlay').hidden) closeHPDetail();
  });
}

async function runEval(w, btn) {
  const res = document.getElementById('result');
  btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>评测中';
  res.innerHTML = '<div class="hint">正在评测 ' + esc(w.title) + ' …</div>';
  showWait();
  try {
    const r = await (await fetch('/api/evaluate', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({dir: w.dir,
        static_only: document.getElementById('static-only').checked})
    })).json();
    if (r.error) {
      stopWait();
      res.innerHTML = '<div class="err">出错：' + esc(r.error) + '</div>';
      document.getElementById('ip-chat').innerHTML = ipMsg({tag:'出错了',
        body:'<div class="say">这次审计没能跑完，报错信息在上方。</div>' +
          ipActions([{text:'去练习场', href:'javascript:void(0)',
                       onclick:"goto('practice');return false", cls:'primary'}])});
      return;
    }
    showResult(r);
  } catch (e) {
    stopWait();
    res.innerHTML = '<div class="err">请求失败：' + esc(e) + '</div>';
  } finally {
    btn.disabled = false; btn.textContent = '评测';
  }
}

function esc(s) {
  const el = document.createElement('div');
  el.textContent = s == null ? '' : String(s);
  return el.innerHTML;
}

function showResult(r) {
  window.__evivibeResult = r;
  const res = document.getElementById('result');
  const status = r.status === 'accepted' ? 'ok' : 'gated';
  const label = r.status === 'accepted' ? '通过评测' :
    (r.status === 'flagged' ? '有需优先处理的风险' :
     (r.status === 'gated' ? '早期评分报告' : r.status));
  let gates = r.gates.map(g =>
    '<span class="gate ' + (g.passed ? 'pass' : 'fail') + '">' +
    g.name + (g.passed ? ' 通过' : ' 需关注') + '</span>').join('');
  let dims = Object.entries(r.dimension_scores).map(([k, v]) =>
    '<span class="dim">' + k + ' <b>' + (v == null ? '—' : v) + '</b>' +
    (v == null ? '<span class="hint">未覆盖</span>' : '') + '</span>').join('');
  const disputes = {};
  (r.disputes || []).forEach(d => { disputes[d.finding_id] = d; });
  const contested = Object.keys(disputes).length;
  let finds = r.findings.map((f, i) => {
    const d = disputes[f.id];
    let badge = '';
    if (d) {
      const cls = d.status === 'open' ? '' : ' ' + d.status;
      const dlabel = d.status === 'accepted' ? '质疑成立 · 已复核' :
        d.status === 'rejected' ? '质疑未采纳 · 已复核' : '已质疑 · 待复核';
      const extra = d.resolution ? ' · ' + esc(d.resolution) : '';
      badge = '<span class="dispute-badge' + cls + '">' + dlabel + extra + '</span>' +
        '<div class="hint">' + esc(d.reason) + '</div>' +
        (d.counter_evidence ? '<div class="hint">反证：' +
          esc(d.counter_evidence) + '</div>' : '');
    }
    const form = '<div class="dispute-form" id="df-' + i + '" style="display:none">' +
      '<textarea id="dr-' + i + '" placeholder="说明这条结论为什么不成立，例如证据读错、探针误报、需求理解偏差…"></textarea>' +
      '<input id="dc-' + i + '" placeholder="反证：证据 ID、文件名或代码位置（可选）">' +
      '<div class="row"><button class="btn-main" onclick="submitDispute(' + i + ')">提交质疑</button>' +
      '<button class="btn-ghost" onclick="toggleDispute(' + i + ')">取消</button></div></div>';
    return '<li><div class="finding-main"><div class="finding-title">' +
      '<span class="sev ' + esc(f.severity) + '"></span>[' + esc(f.dimension) +
      '] ' + esc(f.title) + ' <span class="hint">证据 ' +
      esc(f.evidence_ids.join(', ')) + '</span></div>' + badge + form +
      '</div><div class="finding-ops">' +
      '<button class="dispute-btn" onclick="toggleDispute(' + i + ')">' +
      (d ? '补充' : '质疑') + '</button>' +
      '<button class="dispute-btn" onclick="openFeedbackByIdx(' + i + ');return false">反馈</button>' +
      '</div></li>';
  }).join('');
  let notes = [];
  if (r.note) {
    notes.push('<div class="hint">' + r.note + '</div>');
  } else if (r.mode === 'static' || r.mode === 'static-auto') {
    notes.push('<div class="hint">源码级运行实测：已把中文样本交给作品的解码逻辑实际重放，'
      + '不依赖说明书或截图；真实浏览器交互与长期使用仍未覆盖。</div>');
  }
  res.innerHTML = '<div class="result-head" id="result-head"><span class="dot"></span>' +
    '评审结果 · <b>' + esc(r.work_id) + '</b>' +
    '<span class="hint">完整报告为独立 HTML 页面，点下方卡片在新标签页打开</span></div>' +
    notes.join('') +
    '<div class="scorebox"><div class="big ' + status + '">' +
    r.weighted_score + '</div><span class="badge ' + status + '">' + label +
    '</span><span class="hint">缺陷 ' + r.findings.length + ' 条' +
    (contested ? ' · 已质疑 ' + contested + ' 条' : '') +
    ' · 点击报告可展开完整证据链</span></div>' +
    '<div class="gates">' + gates + '</div>' +
    '<div class="dims">' + dims + '</div>' +
    (finds ? '<ul class="findings">' + finds + '</ul>' : '') +
    '<a class="report-link" href="' + r.html_url + '?theme=' + currentTheme() +
      '" target="_blank" rel="noopener">' +
      '<span class="rl-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
      'stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">' +
      '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>' +
      '<path d="M14 2v6h6M8 13h8M8 17h5"/></svg></span>' +
      '<span class="rl-body"><b>打开完整评测报告</b>' +
      '<span class="hint">独立 HTML 页面 · 雷达图 / 门槛 / 缺陷 / 证据链 / 客户版通俗说明</span></span>' +
      '<span class="rl-go">↗</span></a>';
  renderIPChat(r);
  loadFeedbackSegments();   // a new report adds new selectable paragraphs
  // The result block sits below the 492-row human-PR table; bring it into view.
  requestAnimationFrame(() => {
    const el = document.getElementById('result-head');
    if (el) el.scrollIntoView({behavior:'smooth', block:'start'});
  });
}

function toggleDispute(i) {
  const box = document.getElementById('df-' + i);
  if (box) box.style.display = box.style.display === 'none' ? 'flex' : 'none';
}

async function submitDispute(i) {
  const r = window.__evivibeResult;
  if (!r) return;
  const f = r.findings[i];
  const reason = document.getElementById('dr-' + i).value.trim();
  if (!reason) { alert('请填写质疑理由'); return; }
  const counter = document.getElementById('dc-' + i).value.trim();
  const btn = document.querySelector('#df-' + i + ' .btn-main');
  btn.disabled = true; btn.textContent = '提交中…';
  try {
    const d = await (await fetch('/api/disputes', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({work_id: r.work_id, finding_id: f.id,
        finding_title: f.title, reason: reason, counter_evidence: counter})
    })).json();
    if (d.error) { alert('提交失败：' + d.error); return; }
    r.disputes = (r.disputes || []).filter(x => x.finding_id !== f.id);
    r.disputes.push(d.dispute);
    showResult(r);
  } catch (e) {
    alert('提交失败：' + e);
  } finally {
    btn.disabled = false; btn.textContent = '提交质疑';
  }
}

// ---------- source comparison entry ----------
const CMP = {q:'', hit:'', page:1, size:12, bound:false};
function renderCompareList() {
  const list = document.getElementById('cmp-list');
  if (!HP.all.length) {
    list.innerHTML = '<div class="hint">正在载入人工 PR 记录…</div>';
    loadHumanPR().then(renderCompareList);
    return;
  }
  const q = CMP.q.toLowerCase();
  let rows = HP.all.filter(r => {
    if (CMP.hit === 'hit' && !r.align.hit_removed) return false;
    if (CMP.hit === 'miss' && r.align.hit_removed) return false;
    return [r.repo, r.pr, r.title].join(' ').toLowerCase().indexOf(q) >= 0;
  });
  const pages = Math.max(1, Math.ceil(rows.length / CMP.size));
  if (CMP.page > pages) CMP.page = pages;
  const start = (CMP.page - 1) * CMP.size;
  rows = rows.slice(start, start + CMP.size);
  list.innerHTML = rows.length ? rows.map((r,i) =>
    '<div class="hp-row enter" style="--d:' + (i*18) + 'ms;cursor:pointer" ' +
    'onclick="location.href=\'/compare?case=' + encodeURIComponent(r.id) + '\'">' +
    '<div><div class="t">' + esc(r.title || (r.repo + ' #' + r.pr)) + '</div>' +
    '<div class="m">' + esc(r.repo) + ' #' + esc(r.pr) + ' · ' +
    (r.findings||[]).length + ' 条意见 · ' + (r.files||[]).length + ' 个文件</div></div>' +
    '<div class="side"><span class="hp-tag ' + (r.align.hit_removed?'hit':'miss') + '">' +
    (r.align.hit_removed?'命中':'未命中') + '</span>' +
    '<div class="hp-metrics">打开改前 / 改后 →</div></div></div>').join('')
    : '<div class="hint">没有符合条件的记录。</div>';
  document.getElementById('cmp-pager').innerHTML =
    '<button ' + (CMP.page<=1?'disabled':'') + ' onclick="CMP.page--;renderCompareList()">上一页</button>' +
    '<span>' + CMP.page + ' / ' + pages + ' · 共 ' + HP.all.length + ' 条</span>' +
    '<button ' + (CMP.page>=pages?'disabled':'') + ' onclick="CMP.page++;renderCompareList()">下一页</button>';
  if (!CMP.bound) {
    CMP.bound = true;
    document.getElementById('cmp-q').addEventListener('input', e => {
      CMP.q = e.target.value; CMP.page = 1; renderCompareList(); });
    document.getElementById('cmp-chips').addEventListener('click', e => {
      const b = e.target.closest('button'); if (!b) return;
      CMP.hit = b.dataset.hit; CMP.page = 1;
      document.querySelectorAll('#cmp-chips button').forEach(x =>
        x.classList.toggle('active', x === b));
      renderCompareList(); });
  }
}

// ---------- feedback segment picker ----------
// Choose a paragraph from a saved report; every other field is derived from it.
const FB_SEG = {works: [], segments: [], loaded: false, current: null};
const SEG_KIND = {finding:'意见', gate:'风险', report:'整体'};
const SEG_KIND_LONG = {finding:'审计意见', gate:'风险检查项', report:'整体结论'};

let SEG_LOADING = null;
function loadFeedbackSegments() {
  if (SEG_LOADING) return SEG_LOADING;
  SEG_LOADING = _fetchFeedbackSegments().finally(() => { SEG_LOADING = null; });
  return SEG_LOADING;
}
async function _fetchFeedbackSegments() {
  try {
    const d = await (await fetch('/api/feedback/segments', {cache:'no-store'})).json();
    FB_SEG.works = d.works || []; FB_SEG.segments = d.segments || [];
  } catch (e) { FB_SEG.works = []; FB_SEG.segments = []; }
  FB_SEG.loaded = true;
  renderSegmentOptions();
}
function renderSegmentOptions() {
  const sel = document.getElementById('fb-segment');
  const prev = sel.value;
  sel.innerHTML = '<option value="">请选择作品与段落…</option>';
  (FB_SEG.works || []).forEach(w => {
    const g = document.createElement('optgroup');
    g.label = w.id + ' · ' + w.score + ' 分';
    (FB_SEG.segments || []).filter(s => s.work_id === w.id).forEach(s => {
      const o = document.createElement('option');
      o.value = s.id;
      o.textContent = (SEG_KIND[s.kind] || '段落') + ' · ' + s.label;
      g.appendChild(o);
    });
    if (g.children.length) sel.appendChild(g);
  });
  document.getElementById('fb-seg-empty').hidden = (FB_SEG.segments || []).length > 0;
  if (prev && (FB_SEG.segments || []).some(s => s.id === prev)) sel.value = prev;
  renderSegmentChips();
}
function renderSegmentChips() {
  const el = document.getElementById('fb-seg-list');
  const sel = document.getElementById('fb-segment');
  let wid = FB_SEG.current && FB_SEG.current.work_id;
  if (!wid && sel.value) {
    const s = (FB_SEG.segments || []).find(x => x.id === sel.value);
    if (s) wid = s.work_id;
  }
  if (!wid && FB_SEG.works.length) wid = FB_SEG.works[0].id;
  const list = (FB_SEG.segments || []).filter(s => s.work_id === wid);
  el.innerHTML = list.map(s => {
    const t = s.label.length > 20 ? s.label.slice(0, 20) + '…' : s.label;
    return '<button class="fb-seg-chip' + (sel.value === s.id ? ' active' : '') +
      '" data-id="' + esc(s.id) + '"><b>' + (SEG_KIND[s.kind] || '') + '</b>' +
      esc(t) + '</button>';
  }).join('');
}
function selectFeedbackSegment(id, opts) {
  opts = opts || {};
  const s = (FB_SEG.segments || []).find(x => x.id === id);
  const preset = document.getElementById('fb-preset');
  if (!s) {
    FB_SEG.current = null;
    ['fb-work','fb-finding','fb-finding-title'].forEach(k =>
      document.getElementById(k).value = '');
    preset.hidden = true;
    renderSegmentChips();
    return null;
  }
  FB_SEG.current = s;
  document.getElementById('fb-segment').value = s.id;
  document.getElementById('fb-work').value = s.work_id;
  document.getElementById('fb-finding').value = s.finding_id;
  document.getElementById('fb-finding-title').value = s.title;
  document.getElementById('fb-counter').value = s.evidence || '';
  document.getElementById('fb-expected').value = s.expected || '';
  preset.innerHTML = '<div class="pt">' + esc(s.title) + '</div>' +
    '<div class="pk">' + (SEG_KIND_LONG[s.kind] || '段落') + ' · ' + esc(s.work_id) + '</div>' +
    '<div class="pm">意见 ID：' + esc(s.finding_id) +
    (s.severity ? ' · 严重度 ' + esc(s.severity) : '') +
    (s.dimension ? ' · 维度 ' + esc(s.dimension) : '') +
    (s.hint ? '<br>' + esc(s.hint) : '') +
    '<br>下面两栏已按这个段落预填，可以改；「哪里不对」写一句就行。</div>';
  preset.hidden = false;
  renderSegmentChips();
  if (opts.focus !== false) document.getElementById('fb-reason').focus();
  return s;
}
function preselectFeedbackSegment(workId, key) {
  const segs = FB_SEG.segments || [];
  let s = segs.find(x => x.work_id === workId &&
    (x.finding_id === key || x.title === key));
  if (!s) s = segs.find(x => x.finding_id === key || x.title === key);
  if (!s) s = segs.find(x => x.work_id === workId);
  if (s) selectFeedbackSegment(s.id);
  return !!s;
}
document.getElementById('fb-segment').addEventListener('change', e =>
  selectFeedbackSegment(e.target.value));
document.getElementById('fb-seg-list').addEventListener('click', e => {
  const b = e.target.closest('.fb-seg-chip');
  if (b) selectFeedbackSegment(b.dataset.id);
});
document.getElementById('fb-quick').addEventListener('click', e => {
  const b = e.target.closest('button[data-t]');
  if (!b) return;
  const el = document.getElementById('fb-reason');
  const starters = {
    '证据对不上': '这条意见引用的证据和实际代码对不上：',
    '探针误报': '这次实测探针的判断不成立，因为：',
    '需求理解有偏差': '这条意见误解了作品要解决的问题：'
  };
  const starter = starters[b.dataset.t];
  const cur = el.value.trim();
  if (cur.indexOf(starter) < 0) {
    el.value = (cur ? cur + '\n' : '') + starter;
  }
  el.focus();
});

// ---------- feedback loop ----------
const FB = {cats:{}, labels:{}, transitions:{}, loaded:false};
function fbDate(ts) {
  if (!ts) return '-';
  const d = new Date(ts*1000);
  return d.toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
}
function renderFeedback(d) {
  FB.cats = d.categories || {}; FB.labels = d.status_labels || {};
  FB.transitions = d.transitions || {};
  const sel = document.getElementById('fb-cat');
  if (sel.options.length === 0) {
    sel.innerHTML = '<option value="">自动判断分类</option>' +
      Object.entries(FB.cats).map(([k,v]) =>
        '<option value="' + k + '">' + esc(v.label) + ' · ' + esc(v.hint) + '</option>').join('');
  }
  const s = d.stats || {};
  const cards = [['全部反馈',s.total||0],['待分诊',s.pending||0],
                 ['反馈成立',(s.by_status||{}).accepted||0],
                 ['已回归验证',(s.by_status||{}).verified||0],
                 ['采纳率',(s.accept_rate==null?0:Math.round(s.accept_rate*100))+'%'],
                 ['平均处理',s.avg_resolve_seconds? s.avg_resolve_seconds+'s' : '—']];
  document.getElementById('fb-stats').innerHTML = cards.map(c =>
    '<div class="fb-stat"><b>' + esc(c[1]) + '</b><span>' + esc(c[0]) + '</span></div>').join('');
  const nb = document.getElementById('nb-feedback');
  if (nb) nb.textContent = s.total || 0;
  const acts = (d.insights && d.insights.actions) || [];
  document.getElementById('fb-actions').innerHTML = acts.length ? acts.map(a =>
    '<div class="act-row"><span class="pri">' + esc(a.label) + '</span>' +
    '<span class="tx">' + esc(a.suggestion) + '</span></div>').join('')
    : '<div class="hint">还没有反馈数据。提交第一条后，这里会按类别给出规则调优点。</div>';
  const rows = d.feedback || [];
  document.getElementById('fb-count').textContent = '（共 ' + rows.length + ' 条）';
  const el = document.getElementById('fb-list');
  if (!rows.length) {
    el.innerHTML = '<div class="hint">还没有反馈。可以从审计结果里点「标记这条意见有误」，'
      + '或在左侧表单直接提交。</div>';
    return;
  }
  el.innerHTML = rows.slice().reverse().map(f => {
    const cat = FB.cats[f.category] || {label:f.category, route:''};
    const label = FB.labels[f.status] || f.status;
    const ops = (FB.transitions[f.status] || []).map(t =>
      '<button class="' + (t==='accepted'||t==='verified'?'go':(t==='rejected'?'no':'')) +
      '" onclick="decideFeedback(' + jsq(f.id) + ',' + jsq(t) + ')">' +
      esc(FB.labels[t] || t) + '</button>').join('');
    const tl = (f.timeline || []).slice().reverse().map(x =>
      '<li>' + esc(fbDate(x.at)) + ' · ' + esc(x.actor || '') + ' · ' +
      esc((x.from||'') + (x.from && x.to ? ' → ' : '') + (x.to||'')) +
      (x.note ? ' · ' + esc(x.note) : '') + '</li>').join('');
    return '<div class="fb-item"><div class="r1"><span class="ttl">' +
      esc(f.finding_title || f.finding_id) + '</span>' +
      '<span class="ip-tag">' + esc(cat.label) + '</span>' +
      '<span class="ip-tag ' + (f.status==='accepted'||f.status==='verified'?'ok':'') + '">' +
      esc(label) + '</span></div>' +
      '<div class="reason">' + esc(f.reason) +
      (f.counter_evidence ? '<br><b>反证：</b>' + esc(f.counter_evidence) : '') +
      (f.expected ? '<br><b>期望：</b>' + esc(f.expected) : '') +
      (f.resolution ? '<br><b>复核结论：</b>' + esc(f.resolution) : '') + '</div>' +
      '<div class="meta">' + esc(f.work_id) + ' · ' + esc(f.finding_id) +
      ' · ' + esc(f.source) + ' · 创建 ' + esc(fbDate(f.created_at)) +
      (f.assignee ? ' · 负责人 ' + esc(f.assignee) : '') + '</div>' +
      '<div class="ops">' + ops + '<button onclick="toggleTl(' + jsq(f.id) + ')">处理时间线</button></div>' +
      '<ul class="tl" id="tl-' + esc(f.id) + '" style="display:none">' + tl + '</ul></div>';
  }).join('');
}
function toggleTl(id) {
  const el = document.getElementById('tl-' + id);
  if (el) el.style.display = el.style.display === 'none' ? 'block' : 'none';
}
async function loadFeedback() {
  try {
    const d = await (await fetch('/api/feedback')).json();
    renderFeedback(d); FB.loaded = true;
  } catch (e) {
    document.getElementById('fb-list').innerHTML =
      '<div class="err">反馈数据读取失败：' + esc(e) + '</div>';
  }
}
async function submitFeedback() {
  const note = document.getElementById('fb-send-note');
  const body = {
    work_id: document.getElementById('fb-work').value.trim(),
    finding_id: document.getElementById('fb-finding').value.trim() || 'manual-' + Date.now(),
    finding_title: document.getElementById('fb-finding-title').value.trim() ||
      document.getElementById('fb-finding').value.trim(),
    category: document.getElementById('fb-cat').value,
    reason: document.getElementById('fb-reason').value.trim(),
    counter_evidence: document.getElementById('fb-counter').value.trim(),
    expected: document.getElementById('fb-expected').value.trim(),
    source: 'ip-sidebar'
  };
  if (!body.work_id || !body.reason) {
    note.textContent = (!body.work_id ? '请先在上方选一个反馈段落。' : '') +
      (!body.reason ? '还请写一句「哪里不对」。' : '');
    return;
  }
  note.textContent = '提交中…';
  try {
    const d = await (await fetch('/api/feedback', {method:'POST',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)})).json();
    if (d.error) { note.textContent = '提交失败：' + d.error; return; }
    note.textContent = '已记录 · 分类：' +
      ((FB.cats[d.feedback.category]||{}).label || d.feedback.category) +
      ' · 状态：' + (FB.labels[d.feedback.status] || d.feedback.status);
    document.getElementById('fb-reason').value = '';
    document.getElementById('fb-counter').value = '';
    document.getElementById('fb-expected').value = '';
    renderFeedback({feedback:(await (await fetch('/api/feedback')).json()).feedback,
                    stats:d.stats, insights:d.insights,
                    categories:FB.cats, status_labels:FB.labels,
                    transitions:FB.transitions});
  } catch (e) { note.textContent = '提交失败：' + e; }
}
async function decideFeedback(id, to) {
  const note = prompt('复核备注（可留空）：', '');
  if (note === null) return;
  try {
    const d = await (await fetch('/api/feedback/decide', {method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({id:id, to:to, note:note,
        resolution:to==='accepted'||to==='rejected'?note:''})})).json();
    if (d.error) { alert('操作失败：' + d.error); return; }
    renderFeedback({feedback:(await (await fetch('/api/feedback')).json()).feedback,
                    stats:d.stats, insights:d.insights,
                    categories:FB.cats, status_labels:FB.labels,
                    transitions:FB.transitions});
  } catch (e) { alert('操作失败：' + e); }
}
async function exportFeedback() {
  const d = await (await fetch('/api/feedback/export')).json();
  document.getElementById('fb-export-note').textContent =
    '已导出 ' + d.n + ' 条回归样本 → data/feedback_training.jsonl';
}

// ---------- import ----------
const drop = document.getElementById('drop');
const fileInput = document.getElementById('file');
const statusEl = document.getElementById('status');
const dropTitle = document.getElementById('drop-title');
const dropDefaultTitle = dropTitle.textContent;
let pendingEval = false;
let dragDepth = 0;

document.getElementById('pick').onclick = () => { pendingEval = false; fileInput.click(); };
document.getElementById('pick-eval').onclick = () => { pendingEval = true; fileInput.click(); };
fileInput.onchange = () => { if (fileInput.files[0]) upload(fileInput.files[0]); };

function setDragState(on) {
  drop.classList.toggle('over', on);
  dropTitle.textContent = on ? '松开即可导入' : dropDefaultTitle;
}
drop.addEventListener('dragenter', e => {
  if (!isFileDrag(e)) return;   // dragging a work card is not an upload
  e.preventDefault(); dragDepth++; setDragState(true);
});
drop.addEventListener('dragover', e => { if (isFileDrag(e)) e.preventDefault(); });
drop.addEventListener('dragleave', e => {
  if (!isFileDrag(e)) return;
  e.preventDefault(); dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) setDragState(false);
});
drop.addEventListener('drop', e => {
  e.preventDefault(); dragDepth = 0; setDragState(false);
  const f = e.dataTransfer.files[0];
  if (f) { pendingEval = true; upload(f); }
});

async function upload(file) {
  if (!file.name.toLowerCase().endsWith('.zip')) {
    statusEl.className = 'status err';
    statusEl.textContent = '请上传 .zip 压缩包（文件夹右键 → 压缩为 zip）';
    return;
  }
  const MAX = 80 * 1024 * 1024;
  const mb = (file.size / 1048576).toFixed(1);
  if (file.size > MAX) {
    statusEl.className = 'status err';
    statusEl.textContent = '文件 ' + mb + ' MB 超过 80 MB 上限；请删掉 node_modules / .git / 依赖目录后重新压缩';
    return;
  }
  statusEl.className = 'status';
  statusEl.textContent = '正在上传 ' + file.name + '（' + mb + ' MB）…';
  let res = null;
  // One retry covers the window where the local launcher restarts the server.
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      res = await fetch('/api/import', {
        method: 'POST',
        headers: {'X-Filename': encodeURIComponent(file.name)},
        body: file,
      });
      break;
    } catch (e) {
      if (attempt === 0) {
        statusEl.textContent = '连接中断，正在重试…';
        await new Promise(r => setTimeout(r, 700));
      }
    }
  }
  if (!res) {
    statusEl.className = 'status err';
    statusEl.textContent = '连不上本地服务：请双击桌面「EviVibe 评测台.bat」重新启动，然后刷新页面再试';
    return;
  }
  try {
    const d = await res.json();
    if (d.error) { statusEl.className = 'status err'; statusEl.textContent = '导入失败：' + d.error; return; }
    statusEl.className = 'status ok';
    statusEl.textContent = d.existing
      ? '这份源码已经导入过（' + d.title + '），没有重复创建目录；直接点它的「评测」即可'
      : '已导入「' + d.title + '」→ works/' + d.work_id +
        (d.created_manifest ? '（已自动生成 work.json，建议先补充需求描述）' : '');
    if (d.scope_hint) { statusEl.textContent += ' · ' + d.scope_hint; }
    if (!d.existing && Number(d.work_count) >= 30) {
      statusEl.textContent += ' · 当前已有 ' + d.work_count +
        ' 份作品，不用的卡片可以拖进垃圾桶收起来';
    }
    if (!document.getElementById('static-only').checked) {
      const probe = await (await fetch('/api/probe?dir=' +
        encodeURIComponent(d.dir))).json();
      if (probe.static_recommended) {
        document.getElementById('static-only').checked = true;
        statusEl.textContent += ' · 未检测到任务记录，已自动切换为运行实测探针';
      }
    }
    fileInput.value = '';
    await loadWorks();
    if (pendingEval) {
      runEval({id: d.work_id, title: d.title, dir: d.dir}, document.createElement('button'));
    }
  } catch (e) {
    statusEl.className = 'status err';
    statusEl.textContent = '上传出错：服务返回了无法解析的内容（' + e + '）；请重启评测台后重试';
  }
}

// ---------- practice ----------
let plCurrent = null, plFilter = '';

async function loadProgress() {
  const el = document.getElementById('pl-stats');
  try {
    const r = await fetch('/api/practice/progress', {cache: 'no-store'});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const s = await r.json();
    const d = s.by_difficulty || {};
    el.innerHTML =
      '<div class="stat"><b>' + s.solved + '/' + s.total_challenges +
      '</b><span>已通关</span></div>' +
      ['easy','medium','hard'].map(k =>
        '<div class="stat"><b>' + ((d[k]||{}).solved||0) + '/' +
        ((d[k]||{}).total||0) + '</b><span>' +
        ({easy:'简单',medium:'中等',hard:'困难'}[k]) + '</span></div>').join('') +
      '<div class="stat"><b>' + s.total_attempts +
      '</b><span>累计提交</span></div>';
  } catch (e) {
    el.innerHTML = '<div class="stat"><b>—</b><span>进度读取失败</span></div>';
  }
}

let plRetryTimer = null;
async function loadChallenges(diff, isRetry) {
  plFilter = diff;
  document.querySelectorAll('#pl-filter button').forEach(b =>
    b.classList.toggle('active', b.dataset.d === diff));
  moveFilterIndicator();
  const url = '/api/practice/challenges' + (diff ? '?difficulty=' + diff : '');
  const grid = document.getElementById('pl-grid');
  let data, prog = {};
  try {
    const res = await fetch(url, {cache: 'no-store'});
    if (!res.ok) throw new Error('HTTP ' + res.status);
    data = await res.json();
    try {
      const pres = await fetch('/api/practice/progress', {cache: 'no-store'});
      if (pres.ok) prog = await pres.json();
    } catch (e) {}
  } catch (e) {
    if (!isRetry) {
      clearTimeout(plRetryTimer);
      plRetryTimer = setTimeout(() => loadChallenges(diff, true), 700);
      return;
    }
    grid.innerHTML = '<div class="hint">题目加载失败（' + e.message +
      '）· 服务可能刚重启，<a href="#" onclick="loadChallenges(plFilter);return false;">重新加载</a></div>';
    return;
  }
  if (!data || !data.challenges) {
    grid.innerHTML = '<div class="hint">接口没有返回题目数据。</div>';
    return;
  }
  grid.innerHTML = '';
  let i = 0;
  for (const c of data.challenges) {
    const best = (prog.best || {})[c.id];
    const el = document.createElement('div');
    el.className = 'pl-card enter';
    el.style.setProperty('--d', ((i % 10) * 22) + 'ms');
    el.addEventListener('animationend', () => el.classList.remove('enter'), {once: true});
    el.innerHTML = '<h4></h4><div class="tags"></div>' +
      '<div class="hint" style="margin-top:8px"></div>';
    el.querySelector('h4').textContent = c.title;
    el.querySelector('.tags').innerHTML =
      '<span class="tag ' + c.difficulty + '">' + c.difficulty_label + '</span>' +
      '<span class="tag">' + c.category + '</span>' +
      (best && best.passed ? '<span class="tag solved">已通关</span>'
       : best ? '<span class="tag">最高 ' + best.score + '</span>' : '');
    el.querySelector('.hint').textContent =
      '改写 ' + c.scale + ' 行 · 约 ' + c.est_minutes + ' 分钟';
    el.onclick = () => openChallenge(c.id);
    grid.appendChild(el);
    i++;
  }
}

async function openChallenge(id) {
  const c = await (await fetch('/api/practice/challenge/' + id)).json();
  if (c.error) return;
  plCurrent = c;
  document.getElementById('pl-list').style.display = 'none';
  document.getElementById('pl-detail').style.display = 'block';
  document.getElementById('pl-title').textContent = c.title;
  document.getElementById('pl-meta').textContent =
    c.difficulty_label + ' · ' + c.category + ' · 改写 ' + c.scale +
    ' 行 · 预计 ' + c.est_minutes + ' 分钟';
  document.getElementById('pl-desc').textContent = c.description;
  editorSetValue(c.vulnerable || c.starter);
  document.getElementById('pl-hints').textContent = (c.hints || []).map(
    (h, i) => (i + 1) + '. ' + h).join(String.fromCharCode(10));
  document.getElementById('pl-hints').style.display = 'none';
  document.getElementById('pl-result').innerHTML = '';
  document.getElementById('pl-code').focus();
  try { document.getElementById('pl-code').setSelectionRange(0, 0); } catch (e) {}
  updateCaret();
}

function plBack() {
  document.getElementById('pl-list').style.display = 'block';
  document.getElementById('pl-detail').style.display = 'none';
  loadProgress(); loadChallenges(plFilter);
}
function plToggleHints() {
  const el = document.getElementById('pl-hints');
  el.style.display = el.style.display === 'none' ? 'block' : 'none';
}
function plReset() {
  if (plCurrent) editorSetValue(plCurrent.vulnerable || plCurrent.starter);
}
async function plSubmit() {
  if (!plCurrent) return;
  const btn = document.querySelector('#pl-detail .btn-main');
  btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>评分中';
  try {
    const r = await (await fetch('/api/practice/submit', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: plCurrent.id,
                            code: document.getElementById('pl-code').value})
    })).json();
    if (r.error) {
      document.getElementById('pl-result').innerHTML =
        '<div class="err">' + r.error + '</div>'; return;
    }
    const b = r.breakdown;
    const tests = (r.detail.correctness.results || []).map(t =>
      '<div class="test-row' + (t.ok ? '' : ' fail') + '">' +
      (t.ok ? '✓ ' : '✗ ') + t.name +
      (t.ok ? '' : ' — 得到 ' + (t.got || '') + '，期望 ' + (t.expect || '')) +
      '</div>').join('');
    const gaps = Object.entries(r.detail.completeness.gaps || {}).map(([k, v]) =>
      '<span class="tag ' + (v.filled ? 'easy' : 'hard') + '">' +
      k + ' ' + (v.filled ? '已改写' : '未改写') + '</span>').join(' ');
    const fh = (r.detail.security.forbidden_hits || []);
    document.getElementById('pl-result').innerHTML =
      '<div class="scorebox"><div class="big ' + (r.passed ? 'ok' : 'gated') +
      '">' + r.score + '</div><span class="badge ' +
      (r.passed ? 'ok' : 'gated') + '">' + (r.passed ? '通关' : '未通关') +
      '</span><span class="hint">60 分、测试通过率 ≥80%、安全 ≥80 判定通关</span></div>' +
      '<div class="score-bars">' +
      [['改写', b.completeness], ['功能', b.correctness],
       ['安全', b.security], ['质量', b.quality]].map(([n, v]) =>
        '<div class="sbar"><span>' + n + '</span><b>' + v + '</b>' +
        '<div class="track"><div class="fill" style="width:' + v +
        '%"></div></div></div>').join('') + '</div>' +
      '<div style="margin:10px 0">' + gaps + '</div>' +
      (fh.length ? '<div class="err" style="font-size:12px">危险模式: ' +
        fh.join(', ') + '</div>' : '') +
      '<h3 style="font-size:13px;font-weight:500;margin:20px 0 8px">测试结果</h3>' + tests;
  } catch (e) {
    document.getElementById('pl-result').innerHTML =
      '<div class="err">提交失败：' + e + '</div>';
  } finally {
    btn.disabled = false; btn.textContent = '提交评分';
  }
}

document.querySelectorAll('#pl-filter button').forEach(b => {
  b.onclick = () => loadChallenges(b.dataset.d);
});

// ---------- OJ editor ----------
const PY_KW = new Set(['and','as','assert','async','await','break','class','continue',
  'def','del','elif','else','except','finally','for','from','global','if','import',
  'in','is','lambda','nonlocal','not','or','pass','raise','return','try','while',
  'with','yield','None','True','False']);
const PY_BI = new Set(['print','len','range','str','int','float','list','dict','set',
  'tuple','open','eval','exec','isinstance','enumerate','zip','map','filter','sum',
  'min','max','abs','sorted','any','all','hashlib','hmac','secrets','json','re',
  'os','ast','html','subprocess','time','bytes','bool','type','repr']);
const PAIRS = {'(': ')', '[': ']', '{': '}'};
const CLOSERS = {')': '(', ']': '[', '}': '{'};
const TRIPLE_DQ = String.fromCharCode(34).repeat(3);
const TRIPLE_SQ = String.fromCharCode(39).repeat(3);

function tok(cls, txt) {
  return '<span class="tk-' + cls + '">' + esc(txt) + '</span>';
}
function highlightPython(src) {
  let out = '', i = 0;
  const n = src.length;
  while (i < n) {
    const c = src[i];
    const rest = src.slice(i);
    if (rest.startsWith(TRIPLE_DQ) || rest.startsWith(TRIPLE_SQ)) {
      const q = rest.slice(0, 3);
      const end = src.indexOf(q, i + 3);
      const stop = end < 0 ? n : end + 3;
      out += tok('s', src.slice(i, stop)); i = stop; continue;
    }
    if (c === '#') {
      const m = rest.match(/^#[^\n]*/);
      out += tok('c', m[0]); i += m[0].length; continue;
    }
    if (c === '"' || c === "'") {
      let j = i + 1;
      while (j < n) {
        if (src[j] === '\\') { j += 2; continue; }
        if (src[j] === c || src[j] === '\n') break;
        j++;
      }
      if (j < n && src[j] === c) j++;
      out += tok('s', src.slice(i, j)); i = j; continue;
    }
    if (c >= '0' && c <= '9') {
      const m = rest.match(/^\d+(\.\d+)?/);
      out += tok('n', m[0]); i += m[0].length; continue;
    }
    if (/[A-Za-z_]/.test(c)) {
      const m = rest.match(/^[A-Za-z_]\w*/);
      const w = m[0];
      out += PY_KW.has(w) ? tok('k', w) : (PY_BI.has(w) ? tok('b', w) : esc(w));
      i += w.length; continue;
    }
    out += esc(c); i++;
  }
  return out + '\n';
}

const plCode = document.getElementById('pl-code');
const plHighlight = document.getElementById('pl-highlight');
const plGutter = document.getElementById('pl-gutter');
const plCaret = document.getElementById('pl-caret');
const plLines = document.getElementById('pl-lines');
const plActiveLine = document.getElementById('pl-active-line');
const LINE_H = 22, PAD_T = 16;

function lineStartOf(val, pos) {
  return val.lastIndexOf('\n', pos - 1) + 1;
}
function updateCaret() {
  const pos = plCode.selectionStart;
  const before = plCode.value.slice(0, pos);
  const line = before.split('\n').length;
  const col = pos - before.lastIndexOf('\n');
  plCaret.textContent = 'Ln ' + line + ', Col ' + col;
  plActiveLine.style.transform = 'translateY(' + ((line - 1) * LINE_H - plCode.scrollTop) + 'px)';
}
function syncEditor() {
  const val = plCode.value;
  plHighlight.innerHTML = highlightPython(val);
  const lines = val.split('\n').length;
  const nums = [];
  for (let k = 1; k <= lines; k++) nums.push('<div>' + k + '</div>');
  plGutter.innerHTML = nums.join('');
  plLines.textContent = lines + ' 行';
  plHighlight.scrollTop = plCode.scrollTop;
  plHighlight.scrollLeft = plCode.scrollLeft;
  plGutter.scrollTop = plCode.scrollTop;
  updateCaret();
}
function editorSetValue(text) {
  plCode.value = text || '';
  plCode.scrollTop = 0; plCode.scrollLeft = 0;
  try { plCode.setSelectionRange(0, 0); } catch (e) {}
  syncEditor();
}
function insertIndentNewline() {
  const val = plCode.value, s = plCode.selectionStart, e = plCode.selectionEnd;
  const ls = lineStartOf(val, s);
  const line = val.slice(ls, s);
  const indent = (line.match(/^[ \t]*/) || [''])[0];
  const trimmed = line.trim();
  const opens = (line.match(/[\(\[\{]/g) || []).length;
  const closes = (line.match(/[\)\]\}]/g) || []).length;
  let next = indent;
  if (/:\s*(#.*)?$/.test(trimmed) || opens > closes) {
    next = indent + '    ';
  } else if (/^(return|break|continue|pass|raise)\b/.test(trimmed) && indent.length >= 4) {
    next = indent.slice(0, -4);
  }
  const after = val.slice(e);
  const closing = /^\s*[\)\]\}]/.test(after);
  let insert = '\n' + next;
  if (closing) insert += '\n' + indent;
  plCode.setRangeText(insert, s, e, 'end');
  if (closing) plCode.selectionStart = plCode.selectionEnd = s + 1 + next.length;
  syncEditor();
}
function indentSelection(dedent) {
  const val = plCode.value, s = plCode.selectionStart, e = plCode.selectionEnd;
  if (s === e) {
    if (dedent) {
      const ls = lineStartOf(val, s);
      const head = val.slice(ls, s);
      if (/^[ \t]*$/.test(head)) {
        const m = head.match(/^( {1,4}|\t)/);
        if (m) {
          const cut = m[0].length;
          plCode.setRangeText('', ls, ls + cut, 'end');
          plCode.selectionStart = plCode.selectionEnd = s - cut;
        }
      }
    } else {
      plCode.setRangeText('    ', s, e, 'end');
    }
    syncEditor(); return;
  }
  const ls = lineStartOf(val, s);
  const nl = val.indexOf('\n', e);
  const le = nl < 0 ? val.length : nl;
  const block = val.slice(ls, le);
  const changed = block.split('\n').map(ln => {
    if (dedent) {
      const m = ln.match(/^( {1,4}|\t)/);
      return m ? ln.slice(m[0].length) : ln;
    }
    return '    ' + ln;
  }).join('\n');
  plCode.setRangeText(changed, ls, le, 'select');
  syncEditor();
}
function autoPair(e) {
  const s = plCode.selectionStart, en = plCode.selectionEnd, val = plCode.value;
  if (PAIRS[e.key]) {
    e.preventDefault();
    plCode.setRangeText(e.key + val.slice(s, en) + PAIRS[e.key], s, en, 'end');
    if (s === en) plCode.selectionStart = plCode.selectionEnd = s + 1;
    syncEditor(); return true;
  }
  if (CLOSERS[e.key] && s === en && val[s] === e.key) {
    e.preventDefault();
    plCode.selectionStart = plCode.selectionEnd = s + 1;
    updateCaret(); return true;
  }
  if ((e.key === '"' || e.key === "'") && s === en) {
    const prev = val[s - 1] || '', nxt = val[s] || '';
    if (prev === '\\') return false;
    if (nxt === e.key) {
      e.preventDefault();
      plCode.selectionStart = plCode.selectionEnd = s + 1;
      updateCaret(); return true;
    }
    if (!prev || /[\s(\[{=,:+\-*/%]/.test(prev)) {
      e.preventDefault();
      plCode.setRangeText(e.key + e.key, s, en, 'end');
      plCode.selectionStart = plCode.selectionEnd = s + 1;
      syncEditor(); return true;
    }
  }
  return false;
}
function bindEditor() {
  plCode.addEventListener('input', syncEditor);
  plCode.addEventListener('scroll', () => {
    plHighlight.scrollTop = plCode.scrollTop;
    plHighlight.scrollLeft = plCode.scrollLeft;
    plGutter.scrollTop = plCode.scrollTop;
    updateCaret();
  });
  ['click', 'keyup', 'select', 'focus'].forEach(ev =>
    plCode.addEventListener(ev, updateCaret));
  plCode.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
      e.preventDefault(); plSubmit(); return;
    }
    if (e.key === 'Tab') { e.preventDefault(); indentSelection(e.shiftKey); return; }
    if (e.key === 'Enter') { e.preventDefault(); insertIndentNewline(); return; }
    if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) autoPair(e);
  });
  syncEditor();
}

// ---------- boot ----------
initTheme();
initIPDrag();
initIPSay();
bindEditor();
loadWorks();
loadBin();
bindHumanPR();
loadHumanPR();
moveTabIndicator();
document.getElementById('ip-chat').innerHTML = ipGreeting();
window.addEventListener('resize', () => { moveTabIndicator(); moveFilterIndicator(); });
window.addEventListener('load', () => { moveTabIndicator(); moveFilterIndicator(); });

const initialParams = new URLSearchParams(location.search);
if (initialParams.get('tab') === 'practice') goto('practice');
if (initialParams.get('feedback') === '1') {
  goto('feedback');
  const pre = initialParams.get('finding');
  if (pre) loadFeedbackSegments().then(() => preselectFeedbackSegment('', pre));
}
if (initialParams.get('compare') === '1') goto('compare');
const initialChallenge = initialParams.get('challenge');
if (initialChallenge) { switchTab('practice'); openChallenge(initialChallenge); }
const initialWork = initialParams.get('work');
if (initialWork) {
  fetch('/api/works').then(r => r.json()).then(d => {
    const w = (d.works || []).find(x => x.id === initialWork);
    if (w) runEval(w, document.createElement('button'));
  });
}
const initialHP = initialParams.get('hp');
if (initialHP) {
  const tick = setInterval(() => {
    if (HP.all.length) { clearInterval(tick); openHPDetail(initialHP); }
  }, 120);
}
</script>
</body>
</html>
""".replace("__VERSION__", __version__)


def serve(base: str | None = None, port: int = 8400,
          out_dir: str | None = None, tasks: str | None = None,
          open_browser: bool = True, host: str = "127.0.0.1") -> None:
    base_dir = base or os.getcwd()
    if not os.path.isdir(os.path.join(base_dir, "data", "works")):
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if os.path.isdir(os.path.join(repo, "data", "works")):
            base_dir = repo
    _setup(base_dir, out_dir, tasks)
    url = f"http://127.0.0.1:{port}"
    httpd = ThreadingHTTPServer((host, port), _Handler)
    print(f"EviVibe 评测台已启动: {url} (bind {host})")
    print("作品目录: data/works/ 与 works/ · 报告输出: " +
          _STATE["out_dir"].replace("\\", "/"))
    print("关闭此窗口或按 Ctrl+C 退出。")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已退出。")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(prog="evivibe-gui")
    ap.add_argument("--port", type=int, default=8400)
    ap.add_argument("--base", default=None, help="repository root")
    ap.add_argument("--out", default=None, help="report output dir")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--host", default="127.0.0.1",
                    help="bind address (use 0.0.0.0 for LAN/frp deployment)")
    a = ap.parse_args()
    serve(a.base, a.port, a.out, open_browser=not a.no_browser,
          host=a.host)
