# -*- coding: utf-8 -*-
"""数据源监测守护（services/monitor_guard.py）单元测试。

覆盖：探活判定、端口占用不抢占、未运行才拉起、节流、watchdog 命令解析。
全部用 fake/本地临时端口，不需要 data-converter 进程真的在跑。
"""
import http.server
import json
import socket
import threading

import pytest

from services import monitor_guard as mg


class _PingHandler(http.server.BaseHTTPRequestHandler):
    payload = {"ok": True}

    def do_GET(self):  # noqa: N802
        body = json.dumps(type(self).payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


def _serve(payload):
    handler = type("H", (_PingHandler,), {"payload": payload})
    server = http.server.HTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, server.server_address[1]


def _closed_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture(autouse=True)
def _reset_guard_state():
    mg.reset_state_for_tests()
    yield
    mg.reset_state_for_tests()


def test_probe_false_when_port_closed():
    assert mg.probe(port=_closed_port()) is False


def test_probe_true_only_when_ok_true():
    server, port = _serve({"ok": True})
    try:
        assert mg.probe(port=port) is True
    finally:
        server.shutdown()
    server, port = _serve({"ok": False})
    try:
        assert mg.probe(port=port) is False
    finally:
        server.shutdown()


def test_tick_alive_does_not_spawn(monkeypatch):
    calls = []
    monkeypatch.setattr(mg, "probe", lambda: True)
    monkeypatch.setattr(mg, "port_open", lambda: False)
    monkeypatch.setattr(mg, "spawn_watchdog", lambda root: calls.append(root) or 1)
    out = mg.monitor_guard_tick(root="D:/x", now=1000.0)
    assert out["status"] == "alive"
    assert calls == []


def test_tick_port_busy_never_spawns(monkeypatch):
    calls = []
    monkeypatch.setattr(mg, "probe", lambda: False)
    monkeypatch.setattr(mg, "port_open", lambda: True)
    monkeypatch.setattr(mg, "spawn_watchdog", lambda root: calls.append(root) or 1)
    out = mg.monitor_guard_tick(root="D:/x", now=1000.0)
    assert out["status"] == "port_busy"
    assert calls == []


def test_tick_spawns_when_down_and_throttles(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(mg, "probe", lambda: False)
    monkeypatch.setattr(mg, "port_open", lambda: False)
    monkeypatch.setattr(mg, "spawn_watchdog", lambda root: calls.append(root) or 4321)
    monkeypatch.setattr(mg, "_log", lambda msg: None)

    out = mg.monitor_guard_tick(root=str(tmp_path), now=1000.0)
    assert out == {"status": "spawned", "pid": 4321}
    assert calls == [str(tmp_path)]

    # 节流窗口内不重复拉起
    out2 = mg.monitor_guard_tick(root=str(tmp_path), now=1030.0)
    assert out2["status"] == "throttled"
    assert len(calls) == 1

    # 超过节流窗口后允许再试（watchdog 自己有互斥体，多拉一次无副作用）
    out3 = mg.monitor_guard_tick(root=str(tmp_path), now=1000.0 + mg.RETRY_SECONDS + 1)
    assert out3["status"] == "spawned"
    assert len(calls) == 2


def test_tick_missing_root_and_spawn_failure_are_contained(monkeypatch, tmp_path):
    monkeypatch.setattr(mg, "probe", lambda: False)
    monkeypatch.setattr(mg, "port_open", lambda: False)
    monkeypatch.setattr(mg, "_log", lambda msg: None)

    out = mg.monitor_guard_tick(root=str(tmp_path / "missing"), now=1000.0)
    assert out["status"] == "missing_root"
    assert out["root"] == str(tmp_path / "missing")

    mg.reset_state_for_tests()

    def boom(root):
        raise FileNotFoundError("no watchdog")

    monkeypatch.setattr(mg, "spawn_watchdog", boom)
    out2 = mg.monitor_guard_tick(root=str(tmp_path), now=1000.0)
    assert out2["status"] == "spawn_failed"
    assert "no watchdog" in out2["error"]


def test_resolve_watchdog_command_prefers_venv(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "watchdog_server.py").write_text("print('x')", encoding="utf-8")
    venv = tmp_path / ".venv" / "Scripts"
    venv.mkdir(parents=True)
    pyw = venv / "pythonw.exe"
    pyw.write_bytes(b"")

    cmd = mg.resolve_watchdog_command(str(tmp_path))
    assert cmd[0] == str(pyw)
    assert cmd[1].endswith("watchdog_server.py")
    assert cmd[2:] == ["--interval", "10"]


def test_resolve_watchdog_command_missing_script_returns_empty(tmp_path):
    assert mg.resolve_watchdog_command(str(tmp_path)) == []


def test_data_converter_dir_is_configurable():
    from api import paths_config
    assert paths_config.get_data_converter_dir()
    cfg = paths_config.get_local_config()
    assert "data_converter_dir" in cfg["paths"]
