# -*- coding: utf-8 -*-
"""写回员工花名册.xlsx[新版本]：备份 → 更新/追加 → 失败回滚。

person_id 用 xlsx 行号（与 quickentry API 的 roster_index id 一致，首条数据=2）。
"""
import datetime, os, shutil
import openpyxl

BACKUP_DIR = r"D:\ProjectDevelopment\excel-splitter\tmp\quickentry_backups"

# 识别字段(短名) → 花名册 xlsx 表头(长名)。NEW 行必须按此映射写，否则整行空。
FIELD_TO_HEADER = {
    "姓名": "员工姓名", "手机号": "手机号码", "部门": "所在部门",
    "市场": "归属市场", "岗位": "岗位角色", "在职状态": "在职状态",
    "入职时间": "入职时间", "离职时间": "离职时间",
}


def map_to_headers(vals):
    """把识别记录（短名 key）转成 xlsx 表头 key；长名 key 原样保留。"""
    out = {}
    for k, v in (vals or {}).items():
        out[FIELD_TO_HEADER.get(k, k)] = v
    return out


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


class WriteLock:
    """跨进程独占写锁（防止多个 app.py 进程/线程同时写坏花名册 xlsx）。

    Windows 用 msvcrt.locking 对锁文件加锁；持锁期间文件句柄保持打开，
    其他进程 acquire() 会失败（返回 False）。释放时解锁并关闭句柄。
    """
    def __init__(self, lock_path):
        self.lock_path = lock_path
        self._fh = None
        self._locked = False

    def acquire(self):
        try:
            self._fh = open(self.lock_path, "a+b")
            if os.name == "nt":
                import msvcrt
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            self._locked = True
            return True
        except Exception:
            if self._fh:
                try: self._fh.close()
                except Exception: pass
                self._fh = None
            self._locked = False
            return False

    def release(self):
        if not self._locked:
            return
        try:
            if os.name == "nt":
                import msvcrt
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            try: self._fh.close()
            except Exception: pass
            self._fh = None
            self._locked = False

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError("write lock busy")
        return self

    def __exit__(self, *args):
        self.release()


def apply_changes(changes, source_path):
    # 关口0：源文件被 Excel 锁定时直接返回明确提示，不写、不备份、不回滚
    if is_locked(source_path):
        name = os.path.basename(source_path)
        return {"ok": False, "backup_path": "",
                "error": "源文件「%s」正被 Excel 打开（检测到 ~$ 锁文件）。"
                         "请先关闭该 Excel 窗口，再点确认入库。" % name}
    # 关口0.5：跨进程独占写锁——防止两个 app.py 进程/线程同时读改写同一个 xlsx
    # 造成字节交错使文件损坏（BadZipFile）。拿不到锁就明确拒绝，不写不备份。
    lock = WriteLock(source_path + ".write.lock")
    if not lock.acquire():
        return {"ok": False, "backup_path": "",
                "error": "源文件正被另一个录入进程占用写入，本次写入已拒绝以防文件损坏，"
                         "请稍后重试。"}
    try:
        return _apply_changes_locked(changes, source_path)
    finally:
        lock.release()


def _apply_changes_locked(changes, source_path):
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
                for field, val in map_to_headers(ch.get("new") or {}).items():
                    if field in col:
                        ws.cell(row=row, column=col[field], value=val)
            elif action == "NEW":
                # 兼容两种输入：前端已给长名(员工姓名/手机号码) → 直接用；
                # 只给短名(姓名/手机号) → map_to_headers 转成表头名。
                vals = map_to_headers(ch.get("new") or {})
                vals.update(map_to_headers({
                    k: ch.get(k) for k in ("员工姓名", "手机号", "姓名")
                    if ch.get(k)
                }))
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
