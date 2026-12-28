# -*- coding: utf-8 -*-
"""统一源文件解析器 services/source_reader.py 单测（2026-12-28 阶段1）。"""
import openpyxl

from services import source_reader


def _make_roster(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "新版本"
    ws.append(["所在部门", "员工姓名", "手机号码", "门店编码", "岗位编码", "岗位角色", "在职状态"])
    ws.append(["杭州市区商务商超", "张三", "13800000001", "T001", "P001", "专职", "在职"])
    ws.append(["宁波商务商超", "李四", "13800000002", "T002", "P002", "兼职", "离职"])
    ws.append([None, None, None, None, None, None, None])
    wb.save(path)


def test_read_roster_rows_keeps_excel_row_id_and_empty_rows(tmp_path):
    p = tmp_path / "员工花名册.xlsx"
    _make_roster(p)
    rows = source_reader.read_roster_rows(str(p), with_row_id=True)
    # auto_ingest/quickentry 语义：id = Excel 行号（首条数据=2）；尾部空行由底层读取器裁掉
    assert len(rows) == 2
    assert rows[0]["id"] == 2 and rows[0]["员工姓名"] == "张三"
    assert rows[1]["id"] == 3 and rows[1]["员工姓名"] == "李四"


def test_read_roster_dicts_skips_empty_rows_and_strips_headers(tmp_path):
    p = tmp_path / "员工花名册.xlsx"
    _make_roster(p)
    rows = source_reader.read_roster_dicts(str(p))
    assert len(rows) == 2
    assert rows[0]["所在部门"] == "杭州市区商务商超"
    assert "id" not in rows[0]


def test_read_roster_index_maps_name_to_dept_and_store(tmp_path):
    p = tmp_path / "员工花名册.xlsx"
    _make_roster(p)
    idx = source_reader.read_roster_index(str(p))
    assert idx["张三"] == [("杭州市区商务商超", "T001")]
    assert idx["李四"] == [("宁波商务商超", "T002")]


def _make_hr(path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "在职"
    ws.append(["手机号码", "促销员名称", "促销员编码", "市场1", "岗位", "状态", "入职时间"])
    ws.append(["13800000001", "张三", "P001", "杭州", "专职", "在职", "2024-01-01"])
    ws2 = wb.create_sheet("离职")
    ws2.append(["手机号码", "促销员名称", "促销员编码", "市场1", "岗位", "状态", "离职时间"])
    # 离职 sheet 两列反义：促销员名称=编码，促销员编码=姓名
    ws2.append(["13800000002", "P002", "李四", "宁波", "兼职", "离职", "2026-12-01"])
    wb.save(path)


def test_hr_index_swaps_reversed_columns_on_off_sheet(tmp_path):
    p = tmp_path / "健康顾问人事26.12.24.xlsx"
    _make_hr(p)
    on, off = source_reader.hr_index(str(p))
    assert on["13800000001"]["姓名"] == "张三"
    assert on["13800000001"]["编码"] == "P001"
    assert off["13800000002"]["姓名"] == "李四"      # 来自己经纠正的列
    assert off["13800000002"]["编码"] == "P002"
    assert off["13800000002"]["离职时间"] == "2026-12-01"
    raw = source_reader.read_hr_raw(str(p))
    assert len(raw["在职"]) == 1 and len(raw["离职"]) == 1


def test_missing_sheet_returns_empty(tmp_path):
    p = tmp_path / "x.xlsx"
    wb = openpyxl.Workbook(); wb.active.title = "别的"; wb.save(p)
    assert source_reader.read_sheet_dicts(str(p), "不存在") == []
    assert source_reader.read_roster_rows(str(p)) == []
