# -*- coding: utf-8 -*-
"""统一图像识别策略测试：rapidocr 主方案、缺字段才 Qwen3-VL 兜底。纯 mock 不压真实模型。"""
import pytest
from services import image_recognizer as ir


def _rec(name, phone):
    return {"姓名": name, "手机号": phone, "missing": ([] if name and phone else ["手机号"])}


def test_ocr_complete_uses_ocr_without_vision(monkeypatch):
    """字段齐全 → 直接用 RapidOCR，绝不调视觉模型。"""
    monkeypatch.setattr("services.quick_ocr.recognize_image",
                        lambda p: [{"姓名": "张三", "手机号": "13800138000"}])
    monkeypatch.setattr("services.quick_extract.normalize_record",
                        lambda r: _rec(r["姓名"], r["手机号"]))
    called = []
    monkeypatch.setattr(ir, "_vision_ready", lambda: called.append(1) or True)
    recs, engine = ir.recognize("x.png")
    assert engine == ir.ENGINE_OCR
    assert not called, "字段齐全时不应检查/调用视觉模型"


def test_ocr_missing_falls_back_to_vision(monkeypatch):
    """OCR 缺手机号 → 调视觉模型补齐，采用视觉结果。"""
    monkeypatch.setattr("services.quick_ocr.recognize_image",
                        lambda p: [{"姓名": "嵇彦", "手机号": ""}])
    monkeypatch.setattr(ir, "_vision_ready", lambda: True)
    monkeypatch.setattr("services.ollama_client.recognize_image",
                        lambda p: [{"姓名": "嵇彦", "手机号": "13335915901"}])
    monkeypatch.setattr("services.quick_extract.normalize_record",
                        lambda r: _rec(r["姓名"], r["手机号"]))
    recs, engine = ir.recognize("x.png")
    assert engine == ir.ENGINE_VISION
    assert recs[0]["手机号"] == "13335915901"


def test_vision_unavailable_keeps_ocr_result(monkeypatch):
    """视觉模型不可用 → 保留 OCR 结果，引擎仍记 OCR。"""
    monkeypatch.setattr("services.quick_ocr.recognize_image",
                        lambda p: [{"姓名": "嵇彦", "手机号": ""}])
    monkeypatch.setattr(ir, "_vision_ready", lambda: False)
    recs, engine = ir.recognize("x.png")
    assert engine == ir.ENGINE_OCR
    assert recs[0]["手机号"] == ""


def test_vision_error_keeps_ocr_result(monkeypatch):
    """视觉模型抛异常 → 吞掉回退 OCR，不阻断录入。"""
    monkeypatch.setattr("services.quick_ocr.recognize_image",
                        lambda p: [{"姓名": "嵇彦", "手机号": ""}])
    monkeypatch.setattr(ir, "_vision_ready", lambda: True)
    def boom(p):
        raise RuntimeError("Ollama 崩了")
    monkeypatch.setattr("services.ollama_client.recognize_image", boom)
    monkeypatch.setattr("services.quick_extract.normalize_record",
                        lambda r: _rec(r["姓名"], r["手机号"]))
    recs, engine = ir.recognize("x.png")
    assert engine == ir.ENGINE_OCR


def test_vision_worse_than_ocr_keeps_ocr(monkeypatch):
    """视觉兜底结果仍缺必填 → 不采用，保留 OCR 结果。"""
    monkeypatch.setattr("services.quick_ocr.recognize_image",
                        lambda p: [{"姓名": "嵇彦", "手机号": ""}])
    monkeypatch.setattr(ir, "_vision_ready", lambda: True)
    monkeypatch.setattr("services.ollama_client.recognize_image",
                        lambda p: [{"姓名": "", "手机号": ""}])
    monkeypatch.setattr("services.quick_extract.normalize_record",
                        lambda r: _rec(r["姓名"], r["手机号"]))
    recs, engine = ir.recognize("x.png")
    assert engine == ir.ENGINE_OCR
