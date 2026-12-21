# -*- coding: utf-8 -*-
"""run_analysis() 抽出的辅助函数测试（假 cursor，不碰真实 DB）。

认知审计阶段 2：拆 api/analysis.py::run_analysis() 前先补测试安全网。
"""
import pytest

from api import analysis as A


class FakeCur:
    """记录 execute 的假游标。"""
    def __init__(self):
        self.calls = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        self.calls.append((sql, params))


def _result(order="E001", goods="A品"):
    return {
        "订单号": order, "商品名称": goods, "订单状态": "已完成",
        "订单创建时间": "2026-12-01 10:00:00",
        "买家姓名": "张三", "买家手机号": "138****5678", "收货人提货人": "",
        "收货人手机号": "", "订单抵用积分数": 20,
        "商品实际成交金额": "9.9", "订单成交金额": "9.9",  # DWD 用前者，ADS 用后者
        "一级分类": "测试", "手机号是否脏": 0,
        "健康值": 100, "健康值原因": "自购", "是否人工干预": 0,
        "健康顾问": "顾问甲", "归属市场": "杭州市场", "购买属性": "自购",
        "人员编码": "P001", "商品数量": 1,
    }


def test_write_dwd_rows_deletes_then_inserts():
    """_write_dwd_rows：先删同区间旧数据，再逐行插入，行数正确。"""
    cur = FakeCur()
    rows = [_result("E001"), _result("E002")]
    A._write_dwd_rows(cur, rows, "2026-12-01", "2027-01-01")
    assert any("DELETE FROM dwd_order_cleaned" in sql for sql, _ in cur.calls), "先删旧"
    inserts = [sql for sql, _ in cur.calls if "INSERT INTO dwd_order_cleaned" in sql]
    assert len(inserts) == 2
    assert cur.calls[0][0].startswith("DELETE"), "删除必须在插入前"


def test_write_analysis_results_upserts_all_layers():
    """_write_analysis_results：ADS/DWS 各 upsert 每行，并清理陈旧结论。"""
    cur = FakeCur()
    results = [_result("E001"), _result("E002")]
    A._write_analysis_results(cur, results, "jfqjg", "B001", "2026-12",
                              "2026-12-01", "2027-01-01")
    ads = [sql for sql, _ in cur.calls if "INSERT INTO ads_analysis_result" in sql]
    dws = [sql for sql, _ in cur.calls if "INSERT INTO dws_order_matched" in sql]
    stale = [sql for sql, _ in cur.calls if "DELETE FROM ads_analysis_result" in sql]
    assert len(ads) == 2 and len(dws) == 2
    assert len(stale) == 1, "清理陈旧结论一次"
    assert all("ON DUPLICATE KEY UPDATE" in sql for sql in ads + dws)
