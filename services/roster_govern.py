# -*- coding: utf-8 -*-
"""花名册治理正式入口模块（替代原 tmp/_govern_person.py）。

职责：
1. 读取 员工花名册.xlsx[新版本]（经由统一配置中心 api.paths_config.get_roster_file）；
2. 结合 configs/市场映射-扩展.json 归一所在部门/归属市场，生成确定性业务键（SHA1 前 16 位）；
3. 幂等写入 memberworkbench.dim_person / dim_person_phone；
4. 调用 services.person_decision.apply_decisions(cur) 重放全部用户判断记忆。

用法：
    python services/roster_govern.py --write
    python services/roster_govern.py --dry-run
"""
import argparse
import hashlib
import json
import os
import sys

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from api.paths_config import BASE_DIR, MARKET_EXT_CONFIG_PATH, get_roster_file
from db.memberworkbench import get_mw_connection
from services.fast_excel import _cell_to_str, read_rows_fast
from services.person_decision import apply_decisions


SHEET_NAME = "新版本"


def _load_market_map() -> dict:
    try:
        with open(MARKET_EXT_CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg.get("部门映射", cfg)
    except Exception:
        return {}


def normalize_market(dept: str, market_map: dict) -> str:
    v = (dept or "").strip()
    if not v:
        return ""
    if v in market_map:
        return market_map[v]
    if (v + "部") in market_map:
        return market_map[v + "部"]
    for seg in reversed([s.strip() for s in v.split("/") if s.strip()]):
        if seg in market_map:
            return market_map[seg]
        if (seg + "部") in market_map:
            return market_map[seg + "部"]
    return "职能部门"


def make_biz_key(name: str, phone: str, hire_date: str = "", source: str = "员工花名册") -> str:
    raw = f"{name}|{phone}|{hire_date}|{source}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def run_govern(write: bool = False, source_path: str | None = None) -> dict:
    src = source_path or get_roster_file()
    if not os.path.isfile(src):
        raise FileNotFoundError(
            f"未找到花名册源文件：{src}。请在 config/local.json 中配置 paths.roster_file 或 paths.roster_root。"
        )

    raw_rows = read_rows_fast(src, SHEET_NAME, min_row=1)
    if not raw_rows:
        return {"ok": True, "source": src, "loaded": 0, "written": 0, "decisions": {}}

    headers = [_cell_to_str(h) for h in raw_rows[0]]
    market_map = _load_market_map()

    records = []
    for row in raw_rows[1:]:
        d = {h: _cell_to_str(v) for h, v in zip(headers, row) if h}
        name = d.get("员工姓名", "").strip()
        phone = d.get("手机号码", "").strip()
        dept = d.get("所在部门", "").strip()
        role = d.get("岗位角色", "").strip()
        status = d.get("在职状态", "").strip() or "在职"
        if not name:
            continue
        if not phone and not status and not role:
            continue
        mkt = d.get("归属市场", "").strip() or normalize_market(dept, market_map)
        final_dept = mkt if (mkt and mkt != "职能部门") else dept
        is_consultant = 1 if ("顾问" in role or "促销" in role) else 0
        records.append({
            "业务键": make_biz_key(name, phone),
            "员工姓名": name,
            "手机号码": phone,
            "所在部门": final_dept,
            "归属市场": mkt,
            "岗位角色": role,
            "在职状态": status,
            "门店编码": d.get("门店编码", "").strip(),
            "岗位编码": d.get("岗位编码", "").strip(),
            "是否健康顾问": is_consultant,
            "来源表": os.path.basename(src),
        })

    if not write:
        return {"ok": True, "source": src, "loaded": len(records), "written": 0, "dry_run": True}

    conn = get_mw_connection(use_dict=True)
    written = 0
    decision_stat = {}
    try:
        with conn.cursor() as cur:
            for rec in records:
                cur.execute(
                    """
                    INSERT INTO dim_person
                      (业务键, 员工姓名, 所在部门, 归属市场, 岗位角色, 在职状态,
                       门店编码, 岗位编码, 是否健康顾问, 来源表)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON DUPLICATE KEY UPDATE
                      所在部门=VALUES(所在部门),
                      归属市场=VALUES(归属市场),
                      岗位角色=VALUES(岗位角色),
                      在职状态=VALUES(在职状态),
                      门店编码=VALUES(门店编码),
                      岗位编码=VALUES(岗位编码),
                      是否健康顾问=VALUES(是否健康顾问),
                      来源表=VALUES(来源表)
                    """,
                    (
                        rec["业务键"], rec["员工姓名"], rec["所在部门"], rec["归属市场"],
                        rec["岗位角色"], rec["在职状态"], rec["门店编码"], rec["岗位编码"],
                        rec["是否健康顾问"], rec["来源表"],
                    ),
                )
                cur.execute("SELECT id FROM dim_person WHERE 业务键=%s", (rec["业务键"],))
                pid = cur.fetchone()["id"]
                if rec["手机号码"]:
                    cur.execute(
                        "INSERT IGNORE INTO dim_person_phone (人员ID, 手机号) VALUES (%s, %s)",
                        (pid, rec["手机号码"]),
                    )
                written += 1

            decision_stat = apply_decisions(cur)
        conn.commit()
    finally:
        conn.close()

    return {
        "ok": True,
        "source": src,
        "loaded": len(records),
        "written": written,
        "decisions": decision_stat,
    }


def trigger_governance(script_path: str | None = None, source_path: str | None = None) -> tuple[bool, str]:
    """统一治理触发入口：默认同进程直调 run_govern(write=True)，外部自定义脚本回退 subprocess。"""
    import subprocess
    from api.paths_config import get_govern_script

    target = script_path or get_govern_script()
    self_path = os.path.abspath(__file__)
    try:
        if os.path.abspath(target) == self_path:
            res = run_govern(write=True, source_path=source_path)
            return True, f"治理成功（入库 {res.get('written', 0)} 人）"
        p = subprocess.run(
            [sys.executable, target, "--write"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=600,
            cwd=BASE_DIR,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        return (True, "治理成功") if p.returncode == 0 else (False, (p.stderr or "")[-300:])
    except Exception as e:
        return False, str(e)[:300]


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="花名册治理并重放用户判断记忆")
    parser.add_argument("--write", action="store_true", help="写入 memberworkbench 并重放判断")
    parser.add_argument("--source", default="", help="可选：指定员工花名册.xlsx 路径")
    args = parser.parse_args()

    res = run_govern(write=args.write, source_path=args.source or None)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == "__main__":
    main()
