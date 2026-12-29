# -*- coding: utf-8 -*-
"""tick() 状态机分支测试（纯合成，不碰真实截图/治理/DB）。

认知审计阶段 2：拆 auto_ingest.tick() God function 前先补测试安全网。
所有外部依赖（路径/识别/花名册索引/写库/治理/审计）均 monkeypatch，
只验证 tick 自身的编排逻辑与状态机流转。
"""
import json

import pytest

from services import auto_ingest as ai


def _setup(tmp_path, monkeypatch):
    """搭建隔离环境：待录入/已完成目录 + 假花名册路径。"""
    pending = tmp_path / "已录入"
    done = tmp_path / "已完成"
    pending.mkdir()
    done.mkdir()
    source = str(tmp_path / "员工花名册.xlsx")
    monkeypatch.setattr(ai, "paths", lambda: (str(pending), str(done), source))
    return pending, done, source


def _img(pending, name="a.png"):
    p = pending / name
    p.write_bytes(b"fake-image-bytes")
    return p


@pytest.fixture
def stubs(monkeypatch):
    """统一打桩，返回可断言的调用记录。"""
    calls = {"recognize": [], "govern": [], "write": [], "audit": []}

    def fake_recognize(path):
        calls["recognize"].append(path)
        name = "黄馨漪" if "a.png" in path else "测试人"
        return ({"姓名": name, "手机号": "13900000001", "missing": [],
                 "部门": "综合管培生部", "市场": "", "岗位": "管培生", "在职状态": "在职",
                 "岗位编码": "", "门店编码": ""}, None, "RapidOCR")

    def fake_index(source):
        # 空花名册：所有人都是新人
        return {"by_phone": {}, "persons": {}}

    def fake_write(changes, source):
        calls["write"].append(changes)
        return {"ok": True, "backup_path": "fake-backup", "error": ""}

    def fake_govern():
        calls["govern"].append(1)
        return True, "治理成功(test)"

    def fake_audit(recs, voucher_note=""):
        calls["audit"].append((recs, voucher_note))

    monkeypatch.setattr(ai, "_recognize", fake_recognize)
    monkeypatch.setattr(ai, "_build_index", fake_index)
    monkeypatch.setattr(ai, "_run_governance", fake_govern)
    monkeypatch.setattr(ai, "_audit_quick_records", fake_audit)
    # quick_write.apply_changes 在函数内 import，需打桩模块属性
    from services import quick_write
    monkeypatch.setattr(quick_write, "apply_changes", fake_write)
    return calls


def test_tick_no_files(tmp_path, monkeypatch, stubs):
    """空目录 → 全 0，不触发任何识别/治理。"""
    pending, done, source = _setup(tmp_path, monkeypatch)
    r = ai.auto_ingest_tick()
    assert r == {"scanned": 0, "written": 0, "moved": 0, "failed": 0, "skipped": 0}
    assert not stubs["recognize"] and not stubs["govern"]


def test_tick_new_person_full_flow(tmp_path, monkeypatch, stubs):
    """新人：识别→写库→治理→移动→状态清空，一批只治理一次。"""
    pending, done, source = _setup(tmp_path, monkeypatch)
    _img(pending)
    r = ai.auto_ingest_tick()
    assert r["scanned"] == 1 and r["written"] == 1 and r["moved"] == 1
    assert r["failed"] == 0
    assert len(stubs["govern"]) == 1, "一批只治理一次"
    assert len(stubs["write"]) == 1 and len(stubs["write"][0]) == 1
    # 文件已移到已完成，待录入清空
    assert list(pending.glob("*.png")) == []
    assert len(list(done.glob("*.png"))) == 1
    assert "黄馨漪" in list(done.glob("*.png"))[0].name
    # 成功审计已写
    assert stubs["audit"]


def test_tick_recognize_failure_marked_failed(tmp_path, monkeypatch, stubs):
    """识别失败 → 记 failed 状态、不写库、不治理、文件留原地。"""
    pending, done, source = _setup(tmp_path, monkeypatch)
    _img(pending)
    monkeypatch.setattr(ai, "_recognize", lambda p: (None, "OCR 失败", "RapidOCR"))
    r = ai.auto_ingest_tick()
    assert r["failed"] == 1 and r["written"] == 0 and r["moved"] == 0
    assert not stubs["write"] and not stubs["govern"]
    st = ai.load_ingest_state(str(pending))
    assert st["a.png"]["status"] == "failed" and "OCR 失败" in st["a.png"]["error"]
    assert list(pending.glob("*.png")), "失败文件留原地"


def test_tick_conflict_deferred(tmp_path, monkeypatch, stubs):
    """姓名/编码冲突 → 暂缓，不写库不治理，状态记 conflict + 快照。"""
    pending, done, source = _setup(tmp_path, monkeypatch)
    _img(pending)
    # 让识别返回带冲突编码的记录
    monkeypatch.setattr(ai, "_recognize", lambda p: (
        {"姓名": "黄馨漪", "手机号": "13900000001", "missing": [],
         "部门": "综合管培生部", "岗位编码": "P001", "门店编码": "T001"}, None, "RapidOCR"))
    monkeypatch.setattr(ai, "_build_index", lambda s: {
        "by_phone": {"13900000001": 2},
        "persons": {2: {"员工姓名": "黄馨漪", "岗位编码": "P999", "门店编码": "T001"}},
    })
    r = ai.auto_ingest_tick()
    assert r["failed"] == 1 and r["written"] == 0 and r["moved"] == 0
    assert not stubs["write"] and not stubs["govern"]
    st = ai.load_ingest_state(str(pending))
    assert st["a.png"]["status"] == "conflict"
    assert st["a.png"]["conflict_snapshot"]["岗位编码"] == "P999"


def test_tick_conflict_snapshot_unchanged_skipped(tmp_path, monkeypatch, stubs):
    """冲突暂缓且主档快照未变 → 下轮跳过，不重复识别/刷审计。"""
    pending, done, source = _setup(tmp_path, monkeypatch)
    img = _img(pending)
    fp = ai._fingerprint(str(img))
    state_file = pending / ".auto_ingest_state.json"
    state_file.write_text(json.dumps({
        "a.png": {"status": "conflict", "fp": fp, "person_id": 2,
                  "conflict_snapshot": {"岗位编码": "P999"}},
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(ai, "_build_index", lambda s: {
        "by_phone": {}, "persons": {2: {"岗位编码": "P999"}},
    })
    r = ai.auto_ingest_tick()
    assert r["skipped"] == 1 and not stubs["recognize"] and not stubs["audit"]


def test_tick_written_phase_retry_governance(tmp_path, monkeypatch, stubs):
    """已写库未治理（phase=written）→ 只补治理+移动，不重复写库/识别。"""
    pending, done, source = _setup(tmp_path, monkeypatch)
    img = _img(pending)
    fp = ai._fingerprint(str(img))
    state_file = pending / ".auto_ingest_state.json"
    state_file.write_text(json.dumps({
        "a.png": {"status": "written", "phase": "written", "fp": fp,
                  "label": "黄馨漪", "rec": {"部门": "综合管培生部"}},
    }, ensure_ascii=False), encoding="utf-8")
    r = ai.auto_ingest_tick()
    assert r["moved"] == 1 and r["written"] == 0
    assert len(stubs["govern"]) == 1
    assert not stubs["recognize"] and not stubs["write"], "不应重复识别/写库"
    assert list(pending.glob("*.png")) == []


# ---------------------------------------------------------------------------
# 2026-12-28：失败不再永久跳过（退避重试）+ 同名不同手机号暂缓
# ---------------------------------------------------------------------------
def test_failed_file_retries_after_backoff(tmp_path, monkeypatch, stubs):
    """失败且指纹未变：退避期内跳过；到点后自动重试成功。"""
    pending, done, source = _setup(tmp_path, monkeypatch)
    img = _img(pending)
    fp = ai._fingerprint(str(img))
    state_file = pending / ".auto_ingest_state.json"
    # 初始：失败但重试时间在未来 → 跳过，不调用识别
    state_file.write_text(json.dumps({"a.png": {
        "status": "failed", "fp": fp, "error": "xlsx locked",
        "attempts": 1, "retry_at": 9999999999}}, ensure_ascii=False), encoding="utf-8")
    r = ai.auto_ingest_tick()
    assert r["skipped"] == 1 and not stubs["recognize"]

    # 到点：允许重试，识别+写库+治理+移动全部走通
    state_file.write_text(json.dumps({"a.png": {
        "status": "failed", "fp": fp, "error": "xlsx locked",
        "attempts": 1, "retry_at": 1}}, ensure_ascii=False), encoding="utf-8")
    r2 = ai.auto_ingest_tick()
    assert r2["written"] == 1 and r2["moved"] == 1
    assert stubs["recognize"], "退避到期必须重新识别"


def test_mark_failed_sets_retry_at_and_backoff(monkeypatch):
    state = {}
    ai._mark_failed(state, "a.png", "fp1", "locked")
    assert state["a.png"]["status"] == "failed"
    assert state["a.png"]["attempts"] == 1
    assert state["a.png"]["retry_at"] > 0
    first = state["a.png"]["retry_at"]
    ai._mark_failed(state, "a.png", "fp1", "locked")
    assert state["a.png"]["attempts"] == 2
    assert state["a.png"]["retry_at"] >= first


def test_auto_tick_worker_updates_state(monkeypatch):
    """独立工作线程执行一轮 tick 后要刷新 STATE，供 /api/quickentry/auto-status 展示。"""
    old = dict(ai.STATE)
    try:
        monkeypatch.setattr(ai, "auto_ingest_tick",
                            lambda: {"moved": 2, "failed": 1, "scanned": 3})
        ai._auto_tick_worker()
        assert ai.STATE["last_result"]["moved"] == 2
        assert ai.STATE["last_tick"]
    finally:
        ai.STATE.update(old)


def test_tick_missing_market_mapping_paused_and_retried_after_mapping_update(
        tmp_path, monkeypatch, stubs):
    """市场映射缺失：识别→暂缓不写库，state 记 mapping_missing；映射表更新后自动重试。"""
    pending, done, source = _setup(tmp_path, monkeypatch)
    _img(pending)
    rec = {"姓名": "韩慧仁", "手机号": "18544179183", "missing": [],
           "部门": "综合管培生部", "市场": "火星销售部", "岗位": "综合管培生",
           "在职状态": "", "岗位编码": "", "门店编码": "", "_mapping_missing": ["火星销售部"]}
    monkeypatch.setattr(ai, "_recognize", lambda p: (rec, None, "RapidOCR"))

    r = ai.auto_ingest_tick()
    assert r["failed"] == 1 and r["written"] == 0 and r["moved"] == 0
    assert not stubs["write"] and not stubs["govern"]
    st = ai.load_ingest_state(str(pending))
    assert st["a.png"]["status"] == "mapping_missing"
    assert "火星销售部" in st["a.png"]["error"]
    assert st["a.png"]["mapping_sig"]

    # 映射表没变 → 跳过；把 state 的 mapping_sig 改成旧值模拟映射表已更新 → 重新识别并入库
    r2 = ai.auto_ingest_tick()
    assert r2["skipped"] == 1 and r2["failed"] == 0
    st["a.png"]["mapping_sig"] = "old-sig"
    (pending / ".auto_ingest_state.json").write_text(json.dumps(st, ensure_ascii=False),
                                                     encoding="utf-8")
    rec2 = dict(rec); rec2["_mapping_missing"] = []; rec2["市场"] = ""
    monkeypatch.setattr(ai, "_recognize", lambda p: (rec2, None, "RapidOCR"))
    r3 = ai.auto_ingest_tick()
    assert r3["written"] == 1 and r3["moved"] == 1
