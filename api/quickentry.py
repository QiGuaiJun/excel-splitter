# -*- coding: utf-8 -*-
"""快速录入 API：识别预览 + 确认入库 + 触发治理。

写目标 = 员工花名册.xlsx[新版本] 源文件（下次治理自动同步进主档，不绕开判断重放）。
"""
import os, subprocess, sys, tempfile
from flask import Blueprint, jsonify, request

from services import ollama_client, quick_extract, quick_match, quick_ocr, quick_write

bp = Blueprint("quickentry", __name__)
GOVERN = r"D:\ProjectDevelopment\excel-splitter\tmp\_govern_person.py"
PY = sys.executable


def _source_path():
    """员工花名册.xlsx 路径：读统一配置（子目录优先、根目录兜底）。"""
    try:
        import json
        cfg = json.load(open(r"D:\ProjectDevelopment\源目录配置.json", encoding="utf-8"))
        root = cfg.get("根目录", r"D:\工作\森宇\资源文件\人员花名册")
        sub = cfg.get("主表目录", "")
        cand = os.path.join(root, sub, "员工花名册.xlsx") if sub else ""
        if cand and os.path.exists(cand):
            return cand
        return os.path.join(root, "员工花名册.xlsx")
    except Exception:
        return r"D:\工作\森宇\资源文件\人员花名册\员工花名册.xlsx"


SOURCE = _source_path()


def _roster_rows():
    import openpyxl
    wb = openpyxl.load_workbook(SOURCE, read_only=True, data_only=True)
    ws = wb["新版本"]
    hdr = [c.value for c in ws[1]]
    rows = []
    for i, r in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        d = {h: v for h, v in zip(hdr, r) if h}
        d["id"] = i          # xlsx 行号 = 界面 person_id
        rows.append(d)
    wb.close()
    return rows


def build_preview(recs, idx):
    return [{"rec": r, **quick_match.match_record(r, idx)} for r in recs]


def mark_governance_done():
    """治理成功后，把花名册/人事表残留的「待治理」日志翻成「成功」。

    背景：data-converter 监测到源文件变更后只落「待治理」日志；excel-splitter 侧
    治理重建主档成功后，之前没人回写状态，导致数据采集页一直显示「文件已变更，
    待重新治理」，给用户"数据没刷新"的错觉。治理是全量重建（读最新 xlsx + 人事表），
    因此一次成功治理即覆盖所有待治理项。返回更新条数，异常返回 -1（不阻断入库）。
    """
    try:
        import pymysql
        conn = pymysql.connect(host="127.0.0.1", port=3306, user="root", password="123456",
                               database="memberworkbench", charset="utf8mb4", autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE log_sync SET 状态='成功', "
                    "错误信息='快速录入后已自动重新治理，人员主档已刷新' "
                    "WHERE 维度类型 IN ('花名册','人事表') AND 状态='待治理'")
                return cur.rowcount
        finally:
            conn.close()
    except Exception:
        return -1


@bp.route("/quickentry/auto-status", methods=["GET"])
def auto_status():
    """后台自动录入线程状态 + 待处理/已完成文件数。"""
    from services import auto_ingest
    pending, done, source = auto_ingest.paths()
    def _imgs(d):
        try:
            return [f for f in os.listdir(d)
                    if os.path.splitext(f)[1].lower() in auto_ingest.IMG_EXT]
        except Exception:
            return []
    return jsonify({"ok": True, "data": {
        **auto_ingest.STATE,
        "pending_dir": pending, "done_dir": done,
        "pending_count": len(_imgs(pending)),
        "done_count": len(_imgs(done)),
    }})


@bp.route("/quickentry/status", methods=["GET"])
def status():
    ok, err = ollama_client.health()
    models = ollama_client.list_models()
    model_ready = any(ollama_client.VISION_MODEL in m for m in models)
    # OCR 回退是否可用（视觉模型拉不下来时用）
    try:
        import rapidocr_onnxruntime  # noqa: F401
        ocr_ready = True
    except ImportError:
        ocr_ready = False
    return jsonify({"ok": True, "data": {
        "ollama": ok, "error": err, "models": models,
        "model_ready": model_ready,
        "ocr_ready": ocr_ready,
        "image_mode": "vision" if model_ready else ("ocr" if ocr_ready else "none"),
    }})


@bp.route("/quickentry/recognize", methods=["POST"])
def recognize():
    f = request.files.get("file")
    if not f:
        return jsonify({"ok": False, "msg": "缺少文件"}), 400
    idx = quick_match.build_roster_index(_roster_rows())
    ext = os.path.splitext(f.filename)[1].lower()
    path = None
    try:
        fd, path = tempfile.mkstemp(suffix=ext); os.close(fd)
        f.save(path)
        if ext in (".xlsx", ".xls", ".csv"):
            recs = quick_extract.extract_from_table(path)
        else:
            # 图片：优先视觉模型；模型不可用则回退本地 OCR（rapidocr + 正则）
            models = ollama_client.list_models()
            if any(ollama_client.VISION_MODEL in m for m in models):
                raw = ollama_client.recognize_image(path)
                recs = [quick_extract.normalize_record(x) for x in raw]
            else:
                recs = quick_ocr.recognize_image(path)
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)[:300]}), 500
    finally:
        if path and os.path.exists(path):
            os.remove(path)
    return jsonify({"ok": True, "data": build_preview(recs, idx)})


@bp.route("/quickentry/confirm", methods=["POST"])
def confirm():
    data = request.get_json(force=True, silent=True) or {}
    changes = data.get("changes", [])
    r = quick_write.apply_changes(changes, SOURCE)
    gov = "skipped"
    if r["ok"]:
        try:
            p = subprocess.run([PY, GOVERN, "--write"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace",
                               timeout=600, cwd=r"D:\ProjectDevelopment\excel-splitter",
                               env={**os.environ, "PYTHONIOENCODING": "utf-8"})
            gov = "ok" if p.returncode == 0 else "fail: " + (p.stderr or "")[-300:]
            if p.returncode == 0:
                n = mark_governance_done()
                if n >= 0:
                    gov += "；同步状态已更新 %d 条" % n
        except Exception as e:
            gov = "fail: " + str(e)[:200]
    return jsonify({"ok": r["ok"], "data": {
        "backup_path": r["backup_path"], "governance": gov, "error": r["error"],
    }})
