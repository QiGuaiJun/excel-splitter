# -*- coding: utf-8 -*-
"""统一图像识别入口：rapidocr 本机主方案，Qwen3-VL 备选兜底。

设计（用户 2026-12-18 拍板）：
- 主方案 rapidocr：纯本地、毫秒级，日常截图足够。
- 备选 Qwen3-VL:2b：仅当 rapidocr 结果缺「姓名/手机号」必填字段时才调用；
  本机纯 CPU 推理约 110~130 秒/张，绝不作为默认路径。
- 返回 (records, engine)：engine 是本次实际采用的引擎，供变更记录留痕
  （"RapidOCR" / "Qwen3-VL"）。视觉兜底异常或无模型时保留 OCR 结果。

视觉模型的任何异常都吞掉并回退 OCR 结果（不阻断录入）；主方案 rapidocr
自身失败则向上抛出，由调用方记为识别失败。
"""
import logging

log = logging.getLogger(__name__)

ENGINE_OCR = "RapidOCR"
ENGINE_VISION = "Qwen3-VL"

# 触发兜底的必填字段（与 quick_extract.normalize_record 的 missing 对齐）
_REQUIRED = ("姓名", "手机号")


def _is_complete(rec):
    """记录是否含全部必填字段。"""
    missing = rec.get("missing")
    if missing is None:
        return all(str(rec.get(k, "") or "").strip() for k in _REQUIRED)
    return not any(k in missing for k in _REQUIRED)


def _vision_ready():
    """视觉模型是否已拉取可用（Ollama 在线且含 VISION_MODEL）。"""
    try:
        from services import ollama_client as oc
        return any(oc.VISION_MODEL in m for m in oc.list_models())
    except Exception:
        return False


def _normalize_raw(r, quick_extract, keep_meta_from=None):
    """normalize_record 会丢扩展字段；这里把 OCR 行 / 映射缺失提醒保留下来。"""
    src = keep_meta_from if keep_meta_from is not None else (r or {})
    out = quick_extract.normalize_record(r)
    if src.get("_ocr_lines"):
        out["_ocr_lines"] = src["_ocr_lines"]
    misses = src.get("_mapping_missing")
    if misses is None:
        misses = quick_extract.market_mapping_missing(out)
    if misses:
        out["_mapping_missing"] = list(misses)
    return out


def recognize(path, allow_fallback=True):
    """识别一张图片，返回 (records, engine)。

    records: 规范化后的记录列表（每条含 missing；市场不在映射表时带 _mapping_missing）。
    engine:  ENGINE_OCR 或 ENGINE_VISION（实际采用结果的引擎）。
    """
    from services import quick_ocr, quick_extract

    # 1) 主方案：rapidocr（市场缺失的 OCR 复核已在 quick_ocr 内完成）
    raw = quick_ocr.recognize_image(path)
    recs = [_normalize_raw(r, quick_extract) for r in raw]
    if recs and all(_is_complete(r) for r in recs):
        return recs, ENGINE_OCR

    # 2) 备选：仅在缺必填字段、且视觉模型可用时兜底
    if not allow_fallback or not _vision_ready():
        return recs, ENGINE_OCR
    try:
        from services import ollama_client as oc
        vraw = oc.recognize_image(path)
        vrecs = [_normalize_raw(x, quick_extract) for x in vraw]
        # 视觉结果更完整（至少有一条且全部含必填字段）才采用；否则保留 OCR 结果
        if vrecs and all(_is_complete(r) for r in vrecs):
            return vrecs, ENGINE_VISION
        log.info("视觉兜底结果仍缺必填字段，保留 RapidOCR 结果")
    except Exception as e:
        log.warning("Qwen3-VL 兜底失败，回退 RapidOCR：%s", e)
    return recs, ENGINE_OCR
