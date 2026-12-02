# -*- coding: utf-8 -*-
"""数仓数据表 API：把 memberworkbench 里的真实表暴露给「数据分发」模块选用。

背景（为什么需要这个模块）：
「数据分发」步骤 1 的上方有「从数据源中心选择」按钮，它原来读的是
/api/sources —— 那张表在 3307 excel_workbench_test.data_sources 里，是
一个**手工登记的 Excel 文件清单**，长期 0 行，所以弹窗永远显示
「暂无已就绪的 Excel 数据源」，而用户真正要选的（分析结果、人员主档、
小票…）都在 3306 memberworkbench 里，从来就没出现在这个弹窗里。

本模块做两件事：
1. GET  /api/warehouse/tables  列出可供分发的数仓表（白名单，带行数/列数/说明）
2. POST /api/warehouse/export  把选中的表导出成 xlsx 落到 uploads/，返回与
   /api/inspect 完全一致的响应结构，这样分发模块的后续流程（选子表、选字段、
   脱敏、汇总、拆分）一行都不用改。

安全：表名只允许出现在白名单里，绝不拼接请求里的原始字符串。
"""
import os
import re
import uuid

import pymysql
from flask import Blueprint, jsonify, request

from api.paths_config import UPLOAD_DIR
from db.memberworkbench import get_mw_connection

bp = Blueprint("warehouse", __name__)

# 可供「数据分发」使用的表。顺序即界面上展示的顺序：先给结论表，再给明细。
TABLES = [
    ("ads_analysis_result", "分析结果（订单归属结论）",
     "每个订单一条当前结论：健康顾问、归属市场、购买属性、健康值。分发时通常按「归属市场」拆分。"),
    ("dws_order_matched", "订单匹配结果", "订单号 + 顾问 + 市场 + 健康值，比分析结果少商品列。"),
    ("dwd_order_cleaned", "清洗后订单明细", "过滤掉已关闭订单后的明细，含完整手机号（未脱敏）。"),
    ("ods_youzan_order", "有赞订单原始表", "有赞导出的原始订单行，一单多商品会有多行。"),
    ("dim_person", "人员主档（花名册）", "治理后的 6100 人主档，含部门、市场、在职状态、健康顾问标记。"),
    ("dim_person_phone", "人员手机号", "人员与手机号的对应关系，一人多号会多行。"),
    ("dim_ticket", "线下小票", "会员小票全量，30 万行，导出较慢。"),
    ("dim_goods_dict", "商品分类字典", "商品名到一级分类的映射。"),
]

_NAMES = {t[0] for t in TABLES}
_DESC = {t[0]: (t[1], t[2]) for t in TABLES}

# 导出时剔掉的内部列：自增 id、落库时间、批次号——分发给市场/顾问的表格里
# 这些既没用又会让人误以为是业务字段。
_DROP_COLS = {"id", "created_at", "updated_at", "批次号", "任务ID"}

# 大表导出上限：distribute 的 split 会把整个 xlsx 读进内存，30 万行小票
# 导出来会让浏览器和 pandas 都很吃力。超出上限就截断并在响应里如实说明。
_LIMIT = {
    "dim_ticket": 100000,
}
_DEFAULT_LIMIT = 0  # 0 = 不限制


def _count(cur, table):
    cur.execute("SELECT COUNT(*) AS c FROM `%s`" % table)
    return int(cur.fetchone()["c"])


@bp.route("/warehouse/tables", methods=["GET"])
def list_tables():
    """列出可供分发的数仓表。行数取实时值，取不到就给 0，不让整个列表失败。"""
    conn = get_mw_connection()
    out = []
    try:
        with conn.cursor() as cur:
            for name, label, desc in TABLES:
                try:
                    cur.execute("SELECT COUNT(*) AS c FROM `%s`" % name)
                    rows = int(cur.fetchone()["c"])
                    cur.execute("SHOW COLUMNS FROM `%s`" % name)
                    # DictCursor 下 SHOW COLUMNS 每行是 {"Field": 列名, "Type": ...}，
                    # 用 c[0] 会抛 KeyError: 0（曾导致整个列表误显示为 0 行）
                    cols = len([c for c in cur.fetchall()
                                if (c.get("Field") if isinstance(c, dict) else c[0]) not in _DROP_COLS])
                    err = ""
                except Exception as e:  # 表不存在 / 权限问题，不影响其它表
                    rows, cols, err = 0, 0, str(e)[:120]
                out.append({
                    "table": name,
                    "label": label,
                    "desc": desc,
                    "rows": rows,
                    "cols": cols,
                    "error": err,
                    "export_limit": _LIMIT.get(name, _DEFAULT_LIMIT),
                })
    finally:
        conn.close()
    return jsonify({"ok": True, "data": out})


@bp.route("/warehouse/export", methods=["POST"])
def export_table():
    """把选中的数仓表导出为 xlsx，返回与 /api/inspect 相同结构。

    分发模块拿到 file_id 后就能照常走「选子表 → 选字段 → 脱敏 → 汇总 → 拆分」，
    因为这跟用户自己上传一个 Excel 没有区别。
    """
    body = request.get_json(force=True, silent=True) or {}
    table = (body.get("table") or "").strip()
    if table not in _NAMES:
        return jsonify({"ok": False, "msg": "不支持的数据表：%s" % table}), 400

    limit = _LIMIT.get(table, _DEFAULT_LIMIT)
    truncated = False

    from openpyxl import Workbook

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM `%s`" % table)
            total = int(cur.fetchone()["c"])
            sql = "SELECT * FROM `%s`" % table
            if limit and total > limit:
                sql += " LIMIT %d" % limit
                truncated = True
            cur.execute(sql)
            rows = cur.fetchall()
            all_cols = [d[0] for d in cur.description] if cur.description else []
            columns = [c for c in all_cols if c not in _DROP_COLS]
    finally:
        conn.close()

    wb = Workbook(write_only=True)
    ws = wb.create_sheet(title=_DESC[table][0][:30] or "Sheet1")
    ws.append(columns)
    for r in rows:
        line = []
        for c in columns:
            v = r.get(c)
            # openpyxl 不认 datetime，统一转字符串；jsonify 会把 datetime 序列化成
            # GMT 串（界面会显示成 "Fri, 27 Nov 2026 21:06:21 GMT"），所以这里先转好。
            if v is not None and not isinstance(v, (int, float, str)):
                if hasattr(v, "strftime"):
                    v = v.strftime("%Y-%m-%d %H:%M:%S" if hasattr(v, "hour") else "%Y-%m-%d")
                else:
                    v = str(v)
            line.append(v)
        ws.append(line)

    file_id = uuid.uuid4().hex + ".xlsx"
    path = os.path.join(UPLOAD_DIR, file_id)
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    wb.save(path)

    # 与 /api/inspect 保持一致：columns / preview / colMeta 都要有，
    # 否则分发的字段勾选面板渲染不出来。
    def _cell(v):
        """预览用：datetime 转本地格式串，避免 jsonify 输出 GMT 串（界面会差 8 小时）。"""
        if v is None:
            return ""
        if hasattr(v, "strftime"):
            return v.strftime("%Y-%m-%d %H:%M:%S" if hasattr(v, "hour") else "%Y-%m-%d")
        return v

    preview = []
    for r in rows[:3]:
        preview.append([_cell(r.get(c)) for c in columns])
    col_meta = {}
    for c in columns:
        vals = [r.get(c) for r in rows[:300] if r.get(c) not in (None, "")]
        num = 0
        for v in vals:
            try:
                float(v)
                num += 1
            except (TypeError, ValueError):
                pass
        is_num = bool(vals) and num / len(vals) > 0.8
        col_meta[c] = {"numeric": is_num, "measure": is_num}

    sheets = [{
        "name": ws.title,
        "columns": columns,
        "preview": preview,
        "colMeta": col_meta,
    }]

    note = ""
    if truncated:
        note = "该表共 %d 行，已按上限导出前 %d 行" % (total, limit)

    return jsonify({
        "ok": True,
        "file_id": file_id,
        "filename": "%s.xlsx" % _DESC[table][0],
        "table": table,
        "row_count": len(rows),
        "total_rows": total,
        "truncated": truncated,
        "note": note,
        "sheets": sheets,
    })
