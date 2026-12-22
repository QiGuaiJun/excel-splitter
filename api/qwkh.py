# -*- coding: utf-8 -*-
"""企微客户添加（qwkh）· 路由层。

前端「分析清单」里 qwkh 任务卡走这里的接口，不走 analysis/run。
"""
import io
import os
from datetime import datetime

from flask import Blueprint, jsonify, request, send_file

from services import qwkh

bp = Blueprint("qwkh", __name__)


def _json(v):
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    return v


def _rows(rows):
    return [{k: _json(v) for k, v in r.items()} for r in rows]


@bp.route("/qwkh/run", methods=["POST"])
def run():
    data = request.get_json(force=True, silent=True) or {}
    operator = (data.get("operator") or "").strip() or "管理员"
    try:
        res = qwkh.run_batch(operator=operator)
    except Exception as e:
        return jsonify(ok=False, msg="运行失败: %s" % e), 500
    if not res.get("ok"):
        return jsonify(ok=False, msg=res.get("msg", "运行失败"), batch_no=res.get("batch_no")), 500
    return jsonify(ok=True, data=res)


@bp.route("/qwkh/result", methods=["GET"])
def result():
    batch = (request.args.get("batch") or "").strip()
    if not batch:
        return jsonify(ok=False, msg="缺少 batch"), 400
    page = int(request.args.get("page") or 1)
    size = min(int(request.args.get("size") or 50), 500)
    kw = (request.args.get("kw") or "").strip()
    market = (request.args.get("market") or "").strip()
    rows, total = qwkh.fetch_rows(batch, page, size, kw, market)
    return jsonify(ok=True, data={"rows": _rows(rows), "total": total,
                                  "page": page, "size": size,
                                  "markets": qwkh.fetch_markets(batch)})


@bp.route("/qwkh/summary", methods=["GET"])
def summary():
    batch = (request.args.get("batch") or "").strip()
    if not batch:
        return jsonify(ok=False, msg="缺少 batch"), 400
    return jsonify(ok=True, data=_rows(qwkh.fetch_summary(batch)))


@bp.route("/qwkh/download", methods=["GET"])
def download():
    batch = (request.args.get("batch") or "").strip()
    if not batch:
        return jsonify(ok=False, msg="缺少 batch"), 400
    buf = qwkh.export_excel(batch)
    return send_file(buf, as_attachment=True, download_name="企微客户添加-%s.xlsx" % batch,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@bp.route("/qwkh/download-detail", methods=["GET"])
def download_detail():
    """下载明细总表（CSV，UTF-8-SIG）：全部明细行，与积分加钱购「下载明细总表」同口径。"""
    batch = (request.args.get("batch") or "").strip()
    if not batch:
        return jsonify(ok=False, msg="缺少 batch"), 400
    data = qwkh.export_detail_csv(batch)
    return send_file(
        io.BytesIO(data), mimetype="text/csv", as_attachment=True,
        download_name="qwkh_%s_明细.csv" % batch)


@bp.route("/qwkh/generate-delivery", methods=["POST"])
def generate_delivery():
    """生成交差文件：每个归属市场一个 xlsx（明细+汇总）写入指定文件夹。"""
    cfg = request.get_json(force=True, silent=True) or {}
    batch = str(cfg.get("batch") or "").strip()
    out_dir = str(cfg.get("output_dir") or "").strip()
    if not batch:
        return jsonify(ok=False, msg="缺少 batch"), 400
    if not out_dir or not os.path.isdir(out_dir):
        return jsonify(ok=False, msg="请选择有效的输出文件夹"), 400
    try:
        files, total = qwkh.write_delivery_files(out_dir, batch, cfg.get("suffix"))
    except Exception as e:
        return jsonify(ok=False, msg="生成交差文件失败：%s" % e), 500
    if not files:
        return jsonify(ok=False, msg="该批次没有明细记录，请先运行处理"), 404
    return jsonify(ok=True, data={
        "文件": files, "总文件数": len(files), "总记录数": total,
        "输出文件夹": out_dir,
    }, msg="生成完成")


@bp.route("/qwkh/config", methods=["GET"])
def config():
    keep, summary_cfg = qwkh.load_config()
    return jsonify(ok=True, data={"keep_columns": keep, "summary": summary_cfg})


@bp.route("/qwkh/logs", methods=["GET"])
def logs():
    return jsonify(ok=True, data=_rows(qwkh.fetch_logs()))


@bp.route("/qwkh/latest", methods=["GET"])
def latest():
    rows = qwkh.fetch_logs(1)
    return jsonify(ok=True, data=_rows(rows)[0] if rows else None)
