# -*- coding: utf-8 -*-
"""一键关系（okrel）· 路由层。

2026-12-11 改版（用户 m13802/m13804/m13806 口径）：数据源从「上传文件」
改为**直接读 ods_youzan_order 全部订单**（不过滤状态/品类、不清洗），
匹配结果写入独立结果表 ads_onekey_relation_result（与积分加钱购的
ads_analysis_result 隔离），下载从该表按批次导出。

两步：
1. POST /api/onekey-relation/analyze      {batch?} → 读库匹配 → 写结果表 → 回统计
2. GET  /api/onekey-relation/download/<batch>        → 从结果表导出 xlsx

历史接口 /upload 保留为 410（不再接受上传），避免旧页面误调时静默失败。
"""
import os
import threading
import time
import uuid

from flask import Blueprint, jsonify, request, send_file

from db.memberworkbench import get_mw_connection
from services import onekey_relation as okr

bp = Blueprint("onekey_relation", __name__)

# 下载用的临时文件目录（放 runtime 下，不进版本库）
_BASE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "runtime", "onekey_jobs")

# 批次 → 导出文件路径（导出后缓存，避免重复生成）
_EXPORTS = {}
_EXPORTS_LOCK = threading.Lock()

TASK_KEY = "okrel"


def _export_dir():
    os.makedirs(_BASE_DIR, exist_ok=True)
    return _BASE_DIR


def _new_batch_no():
    return time.strftime("%Y%m%d%H%M%S") + "-" + TASK_KEY


def _purge_exports(max_age_sec=3600):
    """清理超过 1 小时的导出文件。"""
    now = time.time()
    with _EXPORTS_LOCK:
        expired = [b for b, v in _EXPORTS.items() if now - v[1] > max_age_sec]
        for b in expired:
            path, _ = _EXPORTS.pop(b, (None, 0))
            if path and os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass


@bp.route("/onekey-relation/upload", methods=["POST"])
def upload():
    """已停用：一键关系改为直接读库，不再需要上传文件。"""
    return jsonify(ok=False,
                   msg="一键关系已改为直接读取订单库，无需上传文件，请直接点「开始分析」"), 410


@bp.route("/onekey-relation/analyze", methods=["POST"])
def analyze():
    """读 ods 全量订单 → 三层匹配 → 写 ads_onekey_relation_result → 回统计。"""
    body = request.get_json(silent=True) or {}
    batch_no = (body.get("batch") or "").strip() or _new_batch_no()
    t0 = time.time()
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            # 同批次重跑先清旧行，保证幂等（结果表以批次为单位可重放）
            cur.execute("DELETE FROM ads_onekey_relation_result WHERE 批次号=%s",
                        (batch_no,))
            conn.commit()
        stats = okr.run_from_ods(conn, batch_no, TASK_KEY)
        with conn.cursor() as cur:
            stats.update(okr.result_batch_stats(cur, batch_no))
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify(ok=False, msg="分析失败: %s" % e), 500
    finally:
        conn.close()
    stats["elapsed_sec"] = round(time.time() - t0, 2)
    stats["ok"] = True
    with _EXPORTS_LOCK:
        _EXPORTS.pop(batch_no, None)  # 重跑后旧导出作废
    return jsonify(**stats)


@bp.route("/onekey-relation/download/<batch_no>", methods=["GET"])
def download(batch_no):
    """从结果表按批次导出 xlsx（文件名 = 一键关系_批次.xlsx）。"""
    _purge_exports()
    with _EXPORTS_LOCK:
        cached = _EXPORTS.get(batch_no)
    if cached and os.path.exists(cached[0]):
        return send_file(cached[0], as_attachment=True,
                         download_name=_download_name(batch_no),
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) n FROM ads_onekey_relation_result WHERE 批次号=%s",
                        (batch_no,))
            n = int((cur.fetchone() or {}).get("n") or 0)
            if not n:
                return jsonify(ok=False, msg="该批次没有结果，请先点「开始分析」"), 404
            buf, _ = okr.export_result_xlsx(cur, batch_no)
    finally:
        conn.close()

    path = os.path.join(_export_dir(), "res_%s.xlsx" % batch_no)
    with open(path, "wb") as out:
        out.write(buf.read())
    with _EXPORTS_LOCK:
        _EXPORTS[batch_no] = (path, time.time())
    return send_file(path, as_attachment=True,
                     download_name=_download_name(batch_no),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


def _download_name(batch_no):
    safe = "".join(c for c in batch_no if c.isalnum() or c in "-_") or "result"
    return "一键关系_%s.xlsx" % safe
