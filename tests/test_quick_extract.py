# -*- coding: utf-8 -*-
"""字段提取与手机号校验测试。"""
import pytest
from services.quick_extract import normalize_record

FIELDS = ["姓名", "手机号", "部门", "市场", "岗位", "在职状态", "入职时间", "离职时间"]


def test_normalize_valid():
    r = normalize_record({"姓名": "张三", "手机号": "13800138000", "部门": "上海市场"})
    assert r["姓名"] == "张三" and r["手机号"] == "13800138000"
    assert r["部门"] == "上海市场" and r["missing"] == []
    for k in FIELDS:
        assert k in r


def test_normalize_missing_required():
    r = normalize_record({"姓名": "张三", "手机号": ""})
    assert r["missing"] == ["手机号"]


def test_normalize_bad_phone():
    r = normalize_record({"姓名": "张三", "手机号": "0579-85835665"})
    assert "手机号" in r["missing"]


def test_normalize_strips_tab_and_space():
    r = normalize_record({"姓名": "  张 三 ", "手机号": " 13800138000\t"})
    assert r["姓名"] == "张三" and r["手机号"] == "13800138000"
