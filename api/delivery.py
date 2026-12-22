# -*- coding: utf-8 -*-
"""交差文件生成 API。

从分析结果（ads_analysis_result）按「归属市场」一键生成按市场拆分的 xlsx：
- 每个市场一个文件（明细 11 列 + 汇总 4 列，红色汇总标签）
- 归属市场空的单 → 「其他/无法归属」单独文件
- 脱敏/姓名改写/金额去尾零走 services.delivery（纯函数）

路由：
- POST /api/delivery/browse_folder  弹系统文件夹选择框（复用 distribute 的做法）
- POST /api/delivery/generate       按批次/区间生成文件到指定文件夹，返回文件清单
"""
from __future__ import annotations

import datetime
import os
import re
import threading

import openpyxl
from flask import Blueprint, jsonify, request
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from db.memberworkbench import get_mw_connection
from services.delivery import (
    DETAIL_COLS, SUMMARY_COLS, NO_MARKET, build_deliverables,
)
from api.analysis import parse_range

bp = Blueprint("delivery", __name__)

SUMMARY_TAB_COLOR = "FFFF0000"
_tk_lock = threading.Lock()

HEAD_FILL = PatternFill("solid", fgColor="1D1D1F")
HEAD_FONT = Font(color="FFFFFF", bold=True, size=11)
THIN = Side(style="thin", color="D9D9D9")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
TOTAL_FILL = PatternFill("solid", fgColor="FFF3E0")
CUSTOMER_FILL = PatternFill("solid", fgColor="FFFF00")   # 顾客行标黄（用户 m09607）


@bp.route("/delivery/browse_folder", methods=["POST"])
def browse_folder():
    """弹出系统文件夹选择框。"""
    if not _tk_lock.acquire(blocking=False):
        return jsonify(ok=False, msg="选择框已打开，请先在弹出的窗口中选择"), 409
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.wm_attributes("-topmost", 1)
        path = filedialog.askdirectory(title="选择交差文件的输出文件夹")
        root.destroy()
        if path:
            return jsonify(ok=True, path=path)
        return jsonify(ok=False, msg="已取消选择"), 200
    except Exception as e:
        return jsonify(ok=False, msg=f"无法弹出选择窗口：{e}，可直接粘贴文件夹路径"), 200
    finally:
        _tk_lock.release()


def _fetch_rows(task_key, month, batch):
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            if batch:
                if not re.fullmatch(r"[A-Za-z0-9_.-]+", batch):
                    raise ValueError("批次号格式无效")
                cur.execute(
                    "SELECT * FROM ads_analysis_result WHERE 任务ID=%s AND 批次号=%s",
                    (task_key, batch))
            else:
                start, end_exclusive, _ = parse_range(month)
                cur.execute(
                    "SELECT * FROM ads_analysis_result WHERE 任务ID=%s "
                    "AND 订单创建时间 >= %s AND 订单创建时间 < %s",
                    (task_key, start, end_exclusive))
            return cur.fetchall()
    finally:
        conn.close()


def _disp_width(s):
    """中文按 2 个字符宽度算，避免汇总表列宽不够、内容被遮挡（用户 m09607）。"""
    s = str(s or "")
    return sum(2 if ord(ch) > 127 else 1 for ch in s)


def _autofit(ws):
    for col in ws.columns:
        letter = get_column_letter(col[0].column)
        width = max((_disp_width(c.value) for c in col), default=4)
        ws.column_dimensions[letter].width = min(max(width + 2, 8), 44)
    ws.freeze_panes = "A2"


DETAIL_NUM_COLS = {"订单抵用积分数", "商品实际成交金额"}
SUMMARY_NUM_COLS = {"订单数", "抵用积分数合计", "成交金额合计"}


def _to_excel_number(val):
    """金额/积分/订单数列转为真正的 int/float 写入 Excel 数字单元格，便于公式求和。"""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return val
    s = str(val).strip()
    if not s:
        return ""
    try:
        f = float(s)
        return int(f) if f == int(f) else f
    except (ValueError, TypeError):
        return val


def _write_one(path, data, market, suffix):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "明细"
    ws.append(DETAIL_COLS)
    for c in ws[1]:
        c.fill = HEAD_FILL; c.font = HEAD_FONT
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = BORDER
    for d in data["明细"]:
        ws.append([
            _to_excel_number(d[c]) if c in DETAIL_NUM_COLS else d[c]
            for c in DETAIL_COLS
        ])
        # 顾客购整行标黄（用户 m09607）
        if str(d.get("购买属性") or "").strip() == "顾客":
            for cell in ws[ws.max_row]:
                cell.fill = CUSTOMER_FILL
    # 手机号列文本格式，防止科学计数法
    phone_idx = DETAIL_COLS.index("买家手机号") + 1
    for row in ws.iter_rows(min_row=2, min_col=phone_idx, max_col=phone_idx):
        for cell in row:
            cell.number_format = "@"
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.border = BORDER
            cell.alignment = Alignment(vertical="center")
    _autofit(ws)

    ws2 = wb.create_sheet("汇总")
    ws2.sheet_properties.tabColor = SUMMARY_TAB_COLOR
    ws2.append(SUMMARY_COLS)
    for c in ws2[1]:
        c.fill = HEAD_FILL; c.font = HEAD_FONT
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = BORDER
    for s in data["汇总"]:
        ws2.append([
            _to_excel_number(s[c]) if c in SUMMARY_NUM_COLS else s[c]
            for c in SUMMARY_COLS
        ])
    for row in ws2.iter_rows(min_row=2):
        for cell in row:
            cell.border = BORDER
            cell.alignment = Alignment(vertical="center")
    # 合计行标色
    last = ws2.max_row
    for c in ws2[last]:
        c.fill = TOTAL_FILL; c.font = Font(bold=True)
    _autofit(ws2)

    fname = "%s-积分加钱购明细（%s）.xlsx" % (market, suffix)
    fpath = os.path.join(path, fname)
    wb.save(fpath)
    return fpath, fname


@bp.route("/delivery/generate", methods=["POST"])
def generate():
    cfg = request.get_json(force=True, silent=True) or {}
    task_key = str(cfg.get("task_key") or "").strip()
    month = str(cfg.get("month") or "").strip()
    batch = str(cfg.get("batch") or "").strip()
    out_dir = str(cfg.get("output_dir") or "").strip()
    if not task_key or (not month and not batch):
        return jsonify(ok=False, msg="缺少 task_key 或 month/batch"), 400
    if not out_dir or not os.path.isdir(out_dir):
        return jsonify(ok=False, msg="请选择有效的输出文件夹"), 400

    try:
        rows = _fetch_rows(task_key, month, batch)
    except Exception as e:
        return jsonify(ok=False, msg=f"读取分析结果失败：{e}"), 500
    if not rows:
        return jsonify(ok=False, msg="该批次/区间没有分析结果，请先运行分析"), 404

    suffix = str(cfg.get("suffix") or "").strip() or datetime.datetime.now().strftime("%m%d")
    try:
        groups = build_deliverables(rows, suffix)
    except Exception as e:
        return jsonify(ok=False, msg=f"构建交差数据失败：{e}"), 500

    files, errors = [], []
    for market, data in groups.items():
        try:
            fpath, fname = _write_one(out_dir, data, market, suffix)
            files.append({"市场": market, "订单数": len(data["明细"]), "文件名": fname})
        except Exception as e:
            errors.append("%s: %s" % (market, e))

    return jsonify(ok=not errors, data={
        "文件": files,
        "总文件数": len(files),
        "总订单数": sum(f["订单数"] for f in files),
        "输出文件夹": out_dir,
        "其他无法归属": NO_MARKET in groups,
    }, errors=errors, msg="生成完成" if not errors else "部分文件生成失败")
