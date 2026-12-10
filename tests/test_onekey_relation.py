# -*- coding: utf-8 -*-
"""TDD：一键关系 —— 手机号识别、补列位置、多笔取最近、匹配不到留空、双格式。"""
import io
import os

import pytest

from services import onekey_relation as okr


def test_find_phones_in_row_name_column_mixed():
    """「买家姓名」列里混着的手机号也要抓；一列多个也能抓全。"""
    row = ["张三", "买家 13800138000 / 13900139000", "订单E123"]
    assert okr.find_phones_in_row(row) == ["13800138000", "13900139000"]


def test_find_phones_rejects_12_digits_and_landline():
    """12位连续数字、座机号不算手机号。"""
    assert okr.find_phones_in_row(["138001380000", "010-12345678", "12345678901"]) == []


def test_augment_rows_puts_cols_leftmost_and_keeps_originals():
    rows = [["买家姓名", "订单号"], ["张三", "E1"], ["李四", "E2"]]
    matched = {"13800138000": {"健康顾问": "王芳", "归属市场": "上海市场", "健康值": 100}}
    rows[1].append("13800138000")
    header, new_rows, stats = okr.augment_rows(rows, matched)
    assert header[:3] == ["健康顾问", "归属市场", "健康值"]
    assert header[3:] == ["买家姓名", "订单号"]
    assert new_rows[0][:3] == ["王芳", "上海市场", 100]
    assert new_rows[0][3:] == ["张三", "E1", "13800138000"]
    assert stats == {"rows": 2, "matched": 1, "not_found": 1}


def test_augment_first_matchable_phone_wins():
    """一行多个手机号：取第一个能匹配到库的，不展开多行。"""
    rows = [["买家姓名", "备用手机"],
            ["13800138000", "13900139000"]]
    matched = {"13900139000": {"健康顾问": "李四", "归属市场": "杭州市场", "健康值": 85}}
    header, new_rows, stats = okr.augment_rows(rows, matched)
    assert len(new_rows) == 1
    assert new_rows[0][:3] == ["李四", "杭州市场", 85]


def test_augment_is_idempotent_on_header():
    """表头已含新列时不重复添加。"""
    rows = [["健康顾问", "归属市场", "健康值", "订单号"], ["王芳", "上海市场", 100, "E1"]]
    header, new_rows, stats = okr.augment_rows(rows, {})
    assert header[:3] == ["健康顾问", "归属市场", "健康值"]
    assert len(header) == 4


def test_write_xlsx_and_csv_roundtrip(tmp_path):
    header = ["健康顾问", "归属市场", "健康值", "订单号"]
    rows = [["王芳", "上海市场", 100, "E1"]]
    xbuf = okr.write_xlsx(header, rows)
    assert xbuf.read(2) == b"PK"
    cbuf = okr.write_csv(header, rows)
    assert cbuf.read() .startswith(b"\xef\xbb\xbf")


def test_match_phones_takes_latest_order(monkeypatch):
    """一个手机号多笔订单，取订单创建时间最近那笔的字段。"""
    class FakeConn:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def close(self): pass
        def cursor(self): return self
        def execute(self, sql, args):
            # 模拟 ORDER BY 订单创建时间 DESC 的结果
            self.rows = [
                {"买家手机号": "13800138000", "健康顾问": "最新顾问", "归属市场": "上海市场", "健康值": 100},
                {"买家手机号": "13800138000", "健康顾问": "旧顾问", "归属市场": "杭州市场", "健康值": 60},
            ]
        def fetchall(self): return self.rows
    monkeypatch.setattr(okr, "get_mw_connection", lambda: FakeConn())
    got = okr.match_phones(["13800138000"])
    assert got["13800138000"]["健康顾问"] == "最新顾问"
    assert got["13800138000"]["健康值"] == 100
