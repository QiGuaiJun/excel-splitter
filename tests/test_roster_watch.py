# -*- coding: utf-8 -*-
"""待治理自动处理：花名册/人事表被人工改后自动触发治理写库。

用依赖注入打桩 DB/治理子进程，不碰真实数据。
"""
import os

import pytest

from services import roster_watch

NOW = 1_800_000_000  # 固定"当前时间"便于注入


@pytest.fixture
def env(tmp_path, monkeypatch):
    src = tmp_path / "员工花名册.xlsx"
    src.write_bytes(b"roster")
    os.utime(src, (NOW - 100, NOW - 100))   # 默认：100 秒前修改 = 已稳定
    state = tmp_path / "state.json"
    calls = {"gov": [], "mark": [], "batch": [], "pending_ids": [],
             "gov_result": (True, "治理成功"), "mark_result": 2}

    monkeypatch.setattr(roster_watch, "pending_governance_ids", lambda: list(calls["pending_ids"]))
    monkeypatch.setattr(roster_watch, "_run_watch_governance",
                        lambda: calls["gov"].append(1) or calls["gov_result"])
    monkeypatch.setattr(roster_watch, "mark_done",
                        lambda: calls["mark"].append(1) or calls["mark_result"])
    monkeypatch.setattr(roster_watch, "log_batch",
                        lambda ids, msg: calls["batch"].append({"ids": ids, "msg": msg}))
    return {"src": str(src), "state": str(state), "calls": calls, "tmp": tmp_path}


def test_no_pending_does_not_govern(env):
    r = roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW)
    assert r["status"] == "idle"
    assert env["calls"]["gov"] == []
    assert env["calls"]["mark"] == []


def test_fresh_file_waits(env):
    """刚修改的文件（<30秒）等稳定，不立刻治理。"""
    env["calls"]["pending_ids"] = [206, 207]
    os.utime(env["src"], (NOW - 5, NOW - 5))
    r = roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW)
    assert r["status"] == "waiting"
    assert env["calls"]["gov"] == []


def test_stable_change_runs_governance_once(env):
    env["calls"]["pending_ids"] = [206, 207]
    r = roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW)
    assert r["status"] == "governed"
    assert len(env["calls"]["gov"]) == 1
    assert len(env["calls"]["mark"]) == 1
    assert len(env["calls"]["batch"]) == 1
    assert env["calls"]["batch"][0]["ids"] == [206, 207]


def test_same_fp_no_regovern(env):
    """治理成功后 pending 因故还在（翻状态延迟），同一指纹不重跑治理。"""
    env["calls"]["pending_ids"] = [206, 207]
    roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW)
    r = roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW + 5)
    assert r["status"] == "idle"
    assert len(env["calls"]["gov"]) == 1


def test_mark_fail_then_retry_only_marks(env):
    """治理成功但翻状态失败 → 下一轮只补翻状态，不重跑治理。"""
    env["calls"]["pending_ids"] = [206, 207]
    env["calls"]["mark_result"] = -1
    r1 = roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW)
    assert r1["status"] == "governed"
    env["calls"]["mark_result"] = 2
    r2 = roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW + 5)
    assert r2["status"] == "governed_again"
    assert len(env["calls"]["gov"]) == 1
    assert len(env["calls"]["mark"]) == 2


def test_locked_file_waits(env):
    env["calls"]["pending_ids"] = [206]
    lock = env["tmp"] / "~$员工花名册.xlsx"
    lock.write_bytes(b"")
    r = roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW)
    assert r["status"] == "waiting"
    assert env["calls"]["gov"] == []


def test_governance_failure_keeps_pending(env):
    env["calls"]["pending_ids"] = [206]
    env["calls"]["gov_result"] = (False, "治理失败: 磁盘错误")
    r = roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW)
    assert r["status"] == "failed"
    assert env["calls"]["mark"] == []          # 失败不翻状态
    assert any("失败" in b["msg"] for b in env["calls"]["batch"])
    st = roster_watch.load_watch_state(env["state"])
    assert st.get("failed_fp") == "206"


def test_failed_same_fp_no_log_spam(env):
    env["calls"]["pending_ids"] = [206]
    env["calls"]["gov_result"] = (False, "治理失败")
    roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW)
    roster_watch.roster_watch_tick(env["src"], env["state"], now=NOW + 5)
    fails = [b for b in env["calls"]["batch"] if "失败" in b["msg"]]
    assert len(fails) == 1                      # 同一指纹失败只记一次


def test_trigger_governance_falls_back_inprocess_on_empty_failure(monkeypatch):
    """子进程空输出非 0（运行环境拒绝 spawn，退出码 5）→ 自动走进程内治理兜底。"""
    from types import SimpleNamespace
    from services import roster_govern as rg

    monkeypatch.setattr(rg.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=5, stdout="", stderr=""))
    called = []
    monkeypatch.setattr(rg, "_run_governance_inprocess",
                        lambda source_path=None: called.append(source_path) or (True, "ok"))
    ok, msg = rg.trigger_governance()
    assert ok is True and msg == "ok"
    assert called == [None]


def test_trigger_governance_reports_normal_failure_without_fallback(monkeypatch):
    from types import SimpleNamespace
    from services import roster_govern as rg

    monkeypatch.setattr(rg.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="boom"))
    called = []
    monkeypatch.setattr(rg, "_run_governance_inprocess",
                        lambda source_path=None: called.append(1) or (True, "ok"))
    ok, msg = rg.trigger_governance()
    assert ok is False and "boom" in msg
    assert called == []


def test_run_governance_unified_entry_calls_trigger_and_marks(monkeypatch):
    """唯一治理入口 roster_govern.run_governance：trigger 成功后自动 mark（2026-12-28 阶段1）。"""
    from services import roster_govern as rg

    calls = []
    monkeypatch.setattr(rg, "trigger_governance", lambda source_path=None: calls.append(("trigger", source_path)) or (True, "治理成功"))
    monkeypatch.setattr(rg, "mark_governance_done", lambda: calls.append(("mark",)) or 2)
    ok, msg = rg.run_governance("unit-test", source_path="x.xlsx")
    assert ok and "治理成功" in msg and "2" in msg
    assert calls == [("trigger", "x.xlsx"), ("mark",)]


def test_run_governance_unified_entry_skips_mark_when_fail_or_mark_false(monkeypatch):
    from services import roster_govern as rg

    marks = []
    monkeypatch.setattr(rg, "trigger_governance", lambda source_path=None: (False, "boom"))
    monkeypatch.setattr(rg, "mark_governance_done", lambda: marks.append(1) or 1)
    ok, msg = rg.run_governance("unit-test")
    assert ok is False and "boom" in msg and marks == []

    monkeypatch.setattr(rg, "trigger_governance", lambda source_path=None: (True, "治理成功"))
    ok2, _ = rg.run_governance("unit-test", mark=False)
    assert ok2 is True and marks == []
