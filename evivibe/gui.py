"""EviVibe local web GUI.

A zero-dependency (stdlib only) local web interface so users never have to
type CLI commands: start it, pick a work, click "evaluate".

    python -m evivibe.gui            # opens browser automatically
    evivibe gui --port 8400

Runs a small local HTTP server; everything stays on this machine.
"""

from __future__ import annotations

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

from . import __version__, config as config_mod, contest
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
        }
        with open(manifest, "w", encoding="utf-8") as fh:
            json.dump(stub, fh, ensure_ascii=False, indent=2)

    return {
        "work_id": os.path.basename(target),
        "title": stem,
        "dir": target.replace("\\", "/"),
        "root": "works",
        "requirement": "已导入 %d 个文件" % extracted,
        "created_manifest": created_manifest,
    }


def _should_auto_static(work_dir: str, static_only: bool) -> bool:
    """A bare source archive has no runtime evidence; don't score it as 0."""
    return (not static_only) and not os.path.isfile(
        os.path.join(work_dir, "runtime_trace.json"))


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
            k: round(v.score, 1)
            for k, v in report.dimension_scores.items()},
        "html_url": f"/report/{report.work_id}.html",
    }
    if auto_static:
        result["note"] = (
            "未找到 runtime_trace.json，已自动按静态体检评分；"
            "此分数仅供参考。正式评测需补充运行证据或使用实测浏览器。"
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
        write_html(report, os.path.join(_STATE["out_dir"], f"{work_id}.html"),
                   store.by_work(work_id), work_dir=work_dir)
    except (OSError, ValueError, KeyError):
        return


class _Handler(BaseHTTPRequestHandler):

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
        elif path == "/api/works":
            self._json({"works": _discover_works(),
                        "tasks": _STATE["tasks"].replace("\\", "/")})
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
                        and not os.path.isfile(os.path.join(wdir,
                                                            "runtime_trace.json"))})
        elif path.startswith("/report/"):
            name = os.path.basename(path[len("/report/"):])
            report_path = os.path.join(_STATE["out_dir"], name)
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
        if self.path == "/api/import":
            self._handle_import()
            return
        if self.path == "/api/practice/submit":
            self._handle_practice_submit()
            return
        if self.path == "/api/disputes":
            self._handle_dispute_submit()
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
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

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
            self._json({"error": "bad request"}, 400)
            return
        if length <= 0 or length > _MAX_UPLOAD:
            self._json({"error": "文件为空或超过 80 MB"}, 400)
            return
        filename = unquote(self.headers.get("X-Filename", "upload.zip"))
        payload = self.rfile.read(length)
        try:
            info = _import_work(filename, payload)
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
            return
        except OSError as exc:
            self._json({"error": f"写入失败: {exc}"}, 500)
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
    --bg: #0b0b0e;
    --bg-grad: radial-gradient(1000px 480px at 50% -12%, rgba(10,132,255,.11), transparent 72%);
    --surface: #16161a;
    --surface-2: #202027;
    --surface-3: #2a2a32;
    --ink: #f5f5f7;
    --muted: #8e8e96;
    --faint: #6e6e78;
    --brand: #0a84ff;
    --brand-hover: #3b9bff;
    --brand-soft: rgba(10,132,255,.14);
    --line: rgba(255,255,255,.09);
    --line-soft: rgba(255,255,255,.05);
    --dash: rgba(255,255,255,.16);
    --ok: #4ade9b; --bad: #ff7a6e; --warn: #e2bd6b;
    --shadow: 0 2px 20px rgba(0,0,0,.30);
    --shadow-hover: 0 8px 30px rgba(0,0,0,.42);
    --header-bg: rgba(11,11,14,.72);
    --ease: cubic-bezier(.22,.68,.24,1);
    --spring: cubic-bezier(.2,.9,.3,1.06);
  }
  html[data-theme="light"] {
    color-scheme: light;
    --bg: #f5f5f7;
    --bg-grad: radial-gradient(1000px 480px at 50% -12%, rgba(0,122,255,.05), transparent 72%);
    --surface: #ffffff;
    --surface-2: #f0f0f3;
    --surface-3: #e6e6eb;
    --ink: #1d1d1f;
    --muted: #86868b;
    --faint: #a8a8ae;
    --brand: #007aff;
    --brand-hover: #0062cc;
    --brand-soft: rgba(0,122,255,.10);
    --line: rgba(0,0,0,.10);
    --line-soft: rgba(0,0,0,.05);
    --dash: rgba(0,0,0,.16);
    --ok: #2f7d5b; --bad: #b3493f; --warn: #8a6d3b;
    --shadow: 0 2px 20px rgba(0,0,0,.06);
    --shadow-hover: 0 8px 26px rgba(0,0,0,.10);
    --header-bg: rgba(245,245,247,.76);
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

  /* ---------- work cards ---------- */
  .cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
           gap: 16px; margin-top: 24px; }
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

  .result { margin-top: 52px; min-height: 160px; }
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
  iframe { width: 100%; height: 620px; border: 0; border-radius: 12px;
           margin-top: 28px; background: var(--surface); box-shadow: var(--shadow); }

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
</style>
</head>
<body>
<header>
  <div class="bar">
    <div class="brand">
      <span class="brand-mark" aria-hidden="true">
        <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
          <defs><linearGradient id="evg" x1="2" y1="4" x2="22" y2="20" gradientUnits="userSpaceOnUse">
            <stop stop-color="#ffffff"/><stop offset="1" stop-color="#8ec5ff"/>
          </linearGradient></defs>
          <path d="M2.5 12.5h3.2l2.2-6 3.3 11 3.1-7.4 2.1 3.4h4.6"
                stroke="url(#evg)" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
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
      <div class="drop-title" id="drop-title">拖入源码 .zip</div>
      <div class="drop-sub">或选择文件导入 · 自动解压到 works/ · 最大 80 MB</div>
    </div>
    <div class="drop-actions">
      <button id="pick">选择文件</button>
      <button class="ghost" id="pick-eval">导入并评测</button>
      <label class="inline-check"><input type="checkbox" id="static-only"> 静态体检</label>
    </div>
    <div class="status" id="status"></div>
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
  document.querySelectorAll('#result iframe').forEach(f => {
    const base = f.getAttribute('src').split('?')[0];
    f.src = base + '?theme=' + next + '&v=' + Date.now();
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
  document.getElementById('view-eval').classList.toggle('active', name === 'eval');
  document.getElementById('view-practice').classList.toggle('active', name === 'practice');
  document.getElementById('tab-eval').classList.toggle('active', name === 'eval');
  document.getElementById('tab-practice').classList.toggle('active', name === 'practice');
  moveTabIndicator();
  if (name === 'practice') { loadProgress(); loadChallenges(''); }
}

// ---------- works ----------
async function loadWorks() {
  const d = await (await fetch('/api/works')).json();
  const el = document.getElementById('cards');
  if (!d.works || !d.works.length) {
    el.innerHTML = '<div class="hint">没有发现作品。把作品目录放到 ' +
      '<code>data/works/</code> 或 <code>works/</code> 下（需含 work.json）。</div>';
    return;
  }
  el.innerHTML = '';
  let i = 0;
  for (const w of d.works) {
    const c = document.createElement('div');
    c.className = 'card enter';
    c.style.setProperty('--d', (i * 26) + 'ms');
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
      tag.textContent = '无运行证据 · 按静态体检评分';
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
  res.innerHTML = '<div class="hint">正在评测 ' + w.title + ' …</div>';
  try {
    const r = await (await fetch('/api/evaluate', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({dir: w.dir,
        static_only: document.getElementById('static-only').checked})
    })).json();
    if (r.error) { res.innerHTML = '<div class="err">出错：' + r.error + '</div>'; return; }
    showResult(r);
  } catch (e) {
    res.innerHTML = '<div class="err">请求失败：' + e + '</div>';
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
    (r.status === 'gated' ? '被硬门槛拦截' : r.status);
  let gates = r.gates.map(g =>
    '<span class="gate ' + (g.passed ? 'pass' : 'fail') + '">' +
    g.name + (g.passed ? ' 通过' : ' 拦截') + '</span>').join('');
  let dims = Object.entries(r.dimension_scores).map(([k, v]) =>
    '<span class="dim">' + k + ' <b>' + v + '</b></span>').join('');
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
      '</div><button class="dispute-btn" onclick="toggleDispute(' + i + ')">' +
      (d ? '补充' : '质疑') + '</button></li>';
  }).join('');
  let notes = [];
  if (r.note) {
    notes.push('<div class="hint">' + r.note + '</div>');
  } else if (r.mode === 'static' || r.mode === 'static-auto') {
    notes.push('<div class="hint">静态体检：仅分析代码，'
      + '没有验证启动与运行行为，此分数仅供参考，不作为正式评测结论。</div>');
  }
  res.innerHTML = notes.join('') +
    '<div class="scorebox"><div class="big ' + status + '">' +
    r.weighted_score + '</div><span class="badge ' + status + '">' + label +
    '</span><span class="hint">缺陷 ' + r.findings.length + ' 条' +
    (contested ? ' · 已质疑 ' + contested + ' 条' : '') +
    ' · 点击报告可展开完整证据链</span></div>' +
    '<div class="gates">' + gates + '</div>' +
    '<div class="dims">' + dims + '</div>' +
    (finds ? '<ul class="findings">' + finds + '</ul>' : '') +
    '<iframe src="' + r.html_url + '?theme=' + currentTheme() + '"></iframe>';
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
    const frame = document.querySelector('#result iframe');
    if (frame) frame.src = r.html_url + '?theme=' + currentTheme() +
      '&v=' + Date.now();
  } catch (e) {
    alert('提交失败：' + e);
  } finally {
    btn.disabled = false; btn.textContent = '提交质疑';
  }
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
drop.addEventListener('dragenter', e => { e.preventDefault(); dragDepth++; setDragState(true); });
drop.addEventListener('dragover', e => { e.preventDefault(); });
drop.addEventListener('dragleave', e => {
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
  statusEl.className = 'status';
  statusEl.textContent = '正在上传 ' + file.name + ' …';
  try {
    const res = await fetch('/api/import', {
      method: 'POST',
      headers: {'X-Filename': encodeURIComponent(file.name)},
      body: file,
    });
    const d = await res.json();
    if (d.error) { statusEl.className = 'status err'; statusEl.textContent = '导入失败：' + d.error; return; }
    statusEl.className = 'status ok';
    statusEl.textContent = '已导入「' + d.title + '」→ works/' + d.work_id +
      (d.created_manifest ? '（已自动生成 work.json，建议先补充需求描述）' : '');
    if (!document.getElementById('static-only').checked) {
      const probe = await (await fetch('/api/probe?dir=' +
        encodeURIComponent(d.dir))).json();
      if (probe.static_recommended) {
        document.getElementById('static-only').checked = true;
        statusEl.textContent += ' · 未检测到运行时证据，已自动切换为静态体检';
      }
    }
    fileInput.value = '';
    await loadWorks();
    if (pendingEval) {
      runEval({id: d.work_id, title: d.title, dir: d.dir}, document.createElement('button'));
    }
  } catch (e) {
    statusEl.className = 'status err';
    statusEl.textContent = '上传出错：' + e;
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
bindEditor();
loadWorks();
bindHumanPR();
loadHumanPR();
moveTabIndicator();
window.addEventListener('resize', () => { moveTabIndicator(); moveFilterIndicator(); });
window.addEventListener('load', () => { moveTabIndicator(); moveFilterIndicator(); });

const initialParams = new URLSearchParams(location.search);
if (initialParams.get('tab') === 'practice') switchTab('practice');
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
          open_browser: bool = True) -> None:
    base_dir = base or os.getcwd()
    if not os.path.isdir(os.path.join(base_dir, "data", "works")):
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if os.path.isdir(os.path.join(repo, "data", "works")):
            base_dir = repo
    _setup(base_dir, out_dir, tasks)
    url = f"http://127.0.0.1:{port}"
    httpd = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    print(f"EviVibe 评测台已启动: {url}")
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
    a = ap.parse_args()
    serve(a.base, a.port, a.out, open_browser=not a.no_browser)
