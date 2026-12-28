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


def test_resolve_dept_market_path_not_truncated_to_team():
    """钉钉/企微长部门路径要解析到标准市场，不能只取最后一段（童美凤 2026-12-28）。"""
    from services.quick_extract import resolve_dept
    assert resolve_dept("商务商超领航部-湖州销售部-湖州销售部促销员组") == "湖州商务商超"
    assert resolve_dept("湖州销售部促销员组") == "湖州商务商超"
    # 认不出标准市场的纯部门路径仍取最后一段（既有行为）
    assert resolve_dept("浙江森山生物科技有限公司-事业中心-综合管培生部") == "综合管培生部"
    assert resolve_dept("上海市场") == "上海市场"
    assert resolve_dept("上海KA") == "上海KA"
    # 全角/斜杠分隔也支持
    assert resolve_dept("商务商超领航部/湖州销售部/湖州销售部促销员组") == "湖州商务商超"


def test_resolve_dept_market_path_not_truncated_to_team():
    """钉钉/企微长部门路径要解析到标准市场，不能只取最后一段（童美凤 2026-12-28）。"""
    from services.quick_extract import resolve_dept
    assert resolve_dept("商务商超领航部-湖州销售部-湖州销售部促销员组") == "湖州商务商超"
    assert resolve_dept("湖州销售部促销员组") == "湖州商务商超"
    # 认不出标准市场的纯部门路径仍取最后一段（既有行为）
    assert resolve_dept("浙江森山生物科技有限公司-事业中心-综合管培生部") == "综合管培生部"
    assert resolve_dept("上海市场") == "上海市场"
    assert resolve_dept("上海KA") == "上海KA"
    # 全角/斜杠分隔也支持
    assert resolve_dept("商务商超领航部/湖州销售部/湖州销售部促销员组") == "湖州商务商超"


def test_resolve_dept_keeps_leaf_department_not_parent_center():
    """营运中心-健康事业部-浙南森山国草处 → 取叶子部门 浙南森山国草处，
    不能被父级「营运中心」在映射表里命中而顶掉（2026-12-28 杨亚炳回归）。"""
    from services.quick_extract import resolve_dept
    assert resolve_dept("营运中心-健康事业部-浙南森山国草处") == "浙南森山国草处"
    assert resolve_dept("商务商超领航部-湖州销售部-促销员组") == "湖州商务商超"


def test_resolve_dept_keeps_leaf_department_not_parent_center():
    """营运中心-健康事业部-浙南森山国草处 → 取叶子部门 浙南森山国草处，
    不能被父级「营运中心」在映射表里命中而顶掉（2026-12-28 杨亚炳回归）。"""
    from services.quick_extract import resolve_dept
    assert resolve_dept("营运中心-健康事业部-浙南森山国草处") == "浙南森山国草处"
    assert resolve_dept("商务商超领航部-湖州销售部-促销员组") == "湖州商务商超"
