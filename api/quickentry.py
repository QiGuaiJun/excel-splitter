# -*- coding: utf-8 -*-
"""快速录入 API：识别预览 + 确认入库 + 触发治理。

写目标 = 员工花名册.xlsx[新版本] 源文件（下次治理自动同步进主档，不绕开判断重放）。
"""
import os, subprocess, sys, tempfile
from flask import Blueprint, jsonify, request

from services import ollama_client, quick_extract, quick_match, quick_ocr, quick_write

bp = Blueprint("quickentry", __name__)
SOURCE = r"D:\工作\森宇\资源文件\人员花名册\员工花名册.xlsx"
GOVERN = r"D:\ProjectDevelopment\excel-splitter\tmp\_govern_person.py"
PY = sys.executable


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
        except Exception as e:
            gov = "fail: " + str(e)[:200]
    return jsonify({"ok": r["ok"], "data": {
        "backup_path": r["backup_path"], "governance": gov, "error": r["error"],
    }})
