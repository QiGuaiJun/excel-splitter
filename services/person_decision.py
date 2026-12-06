# -*- coding: utf-8 -*-
"""人员判断记忆的「重放」引擎。

作用：`_govern_person.py` 每次重建 dim_person / dim_person_phone / dim_person_conflict 之后，
调用本模块把 `cfg_person_decision` 里记录的用户判断重新执行一遍。

设计要点（用户 m04034 选 A：手机号 + 姓名双键）：
- 识别键：姓名 + 手机号，任一能匹配上才执行；两者都在但冲突时以手机号为准。
- 只增不删：cfg_person_decision 永不随重建清空。
- 所有改动留痕：写 log_person_fix。

【项目规则】详见 docs/项目规则-花名册治理.md。新增规则类型前必读，尤其：
  规则1 用户判断只能以规则形式入库，禁止一次性脚本直接 UPDATE；
  规则2 写库前 dry-run + 对账 + 备份三关口；
  规则4 宁可留空不可猜补（"没被占用"≠"属于此人"）；
  规则5 二次重放=0 + 备份 + 单测。
"""
from __future__ import annotations

import json as _json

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

    stat = {"同名人合并": 0, "同号合并": 0, "号码归属": 0, "号码作废": 0, "定状态": 0,
            "定市场": 0, "按票补岗": 0, "确认分离": 0, "补人并归属": 0, "跳过": 0}

    # ---- 1) 同名人合并 ----
    for d in decisions:
        if d["规则类型"] != "同名人合并":
            continue
        name = _n(d["识别姓名"])
        if not name:
            stat["跳过"] += 1
            continue
        cur.execute("SELECT id, 归属市场, 所在部门 FROM dim_person WHERE 员工姓名=%s", (name,))
        rows = cur.fetchall()
        ids = [r["id"] for r in rows]
        if len(ids) <= 1:
            stat["跳过"] += 1
            continue

        mode = _n(d["目标值"])
        if mode == "按市场":
            # 「按相同市场合并」/「上海市场为一人」：同名记录按市场分组，组内合并
            groups = {}
            for r in rows:
                mk = _n(r["归属市场"]) or _n(r["所在部门"])
                groups.setdefault(mk, []).append(r["id"])
            for mk, gids in groups.items():
                if len(gids) <= 1:
                    continue
                keep = _pick_keep(cur, gids)
                if dry:
                    stat["同名人合并"] += 1
                    continue
                stat["同名人合并"] += _merge_group(
                    cur, gids, keep,
                    "用户判断：同一市场合并（%s）：" % mk + _n(d["原话"]),
                    _n(d["来源"]), name, _n(d["识别手机号"]))
            continue

        keep = _pick_keep(cur, ids)
        if dry:
            stat["同名人合并"] += 1
            continue
        stat["同名人合并"] += _merge_group(
            cur, ids, keep, "用户判断：同一人：" + _n(d["原话"]), _n(d["来源"]),
            name, _n(d["识别手机号"]))

    # ---- 1.5) 同号合并（「为同一人」：两个人其实是同一个人，名字写法不同）----
    for d in decisions:
        if d["规则类型"] != "同号合并":
            continue
        name = _n(d["识别姓名"])
        other = _n(d["关联姓名"])
        phone = _n(d["识别手机号"])
        target = _n(d["目标值"]) or name
        if not name or not other or name == other:
            stat["跳过"] += 1
            continue
        ids = []
        for nm in {name, other}:
            cur.execute("SELECT id FROM dim_person WHERE 员工姓名=%s", (nm,))
            ids.extend(r["id"] for r in cur.fetchall())
        ids = list(dict.fromkeys(ids))
        if not ids:
            stat["跳过"] += 1
            continue
        # 防误伤：只有当「这个姓名本身在库里有多个同名的人」时，才需要把该姓名一侧收窄到
        # 「持有本规则手机号的那条」；姓名唯一的一侧全部保留。
        #   · 李敏有 3 条（669 市区 / 670 上海 / 671 上海），用户只判「李敏 / 李敏-杭州 为同一人」
        #     → 李敏侧收窄到持号者 669，另两条原样保留，不会被误并。
        #   · 方建文 / 方建文1 两侧各 1 条 → 两侧都保留，正常合并。
        #   · 王娟 3 条 + 王娟(九百购物) 1 条 → 王娟侧收窄到持号者，另一方仍进来并。
        holder = None
        if phone and len(ids) > 1:
            cur.execute(
                "SELECT 人员ID FROM dim_person_phone WHERE 手机号=%s AND 人员ID IN (%s)"
                % ("%s", ",".join(["%s"] * len(ids))), tuple([phone] + ids))
            hs = [r["人员ID"] for r in cur.fetchall()]
            holder = hs[0] if hs else None
        scoped = set()
        for nm in {name, other}:
            cur.execute("SELECT id FROM dim_person WHERE 员工姓名=%s", (nm,))
            nm_ids = [r["id"] for r in cur.fetchall()]
            if len(nm_ids) > 1:
                if holder is not None and holder in nm_ids:
                    scoped.add(holder)
                else:
                    scoped.update(nm_ids)   # 无持号信息时不敢猜，保持原样
            else:
                scoped.update(nm_ids)
        if scoped:
            ids = list(dict.fromkeys([i for i in ids if i in scoped]))
        if len(ids) == 1:
            # 只有一方在库里（另一方只存在于辅助表、没进主档）——不用合并，
            # 但仍要按用户点名的名字改名（例：森山铁皮枫斗国草馆 → 江红艳）。
            if dry:
                stat["跳过"] += 1
                continue
            cur.execute("SELECT 员工姓名 FROM dim_person WHERE id=%s", (ids[0],))
            cur_name = _n(cur.fetchone()["员工姓名"])
            want = target or name
            if want and want != cur_name:
                cur.execute("SELECT id FROM dim_person WHERE 员工姓名=%s", (want,))
                if not cur.fetchone():
                    cur.execute("UPDATE dim_person SET 员工姓名=%s WHERE id=%s", (want, ids[0]))
                    _record(cur, ids[0], want, phone, "员工姓名", cur_name, want,
                            "用户判断：以此名称为准：" + _n(d["原话"]), _n(d["来源"]))
                    stat["改名"] = stat.get("改名", 0) + 1
                else:
                    stat["跳过"] += 1
            else:
                stat["跳过"] += 1
            continue
        if dry:
            stat["同号合并"] += 1
            continue
        keep = _pick_keep(cur, ids)
        stat["同号合并"] += _merge_group(
            cur, ids, keep, "用户判断：同号且为同一人（%s/%s）：" % (name, other) + _n(d["原话"]),
            _n(d["来源"]), target, phone)
        # 合并后统一姓名：用户点名「为同一人，XX」就以 XX 为准；
        # 否则用主档（识别姓名）那一方。保留行可能是带后缀的那条（如 方建文1），
        # 必须显式改名，不能指望它自己就对。
        want = target or name
        if want:
            cur.execute("SELECT 员工姓名 FROM dim_person WHERE id=%s", (keep,))
            row = cur.fetchone()
            cur_name = _n(row["员工姓名"]) if row else ""
            if cur_name and cur_name != want:
                cur.execute("UPDATE dim_person SET 员工姓名=%s WHERE id=%s", (want, keep))
                _record(cur, keep, want, phone, "员工姓名", cur_name, want,
                        "用户判断：合并后以此名称为准：" + _n(d["原话"]), _n(d["来源"]))

    # ---- 1.8) 号码作废（用户判为脏号/不同人共用，谁都不持有）----
    for d in decisions:
        if d["规则类型"] != "号码作废":
            continue
        phone = _n(d["识别手机号"])
        if not phone:
            stat["跳过"] += 1
            continue
        cur.execute("SELECT 人员ID FROM dim_person_phone WHERE 手机号=%s", (phone,))
        holder = cur.fetchone()
        if dry:
            if holder:
                stat["号码作废"] += 1
            continue
        if holder:
            old_pid = holder["人员ID"]
            cur.execute("DELETE FROM dim_person_phone WHERE 手机号=%s", (phone,))
            _record(cur, old_pid, _n(d["识别姓名"]), phone, "号码作废", phone, "",
                    "用户判断号码为脏数据（不同人共用）：" + _n(d["原话"]), _n(d["来源"]))
            stat["号码作废"] += 1
        else:
            stat["已正确"] = stat.get("已正确", 0) + 1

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
            # 2026-12-06：目标人不存在不再静默跳过——单独计数 + 留痕。
            # 旧行为：储朝静写错字致规则悬空，号一直挂别人名下却无人知晓。
            stat["目标人缺失"] = stat.get("目标人缺失", 0) + 1
            if not dry:
                _record(cur, (holder["人员ID"] if holder else 0), target, phone,
                        "号码归属失败", target, "", "目标人「%s」不在主档，号码归属未执行" % target,
                        _n(d["来源"]))
            continue
        if len(tids) > 1:
            # 目标姓名本身重名 —— 号码该归哪一个，这条规则没说是哪个，不能猜。
            # 只挑「原本就持有这号的人」，否则计入跳过交给用户再判。
            if holder and holder["人员ID"] in tids:
                tids = [holder["人员ID"]]
            else:
                stat["目标名重名待判"] = stat.get("目标名重名待判", 0) + 1
                continue
        tid = tids[0]
        if holder and holder["人员ID"] == tid:
            stat["已正确"] = stat.get("已正确", 0) + 1   # 号码已在正确的人名下，不需要再动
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

    # ---- 2.5) 补人并归属 ----
    # 用户要把手机号判给一个「不在主档、只在人事表/辅助表出现过」的人时，
    # 先把这个人补进 dim_person（属性编码在目标值 JSON 里），再把号码判给他。
    # 这样重建主档后重放仍能自动补回，不会漏。
    # 目标值 JSON: {"姓名":..,"部门":..,"市场":..,"岗位角色":..,"在职状态":..,"入职":..,"离职":..}
    # 手机号可为空：源权威表里有完整记录、但从未进主档的人，直接补录即可。
    # （例：小票上出现的顾问名在人事表在职/离职 sheet 有 P 码+岗位+市场，却没有手机号。）
    for d in decisions:
        if d["规则类型"] != "补人并归属":
            continue
        raw = _n(d["目标值"])
        phone = _n(d["识别手机号"])
        if not raw:
            stat["跳过"] += 1
            continue
        try:
            attrs = _json.loads(raw)
        except Exception:
            stat["跳过"] += 1
            continue
        name = _n(attrs.get("姓名")) or _n(d["识别姓名"])
        if not name:
            stat["跳过"] += 1
            continue
        cur.execute("SELECT id FROM dim_person WHERE 员工姓名=%s", (name,))
        row = cur.fetchone()
        if row:
            pid = row["id"]
        else:
            if dry:
                stat["补人并归属"] += 1
                continue
            role = _n(attrs.get("岗位角色"))
            flag = 1 if role in {"兼职", "专职", "半专", "明兼"} else 0
            mkt = _n(attrs.get("市场"))
            dept = _n(attrs.get("部门"))
            # 用户 2026-12-03 口径：市场岗「所在部门」统一成标准市场名；职能岗保留真实部门名。
            if mkt and mkt != "职能部门":
                dept = mkt
            # 稳定业务键：与治理脚本 biz_key 同口径（姓名+号码+入职+来源哈希）。
            # 重放补人也要有唯一键，否则 uk_bizkey 默认空串会撞。
            import hashlib as _hl
            _src = "用户判断补录:" + _n(d["来源"])
            _raw = "|".join([name, phone, _n(attrs.get("入职")), _src])
            _biz = _hl.sha1(_raw.encode("utf-8")).hexdigest()[:16]
            cur.execute("""
                INSERT INTO dim_person
                  (业务键,员工姓名,所在部门,归属市场,岗位角色,在职状态,入职时间,离职时间,来源表,是否健康顾问)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (_biz, name, dept, mkt,
                  role, _n(attrs.get("在职状态")),
                  attrs.get("入职") or None, attrs.get("离职") or None,
                  _src, flag))
            cur.execute("SELECT id FROM dim_person WHERE 员工姓名=%s", (name,))
            pid = cur.fetchone()["id"]
            _record(cur, pid, name, phone, "补录人员", "", name,
                    "用户判断补人：" + _n(d["原话"]), _n(d["来源"]))
        # 无手机号的人：补录完成即结束，幂等（下次按姓名查到已存在直接跳过）。
        if not phone:
            # 只有真正新插入时才计数：row 已存在说明是重放，不计。
            if not row and not dry:
                stat["补人并归属"] = stat.get("补人并归属", 0) + 1
            continue
        # 号码判给此人
        cur.execute("SELECT 人员ID FROM dim_person_phone WHERE 手机号=%s", (phone,))
        holder = cur.fetchone()
        if holder and holder["人员ID"] == pid:
            continue
        if dry:
            stat["补人并归属"] += 1
            continue
        if holder:
            old_pid = holder["人员ID"]
            cur.execute("DELETE FROM dim_person_phone WHERE 手机号=%s", (phone,))
            _record(cur, old_pid, name, phone, "手机号移出", phone, "",
                    "用户判断号码归 " + name + "：" + _n(d["原话"]), _n(d["来源"]))
        cur.execute("INSERT INTO dim_person_phone (人员ID,手机号) VALUES (%s,%s)", (pid, phone))
        _record(cur, pid, name, phone, "手机号移入", "", phone,
                "用户判断号码归 " + name + "：" + _n(d["原话"]), _n(d["来源"]))
        stat["补人并归属"] += 1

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
                # 2026-12-06 修复：定状态为在职时，必须同时清空手机号上的「生效止」。
                # 否则旧离职记录写进 dim_person_phone.生效止，重放改成在职后
                # 生效起>生效止（152条），号码时间区间不可用。
                cur.execute("UPDATE dim_person SET 离职时间=NULL WHERE id=%s", (pid,))
                cur.execute("UPDATE dim_person_phone SET 生效止=NULL WHERE 人员ID=%s", (pid,))
            _record(cur, pid, name, phone, "在职状态", old, new,
                    "用户判断：" + _n(d["原话"]), _n(d["来源"]))
            stat["定状态"] += 1

    # ---- 3.8) 按票补岗：用小票里记录的岗位补全岗位角色（源辅助表无岗位字段）----
    # 目标值=岗位角色（如 专职/业务代表）；若为健康顾问口径角色则同时把 是否健康顾问 置 1。
    consultant_roles = {"兼职", "专职", "半专", "明兼"}
    for d in decisions:
        if d["规则类型"] != "按票补岗":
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
        want_flag = 1 if new in consultant_roles else 0
        for pid in ids:
            cur.execute("SELECT 岗位角色, 是否健康顾问 FROM dim_person WHERE id=%s", (pid,))
            row = cur.fetchone()
            if not row:
                continue
            old = _n(row["岗位角色"])
            old_flag = row["是否健康顾问"] or 0
            if old == new and old_flag == want_flag:
                continue
            if dry:
                stat["按票补岗"] += 1
                continue
            cur.execute("UPDATE dim_person SET 岗位角色=%s, 是否健康顾问=%s WHERE id=%s",
                        (new, want_flag, pid))
            _record(cur, pid, name, phone, "岗位角色", old, new,
                    "用户判断：按小票岗位补全：" + _n(d["原话"]), _n(d["来源"]))
            _record(cur, pid, name, phone, "是否健康顾问", old_flag, want_flag,
                    "用户判断：随岗位角色同步：" + _n(d["原话"]), _n(d["来源"]))
            stat["按票补岗"] += 1

    # ---- 4) 确认分离（仅记录，不动数据） ----
    for d in decisions:
        if d["规则类型"] == "确认分离":
            stat["确认分离"] += 1

    # ---- 3.5) 定市场（用户在冲突清单里点名的市场，如「刘娟→杭州郊区商务商超」）----
    for d in decisions:
        if d["规则类型"] != "定市场":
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
            cur.execute("SELECT 归属市场 FROM dim_person WHERE id=%s", (pid,))
            old = _n(cur.fetchone()["归属市场"])
            if old == new:
                continue
            if dry:
                stat["定市场"] += 1
                continue
            # 用户 2026-12-03 口径：市场岗「所在部门」与「归属市场」保持一致；
            # 若新市场是职能部门则保留真实部门名不动。
            if new == "职能部门":
                cur.execute("UPDATE dim_person SET 归属市场=%s WHERE id=%s", (new, pid))
            else:
                cur.execute("UPDATE dim_person SET 归属市场=%s, 所在部门=%s WHERE id=%s",
                            (new, new, pid))
            _record(cur, pid, name, phone, "归属市场", old, new,
                    "用户判断：" + _n(d["原话"]), _n(d["来源"]))
            stat["定市场"] += 1

    # ---- 4.9) 日期合法性清洗（用户 2026-12-06 拍板 q4：自动清理非法日期）----
    # 三类非法：①生效起>生效止 ②生效止<入职 ③入职>离职。
    # 规则：在职清空生效止/离职时间；生效起>止清空生效止；入职>离职清空离职时间（入职是权威）。
    if not dry:
        # ①+② 手机号生效止非法
        cur.execute("""
            UPDATE dim_person_phone d JOIN dim_person p ON p.id=d.人员ID
               SET d.生效止=NULL
             WHERE d.生效止 IS NOT NULL
               AND (d.生效起 IS NOT NULL AND d.生效起>d.生效止
                    OR (p.入职时间 IS NOT NULL AND d.生效止<p.入职时间))
        """)
        stat["清理生效止"] = getattr(cur, "rowcount", 0) or 0
        # ③ 入职>离职：清空离职时间（保留入职，入职来自人事表更权威）
        cur.execute("""
            UPDATE dim_person SET 离职时间=NULL
             WHERE 入职时间 IS NOT NULL AND 离职时间 IS NOT NULL AND 入职时间>离职时间
        """)
        stat["清理离职时间"] = getattr(cur, "rowcount", 0) or 0

    # ---- 5) 结案：把用户已经明确表态过的冲突标为已裁决 ----
    # 否则数据已经按用户的意思改好了，冲突清单还挂着「待裁决」，
    # 用户会以为这些都还没处理。
    if not dry:
        done = 0
        bystander = 0   # 顺带结案：规则按宽键（人员ID）命中、未必逐条对应的

        def _close(ctype, where_sql, where_args, note, precise=True):
            """precise=True 算『真解决』；False 算『顺带结案』（按人员ID宽匹配）。"""
            nonlocal done, bystander
            cur.execute(
                "UPDATE dim_person_conflict SET 待裁决=0, 裁决结果=%s, 裁决人='用户'"
                " WHERE 待裁决=1 AND 冲突类型=%s AND " + where_sql,
                tuple([note[:255], ctype] + list(where_args)))
            n = getattr(cur, "rowcount", 0) or 0
            if precise:
                done += n
            else:
                bystander += n

        for d in decisions:
            rtype = d["规则类型"]
            name = _n(d["识别姓名"])
            phone = _n(d["识别手机号"])
            note = ("已按用户判断处理（%s）：" % rtype) + _n(d["原话"])[:120]

            if rtype in ("同号合并", "号码归属", "号码作废", "补人并归属"):
                # 同号冲突按手机号精确结案（冲突行上一定带得出手机号）
                if not phone:
                    continue
                _close("同号不同名", "涉及手机号=%s", (phone,), note)

            elif rtype == "同号分离":
                # 用户判「是两个人（号码复用/填错）」：不动数据，只把这个号上的冲突结案。
                # 精确口径：优先按手机号；手机号是脏值(0/空)时才按人员ID宽匹配并记为顺带。
                if phone and phone != "0":
                    _close("同号不同名", "涉及手机号=%s", (phone,), note)
                else:
                    ids = _person_ids(cur, name, phone)
                    for pid in ids:
                        _close("同号不同名", "涉及人员ID=%s", (pid,), note, precise=False)

            elif rtype == "定状态":
                # 定状态规则用姓名+手机双键定位人；结案按人员ID是"顺带"（同人其它状态冲突也被关）
                ids = _person_ids(cur, name, phone)
                for pid in ids:
                    _close("人事表在职离职并存", "涉及人员ID=%s", (pid,), note, precise=False)
                    _close("花名册与人事表状态不一致", "涉及人员ID=%s", (pid,), note, precise=False)

            elif rtype in ("同名人合并", "确认分离"):
                ids = _person_ids(cur, name, phone)
                if rtype == "确认分离":
                    want = _n(d["目标值"])
                    if want != "全部分离":
                        # 用户说「实测为 N 人」。只有当现存记录数 ≤ N 时，这才算把话说清楚了；
                        # 若记录数 > N（例如 3 条记录却说 2 人），用户还没指明哪几条该合并，
                        # 必须继续挂着待裁决，不能假结案。
                        try:
                            want_n = int(want or 0)
                        except ValueError:
                            want_n = 0
                        cur.execute("SELECT COUNT(*) c FROM dim_person WHERE 员工姓名=%s", (name,))
                        live = cur.fetchone()["c"]
                        if not want_n or live > want_n:
                            for pid in ids:
                                cur.execute("""
                                    UPDATE dim_person_conflict
                                       SET 待裁决=1, 裁决结果=''
                                     WHERE 冲突类型='同名多人待裁决' AND 涉及人员ID=%s
                                """, (pid,))
                            stat["跳过"] += 1
                            continue
                # 同名多人按姓名+人员ID结；同名的多人冲突本就是一组，算真解决。
                for pid in ids:
                    _close("同名多人待裁决", "涉及人员ID=%s", (pid,), note)

        stat["结案"] = done
        stat["顺带结案"] = bystander

    return stat
