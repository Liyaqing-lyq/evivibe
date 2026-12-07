"""GitHub git-history defect dataset harvester.

Collects *human-written* open-source projects (no vibe-coding artifacts) and
uses their bug-fix commits as ground truth:

    parent commit code  -> defective artifact (what EviVibe sees)
    fix commit diff     -> which lines were actually wrong (ground truth)

Everything is cached locally so the dataset works offline once harvested.
Only the Python standard library is used.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Iterable, List, Optional, Tuple

API_ROOT = "https://api.github.com"
RAW_ROOT = "https://raw.githubusercontent.com"

# Classic, long-lived human-maintained projects. Deliberately NOT AI-generated
# demo apps: these have decades of real bug-fix history.
SEED_REPOS = [
    "psf/requests",
    "pallets/flask",
    "aio-libs/aiohttp",
    "sqlalchemy/sqlalchemy",
    "pydantic/pydantic",
    "django/django",
]

_FIX_RE = re.compile(
    r"\b(fix|fixed|fixes|fixing|bug|bugfix|hotfix|patch|repair|resolve[sd]?|"
    r"security|vulnerab\w*|cve[- ]?\d+|crash|leak|overflow|saniti\w*|escape|"
    r"injection|race condition|deadlock|regression)\b", re.I)
_EXCLUDE_RE = re.compile(
    r"\b(merge|bump|release|version|docs?|typo|readme|changelog|formatting|"
    r"style|lint|wip|revert)\b|^fix (typing|dev|test|ci|build|deps)\b", re.I)

# A fix commit must actually change executable statements, not just
# annotations/imports/type hints -- otherwise it is not a behavioral defect.
_NOISE_LINE_RE = re.compile(
    r"^\s*(#|from\s+\S+\s+import|import\s+\S|:param|:return|:type:|"
    r"\"\"\"|'''|$)")
_TYPE_ONLY_RE = re.compile(
    r"TypeAlias|TypeVar|Annotated|->|\bOptional\[|\bUnion\[|"
    r"^\s*\w+\s*:\s*[\w\[\]|]+(\s*=|$)")

# Patterns that indicate a defect our static analyzers should be able to see.
# Used only to *rank* candidate commits, never to alter ground truth.
_RISK_RE = re.compile(
    r"eval\(|exec\(|os\.system|shell\s*=\s*True|pickle\.loads?|"
    r"hardcoded|secret|token|password|api[_-]?key|"
    r"SELECT .*%|SELECT .*format|f[\"'].*SELECT|"
    r"verify\s*=\s*False|assert |subprocess|yaml\.load|"
    r"md5|sha1|random\.random|tempfile\.mktemp|chmod", re.I)


class HarvestError(RuntimeError):
    pass


def _headers(token: Optional[str] = None) -> Dict[str, str]:
    h = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "EviVibe-dataset-harvester/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _get(url: str, token: Optional[str] = None,
         accept: Optional[str] = None, timeout: int = 25,
         retries: int = 3) -> str:
    h = _headers(token)
    if accept:
        h["Accept"] = accept
    req = urllib.request.Request(url, headers=h)
    last = None
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 429):
                raise HarvestError(
                    "GitHub API rate limit reached. Set GITHUB_TOKEN or retry "
                    "after the reset window.")
            raise HarvestError(f"HTTP {exc.code} for {url}")
        except (urllib.error.URLError, OSError) as exc:
            last = exc
            if attempt < retries - 1:
                time.sleep(1.2 * (attempt + 1))
    raise HarvestError(f"network error for {url}: {last}")


def api_json(path: str, token: Optional[str] = None) -> object:
    return json.loads(_get(API_ROOT + path, token))


def api_patch(path: str, token: Optional[str] = None) -> str:
    return _get(API_ROOT + path, token,
                accept="application/vnd.github.v3.patch")


def raw_file(owner: str, repo: str, sha: str, path: str,
             token: Optional[str] = None) -> str:
    quoted = urllib.parse.quote(path, safe="/")
    return _get(f"{RAW_ROOT}/{owner}/{repo}/{sha}/{quoted}", token,
                timeout=30)


# ---------------------------------------------------------------------------
# Unified-diff parsing
# ---------------------------------------------------------------------------
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_FILE_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")


def parse_patch(text: str) -> List[dict]:
    """Return per-file diff info with *old-side* (pre-fix) line numbers."""
    files: List[dict] = []
    current: Optional[dict] = None
    hunk: Optional[dict] = None
    old_no = new_no = 0

    for line in text.splitlines():
        m = _FILE_RE.match(line)
        if m:
            current = {
                "path": m.group(2).strip(),
                "hunks": [],
                "removed_lines": [],
                "added_lines": [],
            }
            files.append(current)
            hunk = None
            continue
        if current is None or line.startswith(("index ", "new file", "deleted file",
                                               "similarity", "rename ")):
            continue
        m = _HUNK_RE.match(line)
        if m:
            old_no = int(m.group(1))
            new_no = int(m.group(3))
            hunk = {"old_start": old_no, "new_start": new_no,
                    "removed": [], "added": [], "context": 0}
            current["hunks"].append(hunk)
            continue
        if hunk is None:
            continue
        if line.startswith("-") and not line.startswith("---"):
            hunk["removed"].append({"line": old_no, "text": line[1:]})
            current["removed_lines"].append({"line": old_no, "text": line[1:]})
            old_no += 1
        elif line.startswith("+") and not line.startswith("+++"):
            hunk["added"].append({"line": new_no, "text": line[1:]})
            current["added_lines"].append({"line": new_no, "text": line[1:]})
            new_no += 1
        else:
            hunk["context"] += 1
            old_no += 1
            new_no += 1

    # Only files with real pre-fix defects (something removed/changed)
    return [f for f in files
            if f["removed_lines"] and f["path"].endswith(".py")]


def _risk_score(files: List[dict]) -> int:
    blob = "\n".join(x["text"] for f in files for x in f["removed_lines"])
    return len(_RISK_RE.findall(blob))


def _is_source_change(files: List[dict]) -> bool:
    total = sum(len(f["removed_lines"]) + len(f["added_lines"]) for f in files)
    if not (1 <= total <= 500 and len(files) <= 6):
        return False
    # Reject commits whose removed lines are all imports/annotations/types.
    real = []
    for f in files:
        for x in f["removed_lines"]:
            t = x["text"]
            if _NOISE_LINE_RE.match(t) or _TYPE_ONLY_RE.search(t):
                continue
            real.append(t)
    return len(real) >= 1


# ---------------------------------------------------------------------------
# Harvest
# ---------------------------------------------------------------------------
def harvest_dataset(out_dir: str,
                    repos: Iterable[str] = SEED_REPOS,
                    max_per_repo: int = 3,
                    token: Optional[str] = None,
                    sleep: float = 0.4) -> dict:
    """Harvest bug-fix commits into ``out_dir/items/<id>/``.

    Returns an index dict; also writes ``out_dir/index.json``.
    """
    os.makedirs(out_dir, exist_ok=True)
    index_path = os.path.join(out_dir, "index.json")
    index = {"source": "github-git-history", "repos": list(repos),
             "harvested_at": time.strftime("%Y-%m-%d %H:%M:%S"),
             "items": []}

    for repo in repos:
        owner, rname = repo.split("/", 1)
        try:
            commits = api_json(f"/repos/{repo}/commits?per_page=100", token)
        except HarvestError as exc:
            print(f"  ! {repo}: {exc}")
            continue
        if not isinstance(commits, list):
            print(f"  ! {repo}: unexpected API response")
            continue

        candidates = []
        for c in commits:
            msg = (c.get("commit", {}).get("message") or "").split("\n")[0]
            if not _FIX_RE.search(msg) or _EXCLUDE_RE.search(msg):
                continue
            candidates.append(c)
            if len(candidates) >= max_per_repo * 2:
                break

        print(f"  {repo}: {len(commits)} commits scanned, "
              f"{len(candidates)} fix candidates")
        picked = 0
        for c in candidates:
            if picked >= max_per_repo:
                break
            sha = c["sha"]
            parents = c.get("parents") or []
            if not parents:
                continue  # initial commit cannot have a "before" state
            parent = parents[0]["sha"]
            try:
                patch = api_patch(f"/repos/{repo}/commits/{sha}", token)
                files = parse_patch(patch)
            except HarvestError as exc:
                print(f"    ! {sha[:8]}: {exc}")
                continue
            if not files or not _is_source_change(files):
                continue

            msg = (c.get("commit", {}).get("message") or "").split("\n")[0]
            item_id = f"{owner}-{rname}-{sha[:8]}"
            item_dir = os.path.join(out_dir, "items", item_id)
            if os.path.isdir(item_dir):
                picked += 1
                continue

            saved: List[str] = []
            ok = True
            for f in files:
                rel = f["path"]
                if rel.startswith("../") or rel.startswith("/"):
                    ok = False
                    break
                try:
                    src = raw_file(owner, rname, parent, rel, token)
                except HarvestError:
                    continue  # file may have been added in this commit
                dest = os.path.join(item_dir, *rel.split("/"))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "w", encoding="utf-8", newline="") as fh:
                    fh.write(src)
                saved.append(rel)
            if not saved:
                ok = False
            if not ok:
                continue

            manifest = {
                "work_id": item_id,
                "title": f"{repo} @ {sha[:8]} — {msg[:90]}",
                "author": "human-open-source",
                "ai_tools": [],
                "requirement": (
                    "This is the pre-fix version of a real human-written "
                    "open-source project. A later commit fixed defects in it. "
                    f"Original fix commit message: {msg[:220]}"),
                "expert_labels": {
                    "overall": 0, "dimensions": {}, "severe_defects": []},
            }
            with open(os.path.join(item_dir, "work.json"), "w",
                      encoding="utf-8") as fh:
                json.dump(manifest, fh, ensure_ascii=False, indent=2)

            truth = {
                "repo": repo, "commit": sha, "parent": parent,
                "message": msg,
                "date": c.get("commit", {}).get("committer", {}).get("date"),
                "html_url": c.get("html_url"),
                "risk_score": _risk_score(files),
                "files": [f for f in files if f["path"] in saved],
            }
            with open(os.path.join(item_dir, "ground_truth.json"), "w",
                      encoding="utf-8") as fh:
                json.dump(truth, fh, ensure_ascii=False, indent=2)

            index["items"].append({
                "id": item_id, "repo": repo, "commit": sha[:8],
                "message": msg[:110], "dir": item_dir.replace("\\", "/"),
                "files": saved, "risk_score": truth["risk_score"],
            })
            print(f"    + {item_id} ({len(saved)} files)")
            picked += 1
            time.sleep(sleep)

    index["count"] = len(index["items"])
    with open(index_path, "w", encoding="utf-8") as fh:
        json.dump(index, fh, ensure_ascii=False, indent=2)
    print(f"\nHarvested {index['count']} defect samples -> {out_dir}")
    return index


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(prog="evivibe-dataset")
    ap.add_argument("--out", default="data/gitbench")
    ap.add_argument("--repos", nargs="*", default=SEED_REPOS)
    ap.add_argument("--max-per-repo", type=int, default=3)
    ap.add_argument("--token", default=os.environ.get("GITHUB_TOKEN"))
    a = ap.parse_args()
    harvest_dataset(a.out, a.repos, a.max_per_repo, a.token)
