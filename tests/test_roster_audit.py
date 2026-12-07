# -*- coding: utf-8 -*-
"""变更追踪服务测试：批次/明细写入、快照对比、失败记录。用真实库（tracked 数据）。"""
import sys
from services import roster_audit as ra


def test_batch_lifecycle():
    bid = ra.start_batch(ra.SRC_MIGRATE, summary="测试批次", voucher="voucher-x")
    assert bid and bid > 0
    ra.add_change(bid, name="测试人", phone="13900000000", field="岗位角色",
                  old="专职", new="兼职", operator="测试", source=ra.SRC_MIGRATE)
    ra.add_change(bid, name="失败人", phone="13900000001", field="整人",
                  old="", new="", result=ra.R_FAIL, fail_reason="识别失败",
                  source=ra.SRC_MIGRATE)
    ra.end_batch(bid, status=ra.ST_PART, total=2, ok=1, fail=1)

    from db.memberworkbench import get_mw_connection
    c = get_mw_connection()
    with c.cursor() as cur:
        cur.execute("SELECT * FROM log_roster_batch WHERE 批次ID=%s", (bid,))
        b = cur.fetchone()
        assert b["状态"] == ra.ST_PART and b["成功数"] == 1 and b["失败数"] == 1
        assert b["摘要"] == "测试批次" and b["来源凭证"] == "voucher-x"
        cur.execute("SELECT * FROM log_roster_change WHERE 批次ID=%s ORDER BY 变更ID", (bid,))
        ch = cur.fetchall()
        assert len(ch) == 2
        assert ch[0]["原值"] == "专职" and ch[0]["新值"] == "兼职"
        assert ch[1]["结果"] == ra.R_FAIL and ch[1]["失败原因"] == "识别失败"
    c.close()
    # 清理测试数据
    c = get_mw_connection()
    with c.cursor() as cur:
        cur.execute("DELETE FROM log_roster_change WHERE 批次ID=%s", (bid,))
        cur.execute("DELETE FROM log_roster_batch WHERE 批次ID=%s", (bid,))
    c.commit()
    c.close()


def test_snapshot_and_diff():
    from db.memberworkbench import get_mw_connection
    c = get_mw_connection()
    with c.cursor() as cur:
        cur.execute("SELECT id FROM dim_person LIMIT 1")
        pid = cur.fetchone()["id"]
    c.close()

    sid = ra.take_snapshot(source="测试快照")
    assert sid and sid > 0
    snap = ra.get_snapshot(sid)
    assert isinstance(snap, list) and len(snap) > 0

    # 造一个字段变化
    c = get_mw_connection()
    with c.cursor() as cur:
        cur.execute("SELECT 岗位角色 FROM dim_person WHERE id=%s", (pid,))
        old = cur.fetchone()["岗位角色"]
        cur.execute("UPDATE dim_person SET 岗位角色='__TEST__' WHERE id=%s", (pid,))
    c.commit()
    c.close()

    bid = ra.start_batch(ra.SRC_MANUAL, summary="测试对比")
    n = ra.diff_and_log(sid, bid, source=ra.SRC_MANUAL)
    assert n >= 1, "应至少捕获一处变化"

    # 还原
    c = get_mw_connection()
    with c.cursor() as cur:
        cur.execute("UPDATE dim_person SET 岗位角色=%s WHERE id=%s", (old, pid))
        cur.execute("DELETE FROM log_roster_change WHERE 批次ID=%s", (bid,))
        cur.execute("DELETE FROM log_roster_batch WHERE 批次ID=%s", (bid,))
        cur.execute("DELETE FROM roster_snapshot WHERE 快照ID=%s", (sid,))
    c.commit()
    c.close()
