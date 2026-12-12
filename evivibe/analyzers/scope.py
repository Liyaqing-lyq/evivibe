"""Shared definition of what belongs to the work under review.

A redistributable archive (the Windows trial build, a server deployment
package, a vendored dependency tree) contains *other* programs: example
works, seeded PR records, PyInstaller's runtime DLLs.  Scanning those as if
they were the submitted program produces borrowed findings -- e.g. a demo
app's ``eval()`` zeroing the trial build, or another work's Chinese-paper
mojibake appearing in its conclusion.  All analyzers therefore share one
skip list, and the scope is expressed in relative path components so it
works on both Windows and Linux.
"""
from __future__ import annotations

import os
from typing import Iterable

# Ordinary dependency / tooling directories.
COMMON_SKIP = frozenset({
    ".git", "node_modules", "venv", ".venv", "__pycache__",
    "build", "dist", "coverage", ".next", ".cache", "migrations",
})

# Resources shipped *with a build*, not written by the work's author.
BUNDLED_DIRS = frozenset({
    "bundle", "seed", "_internal", "EviVibe-Data",
    "evivibe-gui-output", ".trash", "site-packages", "__pypackages__",
    "vendor", "third_party", ".pytest_tmp", "packaging",
    "ocr-assets", "pdf-assets",
})

SKIP_DIRS: frozenset = COMMON_SKIP | BUNDLED_DIRS


def prune(dirs: Iterable[str]) -> list:
    """Use as ``dirs[:] = prune(dirs)`` inside ``os.walk``."""
    return [d for d in dirs if d not in SKIP_DIRS]


def in_scope(root: str, path: str) -> bool:
    rel = os.path.relpath(path, root).replace("\\", "/")
    return not any(part in SKIP_DIRS for part in rel.split("/")[:-1])


def is_bundled(path: str) -> bool:
    """True when a file lives under a redistributable resource directory."""
    parts = path.replace("\\", "/").split("/")[:-1]
    return any(p in BUNDLED_DIRS for p in parts)
