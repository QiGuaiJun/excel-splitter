# -*- coding: utf-8 -*-
"""OCR 回退路径测试：把 rapidocr 的文字行解析成人员记录。
纯函数测试，不依赖 OCR 引擎本身（engine 结果由测试提供）。
"""
import pytest
from services.quick_ocr import group_ocr_lines, parse_group, ocr_lines_to_records

LINES = [
    "人员变更通知（钉钉）",
    "姓名：张三",
    "手机号：13800138000",
    "部门：上海市场",
    "岗位：兼职",
    "姓名：李四",
    "手机号：13912345678",
    "部门：杭州市场",
    "岗位：专职",
]


def test_group_ocr_lines():
    groups = group_ocr_lines(LINES)
    assert len(groups) == 2
    assert any("姓名：张三" in g for g in groups)
    assert any("姓名：李四" in g for g in groups)


def test_parse_group_fields():
    group = ["姓名：张三", "手机号：13800138000", "部门：上海市场", "岗位：兼职"]
    rec = parse_group(group)
    assert rec["姓名"] == "张三"
    assert rec["手机号"] == "13800138000"
    assert rec["部门"] == "上海市场"
    assert rec["岗位"] == "兼职"


def test_ocr_lines_to_records_full():
    recs = ocr_lines_to_records(LINES)
    assert len(recs) == 2
    assert recs[0]["姓名"] == "张三" and recs[1]["姓名"] == "李四"


def test_ocr_lines_to_records_missing_phone():
    lines = ["姓名：王五", "部门：北京市场"]
    recs = ocr_lines_to_records(lines)
    assert len(recs) == 1
    assert "手机号" in recs[0]["missing"]
