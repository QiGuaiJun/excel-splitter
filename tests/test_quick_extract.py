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
    assert resolve_dept("上海KA") == "上海市场"   # 2026-12-28 新增别名
    assert resolve_dept("台州市场部") == "台州商务商超"
    # 全角/斜杠分隔也支持
    assert resolve_dept("商务商超领航部/湖州销售部/湖州销售部促销员组") == "湖州商务商超"


def test_resolve_dept_keeps_leaf_department_not_parent_center():
    """营运中心-健康事业部-浙南森山国草处 → 取叶子部门 浙南森山国草处，
    不能被父级「营运中心」在映射表里命中而顶掉（2026-12-28 杨亚炳回归）。"""
    from services.quick_extract import resolve_dept
    assert resolve_dept("营运中心-健康事业部-浙南森山国草处") == "浙南森山国草处"
    assert resolve_dept("商务商超领航部-湖州销售部-促销员组") == "湖州商务商超"


def test_market_mapping_missing_detects_unknown_sales_market_only():
    """识别到映射表里没有的市场要报缺映射；内勤部门（综合管培生部）不报。"""
    from services.quick_extract import market_mapping_missing
    r = {"市场": "火星销售部", "部门": ""}
    assert market_mapping_missing(r) == ["火星销售部"]
    r2 = {"市场": "", "部门": "新星销售部"}
    assert market_mapping_missing(r2) == ["新星销售部"]
    assert market_mapping_missing({"市场": "", "部门": "综合管培生部"}) == []
    assert market_mapping_missing({"市场": "", "部门": "湖州商务商超"}) == []


def test_mapping_cache_hot_reloads_after_file_changed(tmp_path, monkeypatch):
    """用户补完映射表保存后，不重启服务也能立即识别新市场（缓存按 mtime/size 失效）。"""
    import json
    from services import quick_extract
    cfg = tmp_path / "市场映射-扩展.json"
    cfg.write_text(json.dumps({"部门映射": {"上海市场": "上海市场"}}, ensure_ascii=False),
                   encoding="utf-8")
    monkeypatch.setattr(quick_extract, "_market_map_path", lambda: str(cfg))
    quick_extract._MARKET_MAP_CACHE = (None, None)
    assert quick_extract.match_market("火星销售部") == ""
    cfg.write_text(json.dumps({"部门映射": {"上海市场": "上海市场", "火星销售部": "火星市场"}},
                              ensure_ascii=False), encoding="utf-8")
    assert quick_extract.match_market("火星销售部") == "火星市场"
