# -*- coding: utf-8 -*-
"""交差文件构建器单测（无 MySQL/Flask 依赖）。"""
import pytest

from services.delivery import (
    NO_MARKET, DETAIL_COLS, SUMMARY_COLS,
    trim_amount, group_market, build_detail, build_delivery_summary, build_deliverables,
)


def _row(**kw):
    base = dict(健康顾问="倪小妹", 人员编码="P0011783", 归属市场="上海市场",
                订单号="E20261125140836099202145", 商品名称="测试商品",
                订单创建时间="2026-11-25 14:08:37", 买家姓名="倪小妹",
                买家手机号="13812349518", 订单抵用积分数=20,
                订单成交金额=9.90, 购买属性="自购")
    base.update(kw)
    return base


class TestTrimAmount:
    def test_integer(self):
        assert trim_amount(60) == "60"
        assert trim_amount("60.00") == "60"
        assert trim_amount(0) == "0"

    def test_one_decimal(self):
        assert trim_amount(9.90) == "9.9"
        assert trim_amount("9.90") == "9.9"

    def test_two_decimal_round_half_up(self):
        assert trim_amount(9.95) == "10"
        assert trim_amount("9.95") == "10"
        assert trim_amount(9.94) == "9.9"
        assert trim_amount(12.35) == "12.4"

    def test_empty(self):
        # 2026-12-15 裁决第 5 项：金额统一为数值输出，空值输出 "0"
        assert trim_amount(None) == "0"
        assert trim_amount("") == "0"
        assert trim_amount("  ") == "0"
        assert trim_amount("abc") == "0"


class TestGroupMarket:
    def test_normal(self):
        assert group_market(_row()) == "上海市场"
    def test_empty_goes_to_other(self):
        assert group_market(_row(归属市场="")) == NO_MARKET
        assert group_market(_row(归属市场=None)) == NO_MARKET


class TestBuildDetail:
    def test_self_purchase_name_rewrite(self):
        d = build_detail(_row())
        assert d["买家姓名"] == "上海市场-导购-倪小妹"
        assert d["买家手机号"] == "138****9518"
        assert d["商品实际成交金额"] == "9.9"
        assert d["人员编码"] == "P0011783"
    def test_customer_name_kept(self):
        d = build_detail(_row(购买属性="顾客", 买家姓名="冯闯"))
        assert d["买家姓名"] == "冯闯"
    def test_empty_code_stays_empty(self):
        d = build_detail(_row(人员编码=""))
        assert d["人员编码"] == ""
    def test_column_order_stable(self):
        d = build_detail(_row())
        assert list(d.keys()) == DETAIL_COLS


class TestBuildSummary:
    def test_group_and_total(self):
        details = [
            build_detail(_row(健康顾问="倪小妹", 订单号="E1")),
            build_detail(_row(健康顾问="倪小妹", 订单号="E2")),
            build_detail(_row(健康顾问="刘亭亭", 人员编码="", 订单号="E3")),
        ]
        s = build_delivery_summary(details)
        assert s[0]["健康顾问"] == "倪小妹"
        assert s[0]["订单数"] == "2"
        assert s[0]["抵用积分数合计"] == "40"
        assert s[-1]["健康顾问"] == "合计"
        assert s[-1]["订单数"] == "3"
        assert all(list(r.keys()) == SUMMARY_COLS for r in s)


class TestBuildDeliverables:
    def test_splits_by_market_and_groups_empty(self):
        rows = [
            _row(归属市场="上海市场", 订单号="E1"),
            _row(归属市场="上海市场", 订单号="E2"),
            _row(归属市场="", 订单号="E3"),
        ]
        out = build_deliverables(rows)
        assert list(out.keys()) == ["上海市场", NO_MARKET]
        assert len(out["上海市场"]["明细"]) == 2
        assert len(out[NO_MARKET]["明细"]) == 1
        assert out["上海市场"]["汇总"][-1]["订单数"] == "2"

    def test_detail_sorted_by_advisor_attr_goods(self):
        """用户 m09607：明细按 健康顾问→购买属性→商品名称 升序。"""
        rows = [
            _row(健康顾问="张三", 购买属性="顾客", 商品名称="B品", 订单号="E1"),
            _row(健康顾问="李四", 购买属性="自购", 商品名称="A品", 订单号="E2"),
            _row(健康顾问="张三", 购买属性="顾客", 商品名称="A品", 订单号="E3"),
            _row(健康顾问="张三", 购买属性="自购", 商品名称="A品", 订单号="E4"),
        ]
        out = build_deliverables(rows)
        keys = [(d["健康顾问"], d["购买属性"], d["商品名称"])
                for d in out["上海市场"]["明细"]]
        assert keys == sorted(keys)
        assert keys[0] == ("张三", "自购", "A品")
        assert keys[-1] == ("李四", "自购", "A品")


class TestExcelNumericCells:
    def test_delivery_excel_writes_numeric_cells(self, tmp_path):
        import openpyxl
        from api.delivery import _write_one

        rows = [
            _row(订单号="E1", 订单抵用积分数=20, 订单成交金额=9.95),
            _row(订单号="E2", 订单抵用积分数=10, 订单成交金额=9.90),
        ]
        data = build_deliverables(rows)["上海市场"]
        fpath, _ = _write_one(str(tmp_path), data, "上海市场", "1216")
        wb = openpyxl.load_workbook(fpath)
        ws_d = wb["明细"]
        amt_col = DETAIL_COLS.index("商品实际成交金额") + 1
        pts_col = DETAIL_COLS.index("订单抵用积分数") + 1
        assert ws_d.cell(2, amt_col).value == 10
        assert isinstance(ws_d.cell(2, amt_col).value, (int, float))
        assert ws_d.cell(3, amt_col).value == 9.9
        assert isinstance(ws_d.cell(3, amt_col).value, float)
        assert ws_d.cell(2, pts_col).value == 20
        assert isinstance(ws_d.cell(2, pts_col).value, int)

        ws_s = wb["汇总"]
        assert ws_s.cell(2, 2).value == 2
        assert isinstance(ws_s.cell(2, 2).value, int)
        assert ws_s.cell(2, 3).value == 30
        assert isinstance(ws_s.cell(2, 3).value, (int, float))
        assert ws_s.cell(2, 4).value == 19.9
        assert isinstance(ws_s.cell(2, 4).value, float)
