# -*- coding: utf-8 -*-
"""写回员工花名册.xlsx[新版本]：备份 → 更新/追加 → 失败回滚。

person_id 用 xlsx 行号（与 quickentry API 的 roster_index id 一致，首条数据=2）。
"""
import datetime, os, shutil
import openpyxl

BACKUP_DIR = r"D:\ProjectDevelopment\excel-splitter\tmp\quickentry_backups"


def backup_source(source_path):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dst = os.path.join(BACKUP_DIR, "员工花名册_%s.xlsx" % stamp)
    shutil.copy2(source_path, dst)
    return dst


def apply_changes(changes, source_path):
    backup = backup_source(source_path)
    try:
        wb = openpyxl.load_workbook(source_path)
        ws = wb["新版本"]
        hdr = [c.value for c in ws[1]]
        col = {h: i + 1 for i, h in enumerate(hdr) if h}
        for ch in changes:
            action = ch.get("action")
            if action in ("UPDATE", "NEED_CHECK") and ch.get("person_id"):
                row = int(ch["person_id"])
                for field, val in (ch.get("new") or {}).items():
                    if field in col:
                        ws.cell(row=row, column=col[field], value=val)
            elif action == "NEW":
                vals = ch.get("new") or {}
                ws.append([vals.get(h, "") for h in hdr])
        wb.save(source_path)
        return {"ok": True, "backup_path": backup, "error": ""}
    except Exception as e:
        shutil.copy2(backup, source_path)   # 回滚
        return {"ok": False, "backup_path": backup, "error": str(e)[:300]}
