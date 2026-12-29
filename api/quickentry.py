# -*- coding: utf-8 -*-
"""快速录入 API：识别预览 + 确认入库 + 触发治理。

写目标 = 员工花名册.xlsx[新版本] 源文件（下次治理自动同步进主档，不绕开判断重放）。
"""
import os, subprocess, sys, tempfile
from flask import Blueprint, jsonify, request

from services import (image_recognizer, ollama_client, quick_extract, quick_match, quick_ocr,
                      quick_write, source_reader)
from services import srcpaths
from services.roster_govern import mark_governance_done, run_governance  # mark_governance_done 重导出兼容旧测试

bp = Blueprint("quickentry", __name__)
# 治理脚本与源文件路径都走唯一出处：GOVERN 由 paths_config 解析（最终指向
# scripts/govern_person.py），SOURCE 由 services/srcpaths 解析。
# 以前 quickentry 与 roster_watch 各有一份 _source_path() 副本，只差一行 import，
# 是「同一信息多个出处」的典型，已删除（2026-12-11）。
PY = sys.executable
SOURCE = srcpaths.roster_source()


def build_preview(recs, idx):
    """识别记录 → 匹配预览。部门空但有市场时先归一到所在部门（与自动录入同一口径）。"""
    from services.auto_ingest import _fill_dept_from_market
    out = []
    for r in recs:
        rr = dict(_fill_dept_from_market(r or {}))
        misses = rr.get("_mapping_missing")
        if misses is None:
            misses = quick_extract.market_mapping_missing(rr)
        rr["_mapping_missing"] = list(misses or [])
        out.append({"rec": rr, **quick_match.match_record(rr, idx)})
    return out


def _audit_manual(preview, ok, error, engine=""):
    """手动快速录入写统一变更追踪（批次来源=快速录入），与自动录入同表同格式。"""
    if not preview:
        return
    recs = []
    for p in preview:
        action = p.get("action") or ""
        if action == "MISSING":
            continue
        rec = p.get("rec") or {}
        new = p.get("new") or {}
        old_row = p.get("old") or {}
        # 无变化的 UPDATE 不写审计，避免噪声
        if action != "NEW" and not new:
            continue
        old = {k: old_row.get(k, "") for k in new}
        recs.append({
            "name": rec.get("姓名", ""), "phone": rec.get("手机号", ""),
            "action": action, "new": new, "old": old,
            "result": "成功" if ok else "失败",
            "fail_reason": "" if ok else ("入库失败: " + str(error or "")[:200]),
            "voucher": "手动快速录入", "engine": engine or "",
        })
    if not recs:
        return
    from services import auto_ingest
    # _audit_quick_records 内部已吞异常（日志失败不阻断入库），这里不重复静默 except
    auto_ingest._audit_quick_records(
        recs, voucher_note="手动快速录入" + (("；引擎:%s" % engine) if engine else ""))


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
    imgs = _imgs(pending)
    state = auto_ingest.load_ingest_state(pending)
    pending_files = []
    for fn in sorted(imgs):
        st = state.get(fn) or {}
        pending_files.append({
            "file": fn, "status": st.get("status", ""),
            "error": st.get("error", ""), "label": st.get("label", ""),
            "retry_at": st.get("retry_at", 0),
        })
    return jsonify({"ok": True, "data": {
        **auto_ingest.STATE,
        "pending_dir": pending, "done_dir": done,
        "pending_count": len(imgs),
        "done_count": len(_imgs(done)),
        "pending_files": pending_files,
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
    idx = quick_match.build_roster_index(source_reader.read_roster_rows(SOURCE, with_row_id=True))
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
    """确认入库。

    优先接收前端编辑后的 `records`（识别字段短名），在后端重新 normalize + 匹配，
    不再信任前端提交的旧 `new/action` —— 原来前端改输入框只更新 rec、提交的仍是
    匹配阶段的 p.new，人工修正永远写不进去（2026-12-28 修复）。兼容旧 `changes` 入参。

    姓名/编码与主档不一致时返回 `need_confirm=true` + 冲突明细；前端二次确认后带
    `force=true` 再提交才覆盖主档。
    """
    data = request.get_json(force=True, silent=True) or {}
    engine = str(data.get("engine") or "").strip()[:32]
    force = bool(data.get("force"))
    records = data.get("records")
    preview = []
    if isinstance(records, list):
        idx = quick_match.build_roster_index(source_reader.read_roster_rows(SOURCE, with_row_id=True))
        norm = [quick_extract.normalize_record(r or {}) for r in records]
        missing = ["第%d条缺：%s" % (i + 1, "、".join(r["missing"]))
                   for i, r in enumerate(norm) if r.get("missing")]
        if missing:
            msg = "请先补全姓名/手机号：" + "；".join(missing)
            return jsonify({"ok": False, "msg": msg, "data": {"error": msg}}), 400
        preview = build_preview(norm, idx)

        # 市场映射缺失：重识别复核已做；仍查不到就拦截并提醒补映射，绝不静默归到「职能部门」
        miss_maps = []
        for i, p in enumerate(preview):
            mm = p["rec"].get("_mapping_missing") or []
            if mm:
                miss_maps.append({"index": i, "name": p["rec"].get("姓名", ""),
                                  "values": list(mm)})
        if miss_maps:
            lines = ["第%d条 %s：%s" % (x["index"] + 1, x["name"] or "未命名",
                                       "、".join(x["values"])) for x in miss_maps]
            msg = ("市场映射表缺少：%s —— 已复核 OCR 不是识别错误，请先在 "
                   "configs/市场映射-扩展.json 补充该市场后再录入" % " / ".join(lines))
            return jsonify({"ok": False, "need_mapping": True, "msg": msg,
                            "data": {"missing_mappings": miss_maps, "error": msg}}), 422

        conflicts = []
        for i, p in enumerate(preview):
            pid = p.get("person_id")
            if not pid or p.get("action") not in ("UPDATE", "NEED_CHECK"):
                continue
            person = idx["persons"].get(pid, {})
            from services.auto_ingest import detect_code_conflict, detect_name_conflict
            cs = detect_name_conflict(p["rec"], person) + detect_code_conflict(p["rec"], person)
            if cs:
                conflicts.append({"index": i, "name": (p["rec"].get("姓名") or ""),
                                  "phone": (p["rec"].get("手机号") or ""),
                                  "conflicts": cs})
        if conflicts and not force:
            lines = []
            for c in conflicts:
                lines.append("第%d条 %s：%s" % (
                    c["index"] + 1, c["name"] or c["phone"],
                    "；".join("%s 截图=%s 主档=%s" % (x["字段"], x["截图值"], x["主档值"])
                             for x in c["conflicts"])))
            msg = "与主档不一致，确认后才会覆盖：" + " / ".join(lines)
            return jsonify({"ok": False, "need_confirm": True, "msg": msg,
                            "data": {"conflicts": conflicts, "error": msg}}), 409

        effective = []
        for p in preview:
            if p.get("action") == "MISSING":
                continue
            if p.get("action") != "NEW" and not (p.get("new") or {}):
                continue   # 无变化，不写库、不触发治理
            effective.append({
                "action": p["action"], "person_id": p.get("person_id"),
                "new": p.get("new") or {},
                "员工姓名": (p["rec"].get("姓名") or ""),
                "手机号": (p["rec"].get("手机号") or ""),
            })
    else:
        effective = data.get("changes", [])

    if not effective:
        return jsonify({"ok": True, "data": {
            "backup_path": "", "governance": "无变化，跳过写入与治理", "error": ""}})

    r = quick_write.apply_changes(effective, SOURCE)
    gov = "skipped"
    gov_ok = True
    if r["ok"]:
        ok_gov, msg_gov = run_governance("quickentry", source_path=SOURCE)
        gov = ("ok:" + msg_gov) if ok_gov else ("fail: " + msg_gov)
        gov_ok = ok_gov
    _audit_manual(preview, bool(r["ok"] and gov_ok),
                  r.get("error") or ("" if gov_ok else gov), engine)
    return jsonify({"ok": r["ok"], "data": {
        "backup_path": r["backup_path"], "governance": gov, "error": r["error"],
    }})
