# -*- coding: utf-8 -*-
"""分析任务 API：点「开始分析」跑一条链路（体检→过滤→清洗→匹配→打分→写库）。

「积分加钱购」是第一个实现的分析类型。每个分析类型 = 一个函数 + analysis 表一行。
逻辑在代码里（不建规则引擎），结果写 memberworkbench 的 ads_analysis_result /
dws_order_matched / log_manual_override。

连接走 db.memberworkbench（3306 memberworkbench），不复用 db.connection.py（3307）。
"""
import io
import sys
import time
from collections import defaultdict
from datetime import datetime, date

from flask import Blueprint, jsonify, request, send_file

from db.memberworkbench import get_mw_connection
from services.analysis_engine import (  # noqa: F401
    HEALTH_CODE_AMBIGUOUS,
    HEALTH_COMBO_SCORES,
    HEALTH_CUSTOMER_UNIQUE,
    HEALTH_MANUAL,
    HEALTH_MULTI_RECENT,
    HEALTH_PHONE_DIRTY,
    HEALTH_RECEIVER_FALLBACK,
    HEALTH_RESIGNED,
    HEALTH_ROSTER_CONFLICT,
    HEALTH_SELF_UNIQUE,
    HEALTH_THRESHOLD,
    HEALTH_UNMATCHED,
    OUTPUT_COLUMNS,
    _HEALTH_COMBO_DEFS,
    _atomic_reason,
    _reason_kind,
    clean_phone,
    mask_phone,
    merge_health,
    next_month_start,
    parse_range,
    trim_amount,
)

bp = Blueprint("analysis", __name__)


def _new_batch_no(task_key):
    """批次号：yyyymmddHHMMSS-任务键，唯一索引兜底。"""
    return "%s-%s" % (datetime.now().strftime("%Y%m%d%H%M%S"), task_key)



from services.points_purchase import (  # noqa: F401
    _build_row,
    _customer_market,
    _customer_roster_rec,
    _disambiguate_ticket_record,
    _display_market,
    _load_override,
    _load_roster,
    _load_ticket,
    _load_ticket_alias,
    _pick_roster,
    _roster_code,
    _run_jfqjg,
    _ticket_advisor_resigned,
)

@bp.route("/analysis/tasks", methods=["GET"])
def list_tasks():
    """分析任务清单。"""
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            # 幂等 seed：内置任务键确保分析清单里始终可见（DB 驱动但自愈）
            for key, name in (("qwkh", "企微客户添加"), ("okrel", "一键关系")):
                cur.execute("SELECT id FROM analysis WHERE 任务键=%s", (key,))
                if not cur.fetchone():
                    cur.execute("INSERT INTO analysis (任务键,名称,是否启用) VALUES (%s,%s,1)",
                                (key, name))
                    conn.commit()
            cur.execute("SELECT * FROM analysis ORDER BY id")
            rows = cur.fetchall()
        return jsonify({"ok": True, "data": [_json_row(r) for r in rows]})
    finally:
        conn.close()


def _write_dwd_rows(cur, dwd_rows, start, end_exclusive):
    """DWD 层：先删同区间旧明细，再逐行写清洗后明细（run_analysis 抽出）。"""
    cur.execute(
        "DELETE FROM dwd_order_cleaned "
        "WHERE 订单创建时间 >= %s AND 订单创建时间 < %s",
        (start, end_exclusive))
    for d in dwd_rows:
        cur.execute(
            "INSERT INTO dwd_order_cleaned "
            "(订单号, 商品名称, 订单状态, 订单创建时间, 买家姓名, 买家手机号, "
            " 收货人提货人, 收货人手机号, 订单抵用积分数, 商品实际成交金额, "
            " 一级分类, 手机号是否脏) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (d["订单号"], d["商品名称"], d["订单状态"], d["订单创建时间"],
             d["买家姓名"], d["买家手机号"], d["收货人提货人"],
             d["收货人手机号"], d["订单抵用积分数"],
             d["商品实际成交金额"], d["一级分类"], d["手机号是否脏"]))


def _write_analysis_results(cur, results, task_key, batch_no, label, start, end_exclusive):
    """ADS + DWS 层 upsert 结果，并清理本区间内未产出的陈旧结论（run_analysis 抽出）。"""
    for r in results:
        cur.execute(
            "INSERT INTO ads_analysis_result "
            "(任务ID, 批次号, 时间区间, 健康值, 健康值原因, 是否人工干预, 订单号, "
            " 健康顾问, 归属市场, 购买属性, 买家姓名, 人员编码, 买家手机号, 商品数量, "
            " 订单创建时间, 订单成交金额, 商品名称, 订单抵用积分数) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE "
            "任务ID=VALUES(任务ID), 批次号=VALUES(批次号), 时间区间=VALUES(时间区间), "
            "健康值=VALUES(健康值), 健康值原因=VALUES(健康值原因), "
            "是否人工干预=VALUES(是否人工干预), 健康顾问=VALUES(健康顾问), "
            "归属市场=VALUES(归属市场), 购买属性=VALUES(购买属性), "
            "买家姓名=VALUES(买家姓名), 人员编码=VALUES(人员编码), "
            "买家手机号=VALUES(买家手机号), 商品数量=VALUES(商品数量), "
            "订单创建时间=VALUES(订单创建时间), 订单成交金额=VALUES(订单成交金额), "
            "商品名称=VALUES(商品名称), 订单抵用积分数=VALUES(订单抵用积分数)",
            (task_key, batch_no, label, r["健康值"], r["健康值原因"], r["是否人工干预"],
             r["订单号"], r["健康顾问"], r["归属市场"], r["购买属性"],
             r["买家姓名"], r["人员编码"], r["买家手机号"], r["商品数量"],
             r["订单创建时间"], r["订单成交金额"], r["商品名称"],
             r["订单抵用积分数"]))

    # 同步写 dws_order_matched（订单号唯一，upsert）
    for r in results:
        cur.execute(
            "INSERT INTO dws_order_matched "
            "(订单号, 健康顾问, 归属市场, 购买属性, 健康值, 健康值原因, 是否人工干预) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) "
            "ON DUPLICATE KEY UPDATE "
            "健康顾问=VALUES(健康顾问), 归属市场=VALUES(归属市场), "
            "购买属性=VALUES(购买属性), 健康值=VALUES(健康值), "
            "健康值原因=VALUES(健康值原因), 是否人工干预=VALUES(是否人工干预)",
            (r["订单号"], r["健康顾问"], r["归属市场"], r["购买属性"],
             r["健康值"], r["健康值原因"], r["是否人工干预"]))

    # 清理「本次区间内、但这一批没产出的」陈旧结论
    cur.execute(
        "DELETE FROM ads_analysis_result "
        "WHERE 任务ID=%s AND 批次号<>%s "
        "  AND 订单创建时间 >= %s AND 订单创建时间 < %s",
        (task_key, batch_no, start, end_exclusive))
    return cur.rowcount


@bp.route("/analysis/run", methods=["POST"])
def run_analysis():
    """运行一个分析任务。JSON: {task_key, month, operator?}。

    month 支持 "YYYY-MM" 或 "YYYY-MM~YYYY-MM"。
    每次调用 = 一个批次（analysis_batch），进度/步骤/耗时/失败都留痕，
    前端用 GET /analysis/progress?batch=... 轮询。
    """
    data = request.get_json(force=True, silent=True) or {}
    task_key = (data.get("task_key") or "").strip()
    month = (data.get("month") or "").strip()
    operator = (data.get("operator") or "").strip() or "管理员"
    if not task_key or not month:
        return jsonify({"ok": False, "msg": "缺少 task_key 或 month"}), 400

    try:
        start, end_exclusive, label = parse_range(month)
    except ValueError as e:
        return jsonify({"ok": False, "msg": f"month 格式错误：{e}"}), 400

    if task_key != "jfqjg":
        return jsonify({"ok": False, "msg": f"任务 {task_key} 尚未实现"}), 400

    client_batch = (data.get("batch_no") or "").strip()[:64]
    batch_no = client_batch or _new_batch_no(task_key)
    t0 = time.time()

    # 批次与进度用独立连接（autocommit），否则主事务未提交前前端轮询看不到进度
    pconn = get_mw_connection()
    pconn.autocommit(True)
    pcur = pconn.cursor()

    def progress(step, pct, status="运行中", extra=None):
        """把进度写进 analysis_batch（前端轮询这个）。"""
        try:
            pcur.execute(
                "UPDATE analysis_batch SET 当前步骤=%s, 进度=%s, 状态=%s, 耗时秒=%s WHERE 批次号=%s",
                (step, max(0, min(100, int(pct))), status, int(time.time() - t0), batch_no))
            if extra:
                cols = ",".join("%s=%%s" % k for k in extra)
                pcur.execute("UPDATE analysis_batch SET " + cols + " WHERE 批次号=%s",
                             tuple(extra.values()) + (batch_no,))
        except Exception:
            pass  # 进度写不进去不能影响分析本身

    try:
        pcur.execute(
            "INSERT INTO analysis_batch (批次号,任务ID,时间区间,开始时间,状态,当前步骤,进度,触发人)"
            " VALUES (%s,%s,%s,NOW(),'运行中','启动',2,%s)",
            (batch_no, task_key, label, operator))
    except Exception as e:
        pcur.close()
        pconn.close()
        return jsonify({"ok": False, "msg": f"创建批次失败：{e}"}), 500

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            progress("源数据体检", 5)

            # 源数据体检：确认关键表存在
            for t in ("ods_youzan_order", "dim_goods_dict", "dim_person", "dim_person_phone",
                      "dim_ticket"):
                cur.execute(
                    "SELECT COUNT(*) AS cnt FROM information_schema.tables "
                    "WHERE table_schema='memberworkbench' AND table_name=%s", (t,))
                if cur.fetchone()["cnt"] == 0:
                    raise RuntimeError(f"源表 {t} 不存在")

            # 规则快照：把这次用的花名册/字典/判断规则版本记下来，事后可复现
            progress("加载规则", 10)
            cur.execute("SELECT COUNT(*) c FROM dim_person")
            n_person = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) c FROM dim_goods_dict")
            n_goods = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) c FROM cfg_person_decision")
            n_rule = int(cur.fetchone()["c"])
            snapshot = f"花名册{n_person}人/字典{n_goods}行/判断{n_rule}条"

            roster, status_by_name, status_by_name_market = _load_roster(cur)
            ticket = _load_ticket(cur)
            override = _load_override(cur)

            results, stats, dwd_rows = _run_jfqjg(
                cur, month, roster, ticket, override, status_by_name, status_by_name_market,
                on_step=progress)

            progress("清洗入库", 75)
            _write_dwd_rows(cur, dwd_rows, start, end_exclusive)

            progress("写入结果", 88)
            stale_deleted = _write_analysis_results(
                cur, results, task_key, batch_no, label, start, end_exclusive)

            # 更新最后运行时间
            cur.execute(
                "UPDATE analysis SET 最后运行时间=NOW() WHERE 任务键=%s", (task_key,))

        conn.commit()

        elapsed = int(time.time() - t0)
        # 运行历史（成功）
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO analysis_run_log "
                "(任务ID, 批次号, 时间区间, 开始时间, 结束时间, 耗时秒, 订单总数, 自购, 顾客, "
                " 异常, 无法归属, 商品未识别, 状态, 当前步骤, 进度) "
                "VALUES (%s,%s,%s,%s,NOW(),%s,%s,%s,%s,%s,%s,%s,'成功','完成',100)",
                (task_key, batch_no, label, datetime.fromtimestamp(t0), elapsed,
                 stats.get("总数", 0), stats.get("自购", 0), stats.get("顾客", 0),
                 stats.get("异常", 0), stats.get("无法归属", 0), stats.get("商品未识别", 0)))
        conn.commit()

        progress("完成", 100, "成功", {
            "结束时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "订单总数": stats.get("总数", 0),
            "异常数": stats.get("异常", 0),
            "规则快照": snapshot,
        })

        return jsonify({"ok": True, "data": {
            "stats": stats, "rows": len(results), "batch_no": batch_no,
            "elapsed_sec": elapsed, "snapshot": snapshot,
            "stale_deleted": stale_deleted}})

    except Exception as e:
        conn.rollback()
        err = str(e)[:1000]
        elapsed = int(time.time() - t0)
        # 失败也必须留痕 —— 之前只在成功路径写日志，失败从运行历史里彻底消失
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO analysis_run_log "
                    "(任务ID, 批次号, 时间区间, 开始时间, 结束时间, 耗时秒, 状态, 当前步骤, "
                    " 进度, 错误信息) "
                    "VALUES (%s,%s,%s,%s,NOW(),%s,'失败','失败',0,%s)",
                    (task_key, batch_no, label, datetime.fromtimestamp(t0), elapsed, err))
            conn.commit()
        except Exception:
            pass
        progress("失败", 0, "失败", {"错误信息": err,
                                    "结束时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        return jsonify({"ok": False, "msg": err, "batch_no": batch_no}), 500
    finally:
        conn.close()
        try:
            pcur.close()
            pconn.close()
        except Exception:
            pass


@bp.route("/analysis/result", methods=["GET"])
def get_result():
    """查询结果。query: task_key(必填), month 或 batch（二选一）

    - month="YYYY-MM" / "YYYY-MM~YYYY-MM"：按订单创建时间落在该区间查当前结论。
      （结果表已改成订单号唯一，不能再按「时间区间」列过滤，那列只是"最后碰它的批次区间"）
    - batch="批次号"：查这一批跑了哪些订单
    """
    task_key = (request.args.get("task_key") or "").strip()
    month = (request.args.get("month") or "").strip()
    batch = (request.args.get("batch") or "").strip()
    if not task_key:
        return jsonify({"ok": False, "msg": "缺少 task_key"}), 400
    if not month and not batch:
        return jsonify({"ok": False, "msg": "缺少 month 或 batch"}), 400

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            if batch:
                cur.execute(
                    "SELECT * FROM ads_analysis_result "
                    "WHERE 任务ID=%s AND 批次号=%s ORDER BY 健康值 DESC, 订单号",
                    (task_key, batch))
            else:
                try:
                    start, end_exclusive, _label = parse_range(month)
                except ValueError as e:
                    return jsonify({"ok": False, "msg": f"month 格式错误：{e}"}), 400
                cur.execute(
                    "SELECT * FROM ads_analysis_result "
                    "WHERE 任务ID=%s AND 订单创建时间 >= %s AND 订单创建时间 < %s "
                    "ORDER BY 健康值 DESC, 订单号",
                    (task_key, start, end_exclusive))
            rows = cur.fetchall()
        return jsonify({"ok": True, "data": [_json_row(r) for r in rows], "total": len(rows)})
    finally:
        conn.close()


def _json_row(row):
    """把一行 dict 里的 datetime/date 转成本地时间字符串。

    Flask 默认会把 datetime 序列化成 RFC822 的 GMT 串（"Tue, 01 Dec 2026 16:42:09 GMT"），
    浏览器 new Date() 会按 +8 时区再转一次，界面上就变成 00:42 —— 比真实时间晚了 8 小时。
    这里统一输出本机时区的 "YYYY-MM-DD HH:MM:SS"。
    """
    if not row:
        return row
    out = {}
    for k, v in row.items():
        if isinstance(v, datetime):
            out[k] = v.strftime("%Y-%m-%d %H:%M:%S")
        elif isinstance(v, date):
            out[k] = v.strftime("%Y-%m-%d")
        else:
            out[k] = v
    return out


@bp.route("/analysis/progress", methods=["GET"])
def get_progress():
    """查批次进度（前端轮询）。query: batch（批次号）或 latest=1&task_key=..."""
    batch = (request.args.get("batch") or "").strip()
    task_key = (request.args.get("task_key") or "").strip()

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            if batch:
                cur.execute("SELECT * FROM analysis_batch WHERE 批次号=%s", (batch,))
                row = cur.fetchone()
            else:
                cur.execute("SELECT * FROM analysis_batch "
                            "WHERE 任务ID=%s ORDER BY id DESC LIMIT 1", (task_key,))
                row = cur.fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "批次不存在"}), 404
        return jsonify({"ok": True, "data": _json_row(row)})
    finally:
        conn.close()


@bp.route("/analysis/batches", methods=["GET"])
def list_batches():
    """批次列表（运行历史，可点开看详情）。query: task_key(可选), limit"""
    task_key = (request.args.get("task_key") or "").strip()
    try:
        limit = min(int(request.args.get("limit", 50)), 200)
    except ValueError:
        limit = 50

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            if task_key:
                cur.execute("SELECT * FROM analysis_batch WHERE 任务ID=%s "
                            "ORDER BY id DESC LIMIT %s", (task_key, limit))
            else:
                cur.execute("SELECT * FROM analysis_batch ORDER BY id DESC LIMIT %s", (limit,))
            rows = cur.fetchall()
        return jsonify({"ok": True, "data": [_json_row(r) for r in rows]})
    finally:
        conn.close()


@bp.route("/analysis/exceptions", methods=["GET"])
def list_exceptions():
    """异常工作台：全库所有 ≤70 分订单（订单号唯一，不按任务/区间组织）。

    query: 可选 market / consultant / reason / limit
    返回 {rows, total, by_reason, by_market}，前端用来做筛选条。
    """
    market = (request.args.get("market") or "").strip()
    consultant = (request.args.get("consultant") or "").strip()
    reason = (request.args.get("reason") or "").strip()
    try:
        limit = min(int(request.args.get("limit", 500)), 2000)
    except ValueError:
        limit = 500

    conds = ["健康值 <= %s"]
    args = [HEALTH_THRESHOLD]
    if market:
        conds.append("归属市场=%s")
        args.append(market)
    if consultant:
        conds.append("健康顾问=%s")
        args.append(consultant)
    if reason:
        conds.append("健康值原因 LIKE %s")
        args.append("%" + reason + "%")
    where = " AND ".join(conds)

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 订单号, 健康顾问, 归属市场, 购买属性, 健康值, 健康值原因, "
                "       是否人工干预, 买家姓名, 订单创建时间, 商品名称, 批次号 "
                "FROM ads_analysis_result WHERE " + where +
                " ORDER BY 健康值 ASC, 订单创建时间 DESC LIMIT %s",
                args + [limit])
            rows = cur.fetchall()
            cur.execute("SELECT COUNT(*) c FROM ads_analysis_result WHERE 健康值 <= %s",
                        (HEALTH_THRESHOLD,))
            total = int(cur.fetchone()["c"])
            # 原因按「主因」归类，而不是按完整原因串分组 ——
            # 「顾问离职+花名册冲突+自购唯一命中」这类会碎成几十个标签，筛选条没法用。
            cur.execute(
                "SELECT 健康值原因 FROM ads_analysis_result WHERE 健康值 <= %s",
                (HEALTH_THRESHOLD,))
            kind_cnt = {}
            for x in cur.fetchall():
                k = _reason_kind(x["健康值原因"])
                kind_cnt[k] = kind_cnt.get(k, 0) + 1
            by_reason = [{"原因": k, "数": v}
                         for k, v in sorted(kind_cnt.items(), key=lambda kv: -kv[1])]
            cur.execute(
                "SELECT 归属市场 AS m, COUNT(*) c FROM ads_analysis_result "
                "WHERE 健康值 <= %s GROUP BY 归属市场 ORDER BY c DESC", (HEALTH_THRESHOLD,))
            by_market = [{"市场": x["m"] or "（空）", "数": int(x["c"])} for x in cur.fetchall()]
        return jsonify({"ok": True, "data": {
            "rows": [_json_row(r) for r in rows], "total": total, "matched": len(rows),
            "by_reason": by_reason, "by_market": by_market}})
    finally:
        conn.close()


@bp.route("/analysis/override", methods=["POST"])
def manual_override():
    """人工改订单顾问关系。JSON: {order_no, new_consultant, operator}

    写 log_manual_override（留痕），更新 dws_order_matched 和
    ads_analysis_result 里该订单的顾问 + 健康值=100 + 是否人工干预=1。
    """
    data = request.get_json(force=True, silent=True) or {}
    order_no = (data.get("order_no") or "").strip()
    new_consultant = (data.get("new_consultant") or "").strip()
    operator = (data.get("operator") or "").strip() or "管理员"
    if not order_no or not new_consultant:
        return jsonify({"ok": False, "msg": "缺少 order_no 或 new_consultant"}), 400

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            # 查原顾问 + 原市场 + 原购买属性（留痕，并供重跑时还原）
            cur.execute(
                "SELECT 健康顾问, 归属市场, 购买属性 FROM dws_order_matched WHERE 订单号=%s",
                (order_no,))
            row = cur.fetchone()
            if row:
                old_consultant = row["健康顾问"] or ""
                old_market = row["归属市场"] or ""
                old_purchase = row["购买属性"] or ""
            else:
                # dws 里还没有（首次干预），回落到 ads 结果
                cur.execute(
                    "SELECT 健康顾问, 归属市场, 购买属性 FROM ads_analysis_result "
                    "WHERE 订单号=%s ORDER BY id DESC LIMIT 1", (order_no,))
                row2 = cur.fetchone()
                old_consultant = (row2["健康顾问"] or "") if row2 else ""
                old_market = (row2["归属市场"] or "") if row2 else ""
                old_purchase = (row2["购买属性"] or "") if row2 else ""

            # 记录干预（同订单覆盖留痕：靠 id 自增 + created_at 天然保留历史行）
            cur.execute(
                "INSERT INTO log_manual_override "
                "(订单号, 原顾问, 改前市场, 改前购买属性, 新顾问, 操作人) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (order_no, old_consultant, old_market, old_purchase,
                 new_consultant, operator))

            # 更新 dws_order_matched；若无则插一条（订单号唯一）
            # 保留原市场/购买属性（问题1修复：不再写成空串）
            cur.execute(
                "INSERT INTO dws_order_matched "
                "(订单号, 健康顾问, 归属市场, 购买属性, 健康值, 健康值原因, 是否人工干预) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) "
                "ON DUPLICATE KEY UPDATE "
                "健康顾问=VALUES(健康顾问), 健康值=VALUES(健康值), "
                "健康值原因=VALUES(健康值原因), 是否人工干预=VALUES(是否人工干预)",
                (order_no, new_consultant, old_market, old_purchase,
                 100, "人工干预", 1))

            # 更新 ads_analysis_result（只改顾问与健康值，市场/属性保持原样）
            cur.execute(
                "UPDATE ads_analysis_result SET 健康顾问=%s, 健康值=100, "
                "健康值原因='人工干预', 是否人工干预=1 WHERE 订单号=%s",
                (new_consultant, order_no))
        conn.commit()
        return jsonify({"ok": True, "data": {
            "order_no": order_no, "old_consultant": old_consultant,
            "new_consultant": new_consultant}})
    except Exception as e:
        conn.rollback()
        return jsonify({"ok": False, "msg": str(e)}), 500
    finally:
        conn.close()


@bp.route("/analysis/sync-status", methods=["GET"])
def sync_status():
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 维度类型, 文件名, 文件修改时间, 行数, 状态, created_at "
                "FROM log_sync ORDER BY id DESC LIMIT 20")
            rows = cur.fetchall()
        return jsonify({"ok": True, "data": [_json_row(r) for r in rows]})
    finally:
        conn.close()


@bp.route("/analysis/sources-overview", methods=["GET"])
def sources_overview():
    """数据采集页：展示 memberworkbench 数仓各维度源的数据情况。

    返回 4 个维度源（花名册/商品字典/小票/有赞订单）的行数、关键统计、
    最新同步时间（取自 log_sync）。
    """
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            def _count(table):
                cur.execute(f"SELECT COUNT(*) AS c FROM {table}")
                return int(cur.fetchone()["c"])

            def _latest(dim):
                cur.execute(
                    "SELECT id, 维度类型, 文件名, 行数, 状态, created_at "
                    "FROM log_sync WHERE 维度类型=%s ORDER BY id DESC LIMIT 1", (dim,))
                return cur.fetchone()

            # 花名册（2026-12-01 起读治理后的 dim_person，不再是旧的 dim_roster）
            cur.execute("SELECT 在职状态, COUNT(*) AS c FROM dim_person GROUP BY 在职状态")
            roster_st = {r["在职状态"] or "空": int(r["c"]) for r in cur.fetchall()}
            roster_stats = [{"k": "在职", "v": roster_st.get("在职", 0)},
                            {"k": "离职", "v": roster_st.get("离职", 0)},
                            {"k": "状态待定", "v": roster_st.get("空", 0)}]
            roster_count = _count("dim_person")

            # 商品字典
            cur.execute("SELECT COUNT(DISTINCT 一级分类) AS c FROM dim_goods_dict")
            goods_cat = int(cur.fetchone()["c"])
            goods_count = _count("dim_goods_dict")

            # 小票
            cur.execute("SELECT MIN(提单时间) AS mn, MAX(提单时间) AS mx, "
                        "COUNT(DISTINCT 消费者手机号) AS p FROM dim_ticket")
            t = cur.fetchone()
            ticket_count = _count("dim_ticket")

            # 有赞订单
            cur.execute("SELECT MIN(订单创建时间) AS mn, MAX(订单创建时间) AS mx FROM ods_youzan_order")
            y = cur.fetchone()
            cur.execute("SELECT 订单状态, COUNT(*) AS c FROM ods_youzan_order GROUP BY 订单状态")
            yz_st = {r["订单状态"] or "空": int(r["c"]) for r in cur.fetchall()}
            youzan_count = _count("ods_youzan_order")

            # 企业微信客户添加：每批源文件都是「全量快照」（后一份包含前一份的记录），
            # 所以这里只展示**最新批次**的行与统计，不能把多批相加（会重复计数）。
            cur.execute("SELECT 批次号, 状态, 原始行数, 匹配成功数, 未找到数, 文件名 "
                        "FROM log_qw_batch ORDER BY id DESC LIMIT 1")
            ql = cur.fetchone()
            qw_batch = ql["批次号"] if ql else ""
            if qw_batch:
                cur.execute("SELECT COUNT(*) AS c FROM ads_qw_contact WHERE 批次号=%s", (qw_batch,))
                qw_count = int(cur.fetchone()["c"])
                cur.execute("SELECT MAX(添加时间) AS mx FROM ads_qw_contact WHERE 批次号=%s", (qw_batch,))
                qw_row = cur.fetchone()
                # 添加时间是源文件里的 "2026/12/15 08:04" —— 统一成和其它卡一样的 YYYY-MM-DD
                qw_mx = (qw_row["mx"] or "").replace("/", "-")[:10] if (qw_row and qw_row["mx"]) else "—"
            else:
                qw_count, qw_mx = 0, "—"
            qw_stats = [
                {"k": "匹配成功", "v": (int(ql["匹配成功数"]) if ql else 0)},
                {"k": "未找到", "v": (int(ql["未找到数"]) if ql else 0)},
            ]

            def _fmt_t(v):
                if v is None:
                    return "—"
                s = str(v)
                return s[:10]  # 日期部分 YYYY-MM-DD

            def _sync_row(r):
                if not r:
                    return None
                return {"维度类型": r["维度类型"], "文件名": r["文件名"],
                        "行数": r["行数"], "状态": r["状态"],
                        "created_at": str(r["created_at"]) if r["created_at"] else ""}

            def _sync(dim):
                return _sync_row(_latest(dim))

            # 人员主档由「员工花名册 + 人事表」两份源文件驱动：谁后同步就显示谁。
            # 原来只看花名册 → 用户更新人事表（26.12.24）后卡片仍显示花名册文件名/时间，
            # 明明已检测并治理完也像是「检测没生效」（2026-12-25 反馈）。
            _person_rows = [r for r in (_latest("花名册"), _latest("人事表")) if r]
            _person_latest = max(_person_rows, key=lambda r: r["id"]) if _person_rows else None
            person_sync = _sync_row(_person_latest)
            person_sync_detail = {"花名册": _sync_row(_latest("花名册")),
                                  "人事表": _sync_row(_latest("人事表"))}

            ticket_mn, ticket_mx = _fmt_t(t["mn"]), _fmt_t(t["mx"])
            youzan_mn, youzan_mx = _fmt_t(y["mn"]), _fmt_t(y["mx"])

            # 数据最新日期：这个源里数据本身覆盖到哪一天（不是同步时间）
            data = [
                {"表名": "dim_person", "名称": "人员主档（花名册·人事表）", "行数": roster_count,
                 "统计": roster_stats, "同步": person_sync,
                 "同步明细": person_sync_detail, "最新日期": "—"},
                {"表名": "dim_goods_dict", "名称": "商品字典", "行数": goods_count,
                 "统计": [{"k": "一级分类数", "v": goods_cat}], "同步": _sync("商品字典"),
                 "最新日期": "—"},
                {"表名": "dim_ticket", "名称": "线下小票", "行数": ticket_count,
                 "统计": [{"k": "时间范围", "v": f"{ticket_mn} ~ {ticket_mx}"},
                          {"k": "唯一手机号", "v": int(t["p"])}], "同步": _sync("小票"),
                 "最新日期": ticket_mx},
                {"表名": "ods_youzan_order", "名称": "有赞订单", "行数": youzan_count,
                 "统计": [{"k": "时间范围", "v": f"{youzan_mn} ~ {youzan_mx}"},
                          {"k": "已完成", "v": yz_st.get("已完成", 0)},
                          {"k": "已关闭", "v": yz_st.get("已关闭", 0)},
                          {"k": "待发货", "v": yz_st.get("待发货", 0)},
                          {"k": "已发货", "v": yz_st.get("已发货", 0)}],
                 "同步": _sync("有赞订单"), "最新日期": youzan_mx},
                {"表名": "ads_qw_contact", "名称": "企业微信客户添加", "行数": qw_count,
                 "统计": qw_stats, "同步": _sync("企业微信"), "最新日期": qw_mx},
            ]
        # 监测服务是否存活：前端据此提示「源文件变更不会被自动检测」，不再静默展示旧时间
        from services import monitor_guard
        monitor_alive = monitor_guard.probe()
        return jsonify({"ok": True, "data": data, "monitor_alive": monitor_alive})
    finally:
        conn.close()


@bp.route("/analysis/run-log", methods=["GET"])
def run_log():
    """查询运行历史。query: task_key(可选), month(时间区间，可选), limit"""
    task_key = (request.args.get("task_key") or "").strip()
    month = (request.args.get("month") or "").strip()
    try:
        limit = min(int(request.args.get("limit", 50)), 200)
    except ValueError:
        limit = 50

    conds = []
    args = []
    if task_key:
        conds.append("任务ID=%s")
        args.append(task_key)
    if month:
        conds.append("时间区间=%s")
        args.append(month)
    where = ("WHERE " + " AND ".join(conds)) if conds else ""

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT r.*, a.名称 AS 任务名称 FROM analysis_run_log r "
                f"LEFT JOIN analysis a ON a.任务键 = r.任务ID {where} "
                "ORDER BY r.id DESC LIMIT %s",
                args + [limit])
            rows = cur.fetchall()
        return jsonify({"ok": True, "data": [_json_row(r) for r in rows]})
    finally:
        conn.close()


@bp.route("/analysis/download", methods=["GET"])
def download_result():
    """下载某任务某区间明细总表（CSV：前10列固定顺序 + 末尾健康值/健康值原因；不脱敏，用户 m09719）。

    query: task_key, month 或 batch
    """
    task_key = (request.args.get("task_key") or "").strip()
    month = (request.args.get("month") or "").strip()
    batch = (request.args.get("batch") or "").strip()
    if not task_key or (not month and not batch):
        return jsonify({"ok": False, "msg": "缺少 task_key 或 month/batch"}), 400

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            if batch:
                cur.execute(
                    "SELECT * FROM ads_analysis_result "
                    "WHERE 任务ID=%s AND 批次号=%s ORDER BY 健康顾问, 订单号",
                    (task_key, batch))
            else:
                start, end_exclusive, _label = parse_range(month)
                cur.execute(
                    "SELECT * FROM ads_analysis_result "
                    "WHERE 任务ID=%s AND 订单创建时间 >= %s AND 订单创建时间 < %s "
                    "ORDER BY 健康顾问, 订单号",
                    (task_key, start, end_exclusive))
            rows = cur.fetchall()
    finally:
        conn.close()

    # 映射到 10 列产出（列名对齐）
    col_map = {
        "健康顾问": "健康顾问", "归属市场": "归属市场", "订单号": "订单号",
        "商品名称": "商品名称", "订单创建时间": "订单创建时间",
        "买家姓名": "买家姓名", "买家手机号": "买家手机号",
        "订单抵用积分数": "订单抵用积分数",
        "商品实际成交金额": "订单成交金额",
        "购买属性": "购买属性",
        "健康值": "健康值", "健康值原因": "健康值原因",
    }
    buf = io.StringIO()
    buf.write(",".join(OUTPUT_COLUMNS) + "\n")
    for r in rows:
        vals = []
        for c in OUTPUT_COLUMNS:
            src = col_map[c]
            v = r.get(src)
            if c == "买家手机号":
                # 用户 m09719：明细总表不脱敏，ADS 存完整号就原样输出。
                v = v if v is not None else ""
            elif c == "商品实际成交金额":
                v = trim_amount(v)         # 下载时去尾零（ADS 存的是原始值）
            elif c == "订单创建时间" and v:
                v = str(v)
            vals.append(str(v if v is not None else ""))
        # 简单 CSV 转义（字段含逗号/引号）
        buf.write(",".join(
            '"' + v.replace('"', '""') + '"' if ("," in v or '"' in v or "\n" in v) else v
            for v in vals) + "\n")

    output = buf.getvalue()
    buf.close()
    return send_file(
        io.BytesIO(output.encode("utf-8-sig")),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"{task_key}_{month}_明细.csv",
    )
