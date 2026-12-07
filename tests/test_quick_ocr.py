# -*- coding: utf-8 -*-
"""OCR 回退路径测试：把 rapidocr 的文字行解析成人员记录。
纯函数测试，不依赖 OCR 引擎本身（engine 结果由测试提供）。
"""
import pytest
from services.quick_ocr import (
    group_ocr_lines, parse_group, ocr_lines_to_records, lines_to_pairs,
)

OA_LINES = [
    "健康顾问离职流程", "流程编号", "jkgwlz2026120312200", "发起人", "袁芬芬",
    "申请时间", "2026-12-03 11:27", "所在市场", "宁波OTC部", "门店类型", "其他门店",
    "补岗说明", "离职补岗时间", "促销员编号", "P0009917", "离职促销名称", "杨群飞",
    "身份证号", "330225197507235842", "手机号码", "13566504806", "促销员类型", "专职",
    "终端编号", "T0003001", "终端名称", "三江购物俱乐部股份有限公司象山西周分公司",
    "离职时间", "2026-11-20", "交接人编号", "交接促销名称",
]


def test_lines_to_pairs_split_format():
    """OA表单：标签一行、值一行。"""
    pairs = lines_to_pairs(OA_LINES)
    assert pairs.get("姓名") == "杨群飞"
    assert pairs.get("手机号") == "13566504806"
    assert pairs.get("市场") == "宁波OTC部"
    assert pairs.get("岗位") == "专职"
    assert pairs.get("离职时间") == "2026-11-20"
    # 发起人不是本人，不能当姓名
    assert pairs.get("姓名") != "袁芬芬"


def test_oa_form_to_records():
    """真实OA离职流程 → 解析出1条记录。"""
    recs = ocr_lines_to_records(OA_LINES)
    assert len(recs) == 1
    r = recs[0]
    assert r["姓名"] == "杨群飞"
    assert r["手机号"] == "13566504806"
    assert r["市场"] == "宁波OTC部"
    assert r["岗位"] == "专职"
    assert r["missing"] == []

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
