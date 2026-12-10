# -*- coding: utf-8 -*-
"""一键关系（okrel）· 路由层：上传任意 Excel/CSV → 补三列 → 下载。"""
import json
import os
import tempfile
import time

from flask import Blueprint, jsonify, request, send_file

from services import onekey_relation as okr

bp = Blueprint("onekey_relation", __name__)

ALLOWED = (".xlsx", ".xls", ".csv", ".txt")


@bp.route("/onekey-relation/upload", methods=["POST"])
def upload():
    """上传文件 → 处理 → 直接返回带三列的结果文件。"""
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(ok=False, msg="请选择文件"), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in ALLOWED:
        return jsonify(ok=False, msg="只支持 xlsx/xls/csv 文件"), 400
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            f.save(tmp)
            tmp_path = tmp.name
        t0 = time.time()
        buf, stats, download_name = okr.process_file(tmp_path)
        stats["elapsed_sec"] = round(time.time() - t0, 2)
        stats["source_name"] = f.filename
        resp = send_file(
            buf, as_attachment=True, download_name=download_name,
            mimetype="application/octet-stream",
        )
        resp.headers["X-Onekey-Stats"] = json.dumps(stats, ensure_ascii=False)
        return resp
    except Exception as e:
        return jsonify(ok=False, msg="处理失败: %s" % e), 500
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)
