"""Deploy the EviVibe server bundle to a Linux host over SSH (public-key auth).

Usage::

    python packaging/deploy_remote.py --key ~/.ssh/id_ed25519_evivibe
    python packaging/deploy_remote.py --check-only

The remote host needs Python 3.9+ only; no pip packages are installed.
"""
from __future__ import annotations

import argparse
import os
import sys
import time

try:
    import paramiko
except ImportError:
    raise SystemExit("需要 paramiko：pip install paramiko")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ZIP = os.path.join(os.path.dirname(ROOT), "EviVibe-服务器部署包.zip")
REMOTE_DIR = "EviVibe-Server"
REMOTE_ZIP = "EviVibe-server-pkg.zip"


def connect(args):
    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    key = os.path.expanduser(args.key)
    cli.connect(args.host, port=args.port, username=args.user,
                key_filename=key, timeout=20, banner_timeout=30,
                auth_timeout=30, look_for_keys=False, allow_agent=False)
    return cli


def run(cli, cmd: str, timeout: int = 60):
    _, out, err = cli.exec_command(cmd, timeout=timeout)
    text = out.read().decode("utf-8", "replace").strip()
    etext = err.read().decode("utf-8", "replace").strip()
    code = out.channel.recv_exit_status()
    return code, text, etext


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="8.152.200.16")
    ap.add_argument("--port", type=int, default=10022)
    ap.add_argument("--user", default="cyber")
    ap.add_argument("--key", default="~/.ssh/id_ed25519_evivibe")
    ap.add_argument("--zip", default=DEFAULT_ZIP)
    ap.add_argument("--http-port", type=int, default=8400)
    ap.add_argument("--check-only", action="store_true")
    ap.add_argument("--no-upload", action="store_true",
                    help="skip uploading, just (re)start with what is on disk")
    args = ap.parse_args()

    try:
        cli = connect(args)
    except Exception as exc:
        print(f"SSH 登录失败：{type(exc).__name__}: {exc}")
        print("若提示 publickey，说明公钥还没加到服务器 ~/.ssh/authorized_keys。")
        print("公钥：" + open(os.path.expanduser(args.key) + ".pub",
                             encoding="utf-8").read().strip())
        return 2
    print(f"已登录 {args.user}@{args.host}:{args.port}", flush=True)
    pubkey = open(os.path.expanduser(args.key) + ".pub",
                  encoding="utf-8").read().strip()

    code, out, err = run(cli, "python3 -V; command -v python3; uname -s")
    print("远端环境:", out.replace("\n", " | ") or err, flush=True)

    if args.check_only:
        code, out, err = run(cli, f"cd ~/{REMOTE_DIR} 2>/dev/null && "
                                 "./status.sh || echo '未部署'")
        print(out or err)
        cli.close()
        return 0

    if not args.no_upload:
        if not os.path.isfile(args.zip):
            print("部署包不存在:", args.zip)
            print("先运行 python packaging/build_server.py")
            return 2
        size = os.path.getsize(args.zip) / (1024 * 1024)
        print(f"上传部署包 ({size:.1f} MB) ...", flush=True)
        sftp = cli.open_sftp()
        sftp.put(args.zip, REMOTE_ZIP)
        sftp.close()
        code, out, err = run(cli,
            "python3 -c \"import zipfile,os; "
            "zipfile.ZipFile('%s').extractall(os.path.expanduser('~')); "
            "print('extracted')\"" % REMOTE_ZIP, timeout=120)
        print("解压:", out or err, flush=True)
        if code != 0:
            return 3

    # zip does not preserve the executable bit on all platforms
    run(cli, f"chmod +x ~/{REMOTE_DIR}/*.sh")
    code, out, err = run(cli, f"cd ~/{REMOTE_DIR} && ./stop.sh", timeout=30)
    code, out, err = run(cli,
        f"cd ~/{REMOTE_DIR} && EVIVIBE_PORT={args.http_port} ./start.sh",
        timeout=60)
    print("启动:", out or err, flush=True)
    if code != 0:
        return 4

    time.sleep(2)
    code, out, err = run(cli,
        f"curl -s -o /dev/null -w '%{{http_code}}' "
        f"http://127.0.0.1:{args.http_port}/ --max-time 8")
    health = out or err
    print(f"本地健康检查: http={health}", flush=True)
    code, out, err = run(cli, f"cd ~/{REMOTE_DIR} && ./status.sh")
    print(out or err, flush=True)
    print("\n部署完成。")
    print(f"- 服务器内部地址: http://127.0.0.1:{args.http_port}/  "
          f"(内网 http://10.30.58.19:{args.http_port}/)")
    print("- 外网访问需管理员在 frp 上加一条 TCP 映射到该端口；"
          "如果只映射了 SSH(10022)，外网暂时只能连 SSH。")
    print("- 公钥:", pubkey)
    cli.close()
    return 0 if health.startswith("2") else 5


if __name__ == "__main__":
    sys.exit(main())
