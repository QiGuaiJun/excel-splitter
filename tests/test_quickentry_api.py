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


def test_mark_governance_done_exists_and_safe(monkeypatch):
    """治理成功后回写同步状态的函数存在且异常安全（DB 不可用时返回 -1，不抛）。"""
    from api.quickentry import mark_governance_done
    # 不真的连库：monkeypatch pymysql.connect 抛异常，应返回 -1 而非抛
    import api.quickentry as qe
    import pymysql
    def boom(*a, **kw):
        raise RuntimeError("no db")
    monkeypatch.setattr(pymysql, "connect", boom)
    assert mark_governance_done() == -1
