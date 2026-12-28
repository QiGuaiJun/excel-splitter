# -*- coding: utf-8 -*-
"""源目录解析 —— 全仓唯一出处。

配置唯一来源：**仓库内 `config/paths.json`**（纳入 git，2026-12-28 阶段 1 收敛）。
本机差异用环境变量 `EXCEL_SPLITTER_PATHS_FILE` 指向另一份同结构 JSON 覆盖；
不再读取仓库外的旧版「源目录配置.json」。

规则：任何「源文件在哪」的问题，只允许在这里回答；其余模块（api/paths_config.py、
scripts/govern_person.py、data-converter-tool/server.py）都必须调用本模块或读取同一份 JSON。
"""
from __future__ import annotations

import json
import os
import re

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = (os.environ.get("EXCEL_SPLITTER_PATHS_FILE")
               or os.path.join(_REPO_ROOT, "config", "paths.json"))

_ROSTER_NAME = "员工花名册.xlsx"
_DEFAULT_ROOT = r"D:\工作\森宇\资源文件\人员花名册"
_DEFAULT_MEMBER_ROOT = r"D:\工作\森宇\资源文件\会员数据导入"
_DEFAULT_MEMBER_SUBS = {"企业微信": "企业微信", "会员小票": "会员小票", "云购商城": "云购商城"}

_DEFAULTS = {
    "roster_root": _DEFAULT_ROOT,
    "main_dir": "花名册主表",
    "aux_dir": "花名册辅助表",
    "hr_dir": "人事表",
    "entry_root": "人员信息录入",
    "pending_dir": "已录入",
    "done_dir": "已完成",
    "member_root": _DEFAULT_MEMBER_ROOT,
    "qwkh_dir": "",
    "data_converter_dir": r"D:\ProjectDevelopment\data-converter-tool",
    "member_subs": dict(_DEFAULT_MEMBER_SUBS),
}


def config_path(path: str | None = None) -> str:
    return path or CONFIG_PATH


def load_config(path: str | None = None) -> dict:
    """读 config/paths.json；兼容旧版中文键（根目录/主表目录/…）。读不到用内置默认值。"""
    cfg = dict(_DEFAULTS)
    cfg["member_subs"] = dict(_DEFAULT_MEMBER_SUBS)
    data = {}
    try:
        with open(config_path(path), encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception:
        data = {}
    legacy = {
        "根目录": "roster_root", "主表目录": "main_dir", "辅助表目录": "aux_dir",
        "人事表目录": "hr_dir", "录入根目录": "entry_root",
        "待录入目录": "pending_dir", "已完成目录": "done_dir",
        "会员数据导入根目录": "member_root",
    }
    for old, new in legacy.items():
        if old in data and data.get(old) is not None:
            cfg[new] = data[old]
    for k in _DEFAULTS:
        if k in data and data[k] is not None:
            cfg[k] = data[k]
    if not isinstance(cfg.get("member_subs"), dict):
        cfg["member_subs"] = dict(_DEFAULT_MEMBER_SUBS)
    return cfg


def roster_root(path: str | None = None) -> str:
    return load_config(path)["roster_root"]


def _subdirs(path: str | None = None) -> list[str]:
    cfg = load_config(path)
    return [d for d in (cfg["main_dir"], cfg["aux_dir"], cfg["hr_dir"]) if d]


def find_source(filename: str, path: str | None = None) -> str:
    """在 主表/辅助表/人事表 子目录里找文件，找不到回根目录（不保证存在）。"""
    root = roster_root(path)
    for sub in _subdirs(path):
        cand = os.path.join(root, sub, filename)
        if os.path.exists(cand):
            return cand
    return os.path.join(root, filename)


def source_path(filename: str = _ROSTER_NAME, config_path: str | None = None) -> str:
    """解析主表文件的绝对路径：配置的子目录优先，回根目录兜底。"""
    return find_source(filename, config_path)


def roster_source(config_path: str | None = None) -> str:
    """员工花名册.xlsx 的路径（历史 API，语义等同 source_path()）。"""
    return source_path(_ROSTER_NAME, config_path)


def member_root(path: str | None = None) -> str:
    return load_config(path)["member_root"]


def member_source(filename: str, config_path: str | None = None) -> str:
    """会员数据导入下某个子目录/文件路径（如 企业微信 / 会员小票 / 云购商城）。"""
    cfg = load_config(config_path)
    root = cfg.get("member_root") or _DEFAULT_MEMBER_ROOT
    alias = (cfg.get("member_subs") or {}).get(filename)
    return os.path.join(root, alias or filename)


def qwkh_dir(path: str | None = None) -> str:
    cfg = load_config(path)
    explicit = str(cfg.get("qwkh_dir") or "").strip()
    return explicit or member_source("企业微信", path)


def entry_dirs(path: str | None = None) -> tuple[str, str]:
    """人员信息录入 的 (待录入, 已完成) 两个目录。"""
    cfg = load_config(path)
    root = os.path.join(cfg["roster_root"], cfg["entry_root"])
    return os.path.join(root, cfg["pending_dir"]), os.path.join(root, cfg["done_dir"])


def data_converter_dir(path: str | None = None) -> str:
    return load_config(path)["data_converter_dir"]


def hr_date_key(path: str) -> tuple:
    """人事表文件名日期排序键：健康顾问人事26.12.18.xlsx → (2026, 12, 18)。

    必须按数值比，不能按字符串比（'26.12.7' > '26.12.18' 会选错旧表，2026-12-24 事故）。
    """
    name = os.path.basename(str(path))
    m = re.search(r"健康顾问人事(\d{2,4})\.(\d{1,2})\.(\d{1,2})", name)
    if not m:
        return (0, 0, 0, name)
    y = int(m.group(1))
    y = y + 2000 if y < 100 else y
    return (y, int(m.group(2)), int(m.group(3)), name)


def hr_files(config_path: str | None = None) -> list[str]:
    """全部 健康顾问人事*.xlsx（跳过 ~$ 锁文件），按文件名日期升序返回。"""
    cfg = load_config(config_path)
    root = cfg["roster_root"]
    hr_sub = cfg["hr_dir"]
    dirs = [os.path.join(root, hr_sub), root] if hr_sub else [root]
    out = []
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            if name.startswith("~$"):
                continue
            if name.startswith("健康顾问人事") and name.lower().endswith(".xlsx"):
                p = os.path.join(d, name)
                if os.path.isfile(p):
                    out.append(p)
    return sorted(set(out), key=hr_date_key)


def latest_hr_file(config_path: str | None = None) -> str:
    files = hr_files(config_path)
    return files[-1] if files else ""
