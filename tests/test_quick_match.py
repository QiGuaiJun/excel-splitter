# -*- coding: utf-8 -*-
"""手机号优先匹配四态测试。"""
import pytest
from services.quick_match import build_roster_index, match_record

ROWS = [
    {"id": 1, "员工姓名": "张三", "手机号": "13800138000", "归属市场": "上海市场", "岗位角色": "兼职"},
    {"id": 2, "员工姓名": "李四", "手机号": "13900139000", "归属市场": "北京市场", "岗位角色": ""},
    {"id": 3, "员工姓名": "王五", "手机号": "", "归属市场": "上海市场", "岗位角色": ""},
]
IDX = build_roster_index(ROWS)


def test_update_by_phone():
    r = match_record({"姓名": "张三", "手机号": "13800138000", "归属市场": "杭州市场", "missing": []}, IDX)
    assert r["action"] == "UPDATE" and r["person_id"] == 1
    assert r["old"]["归属市场"] == "上海市场" and r["new"]["归属市场"] == "杭州市场"


def test_need_check_by_unique_name():
    r = match_record({"姓名": "李四", "手机号": "13700137000", "missing": []}, IDX)
    assert r["action"] == "NEED_CHECK" and r["person_id"] == 2


def test_new_when_no_match():
    r = match_record({"姓名": "赵六", "手机号": "13600136000", "missing": []}, IDX)
    assert r["action"] == "NEW" and r["person_id"] is None


def test_missing_never_matches():
    r = match_record({"姓名": "", "手机号": "", "missing": ["姓名", "手机号"]}, IDX)
    assert r["action"] == "MISSING"
