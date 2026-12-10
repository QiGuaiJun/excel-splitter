# -*- coding: utf-8 -*-
"""一键关系（okrel）· 路由层。

三步流程：
1. POST /api/onekey-relation/upload   上传文件 → 回 job_id + filename（不处理）
2. POST /api/onekey-relation/analyze  {job_id} → 匹配数据库补三列 → 回统计
3. GET  /api/onekey-relation/download/<job_id>  下载结果 xlsx（按源文件名命名）
"""
import json
import os
import tempfile
import threading
import time
import uuid

from flask import Blueprint, jsonify, request, send_file

from services import onekey_relation as okr

bp = Blueprint("onekey_relation", __name__)

ALLOWED = (".xlsx", ".xls", ".csv", ".txt")

# job 暂存：{job_id: {"src": 上传临时文件路径, "filename": 原始文件名,
#                     "result": 结果 xlsx 路径 or None, "stats": dict or None,
#                     "download_name": str or None, "created": 时间戳}}
_JOBS = {}
_JOBS_LOCK = threading.Lock()

# job 文件落盘目录（放 runtime 下，不进版本库）
_BASE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "runtime", "onekey_jobs")


def _job_dir():
    os.makedirs(_BASE_DIR, exist_ok=True)
    return _BASE_DIR


def _purge_expired(max_age_sec=3600):
    """清理超过 1 小时的 job 及其文件，避免临时文件堆积。"""
    now = time.time()
    with _JOBS_LOCK:
        expired = [jid for jid, j in _JOBS.items() if now - j["created"] > max_age_sec]
        for jid in expired:
            j = _JOBS.pop(jid, {})
            for k in ("src", "result"):
                p = j.get(k)
                if p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass


@bp.route("/onekey-relation/upload", methods=["POST"])
def upload():
    """第1步：上传文件 → 落盘并回 job_id，不触发处理。"""
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify(ok=False, msg="请选择文件"), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in ALLOWED:
        return jsonify(ok=False, msg="只支持 xlsx/xls/csv/txt 文件"), 400
    _purge_expired()
    job_id = uuid.uuid4().hex
    tmp_path = None
    try:
        d = _job_dir()
        with tempfile.NamedTemporaryFile(suffix=ext, prefix="src_", dir=d, delete=False) as tmp:
            f.save(tmp)
            tmp_path = tmp.name
        with _JOBS_LOCK:
            _JOBS[job_id] = {
                "src": tmp_path,
                "filename": f.filename,
                "result": None,
                "stats": None,
                "download_name": None,
                "created": time.time(),
            }
        return jsonify(ok=True, job_id=job_id, filename=f.filename)
    except Exception as e:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)
        return jsonify(ok=False, msg="上传失败: %s" % e), 500


@bp.route("/onekey-relation/analyze", methods=["POST"])
def analyze():
    """第2步：按 job_id 匹配数据库、补三列、产出 xlsx，回统计。"""
    body = request.get_json(silent=True) or {}
    job_id = body.get("job_id")
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if not job:
        return jsonify(ok=False, msg="找不到该文件，请重新上传"), 404
    if job["result"]:
        # 幂等：已分析过直接回统计
        return jsonify(ok=True, **job["stats"])
    try:
        t0 = time.time()
        buf, stats, download_name = okr.process_file(job["src"],
                                                     source_name=job["filename"])
        result_path = os.path.join(_job_dir(), "res_%s.xlsx" % job_id)
        with open(result_path, "wb") as out:
            out.write(buf.read())
        stats["elapsed_sec"] = round(time.time() - t0, 2)
        stats["source_name"] = job["filename"]
        with _JOBS_LOCK:
            job["result"] = result_path
            job["stats"] = stats
            job["download_name"] = download_name
        return jsonify(ok=True, **stats)
    except Exception as e:
        return jsonify(ok=False, msg="分析失败: %s" % e), 500


@bp.route("/onekey-relation/download/<job_id>", methods=["GET"])
def download(job_id):
    """第3步：下载分析结果 xlsx（文件名 = 原始数据源名 + .xlsx）。"""
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
    if not job:
        return jsonify(ok=False, msg="找不到该文件，请重新上传"), 404
    if not job["result"] or not os.path.exists(job["result"]):
        return jsonify(ok=False, msg="尚未分析，请先点击开始分析"), 409
    return send_file(job["result"], as_attachment=True,
                     download_name=job["download_name"],
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
