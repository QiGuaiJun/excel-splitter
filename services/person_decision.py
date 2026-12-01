# -*- coding: utf-8 -*-
"""人员判断记忆的「重放」引擎。

作用：`_govern_person.py` 每次重建 dim_person / dim_person_phone / dim_person_conflict 之后，
调用本模块把 `cfg_person_decision` 里记录的用户判断重新执行一遍。

设计要点（用户 m04034 选 A：手机号 + 姓名双键）：
- 识别键：姓名 + 手机号，任一能匹配上才执行；两者都在但冲突时以手机号为准。
- 只增不删：cfg_person_decision 永不随重建清空。
- 所有改动留痕：写 log_person_fix。
"""
from __future__ import annotations

import pymysql


def _n(v):
    return (str(v).strip() if v is not None else "")


def load_decisions(cur):
    """读出全部判断规则，按执行顺序排好。"""
    cur.execute("""
        SELECT id, 规则类型, 识别姓名, 识别手机号, 关联姓名, 关联手机号,
               目标值, 冲突类型, 置信度, 原话, 来源
        FROM cfg_person_decision
        ORDER BY 生效起, id
    """)
    return cur.fetchall()


def _person_ids(cur, name, phone):
    """按 姓名 和/或 手机号 找出人员ID集合。"""
    ids = set()
    if phone:
        cur.execute("SELECT 人员ID FROM dim_person_phone WHERE 手机号=%s", (phone,))
        for r in cur.fetchall():
            ids.add(r["人员ID"])
    if name:
        cur.execute("SELECT id FROM dim_person WHERE 员工姓名=%s", (name,))
        for r in cur.fetchall():
            ids.add(r["id"])
    return ids


def _pick_keep(cur, ids):
    """合并时保留哪一个：在职优先 → 手机号多的优先 → id 小的优先。"""
    if not ids:
        return None
    cur.execute("SELECT id, 在职状态 FROM dim_person WHERE id IN (%s)"
                % ",".join(["%s"] * len(ids)), tuple(ids))
    rows = cur.fetchall()
    def score(r):
        on = 0 if _n(r["在职状态"]) == "在职" else 1
        cur.execute("SELECT COUNT(*) n FROM dim_person_phone WHERE 人员ID=%s", (r["id"],))
        np = cur.fetchone()["n"]
        return (on, -np, r["id"])
    return sorted(rows, key=score)[0]["id"]


def _record(cur, pid, name, phone, field, old, new, reason, source):
    cur.execute("""
        INSERT INTO log_person_fix
          (人员ID,员工姓名,识别手机号,字段名,原值,新值,原因,操作人,来源)
        VALUES (%s,%s,%s,%s,%s,%s,%s,'用户',%s)
    """, (pid, name, phone, field, _n(old)[:255], _n(new)[:255], _n(reason)[:255], _n(source)[:128]))


def _merge_group(cur, ids, keep, reason, source, name, phone):
    """把 ids 里除 keep 之外的人并入 keep。"""
    merged = 0
    for pid in ids:
        if pid == keep:
            continue
        cur.execute("UPDATE dim_person_phone SET 人员ID=%s WHERE 人员ID=%s", (keep, pid))
        cur.execute("UPDATE dim_person_conflict SET 涉及人员ID=%s WHERE 涉及人员ID=%s", (keep, pid))
        cur.execute("SELECT 员工姓名 FROM dim_person WHERE id=%s", (pid,))
        r = cur.fetchone()
        old_name = _n(r["员工姓名"]) if r else ""
        cur.execute("DELETE FROM dim_person WHERE id=%s", (pid,))
        _record(cur, keep, name, phone, "合并", "id=%s(%s)" % (pid, old_name),
                "id=%s" % keep, reason, source)
        merged += 1
    return merged


def apply_decisions(cur, decisions=None, dry=False):
    """重放全部判断规则。返回统计 dict。"""
    if decisions is None:
        decisions = load_decisions(cur)

    stat = {"同名人合并": 0, "号码归属": 0, "定状态": 0, "确认分离": 0, "跳过": 0}

    # ---- 1) 同名人合并 ----
    for d in decisions:
        if d["规则类型"] != "同名人合并":
            continue
        name = _n(d["识别姓名"])
        if not name:
            stat["跳过"] += 1
            continue
        cur.execute("SELECT id FROM dim_person WHERE 员工姓名=%s", (name,))
        ids = [r["id"] for r in cur.fetchall()]
        if len(ids) <= 1:
            stat["跳过"] += 1
            continue
        keep = _pick_keep(cur, ids)
        if dry:
            stat["同名人合并"] += 1
            continue
        stat["同名人合并"] += _merge_group(
            cur, ids, keep, "用户判断：同一人：" + _n(d["原话"]), _n(d["来源"]),
            name, _n(d["识别手机号"]))

    # ---- 2) 号码归属 ----
    for d in decisions:
        if d["规则类型"] != "号码归属":
            continue
        phone = _n(d["识别手机号"])
        target = _n(d["目标值"]) or _n(d["识别姓名"])
        if not phone or not target:
            stat["跳过"] += 1
            continue
        # 目标人（用姓名找）
        cur.execute("SELECT id FROM dim_person WHERE 员工姓名=%s", (target,))
        tids = [r["id"] for r in cur.fetchall()]
        # 号码当前持有者
        cur.execute("SELECT 人员ID FROM dim_person_phone WHERE 手机号=%s", (phone,))
        holder = cur.fetchone()
        if not tids:
            stat["跳过"] += 1
            continue
        if len(tids) > 1:
            keep = _pick_keep(cur, tids)
            if not dry:
                _merge_group(cur, tids, keep, "号码归属附带合并同名：" + _n(d["原话"]),
                             _n(d["来源"]), target, phone)
            tids = [keep]
        tid = tids[0]
        if holder and holder["人员ID"] == tid:
            stat["号码归属"] += 1     # 已正确
            continue
        if dry:
            stat["号码归属"] += 1
            continue
        if holder:
            # 号码从别人名下挪走
            old_pid = holder["人员ID"]
            cur.execute("DELETE FROM dim_person_phone WHERE 手机号=%s", (phone,))
            _record(cur, old_pid, target, phone, "手机号移出", phone, "",
                    "用户判断号码归 %s：" % target + _n(d["原话"]), _n(d["来源"]))
        cur.execute("INSERT INTO dim_person_phone (人员ID,手机号) VALUES (%s,%s)", (tid, phone))
        _record(cur, tid, target, phone, "手机号移入", "", phone,
                "用户判断号码归 %s：" % target + _n(d["原话"]), _n(d["来源"]))
        stat["号码归属"] += 1

    # ---- 3) 定状态 ----
    for d in decisions:
        if d["规则类型"] != "定状态":
            continue
        name = _n(d["识别姓名"])
        phone = _n(d["识别手机号"])
        new = _n(d["目标值"])
        if not new:
            stat["跳过"] += 1
            continue
        ids = _person_ids(cur, name, phone)
        if not ids:
            stat["跳过"] += 1
            continue
        for pid in ids:
            cur.execute("SELECT 在职状态 FROM dim_person WHERE id=%s", (pid,))
            old = _n(cur.fetchone()["在职状态"])
            if old == new:
                continue
            if dry:
                stat["定状态"] += 1
                continue
            cur.execute("UPDATE dim_person SET 在职状态=%s WHERE id=%s", (new, pid))
            if new == "在职":
                cur.execute("UPDATE dim_person SET 离职时间=NULL WHERE id=%s", (pid,))
            _record(cur, pid, name, phone, "在职状态", old, new,
                    "用户判断：" + _n(d["原话"]), _n(d["来源"]))
            stat["定状态"] += 1

    # ---- 4) 确认分离（仅记录，不动数据） ----
    for d in decisions:
        if d["规则类型"] == "确认分离":
            stat["确认分离"] += 1

    return stat
