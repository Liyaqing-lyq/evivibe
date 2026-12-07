"""Persistent attempt archive (LeetCode-style progress)."""

from __future__ import annotations

import json
import os
import threading
from typing import Dict, List

from .models import Attempt, Progress

_LOCK = threading.Lock()
_DEFAULT_PATH = os.path.join("data", "practice", "progress.json")


def default_path(base: str | None = None) -> str:
    return os.path.join(base, _DEFAULT_PATH) if base else _DEFAULT_PATH


def load(path: str) -> Progress:
    if not os.path.isfile(path):
        return Progress()
    try:
        with open(path, encoding="utf-8") as fh:
            return Progress.from_dict(json.load(fh))
    except (OSError, ValueError, TypeError):
        return Progress()


def save(progress: Progress, path: str) -> None:
    with _LOCK:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(progress.to_dict(), fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def record(attempt: Attempt, path: str) -> Progress:
    progress = load(path)
    progress.record(attempt)
    save(progress, path)
    return progress


def get_best(progress: Progress, challenge_id: str) -> Dict:
    return progress.best.get(challenge_id, {})
