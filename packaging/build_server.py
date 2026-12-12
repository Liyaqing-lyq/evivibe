"""Build a Linux server deployment bundle for EviVibe.

Usage (from the repo root)::

    python packaging/build_server.py

Produces ``../EviVibe-服务器部署包.zip``.  Unlike the Windows trial build,
this one ships plain Python source (stdlib only) and is meant to run behind
a reverse proxy / frp tunnel on a host with Python 3.9+.
"""
from __future__ import annotations

import os
import shutil
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from build_trial import _copy_tree  # noqa: E402  (shared slim-copy helper)

STAGE = os.path.join(ROOT, "build", "server-pkg")
ZIP_PATH = os.path.join(os.path.dirname(ROOT), "EviVibe-服务器部署包.zip")

SERVE_PY = '''"""Linux service entry point: seeds a writable data dir and starts the GUI."""
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "EviVibe-Data")
SEED = os.path.join(ROOT, "seed")


def seed() -> None:
    pairs = [("data", "data"), ("works", "works")]
    os.makedirs(os.path.join(DATA, "evivibe-gui-output"), exist_ok=True)
    for src_name, dst_name in pairs:
        src, dst = os.path.join(SEED, src_name), os.path.join(DATA, dst_name)
        if os.path.isdir(src) and not os.path.isdir(dst):
            shutil.copytree(src, dst)


def main() -> None:
    seed()
    os.chdir(DATA)
    from evivibe import gui
    gui.serve(base=DATA,
              port=int(os.environ.get("EVIVIBE_PORT", "8400")),
              host=os.environ.get("EVIVIBE_HOST", "0.0.0.0"),
              open_browser=False)


if __name__ == "__main__":
    main()
'''

START_SH = '''#!/usr/bin/env bash
# Start EviVibe in the background (survives SSH logout).
set -euo pipefail
cd "$(dirname "$0")"
export EVIVIBE_PORT="${EVIVIBE_PORT:-8400}"
export EVIVIBE_HOST="${EVIVIBE_HOST:-0.0.0.0}"
PY="$(command -v python3 || command -v python)"
if [ -f run.pid ] && kill -0 "$(cat run.pid)" 2>/dev/null; then
  echo "already running (pid $(cat run.pid))"; exit 0
fi
nohup "$PY" serve.py > server.log 2>&1 < /dev/null &
echo $! > run.pid
sleep 2
echo "started pid $(cat run.pid), port $EVIVIBE_PORT, host $EVIVIBE_HOST"
tail -5 server.log
'''

STOP_SH = '''#!/usr/bin/env bash
cd "$(dirname "$0")"
if [ -f run.pid ]; then
  kill "$(cat run.pid)" 2>/dev/null || true
  rm -f run.pid
  echo stopped
else
  echo "no pid file"
fi
'''

STATUS_SH = '''#!/usr/bin/env bash
cd "$(dirname "$0")"
if [ -f run.pid ] && kill -0 "$(cat run.pid)" 2>/dev/null; then
  echo "running pid $(cat run.pid)"
else
  echo stopped
fi
curl -s -o /dev/null -w "local http=%{http_code}\\n" \\
  "http://127.0.0.1:${EVIVIBE_PORT:-8400}/" || true
tail -8 server.log 2>/dev/null || true
'''

GUIDE = """EviVibe 服务器部署包
====================

一、环境
Linux + Python 3.9+（只用标准库，不需要 pip 安装依赖）。
可选 Node.js：装了会启用中文编码实测探针，评测更准；没装也能运行。

二、启动
    ./start.sh              # 后台启动，默认 0.0.0.0:8400
    ./status.sh             # 查看状态与日志
    ./stop.sh               # 停止
    EVIVIBE_PORT=9000 ./start.sh       # 换端口
    EVIVIBE_HOST=127.0.0.1 ./start.sh  # 只允许本机/frp 客户端访问

三、数据
首次启动会在同目录创建 EviVibe-Data/：
  works/                 导入的作品
  data/                  任务清单、492 条人工 PR 对照记录
  evivibe-gui-output/    评测报告（HTML/JSON/MD）、反馈、回收站
seed/ 是只读种子，只复制一次，不会覆盖用户数据。备份或删除
EviVibe-Data/ 即可重置。

四、外网访问
本包不含 frp 客户端配置。若服务器在内网（例如 10.30.58.19），
需要管理员在 frp 服务端加一条 TCP 映射到这台机器的 8400 端口，
或由反向代理转发。只监听 127.0.0.1 时 frpc 可在本机直连。

五、安全提示
默认 0.0.0.0 没有登录鉴权，任何人访问到端口都能评测/删除数据。
放到公网前请配合 frp 白名单、反向代理鉴权或防火墙限制来源。
"""


def _write(path: str, text: str, executable: bool = False) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    if executable:
        os.chmod(path, 0o755)


def main() -> None:
    if os.path.isdir(STAGE):
        shutil.rmtree(STAGE)
    os.makedirs(STAGE)

    n = _copy_tree(os.path.join(ROOT, "evivibe"),
                   os.path.join(STAGE, "evivibe"))
    seed = os.path.join(STAGE, "seed")
    os.makedirs(os.path.join(seed, "data"), exist_ok=True)
    os.makedirs(os.path.join(seed, "works"), exist_ok=True)
    n += _copy_tree(os.path.join(ROOT, "data", "tasks"),
                    os.path.join(seed, "data", "tasks"))
    for name in ("human_pr_records.json", "human_pr_sources.json"):
        src = os.path.join(ROOT, "data", name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(seed, "data", name))
            n += 1
    n += _copy_tree(os.path.join(ROOT, "data", "works"),
                    os.path.join(seed, "data", "works"))
    n += _copy_tree(os.path.join(ROOT, "works"),
                    os.path.join(seed, "works"))

    _write(os.path.join(STAGE, "serve.py"), SERVE_PY)
    _write(os.path.join(STAGE, "start.sh"), START_SH, True)
    _write(os.path.join(STAGE, "stop.sh"), STOP_SH, True)
    _write(os.path.join(STAGE, "status.sh"), STATUS_SH, True)
    _write(os.path.join(STAGE, "部署说明.txt"), GUIDE)

    if os.path.isfile(ZIP_PATH):
        os.remove(ZIP_PATH)
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as zf:
        for root, dirs, files in os.walk(STAGE):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for name in files:
                path = os.path.join(root, name)
                rel = os.path.relpath(path, STAGE)
                zf.write(path, os.path.join("EviVibe-Server", rel))
    size = os.path.getsize(ZIP_PATH) / (1024 * 1024)
    print(f"Done: {ZIP_PATH}  ({size:.1f} MB, {n} files)")


if __name__ == "__main__":
    main()
