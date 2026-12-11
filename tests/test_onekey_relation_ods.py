# -*- coding: utf-8 -*-
"""一键关系改读库（2026-12-11）· 单测。

口径来源（用户 m13802/m13804/m13806/m13740）：
- 数据源 = ods_youzan_order 全部订单，不过滤状态/品类、不清洗；
- 结果写独立表 ads_onekey_relation_result（与 ads_analysis_result 隔离）；
- 一行 = 一笔订单商品行；匹配不到的订单行**也要保留**（三列留空、健康值 0）。

这里用纯函数测试（不连库）：load_ods_orders 的 SQL 只做结构断言，
build_result_rows / _purchase_attr / _phones_of_order 用内存数据驱动。
"""
import os
import sys

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from services import onekey_relation as okr  # noqa: E402


def _order(**kw):
    """构造一笔 ods 订单行（只填测试关心的列）。"""
    base = {
        "订单号": "E1",
        "商品名称": "【积分当钱花】森山雨伞1把",
        "订单状态": "已完成",
        "订单创建时间": "2026-06-19 12:36:16",
        "买家姓名": "王元花",
        "买家手机号": "\t17767168480",
        "收货人手机号": "13900000000",
        "订单抵用积分数": 10,
        "商品实际成交金额": 0,
        "商品数量": "1.0",
        "订单商品总件数": "1.0",
    }
    base.update(kw)
    return base


def test_phones_of_order_prefers_buyer_then_receiver():
    """候选号：买家优先，收货人次之，去重保序。"""
    rec = _order(买家手机号="13800138000", 收货人手机号="13900139000")
    assert okr._phones_of_order(rec) == ["13800138000", "13900139000"]


def test_phones_of_order_ignores_tab_and_blank():
    """tab 前缀不影响识别；空列不产生候选。"""
    rec = _order(买家手机号="\t13800138000", 收货人手机号="")
    assert okr._phones_of_order(rec) == ["13800138000"]


def test_build_result_rows_keeps_unmatched_order():
    """匹配不到的订单行必须保留（用户口径：不过滤），三列留空、健康值 0。"""
    rows = okr.build_result_rows([_order()], matched={}, batch_no="B1")
    assert len(rows) == 1
    r = rows[0]
    assert r["订单号"] == "E1"
    assert r["健康顾问"] == ""
    assert r["归属市场"] == ""
    assert r["健康值"] == 0
    assert r["健康值原因"] == "无法归属"
    assert r["来源手机号"] == ""
    assert r["匹配层"] == ""


def test_build_result_rows_fills_matched_and_source_phone():
    """命中时：三列落库，并记下命中的那个号与匹配层。"""
    matched = {"17767168480": {"健康顾问": "王元花", "归属市场": "杭州市区商务商超",
                               "健康值": 100, "健康值原因": "自购唯一命中",
                               "匹配层": "花名册"}}
    rows = okr.build_result_rows([_order()], matched, batch_no="B2")
    r = rows[0]
    assert (r["健康顾问"], r["归属市场"], r["健康值"]) == ("王元花", "杭州市区商务商超", 100)
    assert r["来源手机号"] == "17767168480"
    assert r["匹配层"] == "花名册"
    assert r["批次号"] == "B2"


def test_build_result_rows_falls_back_to_receiver_phone():
    """买家号匹配不到时，用收货人号匹配（不是直接留空）。"""
    matched = {"13900139000": {"健康顾问": "李四", "归属市场": "宁波OTC",
                               "健康值": 85, "健康值原因": "顾客小票唯一命中",
                               "匹配层": "小票"}}
    rec = _order(买家手机号="13800000000", 收货人手机号="13900139000")
    rows = okr.build_result_rows([rec], matched, batch_no="B3")
    assert rows[0]["健康顾问"] == "李四"
    assert rows[0]["来源手机号"] == "13900139000"


def test_build_result_rows_keeps_every_order_line():
    """一单多商品 = 多行，不合并（ods 明细逐行保留）。"""
    orders = [_order(商品名称="A"), _order(商品名称="B")]
    rows = okr.build_result_rows(orders, {}, batch_no="B4")
    assert len(rows) == 2
    assert [r["商品名称"] for r in rows] == ["A", "B"]


def test_purchase_attr_roster_is_self_buy():
    """购买属性：花名册层=自购，其余（ads/小票）=顾客，未命中留空。"""
    assert okr._purchase_attr({"匹配层": "花名册"}) == "自购"
    assert okr._purchase_attr({"匹配层": "小票"}) == "顾客"
    assert okr._purchase_attr({"匹配层": "ads"}) == "顾客"
    assert okr._purchase_attr(None) == ""


def test_result_row_has_every_insert_column():
    """组装出的行必须覆盖 INSERT 用到的全部字段（少一个就整批写库失败）。"""
    import re
    cols = set(re.findall(r"%\((\w+)\)s", okr.INSERT_SQL))
    rows = okr.build_result_rows([_order()], {}, batch_no="B5")
    assert cols <= set(rows[0]), "缺少字段: %s" % (cols - set(rows[0]))


def test_ods_select_only_uses_ods_phone_columns():
    """读库只取 ods 里真实存在的两列手机号（分销员/专属导购两列没入库）。"""
    assert "买家手机号" in okr.ODS_SELECT
    assert "收货人手机号" in okr.ODS_SELECT
    assert "分销员手机号" not in okr.ODS_SELECT
    assert "专属导购手机号" not in okr.ODS_SELECT


def test_ods_select_is_unfiltered():
    """用户口径：全部订单不过滤 → SQL 里不能出现状态/品类过滤条件。"""
    sql = " ".join(okr.ODS_SELECT.split())
    assert "WHERE" not in sql.upper(), "读库 SQL 不应带 WHERE 过滤: %s" % sql


# ---------------------------------------------------------------------------
# 下载明细字段必须与积分加钱购的输出字段统一（用户 2026-12-11）
# ---------------------------------------------------------------------------
def test_export_columns_match_jfqjg_output():
    """一键关系下载明细的列 = 积分加钱购 OUTPUT_COLUMNS，同序同名同数量。"""
    from api.analysis import OUTPUT_COLUMNS

    assert [h for h, _ in okr.EXPORT_COLUMNS] == OUTPUT_COLUMNS


def test_export_amount_column_uses_jfqjg_name():
    """金额列对外叫「商品实际成交金额」（jfqjg 口径），源字段是库里的 订单成交金额。"""
    mapping = dict(okr.EXPORT_COLUMNS)
    assert mapping["商品实际成交金额"] == "订单成交金额"


def test_export_does_not_leak_extra_columns():
    """不能多出 jfqjg 没有的列（订单状态/匹配层/来源手机号等仅内部追溯）。"""
    from api.analysis import OUTPUT_COLUMNS

    extra = set(h for h, _ in okr.EXPORT_COLUMNS) - set(OUTPUT_COLUMNS)
    assert extra == set(), "下载多出了列: %s" % extra
