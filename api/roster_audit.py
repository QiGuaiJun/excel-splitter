# -*- coding: utf-8 -*-
"""花名册变更记录 API：批次列表 / 明细 / 个人轨迹 / 导出 Excel。"""
import io
import os
import datetime
from flask import Blueprint, jsonify, request, send_file
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

from db.memberworkbench import get_mw_connection

bp = Blueprint("roster_audit", __name__)


def _q(sql, args=()):
    c = get_mw_connection()
    try:
        with c.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()
    finally:
        c.close()


@bp.route("/roster-audit/batches", methods=["GET"])
def batches():
    """批次列表：可按来源/状态筛选，含每批成功/失败数。"""
    where, args = [], []
    src = request.args.get("source", "").strip()
    status = request.args.get("status", "").strip()
    if src:
        where.append("触发来源=%s"); args.append(src)
    if status:
        where.append("状态=%s"); args.append(status)
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    rows = _q("""SELECT 批次ID,触发来源,开始时间,结束时间,状态,
                        处理总数,成功数,失败数,摘要,来源凭证
                 FROM log_roster_batch %s ORDER BY 批次ID DESC LIMIT 500""" % wsql, args)
    return jsonify({"ok": True, "data": rows})


@bp.route("/roster-audit/changes", methods=["GET"])
def changes():
    """明细列表：可按批次/姓名/手机号/字段/结果/时间区间筛选。"""
    where, args = [], []
    for param, col in (("batch", "批次ID"), ("name", "员工姓名"),
                       ("phone", "识别手机号"), ("field", "字段名"),
                       ("result", "结果"), ("source", "触发来源")):
        v = request.args.get(param, "").strip()
        if v:
            where.append("`%s`=%%s" % col); args.append(v)
    if request.args.get("name_like", "").strip():
        where.append("员工姓名 LIKE %s"); args.append("%" + request.args["name_like"].strip() + "%")
    if request.args.get("date_from", "").strip():
        where.append("时间>=%s"); args.append(request.args["date_from"].strip() + " 00:00:00")
    if request.args.get("date_to", "").strip():
        where.append("时间<=%s"); args.append(request.args["date_to"].strip() + " 23:59:59")
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    rows = _q("""SELECT 变更ID,批次ID,人员ID,员工姓名,识别手机号,字段名,原值,新值,
                        变更类型,结果,失败原因,操作人,触发来源,来源凭证,时间
                 FROM log_roster_change %s ORDER BY 时间 DESC,变更ID DESC LIMIT 2000""" % wsql, args)
    return jsonify({"ok": True, "data": rows})


@bp.route("/roster-audit/person", methods=["GET"])
def person_trace():
    """个人轨迹：输入姓名或手机号，按时间倒序列出所有改动。"""
    kw = request.args.get("kw", "").strip()
    if not kw:
        return jsonify({"ok": True, "data": []})
    like = "%" + kw + "%"
    rows = _q("""SELECT 变更ID,批次ID,员工姓名,识别手机号,字段名,原值,新值,
                        变更类型,结果,失败原因,操作人,触发来源,来源凭证,时间
                 FROM log_roster_change
                 WHERE 员工姓名 LIKE %s OR 识别手机号 LIKE %s
                 ORDER BY 时间 DESC,变更ID DESC LIMIT 500""", (like, like))
    return jsonify({"ok": True, "data": rows})


@bp.route("/roster-audit/summary", methods=["GET"])
def summary():
    """顶部统计：总批次/总变化/失败数/各来源分布。"""
    c = get_mw_connection()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) n FROM log_roster_batch")
            nb = cur.fetchone()["n"]
            cur.execute("SELECT COUNT(*) n FROM log_roster_change")
            nc = cur.fetchone()["n"]
            cur.execute("SELECT COUNT(*) n FROM log_roster_change WHERE 结果='失败'")
            nf = cur.fetchone()["n"]
            cur.execute("SELECT 触发来源, COUNT(*) n FROM log_roster_batch GROUP BY 触发来源 ORDER BY n DESC")
            bysrc = cur.fetchall()
    finally:
        c.close()
    return jsonify({"ok": True, "data": {
        "batches": nb, "changes": nc, "failed": nf, "by_source": bysrc,
    }})


@bp.route("/roster-audit/export", methods=["GET"])
def export():
    """把当前筛选结果导出 xlsx：batch sheet + change sheet。"""
    batches_rows = _q("""SELECT 批次ID,触发来源,开始时间,结束时间,状态,
                                处理总数,成功数,失败数,摘要,来源凭证
                         FROM log_roster_batch ORDER BY 批次ID DESC""")
    changes_rows = _q("""SELECT 变更ID,批次ID,人员ID,员工姓名,识别手机号,字段名,原值,新值,
                                变更类型,结果,失败原因,操作人,触发来源,来源凭证,时间
                         FROM log_roster_change ORDER BY 时间 DESC,变更ID DESC""")

    wb = Workbook()
    hdfill = PatternFill("solid", fgColor="1D1D1F")
    hdfont = Font(color="FFFFFF", bold=True)
    failfill = PatternFill("solid", fgColor="FFEBE9")

    def write_sheet(ws, headers, rows):
        ws.append(headers)
        for i, h in enumerate(headers, 1):
            cell = ws.cell(row=1, column=i)
            cell.fill = hdfill; cell.font = hdfont
            cell.alignment = Alignment(horizontal="center", vertical="center")
        for r in rows:
            ws.append([r.get(h, "") for h in headers])
        # 结果列标红
        if "结果" in headers:
            ri = headers.index("结果") + 1
            for row in range(2, ws.max_row + 1):
                if ws.cell(row=row, column=ri).value == "失败":
                    for col in range(1, len(headers) + 1):
                        ws.cell(row=row, column=col).fill = failfill
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = "A1:%s%d" % (chr(64 + len(headers)), ws.max_row)

    bh = ["批次ID", "触发来源", "开始时间", "结束时间", "状态",
          "处理总数", "成功数", "失败数", "摘要", "来源凭证"]
    ch = ["变更ID", "批次ID", "人员ID", "员工姓名", "识别手机号", "字段名", "原值", "新值",
          "变更类型", "结果", "失败原因", "操作人", "触发来源", "来源凭证", "时间"]
    write_sheet(wb.active, bh, batches_rows)
    wb.active.title = "批次"
    ws2 = wb.create_sheet("明细")
    write_sheet(ws2, ch, changes_rows)

    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    fname = "花名册变更记录_%s.xlsx" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    return send_file(bio, as_attachment=True, download_name=fname,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
