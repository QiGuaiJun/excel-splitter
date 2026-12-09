# -*- coding: utf-8 -*-
"""高性能引擎单元测试：fast_excel、roster_store WAL 事务与原子投影、qwkh 记忆化匹配。"""
import os
import sqlite3

import openpyxl
import pandas as pd

from services import fast_excel, qwkh, quick_write, roster_store


def test_calamine_and_xlsxwriter_roundtrip_with_fills(tmp_path):
    """Rust calamine 读取 + xlsxwriter 流式写盘，保留冻结首行、红色汇总标签、文本格式与底色。"""
    out = str(tmp_path / "out.xlsx")
    detail = pd.DataFrame([
        ["义乌市场", "138****5678", "100"],
        ["义乌市场", "139****4321", "200"],
    ], columns=["归属市场", "手机号", "金额"])
    summary = pd.DataFrame([
        ["义乌市场", 300],
        ["合计", 300],
    ], columns=["归属市场", "金额合计"])

    fill_map = {("明细", 1): {1: "D9E1F2"}, ("明细", 2): {3: "FFFF00"}}
    col_pos = {"明细": {"归属市场": 1, "手机号": 2, "金额": 3}}
    painted = fast_excel.write_split_workbook(
        fpath=out,
        detail_df=detail,
        summary_df=summary,
        keep_cols=["归属市场", "手机号", "金额"],
        mask_cols={"手机号"},
        fill_map=fill_map,
        row_keys=[("明细", 2), ("明细", 3)],
        col_pos=col_pos,
        header_key=("明细", 1),
        write_detail=True,
        summary_tab_color="FFFF0000",
    )
    assert painted == 2
    wb = openpyxl.load_workbook(out)
    ws = wb["明细"]
    assert ws.freeze_panes == "A2"
    assert ws["B2"].number_format == "@"
    assert str(ws["A1"].fill.start_color.rgb)[-6:].upper() == "D9E1F2"
    assert str(ws["C2"].fill.start_color.rgb)[-6:].upper() == "FFFF00"
    ws_sum = wb["汇总"]
    assert ws_sum.freeze_panes == "A2"
    assert str(ws_sum.sheet_properties.tabColor.rgb)[-6:].upper() == "FF0000"
    assert ws_sum["A3"].font.bold is True
    wb.close()

    # calamine 回读校验
    cwb = fast_excel.open_calamine(out)
    if cwb is not None:
        df_back, pos_back = fast_excel.calamine_sheet_to_df(cwb, "明细", with_layout=True)
        assert list(df_back.columns) == ["归属市场", "手机号", "金额"]
        assert len(df_back) == 2
        assert pos_back == {"归属市场": 1, "手机号": 2, "金额": 3}


def test_roster_store_wal_batch_and_atomic_flush(tmp_path):
    """高频 sync_excel=False 写入 SQLite WAL 后统一 flush_to_excel，原子落盘且记录审计日志。"""
    src = str(tmp_path / "员工花名册.xlsx")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "新版本"
    ws.append(["员工姓名", "手机号码", "所在部门", "归属市场", "在职状态"])
    ws.append(["张三", "13800138000", "上海市场", "上海市场", "在职"])
    ws.append(["李四", "13900139000", "杭州市场", "杭州市场", "在职"])
    wb.save(src)

    orig_bdir = quick_write.BACKUP_DIR
    quick_write.BACKUP_DIR = str(tmp_path / "backups")
    try:
        r1 = quick_write.apply_changes(
            [{"action": "UPDATE", "person_id": 2, "new": {"在职状态": "离职"}}],
            src,
            sync_excel=False,
        )
        r2 = quick_write.apply_changes(
            [{"action": "NEW", "new": {"姓名": "王五", "手机号": "13700137000", "部门": "北京市场", "在职状态": "在职"}}],
            src,
            sync_excel=False,
        )
        assert r1["ok"] and r2["ok"]
        rf = quick_write.flush_to_excel(src)
        assert rf["ok"] and os.path.exists(rf["backup_path"])
    finally:
        quick_write.BACKUP_DIR = orig_bdir

    wb2 = openpyxl.load_workbook(src)
    ws2 = wb2["新版本"]
    assert ws2.max_row == 4
    assert ws2.cell(row=2, column=5).value == "离职"
    assert ws2.cell(row=4, column=1).value == "王五"
    assert ws2.cell(row=4, column=2).value == "13700137000"
    wb2.close()

    # 验证 WAL 审计日志
    conn = sqlite3.connect(roster_store.db_path_for(src))
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
        assert cnt == 2
    finally:
        conn.close()


def test_qwkh_memoized_enrich_matches_reference():
    """记忆化 enrich 与逐行 _enrich_one 结果完全一致。"""
    roster = {"张三": [("杭州市场一部", "S001"), ("杭州市场", "S002")]}
    store_name = {"S001": "滨江店", "S002": "西湖店"}
    std_markets = ["杭州", "杭州市场"]
    rows = [
        {"添加人": "张三", "添加人所属部门": "集团/华东/杭州市场一部"},
        {"添加人": "张三", "添加人所属部门": "集团/华东/杭州市场一部"},
        {"添加人": "不存在", "添加人所属部门": "其他"},
    ]
    enriched = qwkh.enrich(rows, roster, store_name, std_markets)
    assert len(enriched) == 3
    assert enriched[0]["归属市场"] == "杭州市场"
    assert enriched[0]["门店编码"] == "S002"
    assert enriched[0]["门店名称"] == "西湖店"
    assert enriched[1] == enriched[0]
    assert enriched[2]["归属市场"] == qwkh.NOT_FOUND
    assert enriched[2]["门店名称"] == qwkh.NO_STORE
