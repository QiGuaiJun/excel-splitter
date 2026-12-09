# -*- coding: utf-8 -*-
"""TDD：跨环节重复新增（快速录入+治理脚本）在卡片层合并为一张。"""
from api.roster_audit import _group_cards


def _add_row(bid, cid, source, operator, t, evidence="", new="新增"):
    return {"变更ID": cid, "批次ID": bid, "人员ID": None, "员工姓名": "何婉仪",
            "识别手机号": "13629915965", "字段名": "整人", "原值": "",
            "新值": new, "变更类型": "新增", "结果": "成功", "失败原因": "",
            "操作人": operator, "触发来源": source, "来源凭证": evidence, "时间": t}


def test_duplicate_add_across_sources_merged_into_one_card():
    rows = [
        _add_row(115, 21188, "快速录入", "系统", "2026-12-09 13:53:18", "PixPin_2026-12-09.png", "新增人员"),
        _add_row(114, 21187, "花名册治理", "治理脚本", "2026-12-09 13:53:17", "", "新增"),
    ]
    cards = _group_cards(rows)
    assert len(cards) == 1, "两条新增（快速录入+治理）应合并成一张卡"
    c = cards[0]
    assert c["员工姓名"] == "何婉仪"
    assert c["触发来源"] == "快速录入", "应保留信息更全的快速录入那条"
    assert c["来源凭证"] == "PixPin_2026-12-09.png"
    assert len(c["fields"]) == 1, "fields 里的重复「新增整人」应去重"


def test_two_genuine_add_events_not_merged_when_different_phones():
    r1 = _add_row(115, 21188, "快速录入", "系统", "2026-12-09 13:53:18")
    r1["识别手机号"] = "13629915965"
    r2 = _add_row(114, 21187, "花名册治理", "治理脚本", "2026-12-09 13:53:17")
    r2["识别手机号"] = "15526251358"
    cards = _group_cards([r1, r2])
    assert len(cards) == 2, "不同人（手机号不同）不应合并"
