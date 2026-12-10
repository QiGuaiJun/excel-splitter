# -*- coding: utf-8 -*-
"""TDD：一键关系 —— 手机号识别、补列位置、多笔取最近、匹配不到留空、xlsx 输出、分列保持原样。"""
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
    assert cbuf.read().startswith(b"\xef\xbb\xbf")


def test_match_phones_takes_latest_order(monkeypatch):
    """一个手机号多笔订单，取订单创建时间最近那笔的字段。"""
    class FakeConn:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def close(self): pass
        def cursor(self): return self
        def execute(self, sql, args):
            self.rows = [
                {"买家手机号": "13800138000", "健康顾问": "最新顾问", "归属市场": "上海市场", "健康值": 100},
                {"买家手机号": "13800138000", "健康顾问": "旧顾问", "归属市场": "杭州市场", "健康值": 60},
            ]
        def fetchall(self): return self.rows
    monkeypatch.setattr(okr, "get_mw_connection", lambda: FakeConn())
    got = okr.match_phones(["13800138000"])
    assert got["13800138000"]["健康顾问"] == "最新顾问"
    assert got["13800138000"]["健康值"] == 100


# ---------------------------------------------------------------------------
# 新增：分隔符识别（防止整行数据挤进一个单元格）
# ---------------------------------------------------------------------------
def test_read_table_detects_tab_delimiter(tmp_path):
    p = tmp_path / "tab.txt"
    p.write_text("买家姓名\t订单号\t买家手机号\n张三\tE1\t13800138000\n", encoding="utf-8")
    rows = okr.read_table(str(p))
    assert rows[0] == ["买家姓名", "订单号", "买家手机号"]
    assert rows[1] == ["张三", "E1", "13800138000"]


def test_read_table_detects_semicolon_delimiter(tmp_path):
    p = tmp_path / "semi.csv"
    p.write_text("买家姓名;订单号;买家手机号\n张三;E1;13800138000\n", encoding="utf-8")
    rows = okr.read_table(str(p))
    assert rows[0] == ["买家姓名", "订单号", "买家手机号"]
    assert rows[1] == ["张三", "E1", "13800138000"]


def test_read_table_comma_with_quoted_field(tmp_path):
    """带引号的逗号字段不能被切断。"""
    p = tmp_path / "quoted.csv"
    p.write_text('买家姓名,备注,买家手机号\n张三,"上海,浦东",13800138000\n', encoding="utf-8")
    rows = okr.read_table(str(p))
    assert rows[1] == ["张三", "上海,浦东", "13800138000"]


# ---------------------------------------------------------------------------
# 新增：process_file 固定 xlsx 输出 + 源文件名 + 列原样
# ---------------------------------------------------------------------------
def test_process_file_always_xlsx_named_after_source_and_preserves_columns(tmp_path, monkeypatch):
    p = tmp_path / "原始数据.csv"
    p.write_text("买家姓名,订单号,买家手机号\n张三,E1,13800138000\n李四,E2,13900139000\n",
                 encoding="utf-8-sig")
    monkeypatch.setattr(okr, "match_phones", lambda phones: {
        "13800138000": {"健康顾问": "王芳", "归属市场": "上海市场", "健康值": 100}
    })
    buf, stats, name = okr.process_file(str(p))
    assert name == "原始数据.xlsx"
    data = buf.read()
    assert data[:2] == b"PK"

    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    ws = wb.active
    header = [c.value for c in ws[1]]
    assert header == ["健康顾问", "归属市场", "健康值", "买家姓名", "订单号", "买家手机号"]
    row2 = [c.value for c in ws[2]]
    assert row2[:3] == ["王芳", "上海市场", 100]
    assert row2[3:] == ["张三", "E1", "13800138000"]
    row3 = [c.value for c in ws[3]]
    assert row3[:3] == ["", "", ""]
    assert row3[3:] == ["李四", "E2", "13900139000"]
    wb.close()


def test_process_file_xlsx_input_also_xlsx_output(tmp_path, monkeypatch):
    """Excel 输入同样输出 xlsx，且文件名按源文件名。"""
    import xlsxwriter
    p = tmp_path / "月度报表.xlsx"
    wb = xlsxwriter.Workbook(str(p))
    ws = wb.add_worksheet("Sheet1")
    ws.write_row(0, 0, ["买家姓名", "手机号"])
    ws.write_row(1, 0, ["张三", "13800138000"])
    wb.close()
    monkeypatch.setattr(okr, "match_phones", lambda phones: {})
    buf, stats, name = okr.process_file(str(p))
    assert name == "月度报表.xlsx"
    assert buf.read(2) == b"PK"


# ---------------------------------------------------------------------------
# 新增：三层匹配（ads > 花名册 > 小票），健康值按 jfqjg 口径
# ---------------------------------------------------------------------------
def test_health_from_roster_self_purchase():
    """顾问自购号：顾问=号码归属人本人，健康值=100（自购唯一命中）。"""
    matched = [{"姓名": "张家香", "部门": "湖州商务商超", "市场": "湖州商务商超",
                "编码": "P0015021", "门店编码": "T0001674", "角色": "专职",
                "在职状态": "在职", "是否冲突": 0, "冲突原因": "", "人员ID": 1212}]
    got = okr._health_from_roster(matched)
    assert got["健康顾问"] == "张家香"
    assert got["归属市场"] == "湖州商务商超"
    assert got["健康值"] == 100
    assert got["健康值原因"] == "自购唯一命中"


def test_health_from_roster_resigned_self_purchase_is_65():
    """离职顾问自购 = 顾问离职60 + 自购100 → 精确定义65。"""
    matched = [{"姓名": "黄小娟", "部门": "杭州市区商务商超", "市场": "杭州市区商务商超",
                "编码": "P0014106", "门店编码": "T0004175", "角色": "专职",
                "在职状态": "离职", "是否冲突": 0, "冲突原因": "", "人员ID": 649}]
    got = okr._health_from_roster(matched)
    assert got["健康顾问"] == "黄小娟"
    assert got["健康值"] == 65
    assert "顾问离职" in got["健康值原因"]


def test_health_from_ticket_unique_customer():
    """顾客号唯一小票命中 = 85。"""
    t = [{"顾问": "王芳", "市场": "上海市场", "顾问编码": "P1", "门店编码": "T1",
          "提单时间": "2026-12-01 10:00:00"}]
    got = okr._health_from_ticket(t, {}, {}, {}, {})
    assert got["健康顾问"] == "王芳"
    assert got["健康值"] == 85


def test_health_from_ticket_multi_advisor_recent():
    """顾客号多顾问 = 多顾问最近一单70。"""
    t = [{"顾问": "王芳", "市场": "上海市场", "顾问编码": "P1", "门店编码": "T1",
          "提单时间": "2026-12-01 10:00:00"},
         {"顾问": "李娜", "市场": "上海市场", "顾问编码": "P2", "门店编码": "T2",
          "提单时间": "2026-12-05 10:00:00"}]
    got = okr._health_from_ticket(t, {}, {}, {}, {})
    assert got["健康顾问"] == "李娜"  # 最近一单
    assert got["健康值"] == 70


def test_match_phones_ads_wins_over_roster(monkeypatch):
    """三层优先级：ads 命中的号，即使花名册也有，取 ads 的值。"""
    class FakeConn:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def close(self): pass
        def cursor(self): return self
        def execute(self, sql, args):
            if "ads_analysis_result" in sql:
                self.rows = [{"买家手机号": "13800138000", "健康顾问": "ADS顾问",
                              "归属市场": "ADS市场", "健康值": 100,
                              "健康值原因": "自购唯一命中", "订单创建时间": "2026-12-01"}]
            else:
                self.rows = []
        def fetchall(self): return self.rows
    monkeypatch.setattr(okr, "get_mw_connection", lambda: FakeConn())
    got = okr.match_phones(["13800138000"])
    assert got["13800138000"]["健康顾问"] == "ADS顾问"


def test_match_phones_falls_back_to_roster(monkeypatch):
    """ads 无命中 → 花名册反查补上顾问自购号。"""
    class FakeConn:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def close(self): pass
        def cursor(self): return self
        def execute(self, sql, args=None):
            if "ads_analysis_result" in sql:
                self.rows = []
            elif "dim_person_conflict" in sql:
                self.rows = []
            elif "FROM dim_person p" in sql:
                self.rows = [{"id": 1212, "员工姓名": "张家香", "所在部门": "湖州商务商超",
                              "归属市场": "湖州商务商超", "岗位编码": "P0015021",
                              "门店编码": "T0001674", "岗位角色": "专职", "在职状态": "在职",
                              "手机号": "17351657689"}]
            elif "小票别名" in sql:
                self.rows = []
            elif "FROM dim_ticket" in sql:
                self.rows = []
            else:
                self.rows = []
        def fetchall(self): return self.rows
    monkeypatch.setattr(okr, "get_mw_connection", lambda: FakeConn())
    got = okr.match_phones(["17351657689"])
    assert got["17351657689"]["健康顾问"] == "张家香"
    assert got["17351657689"]["归属市场"] == "湖州商务商超"
    assert got["17351657689"]["健康值"] == 100
