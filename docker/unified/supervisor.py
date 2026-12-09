"""Run XiaoMusic and both music APIs as one supervised container."""

import os
import signal
import subprocess
import sys
import time

children = []
stopping = False


def stop(signum, frame):
    global stopping
    stopping = True
    for child in children:
        if child.poll() is None:
            child.terminate()


def unprivileged():
    os.setgroups([])
    os.setgid(1000)
    os.setuid(1000)


def launch(name, cmd, cwd, env, drop_privileges=False):
    child = subprocess.Popen(
        cmd, cwd=cwd, env=env, preexec_fn=unprivileged if drop_privileges else None
    )
    children.append(child)
    print("Started " + name, flush=True)
    return child


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
base = os.environ.copy()
qqenv = dict(
    base,
    NODE_ENV="production",
    PORT="3200",
    QQ_AUTH_STATE_PATH="/app/qq-auth/qq-device.json",
    QQ_AUTH_SESSION_PATH="/app/qq-auth/qq-sessions.json",
)
netenv = dict(base, NODE_ENV="production", PORT="3000")
appenv = dict(
    base,
    XIAOMUSIC_QQ_API_URL="http://127.0.0.1:3200",
    XIAOMUSIC_NETEASE_API_URL="http://127.0.0.1:3000",
)
try:
    qq = launch(
        "QQ music API",
        [
            "/usr/bin/node",
            "/opt/xiaomusic-qq/node_modules/@yakult-green-tea/qq-music-api/dist/src/app.js",
        ],
        "/opt/xiaomusic-qq",
        qqenv,
        True,
    )
    netease = launch(
        "NetEase API",
        ["/usr/bin/node", "app.js"],
        "/opt/xiaomusic-netease",
        netenv,
        True,
    )
    app = launch(
        "XiaoMusic", ["/app/.venv/bin/python3", "/app/xiaomusic.py"], "/app", appenv
    )
    while not stopping:
        exited = next((child for child in children if child.poll() is not None), None)
        if exited is not None:
            print(
                "A service exited: " + str(exited.returncode),
                file=sys.stderr,
                flush=True,
            )
            stop(signal.SIGTERM, None)
            break
        time.sleep(0.5)
finally:
    stop(signal.SIGTERM, None)
    for child in children:
        try:
            child.wait(timeout=8)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
sys.exit(0 if stopping and all(c.returncode == 0 for c in children) else 1)
