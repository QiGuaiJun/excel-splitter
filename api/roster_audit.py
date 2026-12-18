# -*- coding: utf-8 -*-
"""花名册变更记录 API：批次列表 / 明细 / 个人轨迹 / 卡片流 / 导出 Excel。"""
import io
import os
import re
import datetime
from flask import Blueprint, jsonify, request, send_file
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

from db.memberworkbench import get_mw_connection

bp = Blueprint("roster_audit", __name__)

_CHANGE_COLS = """变更ID,批次ID,人员ID,员工姓名,识别手机号,字段名,原值,新值,
                   变更类型,结果,失败原因,操作人,触发来源,来源凭证,图像引擎,时间"""

# 用户 2026-12-08：系统自动对比产生的记录不在卡片/导出中展示（不是人工操作，展示无意义）
EXCLUDE_OPERATOR = "系统自动对比"


def _q(sql, args=()):
    c = get_mw_connection()
    try:
        with c.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()
    finally:
        c.close()


def _mask_phone(p):
    """138****5678；空值原样返回。"""
    v = str(p or "").strip()
    return v[:3] + "****" + v[-4:] if len(v) == 11 else v


def _fmt_time(t):
    """datetime → 'YYYY-MM-DD HH:MM:SS' 字符串；避免 jsonify 序列化成 HTTP 日期格式
    （'Mon, 07 Dec 2026 16:03:07 GMT'）导致前端 slice 后只剩英文星期月份、丢了时刻。"""
    if t is None:
        return ""
    if isinstance(t, datetime.datetime):
        return t.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(t, datetime.date):
        return t.strftime("%Y-%m-%d")
    s = str(t).strip()
    # 已是字符串也规整一下（防 HTTP 日期串混入）
    return s if re.match(r"^\d{4}-\d{2}-\d{2}", s) else s


def _filtered_changes():
    """按当前卡片页的筛选条件取字段记录（source/result/kw/date_from/date_to）。
    固定排除「系统自动对比」产生的记录（不是人工操作，用户 2026-12-08 要求不展示）。"""
    where, args = [], []
    where.append("(操作人 IS NULL OR 操作人<>%s)"); args.append(EXCLUDE_OPERATOR)
    src = request.args.get("source", "").strip()
    result = request.args.get("result", "").strip()
    kw = request.args.get("kw", "").strip()
    if src:
        where.append("触发来源=%s"); args.append(src)
    if result:
        where.append("结果=%s"); args.append(result)
    if kw:
        like = "%" + kw + "%"
        where.append("(员工姓名 LIKE %s OR 识别手机号 LIKE %s)"); args += [like, like]
    if request.args.get("date_from", "").strip():
        where.append("时间>=%s"); args.append(request.args["date_from"].strip() + " 00:00:00")
    if request.args.get("date_to", "").strip():
        where.append("时间<=%s"); args.append(request.args["date_to"].strip() + " 23:59:59")
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    return _q("SELECT %s FROM log_roster_change %s "
              "ORDER BY 时间 DESC,变更ID DESC LIMIT 50000" % (_CHANGE_COLS, wsql), args)


def _group_cards(rows):
    """按「手机号+批次」聚合成卡片；空手机号每条独立成卡（用变更ID做键）。

    特例：同一手机号跨批次的「整人新增」合并为一张卡——快速录入与花名册治理
    会对同一次新增各记一条，展示时合并，底层审计日志不动。
    """
    groups = {}
    CT_ADD = "新增"  # 与 services/roster_audit.py 的 CT_ADD 保持一致（避免循环依赖）
    for r in rows:
        phone = str(r["识别手机号"] or "").strip()
        is_add = (phone and r["变更类型"] == CT_ADD
                  and str(r["字段名"] or "").strip() in ("整人", ""))
        if is_add:
            key = ("add", phone)  # 跨批次合并：快速录入 + 花名册治理的重复新增
        else:
            key = ("phone", phone, r["批次ID"]) if phone else ("row", r["变更ID"])
        g = groups.get(key)
        if g is None:
            g = groups[key] = {
                "key": "_".join(str(x) for x in key), "批次ID": r["批次ID"],
                "员工姓名": r["员工姓名"] or "", "识别手机号": _mask_phone(phone),
                "_raw_phone": phone,  # 内部用：查主档身份信息，返回前剥离
                "所在部门": "", "岗位角色": "", "在职状态": "",
                "触发来源": r["触发来源"] or "", "操作人": r["操作人"] or "",
                "来源凭证": r["来源凭证"] or "", "时间": _fmt_time(r["时间"]),
                "图像引擎": r.get("图像引擎") or "",
                "结果": r["结果"] or "", "失败原因": "", "fields": [],
                "_rich": 0,  # 内部用：合并时优先保留信息更全的记录
            }
        else:
            # 合并新增卡时，元信息优先取「有凭证 / 快速录入」那条
            rich = (1 if r["来源凭证"] else 0) + (1 if r["触发来源"] == "快速录入" else 0)
            if is_add and rich > g["_rich"]:
                g["_rich"] = rich
                g["批次ID"] = r["批次ID"]
                g["触发来源"] = r["触发来源"] or ""
                g["操作人"] = r["操作人"] or ""
                g["来源凭证"] = r["来源凭证"] or ""
                g["时间"] = _fmt_time(r["时间"])
                if r.get("图像引擎"):
                    g["图像引擎"] = r["图像引擎"]
        if r["结果"] == "失败" and not g["失败原因"]:
            g["失败原因"] = r["失败原因"] or "失败"
        if r["员工姓名"] and not g["员工姓名"]:
            g["员工姓名"] = r["员工姓名"]
        # 合并卡内重复的「新增整人」字段只保留一条
        if is_add and any(f["字段名"] == (r["字段名"] or "") and f["变更类型"] == CT_ADD
                          for f in g["fields"]):
            continue
        g["fields"].append({
            "字段名": r["字段名"] or "", "原值": r["原值"] or "", "新值": r["新值"] or "",
            "变更类型": r["变更类型"] or "", "结果": r["结果"] or "",
        })
    cards = sorted(groups.values(), key=lambda g: (str(g["时间"] or ""), g["key"]), reverse=True)
    for c in cards:
        c.pop("_rich", None)
    return cards


def fill_identity(cards):
    """按完整手机号批量查主档当前值，填入部门/岗位/状态；查不到的留空。
    只查当前页卡片，避免全量关联。"""
    phones = [c.get("_raw_phone") for c in cards if c.get("_raw_phone")]
    if not phones:
        for c in cards:
            c.pop("_raw_phone", None)
        return cards
    uniq = list(dict.fromkeys(phones))
    info = {}
    c = get_mw_connection()
    try:
        with c.cursor() as cur:
            # 分批 IN 查询（上限约 500）
            for i in range(0, len(uniq), 500):
                chunk = uniq[i:i + 500]
                ph = ",".join(["%s"] * len(chunk))
                cur.execute("""SELECT ph.手机号, p.所在部门, p.岗位角色, p.在职状态
                               FROM dim_person_phone ph JOIN dim_person p ON p.id=ph.人员ID
                               WHERE ph.手机号 IN (%s)""" % ph, chunk)
                for r in cur.fetchall():
                    info[r["手机号"]] = r
    finally:
        c.close()
    for card in cards:
        raw = card.pop("_raw_phone", None)
        r = info.get(raw) if raw else None
        if r:
            card["所在部门"] = r["所在部门"] or ""
            card["岗位角色"] = r["岗位角色"] or ""
            card["在职状态"] = r["在职状态"] or ""
    return cards


@bp.route("/roster-audit/cards", methods=["GET"])
def cards():
    """卡片流：一人+一批次=一张卡片，按时间倒序分页。"""
    try:
        page = max(1, int(request.args.get("page", "1")))
        size = max(1, min(200, int(request.args.get("size", "50"))))
    except ValueError:
        page, size = 1, 50
    all_cards = _group_cards(_filtered_changes())
    total = len(all_cards)
    pages = max(1, (total + size - 1) // size)
    page = min(page, pages)
    page_cards = fill_identity(all_cards[(page - 1) * size: page * size])
    return jsonify({"ok": True, "data": {
        "total": total, "pages": pages, "page": page, "size": size,
        "cards": page_cards,
    }})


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
    where.append("(操作人 IS NULL OR 操作人<>%s)"); args.append(EXCLUDE_OPERATOR)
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
                         变更类型,结果,失败原因,操作人,触发来源,来源凭证,图像引擎,时间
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
                         变更类型,结果,失败原因,操作人,触发来源,来源凭证,图像引擎,时间
                  FROM log_roster_change
                 WHERE (操作人 IS NULL OR 操作人<>%s) AND (员工姓名 LIKE %s OR 识别手机号 LIKE %s)
                 ORDER BY 时间 DESC,变更ID DESC LIMIT 500""", (EXCLUDE_OPERATOR, like, like))
    return jsonify({"ok": True, "data": rows})


@bp.route("/roster-audit/summary", methods=["GET"])
def summary():
    """顶部统计：总批次/总变化/失败数/各来源分布。"""
    c = get_mw_connection()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) n FROM log_roster_batch")
            nb = cur.fetchone()["n"]
            cur.execute("SELECT COUNT(*) n FROM log_roster_change WHERE (操作人 IS NULL OR 操作人<>%s)",
                        (EXCLUDE_OPERATOR,))
            nc = cur.fetchone()["n"]
            cur.execute("SELECT COUNT(*) n FROM log_roster_change WHERE 结果='失败' AND (操作人 IS NULL OR 操作人<>%s)",
                        (EXCLUDE_OPERATOR,))
            nf = cur.fetchone()["n"]
            # 来源分布改为按可见记录统计（否则下拉里会出现只有系统对比记录的来源）
            cur.execute("""SELECT 触发来源, COUNT(*) n FROM log_roster_change
                           WHERE (操作人 IS NULL OR 操作人<>%s)
                           GROUP BY 触发来源 ORDER BY n DESC""", (EXCLUDE_OPERATOR,))
            bysrc = cur.fetchall()
            # 图像引擎分布：让变更记录模块一眼看到各引擎用了多少次
            cur.execute("""SELECT 图像引擎, COUNT(*) n FROM log_roster_change
                           WHERE (操作人 IS NULL OR 操作人<>%s)
                           GROUP BY 图像引擎 ORDER BY n DESC""", (EXCLUDE_OPERATOR,))
            byengine = cur.fetchall()
    finally:
        c.close()
    return jsonify({"ok": True, "data": {
        "batches": nb, "changes": nc, "failed": nf, "by_source": bysrc,
        "by_engine": byengine,
    }})


@bp.route("/roster-audit/export", methods=["GET"])
def export():
    """把当前筛选结果导出 xlsx：batch sheet + change sheet。"""
    batches_rows = _q("""SELECT 批次ID,触发来源,开始时间,结束时间,状态,
                                处理总数,成功数,失败数,摘要,来源凭证
                         FROM log_roster_batch ORDER BY 批次ID DESC""")
    changes_rows = _filtered_changes()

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
          "变更类型", "结果", "失败原因", "操作人", "触发来源", "来源凭证", "图像引擎", "时间"]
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
