# -*- coding: utf-8 -*-
"""快速录入 API：识别预览 + 确认入库 + 触发治理。

写目标 = 员工花名册.xlsx[新版本] 源文件（下次治理自动同步进主档，不绕开判断重放）。
"""
import os, subprocess, sys, tempfile
from flask import Blueprint, jsonify, request

from api.paths_config import BASE_DIR, get_govern_script
from services import image_recognizer, ollama_client, quick_extract, quick_match, quick_ocr, quick_write
from services import srcpaths
from services.roster_govern import mark_governance_done  # 认知审计 A5：下沉到 services，此处重导出兼容

bp = Blueprint("quickentry", __name__)
# 治理脚本与源文件路径都走唯一出处：GOVERN 由 paths_config 解析（最终指向
# scripts/govern_person.py），SOURCE 由 services/srcpaths 解析。
# 以前 quickentry 与 roster_watch 各有一份 _source_path() 副本，只差一行 import，
# 是「同一信息多个出处」的典型，已删除（2026-12-11）。
GOVERN = get_govern_script()
PY = sys.executable
SOURCE = srcpaths.roster_source()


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
        # 新策略：rapidocr 固定为主方案；Qwen3-VL 只在缺字段时兜底
        "primary_engine": image_recognizer.ENGINE_OCR if ocr_ready else "none",
        "fallback_engine": image_recognizer.ENGINE_VISION if model_ready else "none",
        "image_mode": "ocr" if ocr_ready else ("vision" if model_ready else "none"),
    }})


@bp.route("/quickentry/recognize", methods=["POST"])
def recognize():
    f = request.files.get("file")
    if not f:
        return jsonify({"ok": False, "msg": "缺少文件"}), 400
    idx = quick_match.build_roster_index(_roster_rows())
    ext = os.path.splitext(f.filename)[1].lower()
    path = None
    engine = ""
    try:
        fd, path = tempfile.mkstemp(suffix=ext); os.close(fd)
        f.save(path)
        if ext in (".xlsx", ".xls", ".csv"):
            recs = quick_extract.extract_from_table(path)
            engine = "表格"
        else:
            # 图片：rapidocr 本机主方案；缺必填字段时才用 Qwen3-VL 兜底
            recs, engine = image_recognizer.recognize(path)
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)[:300]}), 500
    finally:
        if path and os.path.exists(path):
            os.remove(path)
    return jsonify({"ok": True, "engine": engine, "data": build_preview(recs, idx)})


@bp.route("/quickentry/confirm", methods=["POST"])
def confirm():
    data = request.get_json(force=True, silent=True) or {}
    changes = data.get("changes", [])
    r = quick_write.apply_changes(changes, SOURCE)
    gov = "skipped"
    if r["ok"]:
        from services.roster_govern import trigger_governance
        ok_gov, msg_gov = trigger_governance(GOVERN, source_path=SOURCE)
        gov = "ok" if ok_gov else "fail: " + msg_gov
        if ok_gov:
            n = mark_governance_done()
            if n >= 0:
                gov += "；同步状态已更新 %d 条" % n
    return jsonify({"ok": r["ok"], "data": {
        "backup_path": r["backup_path"], "governance": gov, "error": r["error"],
    }})
