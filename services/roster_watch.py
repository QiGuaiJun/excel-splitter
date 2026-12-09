# -*- coding: utf-8 -*-
"""待治理自动处理：data-converter 检测到花名册/人事表被人工改（落「待治理」日志），
本模块等文件稳定后自动跑一次治理（重放判断记忆），成功后把待治理翻成成功。

触发链：data-converter 检测变更 → log_sync 状态='待治理' → 本模块 tick →
        _govern_person.py --write（重放 cfg_person_decision）→ mark_governance_done → 日志留痕。

设计要点（用户 2026-12-09 拍板）：
- 触发信号用 data-converter 已有的「待治理」，不重复造检测。
- 等文件稳定（修改时间 30 秒不变 + 无 ~$ 锁文件）再跑，避免连续保存重复跑/读半截文件。
- 指纹去重：同一批待治理只跑一次治理；治理成功但翻状态失败时下一轮只补翻状态。
- 治理失败保持待治理，下一轮重试；同一指纹失败日志只记一次（不刷屏）。
"""
import datetime
import json
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8")

GOVERN = r"D:\ProjectDevelopment\excel-splitter\tmp\_govern_person.py"
PY = sys.executable
DB = dict(host="127.0.0.1", port=3306, user="root", password="123456",
          database="memberworkbench", charset="utf8mb4")
STABLE_SECONDS = 30
STATE_FILE = r"D:\ProjectDevelopment\excel-splitter\data\roster_watch_state.json"


def _conn():
    import pymysql
    return pymysql.connect(cursorclass=pymysql.cursors.DictCursor, **DB)


def check_pending():
    """返回待治理的 log_sync id 列表（花名册/人事表）。"""
    try:
        c = _conn()
        try:
            with c.cursor() as cur:
                cur.execute("SELECT id FROM log_sync WHERE 维度类型 IN ('花名册','人事表') "
                            "AND 状态='待治理' ORDER BY id")
                return [r["id"] for r in cur.fetchall()]
        finally:
            c.close()
    except Exception:
        return []


def _source_path():
    try:
        cfg = json.load(open(r"D:\ProjectDevelopment\源目录配置.json", encoding="utf-8"))
        root = cfg.get("根目录", r"D:\工作\森宇\资源文件\人员花名册")
        sub = cfg.get("主表目录", "")
        cand = os.path.join(root, sub, "员工花名册.xlsx") if sub else ""
        if cand and os.path.exists(cand):
            return cand
        return os.path.join(root, "员工花名册.xlsx")
    except Exception:
        return r"D:\工作\森宇\资源文件\人员花名册\员工花名册.xlsx"


def _is_stable(src, now=None):
    """文件修改时间已过 STABLE_SECONDS 且无 ~$ 锁文件。now 可注入（测试用）。"""
    try:
        if os.path.exists(os.path.join(os.path.dirname(src), "~$" + os.path.basename(src))):
            return False
        now = now if now is not None else datetime.datetime.now().timestamp()
        return (now - os.path.getmtime(src)) >= STABLE_SECONDS
    except Exception:
        return False


def run_governance():
    """跑一次治理（重放判断记忆）。返回 (ok, msg)。"""
    try:
        p = subprocess.run([PY, GOVERN, "--write"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600,
                           cwd=r"D:\ProjectDevelopment\excel-splitter",
                           env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        return (True, "治理成功") if p.returncode == 0 else (False, (p.stderr or "")[-300:])
    except Exception as e:
        return False, str(e)[:300]


def mark_done():
    """把花名册/人事表待治理翻成成功。返回条数，异常 -1。"""
    from api.quickentry import mark_governance_done
    return mark_governance_done()


def log_batch(ids, msg):
    """写一条治理批次留痕（失败不影响主流程）。"""
    try:
        c = _conn()
        try:
            with c.cursor() as cur:
                cur.execute(
                    "INSERT INTO log_roster_batch (触发来源,开始时间,结束时间,状态,处理总数,成功数,失败数,摘要,来源凭证) "
                    "VALUES (%s,NOW(),NOW(),%s,%s,%s,0,%s,%s)",
                    ("待治理自动处理", "成功", len(ids), len(ids), msg, "花名册/人事表"),
                )
            c.commit()
        finally:
            c.close()
    except Exception:
        pass


def load_state(path=None):
    path = path or STATE_FILE
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return {}


def save_state(st, path=None):
    path = path or STATE_FILE
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(st, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    except Exception:
        pass


def tick(src=None, state_path=None, now=None):
    """单轮。src/state_path/now 可注入（测试用）。返回 status dict。"""
    src = src or _source_path()
    now = now if now is not None else datetime.datetime.now().timestamp()
    ids = check_pending()
    if not ids:
        return {"status": "idle"}

    st = load_state(state_path)
    fp = "|".join(str(i) for i in ids)

    # 治理成功但翻状态失败：同一指纹下一轮只补翻状态，不重跑治理
    if st.get("governed_fp") == fp and st.get("mark_pending"):
        n = mark_done()
        if n >= 0:
            st["mark_pending"] = False
            save_state(st, state_path)
            log_batch(ids, "待治理自动处理：补翻同步状态 %d 条" % n)
        return {"status": "governed_again", "ids": ids}

    if st.get("governed_fp") == fp and not st.get("mark_pending"):
        return {"status": "idle", "ids": ids}   # 已处理，等 mark_done 真正翻状态

    if not _is_stable(src, now):
        return {"status": "waiting", "ids": ids}

    ok, msg = run_governance()
    if not ok:
        if st.get("failed_fp") != fp:
            log_batch(ids, "待治理自动处理失败：%s" % msg)
            st["failed_fp"] = fp
            save_state(st, state_path)
        return {"status": "failed", "ids": ids, "error": msg}

    n = mark_done()
    st = {"governed_fp": fp, "mark_pending": n < 0}
    save_state(st, state_path)
    log_batch(ids, "待治理自动处理：治理成功，同步状态更新 %d 条" % (n if n >= 0 else 0))
    return {"status": "governed", "ids": ids, "marked": n}
