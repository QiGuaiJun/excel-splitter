# -*- coding: utf-8 -*-
"""花名册变更统一追踪服务。

三张表：
- log_roster_batch  批次表（一次操作=一个批次，回答"有没有成功"）
- log_roster_change 字段明细表（谁的哪个字段从什么改成什么，回答"改成了什么"）
- roster_snapshot   变动前快照（JSON，支撑"人工手改"的自动对比）

设计原则（用户 2026-12-07 拍板）：
- 永久保留、每次变动前存快照；只看+导出，不做界面回滚。
- 失败也记一条（结果=失败 + 原因），前端标红。
- 所有写入都用独立连接，绝不参与业务事务——日志写失败不能阻断录入/治理。
"""
import datetime
import json

from db.memberworkbench import get_mw_connection

# 触发来源常量
SRC_QUICK = "快速录入"
SRC_GOVERN = "花名册治理"
SRC_MANUAL = "人工改源文件"
SRC_SYNC = "数据源同步"
SRC_MIGRATE = "历史迁移"

# 状态 / 结果 / 变更类型
ST_OK, ST_PART, ST_FAIL = "成功", "部分成功", "失败"
R_OK, R_FAIL = "成功", "失败"
CT_ADD, CT_MOD, CT_MERGE, CT_DEL = "新增", "修改", "合并", "删除"


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _s(v, n=255):
    return ("" if v is None else str(v))[:n]


def start_batch(source, summary="", voucher=""):
    """开一个批次，返回批次ID。"""
    try:
        conn = get_mw_connection()
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO log_roster_batch
                  (触发来源,开始时间,状态,处理总数,成功数,失败数,摘要,来源凭证)
                VALUES (%s,%s,%s,0,0,0,%s,%s)
            """, (_s(source, 32), _now(), ST_OK, _s(summary), _s(voucher, 512)))
            bid = cur.lastrowid
        conn.commit()
        conn.close()
        return bid
    except Exception:
        return None


def end_batch(bid, status=ST_OK, total=0, ok=0, fail=0, summary=None):
    try:
        conn = get_mw_connection()
        with conn.cursor() as cur:
            if summary is None:
                cur.execute("""
                    UPDATE log_roster_batch
                    SET 结束时间=%s,状态=%s,处理总数=%s,成功数=%s,失败数=%s
                    WHERE 批次ID=%s
                """, (_now(), status, total, ok, fail, bid))
            else:
                cur.execute("""
                    UPDATE log_roster_batch
                    SET 结束时间=%s,状态=%s,处理总数=%s,成功数=%s,失败数=%s,摘要=%s
                    WHERE 批次ID=%s
                """, (_now(), status, total, ok, fail, _s(summary), bid))
        conn.commit()
        conn.close()
    except Exception:
        pass


def add_change(bid, name="", phone="", field="", old="", new="",
               change_type=CT_MOD, result=R_OK, fail_reason="",
               operator="系统", source="", voucher="", person_id=None):
    """记一条字段级变更。bid 可为 None（归入一条"未分批"批次）。"""
    try:
        conn = get_mw_connection()
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO log_roster_change
                  (批次ID,人员ID,员工姓名,识别手机号,字段名,原值,新值,
                   变更类型,结果,失败原因,操作人,触发来源,来源凭证,时间)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (bid, person_id, _s(name, 64), _s(phone, 32), _s(field, 32),
                  _s(old), _s(new), _s(change_type, 16), _s(result, 16),
                  _s(fail_reason, 512), _s(operator, 64), _s(source, 32),
                  _s(voucher, 512), _now()))
        conn.commit()
        conn.close()
    except Exception:
        pass


def take_snapshot(source=""):
    """变动前存一份完整花名册快照（dim_person + 手机号），返回快照ID。"""
    try:
        conn = get_mw_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM dim_person")
            persons = cur.fetchall()
            cur.execute("SELECT 人员ID,手机号 FROM dim_person_phone")
            phones = {}
            for r in cur.fetchall():
                phones.setdefault(r["人员ID"], []).append(r["手机号"])
            for p in persons:
                p["_phones"] = phones.get(p["id"], [])
            blob = json.dumps(persons, ensure_ascii=False, default=str)
            cur.execute("""
                INSERT INTO roster_snapshot (快照时间,触发来源,行数,数据JSON)
                VALUES (%s,%s,%s,%s)
            """, (_now(), _s(source, 64), len(persons), blob))
            sid = cur.lastrowid
        conn.commit()
        conn.close()
        return sid
    except Exception:
        return None


def get_snapshot(sid):
    try:
        conn = get_mw_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT 数据JSON FROM roster_snapshot WHERE 快照ID=%s", (sid,))
            r = cur.fetchone()
        conn.close()
        return json.loads(r["数据JSON"]) if r else None
    except Exception:
        return None


def diff_and_log(sid, bid, source=SRC_MANUAL, operator="系统自动对比"):
    """对比快照与当前 dim_person，把字段级差异写进明细表。返回变化条数。

    识别键 = 手机号+姓名（与快速录入去重口径一致）。改号会表现为"删除+新增"两条。
    """
    before = get_snapshot(sid)
    if before is None:
        return 0
    try:
        conn = get_mw_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM dim_person")
            after = cur.fetchall()
            cur.execute("SELECT 人员ID,手机号 FROM dim_person_phone")
            phones = {}
            for r in cur.fetchall():
                phones.setdefault(r["人员ID"], []).append(r["手机号"])
            for p in after:
                p["_phones"] = phones.get(p["id"], [])
        conn.close()
    except Exception:
        return 0

    # 只比对要追踪的业务字段
    FIELDS = ["员工姓名", "所在部门", "归属市场", "岗位角色", "在职状态",
              "入职时间", "离职时间", "门店编码", "岗位编码", "_phones"]

    def key(p):
        ph = p.get("_phones") or []
        return ((p.get("员工姓名") or "").strip(),
                "|".join(sorted(str(x) for x in ph)))

    bmap = {key(p): p for p in before}
    amap = {key(p): p for p in after}
    n = 0
    # 新增 / 修改
    for k, p in amap.items():
        old = bmap.get(k)
        person_id = p.get("id")
        name = p.get("员工姓名") or ""
        phone = "|".join(str(x) for x in (p.get("_phones") or []))
        if old is None:
            add_change(bid, name, phone, "整人", "", "新增",
                       CT_ADD, R_OK, operator=operator, source=source,
                       person_id=person_id)
            n += 1
            continue
        for f in FIELDS:
            ov, nv = old.get(f), p.get(f)
            if f == "_phones":
                ov = "|".join(str(x) for x in (ov or []))
                nv = "|".join(str(x) for x in (nv or []))
            ov, nv = _s(ov), _s(nv)
            if ov != nv:
                add_change(bid, name, phone, "手机号" if f == "_phones" else f,
                           ov, nv, CT_MOD, R_OK, operator=operator, source=source,
                           person_id=person_id)
                n += 1
    # 删除
    for k, p in bmap.items():
        if k not in amap:
            add_change(bid, p.get("员工姓名") or "",
                       "|".join(str(x) for x in (p.get("_phones") or [])),
                       "整人", "存在", "删除", CT_DEL, R_OK,
                       operator=operator, source=source, person_id=p.get("id"))
            n += 1
    return n
