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
        write_html(report, os.path.join(_STATE["out_dir"], f"{work_id}.html"),
                   store.by_work(work_id))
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
_PAGE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<title>EviVibe 评测台</title>
<style>
  :root {
    color-scheme: light;
    --bg: #f6f8fa; --ink: #17212b; --muted: #718094; --line: #e3e9ef;
    --brand: #1b5e8f; --ok: #0e7a52; --bad: #b3372f; --warn: #9a6b12;
  }
  * { box-sizing: border-box; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif;
         margin: 0; background: var(--bg); color: var(--ink); font-size: 14px; line-height: 1.5; }
  header { background: #123f66; color: #fff; padding: 14px 0; }
  header .bar { max-width: 1120px; margin: 0 auto; padding: 0 24px; display: flex; align-items: center; }
  header h1 { margin: 0; font-size: 16px; font-weight: 650; letter-spacing: .01em; }
  header h1 span { opacity: .55; font-size: 11px; font-weight: 400; margin-left: 8px; }
  .tabs { display: flex; gap: 2px; margin-left: auto; background: rgba(255,255,255,.12);
          padding: 3px; border-radius: 8px; }
  .tabs button { border: 0; background: transparent; color: #d6e4f0;
                 padding: 6px 15px; border-radius: 6px; font-size: 12px; cursor: pointer; }
  .tabs button.active { background: #fff; color: #123f66; font-weight: 600; }
  main { max-width: 1120px; margin: 32px auto 72px; padding: 0 24px; }
  .view { display: none; } .view.active { display: block; }
  button { font-family: inherit; }
  .hint { color: var(--muted); font-size: 12px; }
  .err { color: var(--bad); }
  .ok { color: var(--ok); }

  /* import */
  .drop { display: flex; align-items: center; gap: 18px; background: #fff;
          border: 2px dashed #b9c9da; border-radius: 12px; padding: 20px 22px;
          transition: border-color .15s, box-shadow .15s; }
  .drop.over { border-color: var(--brand); box-shadow: 0 0 0 3px rgba(27,94,143,.1); }
  .drop-mark { width: 34px; height: 34px; flex: 0 0 auto; border-radius: 9px;
               background: #eaf2f9; color: var(--brand); display: grid; place-items: center;
               font-size: 20px; font-weight: 300; }
  .drop-copy { min-width: 0; }
  .drop-title { font-size: 14px; font-weight: 600; }
  .drop-sub { color: var(--muted); font-size: 12px; margin-top: 2px; }
  .drop-actions { margin-left: auto; display: flex; align-items: center; gap: 8px; }
  .drop button, .btn-main, .btn-ghost { padding: 8px 16px; border-radius: 7px;
      font-size: 12.5px; cursor: pointer; border: 1px solid transparent; }
  .drop button, .btn-main { background: var(--brand); color: #fff; }
  .drop button:hover, .btn-main:hover { background: #164f79; }
  .drop button:disabled, .btn-main:disabled { background: #a9b8c6; cursor: wait; }
  .drop button.ghost, .btn-ghost { background: #fff; color: #40566b; border-color: var(--line); }
  .drop button.ghost:hover, .btn-ghost:hover { border-color: var(--brand); color: var(--brand); }
  .inline-check { display: inline-flex; align-items: center; gap: 5px; color: var(--muted);
                  font-size: 12px; margin-left: 4px; white-space: nowrap; }
  .status { font-size: 12px; margin-top: 10px; min-height: 16px; }

  /* works */
  .cards { display: grid; grid-template-columns: repeat(auto-fill, minmax(330px, 1fr));
           gap: 12px; margin-top: 22px; }
  .card { position: relative; background: #fff; border: 1px solid var(--line);
          border-radius: 10px; padding: 16px 18px 18px; }
  .card h3 { margin: 0; padding-right: 78px; font-size: 15px; font-weight: 600; }
  .card .meta { color: var(--muted); font-size: 11.5px; margin-top: 4px; }
  .card .req { color: #4a5d70; font-size: 12px; line-height: 1.5; margin-top: 10px;
               display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .card button { position: absolute; top: 16px; right: 18px; padding: 6px 13px;
                 background: var(--brand); color: #fff; border: 0; border-radius: 6px;
                 font-size: 12px; cursor: pointer; }
  .card button:hover { background: #164f79; }
  .card button:disabled { background: #a9b8c6; cursor: wait; }

  /* result */
  .result { margin-top: 38px; padding-top: 24px; border-top: 1px solid var(--line); min-height: 160px; }
  .scorebox { display: flex; align-items: center; gap: 18px; flex-wrap: wrap; }
  .big { font-size: 52px; font-weight: 700; line-height: 1; letter-spacing: -.03em; }
  .big.ok { color: var(--ok); } .big.gated { color: var(--bad); }
  .badge { padding: 4px 11px; border-radius: 999px; font-size: 11.5px; color: #fff; align-self: center; }
  .badge.ok { background: var(--ok); } .badge.gated { background: var(--bad); }
  .badge.err { background: var(--warn); }
  .gates, .dims { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 16px; }
  .gate, .dim { font-size: 11.5px; padding: 4px 10px; border-radius: 5px; border: 1px solid var(--line); }
  .gate.pass { background: #eaf6f0; border-color: #b7dcc7; color: var(--ok); }
  .gate.fail { background: #fbeceb; border-color: #eeb6b1; color: var(--bad); }
  .dim { background: #f1f5f9; border-color: transparent; }
  .dim b { color: var(--brand); margin-left: 4px; }
  .findings { list-style: none; margin: 20px 0 0; padding: 0; }
  .findings li { display: flex; align-items: flex-start; gap: 14px;
                 padding: 10px 0; border-bottom: 1px solid var(--line); }
  .finding-main { flex: 1; min-width: 0; }
  .finding-title { font-size: 12.5px; }
  .sev { display: inline-block; width: 8px; height: 8px; border-radius: 2px; margin-right: 7px; }
  .sev.blocker { background: #b3372f; } .sev.critical { background: #c96a1e; }
  .sev.major { background: #a3a12c; } .sev.minor { background: #4a7fb5; }
  .dispute-btn { border: 0; background: transparent; color: var(--brand);
                 font-size: 11.5px; cursor: pointer; padding: 1px 0;
                 white-space: nowrap; }
  .dispute-btn:hover { text-decoration: underline; }
  .dispute-badge { display: inline-block; margin-top: 6px; padding: 3px 9px;
                   border-radius: 5px; background: #fff8e8; color: #8a620f;
                   border: 1px solid #f0dfb8; font-size: 11.5px; }
  .dispute-badge.accepted { background: #fbeceb; border-color: #eeb6b1; color: var(--bad); }
  .dispute-badge.rejected { background: #eef3f8; border-color: var(--line); color: var(--muted); }
  .dispute-form { margin-top: 10px; display: flex; flex-direction: column; gap: 7px;
                  max-width: 620px; }
  .dispute-form textarea, .dispute-form input { width: 100%; padding: 8px 10px;
      border: 1px solid var(--line); border-radius: 6px; font: inherit; font-size: 12px; }
  .dispute-form textarea { min-height: 64px; resize: vertical; }
  .dispute-form .row { display: flex; gap: 8px; }
  .dispute-form .row button { padding: 6px 13px; font-size: 11.5px; }
  iframe { width: 100%; height: 620px; border: 1px solid var(--line);
           border-radius: 10px; margin-top: 24px; background: #fff; }

  /* practice */
  .practice-top { display: flex; align-items: center; justify-content: space-between;
                  gap: 18px; margin-bottom: 20px; }
  .stat-row { display: flex; gap: 22px; flex-wrap: wrap; }
  .stat { padding: 0; background: none; border: 0; min-width: 0; }
  .stat b { display: inline; font-size: 17px; color: var(--brand); margin-right: 5px; }
  .stat span { font-size: 11.5px; color: var(--muted); }
  .pl-filter { display: flex; gap: 6px; }
  .pl-filter button { padding: 5px 13px; border: 1px solid var(--line); background: #fff;
                      border-radius: 999px; cursor: pointer; font-size: 11.5px; color: #40566b; }
  .pl-filter button.active { background: var(--brand); color: #fff; border-color: var(--brand); }
  .pl-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 12px; }
  .pl-card { background: #fff; border: 1px solid var(--line); border-radius: 10px;
             padding: 18px; cursor: pointer; transition: .12s; }
  .pl-card:hover { border-color: var(--brand); box-shadow: 0 3px 12px rgba(27,94,143,.09); }
  .pl-card h4 { margin: 0; font-size: 14.5px; font-weight: 600; }
  .pl-card .tags { display: flex; gap: 5px; flex-wrap: wrap; margin-top: 8px; }
  .pl-card .hint { margin-top: 10px; }
  .tag { font-size: 10.5px; padding: 2px 7px; border-radius: 4px; background: #f1f5f9; color: #53697e; }
  .tag.easy { background: #e9f6ee; color: #17824f; }
  .tag.medium { background: #fdf3e2; color: #976a12; }
  .tag.hard { background: #fbeceb; color: var(--bad); }
  .tag.solved { background: var(--ok); color: #fff; }

  .detail-head { display: flex; align-items: flex-start; gap: 16px; margin-bottom: 22px; }
  .back { border: 0; background: transparent; color: var(--muted);
          font-size: 20px; padding: 0 4px; cursor: pointer; line-height: 1.2; }
  .detail-head h1 { margin: 0; font-size: 22px; font-weight: 650; letter-spacing: -.01em; }
  .detail-head .hint { margin-top: 4px; }
  .detail-actions { margin-left: auto; display: flex; gap: 8px; align-items: center; }
  .detail-actions .btn-ghost { margin-left: 0; }
  .detail-desc { color: #3c4b5b; font-size: 13.5px; line-height: 1.75;
                 max-width: 780px; margin: 26px 0 16px; }
  .detail-desc code { background: #eef3f8; padding: 1px 5px; border-radius: 3px; }
  .editor { width: 100%; min-height: 390px; font-family: Consolas, "Courier New", monospace;
            font-size: 13px; line-height: 1.55; padding: 16px; border: 1px solid var(--line);
            border-radius: 10px; background: #fbfcfe; resize: vertical; tab-size: 4; }
  .score-bars { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin: 18px 0; }
  .sbar { background: #f4f7fa; border-radius: 7px; padding: 11px 12px; }
  .sbar span { font-size: 10.5px; color: var(--muted); }
  .sbar b { display: block; font-size: 20px; margin-top: 2px; }
  .sbar .track { height: 4px; background: #dde6ef; border-radius: 3px;
                 margin-top: 7px; overflow: hidden; }
  .sbar .fill { height: 100%; background: var(--brand); }
  .test-row { font-size: 12px; padding: 5px 9px; border-radius: 5px; margin: 3px 0;
              background: #eaf6f0; color: #12603f; }
  .test-row.fail { background: #fbeceb; color: #a3312a; }
  pre.hintbox { background: #fff8e8; border: 1px solid #f0dfb8; border-radius: 7px;
                padding: 12px; font-size: 12px; white-space: pre-wrap; }
</style>
</head>
<body>
<header>
  <div class="bar">
    <h1>EviVibe <span>evidence-bound evaluation · v__VERSION__</span></h1>
    <div class="tabs">
      <button id="tab-eval" class="active" onclick="switchTab('eval')">作品评测</button>
      <button id="tab-practice" onclick="switchTab('practice')">安全练习场</button>
    </div>
  </div>
</header>
<main>
<div id="view-eval" class="view active">
  <div class="drop" id="drop">
    <input type="file" id="file" accept=".zip" hidden>
    <div class="drop-mark">+</div>
    <div class="drop-copy">
      <div class="drop-title">拖入源码 .zip</div>
      <div class="drop-sub">或选择文件 · 自动解压到 works/</div>
    </div>
    <div class="drop-actions">
      <button id="pick">选择文件</button>
      <button class="ghost" id="pick-eval">导入并评测</button>
      <label class="inline-check"><input type="checkbox" id="static-only"> 静态体检</label>
    </div>
    <div class="status" id="status"></div>
  </div>

  <div class="cards" id="cards"><div class="hint">正在扫描作品目录…</div></div>

  <div class="result" id="result">
    <div class="hint">选择作品后显示评测结果。</div>
  </div>
</div>

<div id="view-practice" class="view">
  <div id="pl-list">
    <div class="practice-top">
      <div class="stat-row" id="pl-stats"></div>
      <div class="pl-filter" id="pl-filter">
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
    <div class="hint" style="margin:-8px 0 10px">在下面的原始代码上直接改写，函数名与参数保持不变。</div>
    <textarea class="editor" id="pl-code" spellcheck="false"></textarea>
    <div id="pl-result"></div>
  </div>
</div>
</main>
<script>
// ---- tab switching ----
function switchTab(name) {
  document.getElementById('view-eval').classList.toggle('active', name === 'eval');
  document.getElementById('view-practice').classList.toggle('active', name === 'practice');
  document.getElementById('tab-eval').classList.toggle('active', name === 'eval');
  document.getElementById('tab-practice').classList.toggle('active', name === 'practice');
  if (name === 'practice') { loadProgress(); loadChallenges(''); }
}

async function loadWorks() {
  const d = await (await fetch('/api/works')).json();
  const el = document.getElementById('cards');
  if (!d.works || !d.works.length) {
    el.innerHTML = '<div class="hint">没有发现作品。把作品目录放到 ' +
      '<code>data/works/</code> 或 <code>works/</code> 下（需含 work.json）。</div>';
    return;
  }
  el.innerHTML = '';
  for (const w of d.works) {
    const c = document.createElement('div');
    c.className = 'card';
    c.innerHTML = '<h3></h3><div class="meta"></div>' +
      '<div class="req"></div><button>评测</button>';
    c.querySelector('h3').textContent = w.title;
    c.querySelector('.meta').textContent =
      w.id + ' · ' + w.root + '/' + w.id;
    const req = c.querySelector('.req');
    req.textContent = w.requirement || '';
    if (!w.has_trace) {
      const tag = document.createElement('span');
      tag.className = 'hint';
      tag.style.marginLeft = '8px';
      tag.style.color = '#a06a08';
      tag.textContent = '· 无运行证据，按静态体检评分';
      req.appendChild(tag);
    }
    const btn = c.querySelector('button');
    btn.onclick = () => runEval(w, btn);
    el.appendChild(c);
  }
}

async function runEval(w, btn) {
  const res = document.getElementById('result');
  btn.disabled = true; btn.textContent = '评测中…';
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
      const label = d.status === 'accepted' ? '质疑成立 · 已复核' :
        d.status === 'rejected' ? '质疑未采纳 · 已复核' : '已质疑 · 待复核';
      const extra = d.resolution ? ' · ' + esc(d.resolution) : '';
      badge = '<span class="dispute-badge' + cls + '">' + label + extra + '</span>' +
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
    notes.push('<div class="hint" style="color:#a06a08">' + r.note + '</div>');
  } else if (r.mode === 'static' || r.mode === 'static-auto') {
    notes.push('<div class="hint" style="color:#a06a08">静态体检：仅分析代码，'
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
    '<iframe src="' + r.html_url + '"></iframe>';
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
    if (frame) frame.src = r.html_url + '?v=' + Date.now();
  } catch (e) {
    alert('提交失败：' + e);
  } finally {
    btn.disabled = false; btn.textContent = '提交质疑';
  }
}

loadWorks();

// ---------- import ----------
const drop = document.getElementById('drop');
const fileInput = document.getElementById('file');
const statusEl = document.getElementById('status');
let pendingEval = false;

document.getElementById('pick').onclick = () => { pendingEval = false; fileInput.click(); };
document.getElementById('pick-eval').onclick = () => { pendingEval = true; fileInput.click(); };
fileInput.onchange = () => { if (fileInput.files[0]) upload(fileInput.files[0]); };

['dragenter', 'dragover'].forEach(ev => drop.addEventListener(ev, e => {
  e.preventDefault(); drop.classList.add('over');
}));
['dragleave', 'drop'].forEach(ev => drop.addEventListener(ev, e => {
  e.preventDefault(); drop.classList.remove('over');
}));
drop.addEventListener('drop', e => {
  const f = e.dataTransfer.files[0];
  if (f) { pendingEval = true; upload(f); }
});

async function upload(file) {
  if (!/\\.zip$/i.test(file.name)) {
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

// ---- practice ----
let plCurrent = null, plFilter = '';

function switchTab(name) {
  document.getElementById('view-eval').classList.toggle('active', name === 'eval');
  document.getElementById('view-practice').classList.toggle('active', name === 'practice');
  document.getElementById('tab-eval').classList.toggle('active', name === 'eval');
  document.getElementById('tab-practice').classList.toggle('active', name === 'practice');
  if (name === 'practice') { loadProgress(); loadChallenges(''); }
}

async function loadProgress() {
  try {
    const s = await (await fetch('/api/practice/progress')).json();
    const d = s.by_difficulty || {};
    document.getElementById('pl-stats').innerHTML =
      '<div class="stat"><b>' + s.solved + '/' + s.total_challenges +
      '</b><span>已通关</span></div>' +
      ['easy','medium','hard'].map(k =>
        '<div class="stat"><b>' + ((d[k]||{}).solved||0) + '/' +
        ((d[k]||{}).total||0) + '</b><span>' +
        ({easy:'简单',medium:'中等',hard:'困难'}[k]) + '</span></div>').join('') +
      '<div class="stat"><b>' + s.total_attempts +
      '</b><span>累计提交</span></div>';
  } catch (e) {}
}

async function loadChallenges(diff) {
  plFilter = diff;
  document.querySelectorAll('#pl-filter button').forEach(b =>
    b.classList.toggle('active', b.dataset.d === diff));
  const url = '/api/practice/challenges' + (diff ? '?difficulty=' + diff : '');
  const data = await (await fetch(url)).json();
  const grid = document.getElementById('pl-grid');
  grid.innerHTML = '';
  const prog = await (await fetch('/api/practice/progress')).json();
  for (const c of data.challenges) {
    const best = (prog.best || {})[c.id];
    const el = document.createElement('div');
    el.className = 'pl-card';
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
  document.getElementById('pl-code').value = c.vulnerable || c.starter;
  document.getElementById('pl-hints').textContent = (c.hints || []).map(
    (h, i) => (i + 1) + '. ' + h).join(String.fromCharCode(10));
  document.getElementById('pl-hints').style.display = 'none';
  document.getElementById('pl-result').innerHTML = '';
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
  if (plCurrent) document.getElementById('pl-code').value =
    plCurrent.vulnerable || plCurrent.starter;
}
async function plSubmit() {
  if (!plCurrent) return;
  const btn = document.querySelector('#pl-detail .btn-main');
  btn.disabled = true; btn.textContent = '评分中…';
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
      '<h3 style="font-size:13px">测试结果</h3>' + tests;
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

const initialParams = new URLSearchParams(location.search);
if (initialParams.get('tab') === 'practice') switchTab('practice');
const initialChallenge = initialParams.get('challenge');
if (initialChallenge) { switchTab('practice'); openChallenge(initialChallenge); }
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
