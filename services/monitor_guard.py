# -*- coding: utf-8 -*-
"""数据源监测服务（data-converter 51978）守护。

背景（2026-12-22 复盘）：
- 有赞订单 / 企业微信 / 会员小票 / 花名册 / 商品字典 / 人事表 的「源文件变更检测」
  全部由 data-converter 的 dimension_sync_loop（127.0.0.1:51978）承担；
  excel-splitter 只消费它写进 log_sync 与业务表的结果。
- 该进程一旦退出（机器重启后没拉起、会话清理、崩溃），监测就**静默失效**：
  数据源状态页各卡片停在旧同步时间，源目录里的新文件无人检测。
  2026-12-03、2026-12-18 两次「数据源监测失效」都是这个形态。
- 这里给 excel-splitter 后台挂一个轻量守护：定时 GET /api/ping，
  发现 51978 没响应且端口没被其它程序占用时，把 data-converter 自带的
  scripts/watchdog_server.py 以脱离会话的方式拉起（它自己会拉起 server.py
  并常驻探测，带命名互斥体单实例保护）。

边界：
- 只负责「监测进程活着」，不写业务表、不重复实现任何同步/指纹逻辑。
- 端口被别的程序占用时绝不抢占（与 watchdog_server.py 口径一致）。
- 重试有节流，日志落 data/monitor_guard.log，不刷屏。
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from api.paths_config import BASE_DIR, get_data_converter_dir

HOST = "127.0.0.1"
PORT = 51978
PING_PATH = "/api/ping"
CHECK_SECONDS = 30          # 守护探测间隔
RETRY_SECONDS = 60.0        # 拉起失败/无效时，最短重试间隔
_PROBE_TIMEOUT = 1.5

LOG_PATH = os.path.join(BASE_DIR, "data", "monitor_guard.log")

# 本机探测必须绕开系统代理，否则 HTTP_PROXY 会把 127.0.0.1 请求兜走
_PING_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_last_attempt = 0.0
_lock = threading.Lock()
_started = False


def _log(msg: str) -> None:
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def probe(host: str = HOST, port: int = PORT, timeout: float = _PROBE_TIMEOUT) -> bool:
    """监测服务是否存活：GET /api/ping 返回 {"ok": true} 才算活着。

    只看 TCP 端口不够——端口可能被别的程序占着，那种情况不是我们的监测服务。
    """
    try:
        req = urllib.request.Request("http://%s:%d%s" % (host, port, PING_PATH))
        with _PING_OPENER.open(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace") or "{}")
        return bool(isinstance(payload, dict) and payload.get("ok") is True)
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return False


def port_open(host: str = HOST, port: int = PORT, timeout: float = 1.0) -> bool:
    """端口是否有进程监听（不区分是不是监测服务）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        return sock.connect_ex((host, port)) == 0
    except OSError:
        return False
    finally:
        sock.close()


def resolve_watchdog_command(root: str) -> list:
    """拼出拉起 data-converter watchdog 的命令；缺脚本时返回 []。

    优先用 data-converter 自己的 .venv（依赖装在那里面，不是当前解释器）。
    """
    root_path = Path(root)
    script = root_path / "scripts" / "watchdog_server.py"
    if not script.is_file():
        return []
    candidates = [
        root_path / ".venv" / "Scripts" / "pythonw.exe",
        root_path / ".venv" / "Scripts" / "python.exe",
    ]
    python = ""
    for cand in candidates:
        if cand.is_file():
            python = str(cand)
            break
    if not python:
        python = sys.executable
    return [python, str(script), "--interval", "10"]


def spawn_watchdog(root: str) -> int:
    """脱离会话拉起 watchdog（父进程退出后它仍存活）。返回子进程 pid。"""
    cmd = resolve_watchdog_command(root)
    if not cmd:
        raise FileNotFoundError("未找到 %s\\scripts\\watchdog_server.py" % root)
    flags = 0
    if os.name == "nt":
        # CREATE_NO_WINDOW：绝不弹控制台黑窗口（原来用 DETACHED_PROCESS）
        flags = 0x08000000 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(
        cmd,
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    return proc.pid


def monitor_guard_tick(root: str = None, now: float = None) -> dict:
    """单轮守护。返回状态 dict，绝不抛异常给后台线程。"""
    global _last_attempt
    now = time.time() if now is None else now
    root = root or get_data_converter_dir()
    try:
        if probe():
            return {"status": "alive"}
        if port_open():
            return {"status": "port_busy"}
        with _lock:
            if now - _last_attempt < RETRY_SECONDS:
                return {"status": "throttled"}
            _last_attempt = now
        if not root or not os.path.isdir(root):
            _log("未找到 data-converter 目录：%s（config/local.json paths.data_converter_dir）" % root)
            return {"status": "missing_root", "root": root}
        try:
            pid = spawn_watchdog(root)
        except Exception as exc:  # noqa: BLE001 - 守护必须活着
            _log("拉起监测服务失败：%s" % exc)
            return {"status": "spawn_failed", "error": str(exc)}
        _log("监测服务未响应，已拉起 data-converter watchdog（pid=%s）" % pid)
        return {"status": "spawned", "pid": pid}
    except Exception as exc:  # noqa: BLE001
        _log("守护探测异常：%s" % exc)
        return {"status": "error", "error": str(exc)}


def _loop(stop_event=None) -> None:
    _log("数据源监测守护已启动（每 %d 秒探测 %s:%d）" % (CHECK_SECONDS, HOST, PORT))
    while stop_event is None or not stop_event.is_set():
        monitor_guard_tick()
        if stop_event is not None:
            stop_event.wait(CHECK_SECONDS)
        else:
            time.sleep(CHECK_SECONDS)


def start(stop_event=None) -> bool:
    """启动后台守护线程（幂等）。"""
    global _started
    if _started:
        return False
    _started = True
    t = threading.Thread(target=_loop, args=(stop_event,), daemon=True,
                         name="monitor-guard")
    t.start()
    return True


def reset_state_for_tests() -> None:
    """测试用：清空节流时间戳（生产代码不调用）。"""
    global _last_attempt
    _last_attempt = 0.0
