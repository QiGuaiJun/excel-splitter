# -*- coding: utf-8 -*-
"""手动快速录入确认接口（/api/quickentry/confirm）测试：编辑后重新匹配、冲突二次确认、无变化跳过、审计。"""
import pytest

from app import app
import api.quickentry as qe
from services import auto_ingest

ROWS = [{
    "id": 2, "员工姓名": "张三", "手机号码": "13800138000",
    "所在部门": "A", "岗位角色": "兼职", "在职状态": "在职",
    "岗位编码": "P001", "门店编码": "T001",
}]


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def env(monkeypatch):
    calls = {"apply": [], "govern": [], "audit": []}
    monkeypatch.setattr(qe.source_reader, "read_roster_rows",
                        lambda *a, **k: [dict(r) for r in ROWS])
    monkeypatch.setattr(qe.quick_write, "apply_changes",
                        lambda changes, source: calls["apply"].append(changes) or
                        {"ok": True, "backup_path": "bak.xlsx", "error": ""})
    monkeypatch.setattr(qe, "run_governance",
                        lambda trigger, source_path=None: calls["govern"].append(trigger) or (True, "治理成功"))
    monkeypatch.setattr(auto_ingest, "_audit_quick_records",
                        lambda recs, voucher_note="": calls["audit"].append((recs, voucher_note)))
    return calls


def test_edited_records_are_recomputed_and_written(client, env):
    """前端改后的字段必须写入：确认的是编辑后的 records，不是预览阶段的旧 new。"""
    payload = {"engine": "RapidOCR", "records": [{
        "姓名": "张三", "手机号": "13800138000", "部门": "新部门",
        "岗位": "专职", "在职状态": "在职", "入职时间": "", "离职时间": ""}]}
    r = client.post("/api/quickentry/confirm", json=payload)
    assert r.status_code == 200 and r.get_json()["ok"] is True
    assert len(env["apply"]) == 1
    ch = env["apply"][0][0]
    assert ch["action"] == "UPDATE" and ch["person_id"] == 2
    assert ch["new"] == {"所在部门": "新部门", "岗位角色": "专职"}
    assert ch["员工姓名"] == "张三" and ch["手机号"] == "13800138000"
    assert env["govern"] == ["quickentry"]
    assert env["audit"], "手动确认也要写快速录入审计批次"
    recs, note = env["audit"][0]
    assert "手动快速录入" in note and recs[0]["engine"] == "RapidOCR"


def test_no_change_skips_write_and_governance(client, env):
    payload = {"records": [{"姓名": "张三", "手机号": "13800138000",
                            "部门": "A", "岗位": "兼职", "在职状态": "在职"}]}
    j = client.post("/api/quickentry/confirm", json=payload).get_json()
    assert j["ok"] is True and "无变化" in j["data"]["governance"]
    assert not env["apply"] and not env["govern"] and not env["audit"]


def test_missing_field_rejected_with_row_number(client, env):
    payload = {"records": [{"姓名": "张三", "手机号": "123"}]}
    r = client.post("/api/quickentry/confirm", json=payload)
    assert r.status_code == 400
    j = r.get_json()
    assert j["ok"] is False and "第1条" in j["data"]["error"]
    assert not env["apply"]


def test_name_or_code_conflict_requires_force(client, env):
    # 手机号命中张三，但截图姓名是李四 → 冲突；未 force 时不写库
    payload = {"records": [{"姓名": "李四", "手机号": "13800138000",
                            "部门": "B", "岗位": "兼职", "在职状态": "在职"}]}
    r = client.post("/api/quickentry/confirm", json=payload)
    assert r.status_code == 409
    j = r.get_json()
    assert j["ok"] is False and j["need_confirm"] is True
    assert j["data"]["conflicts"][0]["conflicts"][0]["字段"] == "员工姓名"
    assert not env["apply"]

    # 用户二次确认（force=true）后才允许覆盖主档
    payload["force"] = True
    j2 = client.post("/api/quickentry/confirm", json=payload).get_json()
    assert j2["ok"] is True and len(env["apply"]) == 1
    assert env["apply"][0][0]["new"]["员工姓名"] == "李四"


def test_unknown_market_blocks_confirm_and_asks_for_mapping(client, env):
    """市场不在映射表 → 不写库，返回 need_mapping 提醒补充映射。"""
    payload = {"records": [{"姓名": "张三", "手机号": "13800138000",
                            "部门": "", "市场": "火星销售部"}]}
    r = client.post("/api/quickentry/confirm", json=payload)
    assert r.status_code == 422
    j = r.get_json()
    assert j["ok"] is False and j["need_mapping"] is True
    assert "火星销售部" in j["msg"]
    assert not env["apply"] and not env["govern"]
