# -*- coding: utf-8 -*-
"""写回员工花名册.xlsx[新版本]：备份 → 更新/追加 → 失败回滚。

person_id 用 xlsx 行号（与 quickentry API 的 roster_index id 一致，首条数据=2）。
"""
import datetime, os, shutil
import openpyxl

BACKUP_DIR = r"D:\ProjectDevelopment\excel-splitter\tmp\quickentry_backups"


def is_locked(source_path):
    """检测源文件是否被 Excel 独占（有 ~$ 锁文件，或无法独占打开）。"""
    folder, name = os.path.split(source_path)
    if os.path.exists(os.path.join(folder, "~$" + name)):
        return True
    try:
        with open(source_path, "r+b"):
            pass
        # Windows 上 r+b 可能不足，再试独占打开
        import ctypes
        h = ctypes.windll.kernel32.CreateFileW(
            source_path, 0x00000000, 0x00000000, None, 3, 0x00000080, None)
        if h == -1:  # INVALID_HANDLE_VALUE
            return True
        ctypes.windll.kernel32.CloseHandle(h)
        return False
    except (PermissionError, OSError):
        return True


def backup_source(source_path):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    dst = os.path.join(BACKUP_DIR, "员工花名册_%s.xlsx" % stamp)
    shutil.copy2(source_path, dst)
    return dst


def apply_changes(changes, source_path):
    # 关口0：源文件被 Excel 锁定时直接返回明确提示，不写、不备份、不回滚
    if is_locked(source_path):
        name = os.path.basename(source_path)
        return {"ok": False, "backup_path": "",
                "error": "源文件「%s」正被 Excel 打开（检测到 ~$ 锁文件）。"
                         "请先关闭该 Excel 窗口，再点确认入库。" % name}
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
        # 回滚失败不能掩盖原始错误
        try:
            shutil.copy2(backup, source_path)
            rb = ""
        except Exception as e2:
            rb = "（回滚也失败：%s）" % str(e2)[:120]
        return {"ok": False, "backup_path": backup,
                "error": str(e)[:300] + rb}
