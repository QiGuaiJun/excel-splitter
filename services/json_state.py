# -*- coding: utf-8 -*-
"""JSON 状态文件读写小工具（2026-12-28 阶段1：消掉 auto_ingest / roster_watch 各自一套 load_state/save_state）。"""
from __future__ import annotations

import json
import os


def load_json(path: str, default=None):
    """读 JSON；文件不存在/损坏返回 default（不抛异常）。"""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {} if default is None else default


def save_json(path: str, data) -> bool:
    """写 JSON（自动建父目录、ensure_ascii=False）；失败返回 False，不抛异常。"""
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False
