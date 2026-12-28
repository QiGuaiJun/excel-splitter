# -*- coding: utf-8 -*-
"""花名册治理的**触发入口**（只做分发，不实现治理）。

治理的完整实现在 `scripts/govern_person.py`（11 份源表合并、人事表在职/离职、
门店/岗位编码、是否多部门/是否信息完整、冲突证据链，共 801 行）。

历史背景：2026-12-11 晚远端推上来一版本文件，内含一个只读「员工花名册[新版本]」
的简化 `run_govern()`（194 行）。它与 scripts/govern_person.py 职责重叠且能力更弱，
一旦被当成治理实现调用，会静默丢掉人事表状态、门店/岗位编码、冲突记录等能力。
合并时（用户拍板「以本地版本为准」）已把简化实现删除，本模块只保留分发职责：
同进程直调或 subprocess 都指向 scripts/govern_person.py。

规则：**不要**在这里重新实现治理逻辑。需要改治理口径请改 scripts/govern_person.py。
"""
import os
import subprocess
import sys
import threading

# sys.path 修正必须放在所有项目内 import 之前。
# 远端 88fe36a 修的正是这个：此前把它写在 `if __name__ == "__main__":` 里，
# 晚于 `from api.paths_config import ...` 执行，导致直接跑本文件报
# `ModuleNotFoundError: No module named 'api'`（已实测复现）。
# 注意：只吸收这一处 sys.path 修复；远端的 167 行简化治理实现不吸收——
# 本模块按用户 2026-12-12 拍板只做分发，治理实现在 scripts/govern_person.py。
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from api.paths_config import BASE_DIR, get_govern_script
from db.memberworkbench import get_mw_connection


def mark_governance_done():
    """治理成功后，把花名册/人事表残留的「待治理」日志翻成「成功」。

    认知审计 A5：本函数原在 api/quickentry.py，但它是纯 service 逻辑（翻 log_sync
    状态），被 services/auto_ingest.py 与 services/roster_watch.py 反向导入，形成
    services→api 环。下沉到本模块后，api/quickentry.py 仅做重导出兼容。

    背景：data-converter 监测到源文件变更后只落「待治理」日志；治理重建主档成功后
    需要回写状态，否则数据采集页一直显示「待重新治理」。治理是全量重建，一次成功
    即覆盖所有待治理项。返回更新条数，异常返回 -1（不阻断入库）。
    """
    try:
        conn = get_mw_connection(use_dict=False)
        conn.autocommit(True)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE log_sync SET 状态='成功', "
                    "错误信息='快速录入后已自动重新治理，人员主档已刷新' "
                    "WHERE 维度类型 IN ('花名册','人事表') AND 状态='待治理'")
                return cur.rowcount
        finally:
            conn.close()
    except Exception:
        return -1


def _run_governance_inprocess(source_path: str | None = None) -> tuple[bool, str]:
    """兜底：子进程被运行环境拒绝（返回非 0 且零输出，如退出码 5）时，在当前进程内跑治理。

    治理脚本本身只用局部连接 + 事务，跑完即关，不把半截事务挂在共享连接上；
    这里仅作为 subprocess 起不来时的最后手段（2026-12-24 实测：被外层沙箱托管的
    python 进程一段时间后再 spawn 子进程会空输出退出码 5，进程内执行正常）。
    """
    import contextlib
    import importlib.util
    import io
    import traceback

    target = get_govern_script()
    spec = importlib.util.spec_from_file_location("_govern_person_inproc", target)
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        old_argv = sys.argv
        buf = io.StringIO()
        argv = [target, "--write"]
        if source_path:
            argv += ["--source", source_path]
        try:
            sys.argv = argv
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                mod.main()
        finally:
            sys.argv = old_argv
        return True, "治理成功(进程内兜底)"
    except Exception as exc:  # noqa: BLE001
        return False, ("进程内治理失败：%s" % traceback.format_exc()[-300:] or str(exc))


_TRIGGER_LOCK = threading.Lock()


def trigger_governance(script_path: str | None = None,
                       source_path: str | None = None) -> tuple[bool, str]:
    """跑一次治理；同一进程内串行（多线程可能同时触发：待治理/企微闭环与自动录入）。"""
    with _TRIGGER_LOCK:
        return _trigger_governance_unlocked(script_path, source_path)


def _trigger_governance_unlocked(script_path: str | None = None,
                                 source_path: str | None = None) -> tuple[bool, str]:
    """跑一次治理（重放 cfg_person_decision）。

    默认目标就是 scripts/govern_person.py，优先走 subprocess：它依赖
    `--write` 的备份/对账/重放三段式，在独立进程里跑才不会把半截事务
    留在 web 进程的连接上。子进程无法启动（非 0 且零输出）时走进程内兜底。
    """
    target = script_path or get_govern_script()
    args = [sys.executable, target, "--write"]
    if source_path:
        args += ["--source", source_path]
    try:
        p = subprocess.run(
            args,
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=600,
            cwd=BASE_DIR,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            # 不给治理子进程分配控制台窗口：否则从 pythonw/无控制台进程触发时会
            # 每次闪出一个黑窗口（2026-12-25 用户反馈黑窗口重复弹出）。
            creationflags=(0x08000000 if os.name == "nt" else 0),
        )
    except Exception as e:
        return False, str(e)[:300]
    if p.returncode == 0:
        return True, "治理成功"
    detail = (p.stderr or p.stdout or "").strip()[-260:] or "无输出"
    if not (p.stdout or "").strip() and not (p.stderr or "").strip():
        ok2, msg2 = _run_governance_inprocess(source_path)
        if ok2:
            return True, msg2
        detail = msg2[-260:]
    try:
        import datetime as _dt
        _log = os.path.join(BASE_DIR, "data", "governance_trigger.log")
        os.makedirs(os.path.dirname(_log), exist_ok=True)
        with open(_log, "a", encoding="utf-8") as _f:
            _f.write("%s rc=%s args=%s cwd=%s out=%r err=%r\n" % (
                _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), p.returncode,
                args, BASE_DIR, (p.stdout or "")[-300:], (p.stderr or "")[-300:]))
    except Exception:
        pass
    return False, "治理失败(退出码 %s)：%s" % (p.returncode, detail)


def run_governance(trigger: str, source_path: str | None = None,
                   mark: bool = True) -> tuple[bool, str]:
    """唯一业务治理入口（2026-12-28 阶段1 统一）。

    quickentry / auto_ingest / roster_watch 只准调用本函数：
      1) trigger_governance() 跑 scripts/govern_person.py --write（子进程 + 兜底）；
      2) mark=True 时把 花名册/人事表 的「待治理」log_sync 翻成「成功」。
    roster_watch 需要自己维护指纹状态机，传 mark=False 后自行调 mark_governance_done。
    """
    ok, msg = trigger_governance(source_path=source_path)
    if not ok:
        return False, "治理失败: " + msg
    if mark:
        try:
            n = mark_governance_done()
            if n >= 0:
                msg = "%s；同步状态更新 %d 条（%s）" % (msg, n, trigger)
        except Exception:
            pass
    return True, msg

def main():
    import argparse
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="触发花名册治理（转调 scripts/govern_person.py）")
    parser.add_argument("--write", action="store_true", help="写入 memberworkbench 并重放判断")
    parser.add_argument("--source", default="", help="可选：指定员工花名册.xlsx 路径")
    args = parser.parse_args()
    if not args.write:
        print("本入口只做分发；干跑请直接执行：python scripts/govern_person.py --dry")
        return
    ok, msg = trigger_governance(source_path=args.source or None)
    print(("OK: " if ok else "FAIL: ") + msg)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
