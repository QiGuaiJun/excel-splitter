# -*- coding: utf-8 -*-
"""写回员工花名册.xlsx[新版本]：备份 → 更新/追加 → 失败回滚。

person_id 用 xlsx 行号（与 quickentry API 的 roster_index id 一致，首条数据=2）。
"""
import datetime, logging, os, shutil
import openpyxl

from api.paths_config import QUICKENTRY_BACKUP_DIR

log = logging.getLogger(__name__)
BACKUP_DIR = QUICKENTRY_BACKUP_DIR

# 识别字段(短名) → 花名册 xlsx 表头(长名)。NEW 行必须按此映射写，否则整行空。
FIELD_TO_HEADER = {
    "姓名": "员工姓名", "手机号": "手机号码", "部门": "所在部门",
    "市场": "归属市场", "岗位": "岗位角色", "在职状态": "在职状态",
    "入职时间": "入职时间", "离职时间": "离职时间",
    # 编码（用户 2026-12-18：促销员编号→岗位编码、终端编号→门店编码）
    "岗位编码": "岗位编码", "门店编码": "门店编码",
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
        except Exception as e:
            log.debug("quick_write 锁获取失败(%s): %s", self.lock_path, e)
            if self._fh:
                try:
                    self._fh.close()
                except Exception as ce:
                    log.debug("quick_write 关闭锁句柄失败: %s", ce)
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
            try:
                self._fh.close()
            except Exception as ce:
                log.debug("quick_write 释放锁句柄失败: %s", ce)
            self._fh = None
            self._locked = False

    def __enter__(self):
        if not self.acquire():
            raise RuntimeError("write lock busy")
        return self

    def __exit__(self, *args):
        self.release()


def apply_changes(changes, source_path, sync_excel=True):
    """写入花名册变更。

    默认 sync_excel=True：先以 ACID 事务提交到本地 SQLite WAL 主库，再通过
    xlsxwriter + os.replace 原子投影回 .xlsx（比 openpyxl 全表重写快 ~10x，且杜绝 BadZipFile）。
    高频批量场景可传 sync_excel=False（单次写入 < 1ms），批末统一调用 flush_to_excel(source_path)。
    """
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
        return _apply_changes_locked(changes, source_path, sync_excel=sync_excel)
    finally:
        lock.release()


def flush_to_excel(source_path):
    """将 SQLite WAL 中积攒的变更一次性原子投影回源 Excel 文件。"""
    from services import roster_store
    if is_locked(source_path):
        name = os.path.basename(source_path)
        return {"ok": False, "backup_path": "",
                "error": "源文件「%s」正被 Excel 打开，请先关闭后再导出。" % name}
    lock = WriteLock(source_path + ".write.lock")
    if not lock.acquire():
        return {"ok": False, "backup_path": "", "error": "源文件正被占用写入，请稍后重试。"}
    try:
        backup = backup_source(source_path)
        roster_store.flush_buffer_to_excel(source_path)
        return {"ok": True, "backup_path": backup, "error": ""}
    except Exception as e:
        return {"ok": False, "backup_path": "", "error": str(e)[:300]}
    finally:
        lock.release()


def _apply_changes_locked(changes, source_path, sync_excel=True):
    from services import roster_store

    backup = backup_source(source_path) if sync_excel else ""
    try:
        roster_store.commit_changes(changes, source_path, map_to_headers)
        if sync_excel:
            roster_store.flush_buffer_to_excel(source_path)
        return {"ok": True, "backup_path": backup, "error": ""}
    except Exception as e:
        # 回滚失败不能掩盖原始错误
        rb = ""
        if backup:
            try:
                shutil.copy2(backup, source_path)
            except Exception as e2:
                rb = "（回滚也失败：%s）" % str(e2)[:120]
        return {"ok": False, "backup_path": backup,
                "error": str(e)[:300] + rb}
