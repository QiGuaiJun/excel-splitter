# -*- coding: utf-8 -*-
"""验证 auto_ingest 的变更追踪埋点：成功/失败都会记，字段级前后值正确。纯 mock 不碰真实库。"""
import pytest
from services import auto_ingest as ai


def test_audit_records_success_update_fields(monkeypatch):
    """更新场景：每个变化字段记一条，含原值→新值。"""
    captured = []
    monkeypatch.setattr("services.roster_audit.start_batch",
                        lambda *a, **k: 99)
    monkeypatch.setattr("services.roster_audit.add_change",
                        lambda *a, **k: captured.append((a, k)))
    ended = []
    monkeypatch.setattr("services.roster_audit.end_batch",
                        lambda *a, **k: ended.append((a, k)))

    records = [{
        "name": "胡冬好", "phone": "13606691942", "action": "UPDATE",
        "new": {"岗位角色": "兼职", "在职状态": "离职"},
        "old": {"岗位角色": "专职", "在职状态": "在职"},
        "result": "成功", "voucher": "shot.png",
    }]
    ai._audit_quick_records(records, voucher_note="测试")

    # 两个字段各一条
    assert len(captured) == 2
    fields = {c[1]["field"] if "field" in c[1] else c[0][4] for c in captured}
    # add_change 位置参数顺序: (bid,name,phone,field,old,new,ctype,result,...)
    pairs = [(c[0][3], c[0][4], c[0][5]) for c in captured]  # (field, old, new)
    assert ("岗位角色", "专职", "兼职") in pairs
    assert ("在职状态", "在职", "离职") in pairs
    assert ended and ended[0][0] == (99,)
    assert ended[0][1]["status"] == "成功"
    assert ended[0][1]["fail"] == 0


def test_audit_records_failure_marked_red(monkeypatch):
    """失败也记一条，结果=失败+原因，批次状态=失败。"""
    captured = []
    monkeypatch.setattr("services.roster_audit.start_batch", lambda *a, **k: 100)
    monkeypatch.setattr("services.roster_audit.add_change",
                        lambda *a, **k: captured.append((a, k)))
    ended = []
    monkeypatch.setattr("services.roster_audit.end_batch",
                        lambda *a, **k: ended.append((a, k)))

    records = [{"name": "", "phone": "", "action": "", "result": "失败",
                "fail_reason": "识别失败: 未识别到记录", "voucher": "bad.png"}]
    ai._audit_quick_records(records, voucher_note="识别阶段")

    assert len(captured) == 1
    a = captured[0][0]
    # add_change 位置参数: bid,name,phone,field,old,new,change_type,result,fail_reason
    assert a[7] == "失败"                 # 结果位
    assert "识别失败" in a[8]             # 失败原因位
    assert ended[0][1]["status"] == "失败"
    assert ended[0][1]["fail"] == 1


def test_audit_records_new_person(monkeypatch):
    """新增场景：一条"整人/新增人员"记录。"""
    captured = []
    monkeypatch.setattr("services.roster_audit.start_batch", lambda *a, **k: 101)
    monkeypatch.setattr("services.roster_audit.add_change",
                        lambda *a, **k: captured.append(a))
    monkeypatch.setattr("services.roster_audit.end_batch", lambda *a, **k: None)
    ai._audit_quick_records([{"name": "新人", "phone": "13900000002",
                              "action": "NEW", "result": "成功", "voucher": "n.png"}])
    assert len(captured) == 1
    # bid,name,phone,field,old,new,ctype,result → field=a[3], new=a[5]
    assert captured[0][3] == "整人" and captured[0][5] == "新增人员"
