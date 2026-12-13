"""Build a redistributable Windows trial bundle for EviVibe.

Usage (from the repo root)::

    python packaging/build_trial.py

Produces ``../EviVibe-试用版.zip`` next to the repo.  The zip contains a
self-contained folder with ``EviVibe.exe`` (no Python install needed), the
packaged stdlib modules, a read-only ``bundle/`` resource seed and a short
Chinese quick-start guide.  The launcher creates ``EviVibe-Data/`` on first
run so all user data stays in one writable, backup-able folder.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist", "EviVibe")
BUILD = os.path.join(ROOT, "build", "pyinstaller")
ZIP_PATH = os.path.join(os.path.dirname(ROOT), "EviVibe-试用版.zip")

_SKIP_DIRS = {".trash", "node_modules", ".git", "__pycache__", ".venv",
              "venv", "ocr-assets", "pdf-assets", ".pytest_cache",
              "dist", "build", ".idea", ".vscode",
              # Bundled runtime resources and a locally imported self-review
              # package are not example works: shipping them would seed a
              # stale copy of the docs and a misleading sample into every
              # fresh install.
              "bundle", "_internal", "EviVibe-Data", "EviVibe-试用版",
              "EviVibe-源码自评包"}
_SKIP_EXT = {".wasm", ".gz", ".mp3", ".mp4", ".pdf", ".zip", ".7z",
             ".rar", ".lockb", ".pyc"}
_MAX_FILE = 2 * 1024 * 1024

_GUIDE = """EviVibe 试用版 · 使用说明
==========================

一、怎么打开
1. 把整个文件夹解压到一个普通目录（桌面或文档里都行，不需要管理员权限）。
2. 双击 EviVibe.exe。
3. 浏览器会自动打开评测台。黑色控制台窗口是服务本体，关掉它即退出。

二、第一次运行
会在同目录创建 EviVibe-Data 文件夹，示例作品、任务清单和 492 条人工 PR
评审记录都放在里面。之后你导入的作品、评测报告、反馈、回收站也都在这里。
备份或删掉这个文件夹即可重置全部试用数据。

三、常用操作
- 导入：把作品 zip 拖到页面上的虚线框（源码目录、单页应用、编译产物
  都可以），或手动放进 EviVibe-Data\\works\\<作品名>\\。
- 评测：作品卡片点「评测」，结果在页面下方展开，同时生成一份独立 HTML
  报告，位于 EviVibe-Data\\evivibe-gui-output\\<作品名>.html。
- 清理：把卡片拖进右上角垃圾桶；回收站里可以恢复或彻底删除。
- 反馈：结果区每条意见有「反馈」按钮，选段落即可自动带出预设值。

四、需要联网吗
不需要。全部在本机 127.0.0.1 上运行，不上传任何代码或数据。

五、可选增强
若电脑装有 Node.js，系统会额外运行「实测探针」：把中文论文样本按不同
编码交给作品源码重放、用真实解析器做语法检查，评测更准。没装也能正常
使用，只是这类探针会跳过，报告里会如实写明证据覆盖率。

六、端口
默认 8400；被占用会自动顺延到 8401-8419，控制台会打印实际地址。

七、评测口径
导入时系统会识别提交形态，并在页面和报告里写明本次口径：源码目录、
单页应用、编译产物、资源包。可评审源码越少，能观测的维度越少，分数
按「未观测保守值」收缩，是证据受限下的保守下界，不是质量上限判断。
编译产物等口径与源码目录口径的分数不直接横向比较；补充源码包或运行
记录后重新评测，即可得到更完整的维度评分。

八、数据说明
随包附带的是公开示例作品与人工 PR 对照实验记录，不含个人反馈数据。
"""


def _copy_tree(src: str, dst: str) -> int:
    """Copy a readable, slimmed-down source tree for redistribution."""
    count = 0
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        rel = os.path.relpath(root, src)
        target = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target, exist_ok=True)
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            path = os.path.join(root, name)
            if ext in _SKIP_EXT:
                continue
            try:
                if os.path.getsize(path) > _MAX_FILE:
                    continue
            except OSError:
                continue
            shutil.copy2(path, os.path.join(target, name))
            count += 1
    return count


def _seed_resources() -> int:
    bundle = os.path.join(DIST, "bundle")
    if os.path.isdir(bundle):
        shutil.rmtree(bundle)
    os.makedirs(os.path.join(bundle, "data"), exist_ok=True)
    os.makedirs(os.path.join(bundle, "works"), exist_ok=True)
    n = 0
    # Task definitions + the human-PR comparison records shown in the UI.
    n += _copy_tree(os.path.join(ROOT, "data", "tasks"),
                    os.path.join(bundle, "data", "tasks"))
    for name in ("human_pr_records.json", "human_pr_sources.json"):
        src = os.path.join(ROOT, "data", name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(bundle, "data", name))
            n += 1
    n += _copy_tree(os.path.join(ROOT, "data", "works"),
                    os.path.join(bundle, "data", "works"))
    n += _copy_tree(os.path.join(ROOT, "works"),
                    os.path.join(bundle, "works"))
    return n


def _write_guide() -> None:
    with open(os.path.join(DIST, "使用说明.txt"), "w",
              encoding="utf-8-sig") as fh:
        fh.write(_GUIDE)


def _make_zip() -> None:
    top = "EviVibe-试用版"
    if os.path.isfile(ZIP_PATH):
        os.remove(ZIP_PATH)
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as zf:
        for root, dirs, files in os.walk(DIST):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                path = os.path.join(root, name)
                rel = os.path.relpath(path, DIST)
                zf.write(path, os.path.join(top, rel))


def main() -> None:
    cmd = [sys.executable, "-m", "PyInstaller",
           "--noconfirm", "--clean", "--onedir", "--console",
           "--name", "EviVibe",
           "--distpath", os.path.join(ROOT, "dist"),
           "--workpath", BUILD, "--specpath", BUILD,
           "--paths", ROOT,
           "--collect-submodules", "evivibe",
           "--collect-data", "evivibe",
           os.path.join("packaging", "launcher.py")]
    print("Building executable ...", flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)
    if not os.path.isfile(os.path.join(DIST, "EviVibe.exe")):
        raise SystemExit("PyInstaller did not produce EviVibe.exe")
    print("Seeding resources ...", flush=True)
    n = _seed_resources()
    _write_guide()
    print("Creating zip ...", flush=True)
    _make_zip()
    size = os.path.getsize(ZIP_PATH) / (1024 * 1024)
    print(f"Done: {ZIP_PATH}  ({size:.1f} MB, {n} seed files)")


if __name__ == "__main__":
    main()
