# -*- coding: utf-8 -*-
"""quickentry API 的纯逻辑 build_preview 测试。"""
import pytest
from api.quickentry import build_preview


def test_build_preview_statuses():
    recs = [
        {"姓名": "张三", "手机号": "13800138000", "missing": []},
        {"姓名": "", "手机号": "", "missing": ["姓名", "手机号"]},
    ]
    idx = {
        "by_phone": {"13800138000": 2},
        "by_name": {"张三": [2]},
        "persons": {2: {"id": 2, "员工姓名": "张三", "手机号": "13800138000", "归属市场": "上海市场"}},
    }
    out = build_preview(recs, idx)
    assert out[0]["action"] == "UPDATE" and out[1]["action"] == "MISSING"
