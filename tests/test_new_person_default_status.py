# -*- coding: utf-8 -*-
"""TDD：新增人员默认在职状态 + 变更卡片合并跨环节重复新增。"""
import datetime
import json
import os
import tempfile

import pytest

from services import roster_store


def test_new_person_defaults_to_zaizhi_when_no_status(tmp_path, monkeypatch):
    """写入 NEW 时若在职状态为空，默认填「在职」（企业微信名片无此栏位）。"""
    xlsx = str(tmp_path / "花名册.xlsx")
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "新版本"
    ws.append(["所在部门", "员工姓名", "手机号码", "门店编码", "岗位编码", "岗位角色", "在职状态"])
    wb.save(xlsx)
    wb.close()

    changes = [{
        "action": "NEW",
        "员工姓名": "何婉仪",
        "手机号": "13629915965",
        "new": {"部门": "综合管培生部", "姓名": "何婉仪", "手机": "13629915965",
                "岗位": "综合管培生"},  # 无在职状态
    }]
    roster_store.commit_changes(changes, xlsx, lambda d: {
        "所在部门": d.get("部门", ""), "员工姓名": d.get("姓名", ""),
        "手机号码": d.get("手机", ""), "岗位角色": d.get("岗位", ""),
        "在职状态": d.get("在职状态", ""),
    })
    dbp = roster_store.db_path_for(xlsx)
    import sqlite3
    conn = sqlite3.connect(dbp)
    try:
        row = conn.execute("SELECT data_json FROM roster_rows").fetchone()
        vals = json.loads(row[0])
    finally:
        conn.close()
    assert vals[6] == "在职", "在职状态为空时应默认填在职，实际：%r" % vals[6]
