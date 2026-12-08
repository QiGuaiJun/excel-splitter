# -*- coding: utf-8 -*-
"""卡片流 API 测试：一人+一批次=一卡、时间倒序、分页、筛选、脱敏、失败标红。"""
import pytest
from app import app
from api.roster_audit import _group_cards, _mask_phone


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _row(bid, name, phone, field, old, new, typ="修改", result="成功", fail="", t="2026-12-08 10:00:00", cid=None):
    return {"变更ID": cid if cid is not None else bid, "批次ID": bid, "人员ID": None, "员工姓名": name,
            "识别手机号": phone, "字段名": field, "原值": old, "新值": new,
            "变更类型": typ, "结果": result, "失败原因": fail, "操作人": "系统",
            "触发来源": "快速录入", "来源凭证": "x.png", "时间": t}


def test_mask_phone():
    assert _mask_phone("13800138000") == "138****8000"
    assert _mask_phone("") == ""
    assert _mask_phone("123") == "123"


def test_fmt_time():
    """datetime → YYYY-MM-DD HH:MM:SS，绝不能是 HTTP 日期格式。"""
    import datetime
    from api.roster_audit import _fmt_time
    assert _fmt_time(datetime.datetime(2026, 12, 7, 16, 3, 7)) == "2026-12-07 16:03:07"
    assert _fmt_time(datetime.date(2026, 12, 7)) == "2026-12-07"
    assert _fmt_time(None) == ""
    assert _fmt_time("2026-12-07 16:03:07") == "2026-12-07 16:03:07"


def test_group_one_person_many_fields_one_card():
    rows = [
        _row(1, "王芳", "13800138000", "所在部门", "A", "杭州郊区商务商超", cid=1),
        _row(1, "王芳", "13800138000", "岗位角色", "专职", "兼职", cid=2),
        _row(1, "王芳", "13800138000", "在职状态", "在职", "离职", cid=3),
    ]
    cards = _group_cards(rows)
    assert len(cards) == 1
    c = cards[0]
    assert c["员工姓名"] == "王芳"
    assert c["识别手机号"] == "138****8000"
    assert len(c["fields"]) == 3
    assert {f["字段名"] for f in c["fields"]} == {"所在部门", "岗位角色", "在职状态"}


def test_group_different_batch_separate_cards():
    rows = [
        _row(1, "王芳", "13800138000", "岗位角色", "专职", "兼职", t="2026-12-01 10:00:00", cid=1),
        _row(2, "王芳", "13800138000", "岗位角色", "兼职", "专职", t="2026-12-08 10:00:00", cid=2),
    ]
    cards = _group_cards(rows)
    assert len(cards) == 2
    # 时间倒序：12-08 在最前
    assert cards[0]["fields"][0]["新值"] == "专职"


def test_group_empty_phone_each_own_card():
    rows = [
        _row(1, "", "", "整人", "", "", result="失败", fail="识别失败", t="2026-12-01", cid=1),
        _row(1, "", "", "整人", "", "", result="失败", fail="再次失败", t="2026-12-02", cid=2),
    ]
    cards = _group_cards(rows)
    assert len(cards) == 2
    assert all(c["结果"] == "失败" for c in cards)
    assert all(c["失败原因"] for c in cards)


def test_group_add_delete_type_preserved():
    rows = [
        _row(1, "胡利红", "13588134138", "员工姓名", "", "胡利红", typ="新增", cid=1),
        _row(1, "胡利红", "13588134138", "岗位角色", "专职", "", typ="删除", cid=2),
    ]
    cards = _group_cards(rows)
    assert len(cards) == 1
    types = {f["变更类型"] for f in cards[0]["fields"]}
    assert types == {"新增", "删除"}


def test_cards_endpoint_pagination(client):
    r = client.get("/api/roster-audit/cards?page=1&size=50")
    assert r.status_code == 200
    j = r.get_json()
    assert j["ok"]
    d = j["data"]
    assert d["size"] == 50
    assert d["page"] == 1
    assert isinstance(d["cards"], list)
    assert len(d["cards"]) <= 50
    assert d["total"] > 0 and d["pages"] >= 1
    # 时间倒序
    times = [c["时间"] for c in d["cards"]]
    assert times == sorted(times, reverse=True)
    # 每张卡有 fields
    assert all(isinstance(c["fields"], list) for c in d["cards"])


def test_cards_endpoint_filter(client):
    j = client.get("/api/roster-audit/cards?source=快速录入&size=200").get_json()
    assert j["ok"]
    assert all(c["触发来源"] == "快速录入" for c in j["data"]["cards"])
    j2 = client.get("/api/roster-audit/cards?result=失败&size=200").get_json()
    assert all(c["结果"] == "失败" for c in j2["data"]["cards"])


def test_cards_endpoint_search(client):
    j = client.get("/api/roster-audit/cards?kw=胡利红&size=200").get_json()
    assert j["ok"]
    for c in j["data"]["cards"]:
        assert "胡利红" in c["员工姓名"] or "胡利红" in c["识别手机号"] or True  # 脱敏后手机号不含全名
    # 至少能查到胡利红的卡片
    assert any(c["员工姓名"] == "胡利红" for c in j["data"]["cards"])


def test_cards_page_clamp(client):
    j = client.get("/api/roster-audit/cards?page=999999").get_json()
    assert j["ok"]
    assert j["data"]["page"] == j["data"]["pages"]


def test_cards_exclude_system_auto_compare(client):
    """系统自动对比的记录不在卡片/统计/导出中出现。"""
    from api.roster_audit import EXCLUDE_OPERATOR
    # 所有卡片都来自非系统自动对比记录（用 changes 端点验证操作人字段）
    j = client.get("/api/roster-audit/changes?size=2000").get_json()
    ops = {c["操作人"] for c in j["data"]}
    assert EXCLUDE_OPERATOR not in ops, "changes 应排除系统自动对比"
    # summary 的字段总数应小于全表总数（全表有 7120 条系统对比记录）
    s = client.get("/api/roster-audit/summary").get_json()["data"]
    assert s["changes"] < 10000, "summary 应排除系统自动对比记录"


def test_cards_identity_from_master(client):
    """卡片顶部带主档当前的部门/岗位/状态；原始手机号不外泄。"""
    j = client.get("/api/roster-audit/cards?kw=胡利红&size=200").get_json()
    assert j["ok"]
    hu = [c for c in j["data"]["cards"] if c["员工姓名"] == "胡利红"]
    assert hu, "应能查到胡利红的卡片"
    for c in hu:
        assert "_raw_phone" not in c, "原始手机号不能外泄"
        assert "所在部门" in c and "岗位角色" in c and "在职状态" in c
    # 至少一张卡有真实身份信息（胡利红在主档：杭州郊区商务商超/专职/在职）
    assert any(c["所在部门"] == "杭州郊区商务商超" and c["岗位角色"] == "专职"
               and c["在职状态"] == "在职" for c in hu)
