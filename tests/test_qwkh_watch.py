# -*- coding: utf-8 -*-
"""企微客户添加·待处理自动闭环（qwkh_tick）。

背景：data-converter 监测到企业微信源文件变更后落 log_sync「待处理」，
excel-splitter 后台线程等文件稳定后自动跑 run_batch 入库并翻状态。
用依赖注入打桩 DB/run_batch，不碰真实数据。
"""
import os

import pytest

from services import qwkh

NOW = 1_800_000_000  # 固定"当前时间"便于注入


@pytest.fixture
def env(tmp_path, monkeypatch):
    src = tmp_path / "企业微信客户添加记录2026-12-15.xlsx"
    src.write_bytes(b"qwkh")
    os.utime(src, (NOW - 100, NOW - 100))   # 默认：100 秒前修改 = 已稳定
    state = tmp_path / "state.json"
    calls = {"ids": [], "run": [], "mark": [], "run_result": None, "mark_result": 1}

    monkeypatch.setattr(qwkh, "pending_qwkh_ids", lambda: list(calls["ids"]))
    monkeypatch.setattr(qwkh, "run_batch",
                        lambda path=None, **kw: calls["run"].append(path) or calls["run_result"])
    monkeypatch.setattr(qwkh, "mark_qw_done", lambda: calls["mark"].append(1) or calls["mark_result"])
    return {"src": str(src), "state": str(state), "calls": calls, "tmp": tmp_path}


def test_no_pending_is_idle(env):
    r = qwkh.qwkh_tick(env["src"], env["state"], now=NOW)
    assert r["status"] == "idle"
    assert env["calls"]["run"] == []


def test_fresh_file_waits(env):
    """刚修改的文件（<30 秒）等稳定，不立刻跑批。"""
    env["calls"]["ids"] = [1]
    os.utime(env["src"], (NOW - 5, NOW - 5))
    r = qwkh.qwkh_tick(env["src"], env["state"], now=NOW)
    assert r["status"] == "waiting"
    assert env["calls"]["run"] == []


def test_stable_change_runs_batch_and_marks(env):
    env["calls"]["ids"] = [1]
    env["calls"]["run_result"] = {"ok": True, "batch_no": "qwkh-x", "rows": 12036,
                                  "matched": 1, "not_found": 0}
    r = qwkh.qwkh_tick(env["src"], env["state"], now=NOW)
    assert r["status"] == "done"
    assert len(env["calls"]["run"]) == 1
    assert env["calls"]["run"][0] == env["src"]
    assert len(env["calls"]["mark"]) == 1
    assert r["batch_no"] == "qwkh-x"


def test_same_fp_no_rerun(env):
    """跑批成功后 pending 因故还在（翻状态延迟），同一指纹不重跑。"""
    env["calls"]["ids"] = [1]
    env["calls"]["run_result"] = {"ok": True, "batch_no": "qwkh-x", "rows": 1}
    qwkh.qwkh_tick(env["src"], env["state"], now=NOW)
    r = qwkh.qwkh_tick(env["src"], env["state"], now=NOW + 5)
    assert r["status"] == "idle"
    assert len(env["calls"]["run"]) == 1


def test_run_failure_keeps_pending(env):
    env["calls"]["ids"] = [1]
    env["calls"]["run_result"] = {"ok": False, "msg": "源文件没有数据行"}
    r = qwkh.qwkh_tick(env["src"], env["state"], now=NOW)
    assert r["status"] == "failed"
    assert env["calls"]["mark"] == []          # 失败不翻状态
    st = qwkh._qw_load_state(env["state"])
    assert st.get("failed_fp") == "1"


def test_locked_file_waits(env):
    env["calls"]["ids"] = [1]
    lock = env["tmp"] / "~$企业微信客户添加记录2026-12-15.xlsx"
    lock.write_bytes(b"")
    r = qwkh.qwkh_tick(env["src"], env["state"], now=NOW)
    assert r["status"] == "waiting"
    assert env["calls"]["run"] == []


def test_no_source_file_reports(env):
    env["calls"]["ids"] = [1]
    r = qwkh.qwkh_tick(str(env["tmp"] / "不存在*.xlsx"), env["state"], now=NOW)
    assert r["status"] == "no_file"
