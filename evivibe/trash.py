"""Recoverable cleanup for imported works and the reports they produced.

Dragging a card onto the bin is deliberately *not* a delete: the work folder
and its generated report files move into ``data/.trash/<entry>/`` and are
listed in ``data/trash_index.json``.  Only an explicit "empty the bin" purges
files for good.  Every path that can be removed is derived from this index or
from the two conventional work roots, never from raw request values.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid

_LOCK = threading.Lock()
_WORK_ROOTS = ("works", os.path.join("data", "works"))
_REPORT_EXTS = (".html", ".json", ".md")


def _paths(base: str):
    return (os.path.join(base, "data", ".trash"),
            os.path.join(base, "data", "trash_index.json"))


def _load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {"items": []}
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return {"items": []}
    return data


def _save(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _work_root(base: str, work_dir: str) -> str | None:
    """Only direct children of works/ or data/works/ may be cleaned up."""
    real = os.path.realpath(work_dir)
    if not os.path.isdir(real):
        return None
    for root in _WORK_ROOTS:
        parent = os.path.realpath(os.path.join(base, root))
        if os.path.dirname(real) == parent and real != parent:
            return root
    return None


def _entry_dir(trash_root: str, entry_id: str) -> str | None:
    if not entry_id or os.path.basename(entry_id) != entry_id or ".." in entry_id:
        return None
    path = os.path.join(trash_root, entry_id)
    return path if os.path.realpath(os.path.dirname(path)) == os.path.realpath(
        trash_root) else None


def _tree_size(path: str) -> int:
    total = 0
    for cur, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(cur, f))
            except OSError:
                pass
    return total


def _unique_path(path: str) -> str:
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 2
    while os.path.exists(f"{stem}-{n}{ext}"):
        n += 1
    return f"{stem}-{n}{ext}"


def list_items(base: str) -> dict:
    """Return the bin contents plus a few counters for the UI."""
    _trash_root, index = _paths(base)
    with _LOCK:
        items = [dict(x) for x in _load(index)["items"]]
    items.sort(key=lambda x: x.get("removed_ts", 0), reverse=True)
    return {"items": items, "count": len(items),
            "size_bytes": sum(x.get("size_bytes", 0) for x in items)}


def trash_work(base: str, out_dir: str, work_id: str,
               work_dir: str, title: str = "") -> dict:
    """Move one work + its reports into the bin. Returns the new entry."""
    trash_root, index = _paths(base)
    with _LOCK:
        root = _work_root(base, work_dir)
        if not root:
            raise ValueError("只能清理 works/ 或 data/works/ 下的作品目录")
        real_dir = os.path.realpath(work_dir)
        entry_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        entry = os.path.join(trash_root, entry_id)
        os.makedirs(entry, exist_ok=True)
        shutil.move(real_dir, os.path.join(entry, "work"))

        # Reports are named after report.work_id, which normally equals the
        # folder name but can differ when an archive ships its own work.json.
        stems = {s for s in (work_id, os.path.basename(real_dir)) if s}
        reports = []
        if os.path.isdir(out_dir):
            for name in sorted(os.listdir(out_dir)):
                stem, ext = os.path.splitext(name)
                if ext.lower() not in _REPORT_EXTS or stem not in stems:
                    continue
                dest_dir = os.path.join(entry, "reports")
                os.makedirs(dest_dir, exist_ok=True)
                shutil.move(os.path.join(out_dir, name),
                            os.path.join(dest_dir, name))
                reports.append(name)

        item = {
            "id": entry_id,
            "work_id": work_id,
            "title": title or os.path.basename(real_dir),
            "root": root,
            "original_dir": real_dir,
            "original_name": os.path.basename(real_dir),
            "removed_ts": time.time(),
            "removed_at": time.strftime("%Y-%m-%d %H:%M"),
            "size_bytes": _tree_size(entry),
            "reports": reports,
        }
        data = _load(index)
        data["items"] = [x for x in data["items"] if x.get("id") != entry_id]
        data["items"].append(item)
        _save(index, data)
        return dict(item)


def restore(base: str, out_dir: str, entry_id: str) -> dict:
    """Put a binned work back; never overwrite a newer file."""
    trash_root, index = _paths(base)
    with _LOCK:
        data = _load(index)
        item = next((x for x in data["items"] if x.get("id") == entry_id), None)
        if not item:
            raise ValueError("回收站里找不到这条记录")
        entry = _entry_dir(trash_root, entry_id)
        if not entry or not os.path.isdir(entry):
            raise ValueError("回收站目录已不存在")
        src = os.path.join(entry, "work")
        if not os.path.isdir(src):
            raise ValueError("回收站里的作品目录已损坏")
        target = _unique_path(os.path.join(base, item["root"],
                                           item["original_name"]))
        shutil.move(src, target)

        conflicts = 0
        rep_dir = os.path.join(entry, "reports")
        if os.path.isdir(rep_dir):
            os.makedirs(out_dir, exist_ok=True)
            for name in sorted(os.listdir(rep_dir)):
                dest = os.path.join(out_dir, name)
                if os.path.exists(dest):
                    stem, ext = os.path.splitext(name)
                    dest = _unique_path(os.path.join(
                        out_dir, f"{stem}-restored{ext}"))
                    conflicts += 1
                shutil.move(os.path.join(rep_dir, name), dest)
        shutil.rmtree(entry, ignore_errors=True)
        data["items"] = [x for x in data["items"] if x.get("id") != entry_id]
        _save(index, data)
        return {"restored": item["title"], "dir": target.replace("\\", "/"),
                "report_conflicts": conflicts}


def purge(base: str, entry_id: str | None = None) -> dict:
    """Permanently remove one entry, or empty the whole bin."""
    trash_root, index = _paths(base)
    with _LOCK:
        data = _load(index)
        items = data["items"]
        targets = ([x for x in items if x.get("id") == entry_id]
                   if entry_id else list(items))
        if entry_id and not targets:
            raise ValueError("回收站里找不到这条记录")
        for item in targets:
            entry = _entry_dir(trash_root, str(item.get("id", "")))
            if entry and os.path.isdir(entry):
                shutil.rmtree(entry, ignore_errors=True)
        data["items"] = [x for x in items if x not in targets]
        _save(index, data)
        return {"purged": len(targets),
                "count": len(data["items"])}
