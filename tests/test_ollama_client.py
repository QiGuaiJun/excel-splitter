# -*- coding: utf-8 -*-
"""Ollama 客户端纯函数测试（不依赖真实服务）。"""
import pytest
from services.ollama_client import build_prompt, parse_model_json


def test_build_prompt_asks_json_only():
    p = build_prompt()
    assert "JSON" in p and "手机号" in p and "姓名" in p
    assert "严禁编造" in p or "不允许编造" in p


def test_parse_model_json_extracts_array():
    raw = '识别结果：\n[{"姓名":"张三","手机号":"13800138000"}]\n希望有帮助'
    assert parse_model_json(raw) == [{"姓名": "张三", "手机号": "13800138000"}]


def test_parse_model_json_empty_on_garbage():
    assert parse_model_json("无法识别") == []
