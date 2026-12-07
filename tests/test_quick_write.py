# -*- coding: utf-8 -*-
"""源文件写入：备份 + 更新/追加 + 失败回滚。"""
import pytest, openpyxl, os
from services.quick_write import backup_source, apply_changes, is_locked


def _make_src(path):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "新版本"
    ws.append(["员工姓名", "手机号码", "所在部门", "归属市场", "岗位角色", "在职状态"])
    ws.append(["张三", "13800138000", "上海市场", "上海市场", "兼职", "在职"])
    wb.save(path)


def test_backup_source(tmp_path):
    src = str(tmp_path / "员工花名册.xlsx"); _make_src(src)
    b = backup_source(src)
    assert os.path.exists(b) and os.path.getsize(b) > 0


def test_update_and_append(tmp_path):
    src = str(tmp_path / "员工花名册.xlsx"); _make_src(src)
    changes = [
        {"action": "UPDATE", "person_id": 2, "new": {"归属市场": "杭州市场"}},
        {"action": "NEW", "person_id": None,
         "new": {"员工姓名": "李四", "手机号": "13900139000", "归属市场": "北京市场"}},
    ]
    r = apply_changes(changes, src)
    assert r["ok"] and os.path.exists(r["backup_path"])
    wb = openpyxl.load_workbook(src); ws = wb["新版本"]
    assert ws.max_row == 3
    assert ws.cell(row=2, column=4).value == "杭州市场"
    assert ws.cell(row=3, column=1).value == "李四"


def test_new_short_keys_map_to_headers(tmp_path):
    """NEW 记录用识别短名(姓名/手机号/部门/岗位) 时必须正确写入 xlsx 表头，不能整行空。"""
    src = str(tmp_path / "员工花名册.xlsx"); _make_src(src)
    changes = [{"action": "NEW", "person_id": None,
                "new": {"姓名": "黄馨漪", "手机号": "17774071577",
                        "部门": "行政人事部", "岗位": "综合管培生", "在职状态": "在职"}}]
    r = apply_changes(changes, src)
    assert r["ok"], r["error"]
    wb = openpyxl.load_workbook(src); ws = wb["新版本"]
    hdr = [c.value for c in ws[1]]
    row = {h: ws.cell(row=3, column=i + 1).value for i, h in enumerate(hdr)}
    assert row["员工姓名"] == "黄馨漪"
    assert row["手机号码"] == "17774071577"
    assert row["所在部门"] == "行政人事部"
    assert row["岗位角色"] == "综合管培生"
    assert row["在职状态"] == "在职"


def test_lock_file_detected(tmp_path):
    """~$ 锁文件存在时 is_locked=True，且 apply_changes 拒绝写入并给明确提示。"""
    src = str(tmp_path / "员工花名册.xlsx"); _make_src(src)
    lock = str(tmp_path / "~$员工花名册.xlsx")
    with open(lock, "w") as f:
        f.write("")
    assert is_locked(src) is True
    r = apply_changes([{"action": "NEW", "new": {"员工姓名": "X", "手机号": "13800138000"}}], src)
    assert r["ok"] is False
    assert "Excel" in r["error"] and "关闭" in r["error"]
    assert r["backup_path"] == ""   # 未写、未备份


def test_not_locked_when_no_lockfile(tmp_path):
    src = str(tmp_path / "员工花名册.xlsx"); _make_src(src)
    assert is_locked(src) is False
