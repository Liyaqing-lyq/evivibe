"""Standalone entry point for the packaged EviVibe trial build.

The GUI writes works, reports, disputes and feedback to disk.  A frozen
one-file/one-dir executable therefore must NOT use its own (possibly
read-only or temporary) directory as the data root.  This launcher:

1. picks a writable data folder next to the exe (falling back to %APPDATA%),
2. seeds it once from the bundled read-only ``bundle/`` resources,
3. chooses a free local port and starts the existing local web GUI.

Nothing here changes evaluation behaviour; it only supplies paths.
"""
from __future__ import annotations

import os
import shutil
import socket
import sys


def _exe_dir() -> str:
    return os.path.dirname(os.path.abspath(sys.executable))


def _seed_dir() -> str:
    near = os.path.join(_exe_dir(), "bundle")
    if os.path.isdir(near):
        return near
    # Running from source (not frozen): the repo root itself is the seed.
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _data_dir() -> str:
    near = os.path.join(_exe_dir(), "EviVibe-Data")
    try:
        os.makedirs(near, exist_ok=True)
        probe = os.path.join(near, ".writable")
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ok")
        os.remove(probe)
        return near
    except OSError:
        fallback = os.path.join(
            os.environ.get("APPDATA") or os.path.expanduser("~"), "EviVibe")
        os.makedirs(fallback, exist_ok=True)
        return fallback


def _seed(data: str, seed: str) -> None:
    """Copy the initial resources once; never overwrite a user's own data."""
    pairs = [("data", "data"), ("works", "works")]
    for src_name, dst_name in pairs:
        src, dst = os.path.join(seed, src_name), os.path.join(data, dst_name)
        if os.path.isdir(src) and not os.path.isdir(dst):
            shutil.copytree(src, dst, ignore=shutil.ignore_patterns(
                ".trash", "__pycache__", "node_modules", ".git"))
    os.makedirs(os.path.join(data, "evivibe-gui-output"), exist_ok=True)


def _free_port(start: int = 8400) -> int:
    for port in range(start, start + 20):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return start


def main() -> None:
    data = _data_dir()
    _seed(data, _seed_dir())
    os.chdir(data)
    from evivibe import gui
    port = int(os.environ.get("EVIVIBE_PORT") or _free_port())
    quiet = os.environ.get("EVIVIBE_NO_BROWSER") == "1"
    gui.serve(base=data, port=port, open_browser=not quiet)


if __name__ == "__main__":
    main()
