# -*- coding: utf-8 -*-
"""源目录解析 —— 全仓唯一出处。

背景（2026-12-11 返工复盘）：`_source_path()` 原本在
`api/quickentry.py:16` 和 `services/roster_watch.py:50` 各有一份完整副本，
两者只差一行 `import json`。这类复制粘贴一旦改动一处就会「读 A、写 B」，
是 e76d122（检测 A、治理 B）同一类事故的温床。

规则：任何「源文件在哪」的问题，只允许在这里回答。新增目录需求时改
`D:\\ProjectDevelopment\\源目录配置.json` 与本模块，不要在调用方重复实现。
"""
from __future__ import annotations

import json
import os

CONFIG_PATH = r"D:\ProjectDevelopment\源目录配置.json"

# 配置文件读不到时的兜底（与历史行为保持一致，不改变默认可用性）
_DEFAULT_ROOT = r"D:\工作\森宇\资源文件\人员花名册"
_DEFAULT_MEMBER_ROOT = r"D:\工作\森宇\资源文件\会员数据导入"
_ROSTER_NAME = "员工花名册.xlsx"


def load_config(path: str | None = None) -> dict:
    """读统一源目录配置；失败返回空 dict（调用方各自用默认值兜底）。"""
    try:
        with open(path or CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def source_path(filename: str = _ROSTER_NAME, config_path: str | None = None) -> str:
    """解析主表文件的绝对路径：配置的子目录优先，回根目录兜底。

    返回的路径不保证存在（调用方需要自己判断），这样解析逻辑本身可单测。
    """
    cfg = load_config(config_path)
    root = cfg.get("根目录") or _DEFAULT_ROOT
    # 主表/辅助表两种子目录都试，覆盖「员工花名册」在花名册主表、
    # 其它文件按配置散落在花名册辅助表的情况。
    subs = [cfg.get("主表目录") or "", cfg.get("辅助表目录") or ""]
    for sub in subs:
        if not sub:
            continue
        cand = os.path.join(root, sub, filename)
        if os.path.exists(cand):
            return cand
    return os.path.join(root, filename)


def roster_source(config_path: str | None = None) -> str:
    """员工花名册.xlsx 的路径（历史 API，语义等同 source_path()）。"""
    return source_path(_ROSTER_NAME, config_path)


def member_source(filename: str, config_path: str | None = None) -> str:
    """会员数据导入下某个文件的路径（如 企业微信 目录）。

    以前 services/qwkh.py:46-48 直接硬编码了三个绝对路径
    （SRC_DIR / ROSTER_PATH / STORE_PATH），与配置各存一份 —— 典型的多出处。
    这里统一走配置，配置缺键时回落到历史默认值，保证行为不变。
    """
    cfg = load_config(config_path)
    root = cfg.get("会员数据导入根目录") or _DEFAULT_MEMBER_ROOT
    return os.path.join(root, filename)
