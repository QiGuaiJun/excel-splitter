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


def trigger_governance(script_path: str | None = None,
                       source_path: str | None = None) -> tuple[bool, str]:
    """跑一次治理（重放 cfg_person_decision）。

    默认目标就是 scripts/govern_person.py，统一走 subprocess：它依赖
    `--write` 的备份/对账/重放三段式，在独立进程里跑才不会把半截事务
    留在 web 进程的连接上。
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
        )
    except Exception as e:
        return False, str(e)[:300]
    if p.returncode == 0:
        return True, "治理成功"
    return False, ((p.stderr or p.stdout or "")[-300:] or "治理失败")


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
