# -*- coding: utf-8 -*-
"""项目路径与本机配置集中管理。

所有项目内路径基于 BASE_DIR（当前仓库根目录）动态解析，彻底消灭跨机硬编码；
外部数据目录与 MySQL 连接信息按优先级读取：
  1. 环境变量（MW_MYSQL_HOST / MW_MYSQL_PORT / MW_MYSQL_USER / MW_MYSQL_PASSWORD / MW_MYSQL_DB）
  2. config/local.json（本机私有配置，不入 Git）
  3. 兼容旧版 源目录配置.json（如果存在）
  4. config/local.example.json 中的默认值
"""
import json
import os
from pathlib import Path

from services import srcpaths

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 项目内核心目录（全部相对当前仓库根目录）
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

CONFIG_DIR = os.path.join(BASE_DIR, "configs")
os.makedirs(CONFIG_DIR, exist_ok=True)

SOURCES_DIR = os.path.join(BASE_DIR, "data", "sources")
os.makedirs(SOURCES_DIR, exist_ok=True)

TMP_DIR = os.path.join(BASE_DIR, "tmp")
os.makedirs(TMP_DIR, exist_ok=True)

QUICKENTRY_BACKUP_DIR = os.path.join(TMP_DIR, "quickentry_backups")
ROSTER_WATCH_STATE_FILE = os.path.join(BASE_DIR, "data", "roster_watch_state.json")
MARKET_EXT_CONFIG_PATH = os.path.join(CONFIG_DIR, "市场映射-扩展.json")

LOCAL_CONFIG_PATH = os.path.join(BASE_DIR, "config", "local.json")
LOCAL_EXAMPLE_PATH = os.path.join(BASE_DIR, "config", "local.example.json")

_DEFAULT_MYSQL = {
    "host": "127.0.0.1",
    "port": 3306,
    "user": "root",
    "password": "123456",
    "database": "memberworkbench",
    "charset": "utf8mb4",
}

_DEFAULT_PATHS = {
    "roster_root": r"D:\工作\森宇\资源文件\人员花名册",
    "roster_file": "",
    "goods_dict_file": "",
    "qwkh_dir": r"D:\工作\森宇\资源文件\会员数据导入\企业微信",
    "legacy_source_config": r"D:\ProjectDevelopment\源目录配置.json",
    "govern_script": "",
    # data-converter-tool 仓库根目录（监测服务 51978 与它自带的 watchdog 所在处）
    "data_converter_dir": r"D:\ProjectDevelopment\data-converter-tool",
}


def _read_json_safe(path: str) -> dict:
    if not path or not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_local_config() -> dict:
    """合并 example 默认值与本机 config/local.json。"""
    base = _read_json_safe(LOCAL_EXAMPLE_PATH)
    override = _read_json_safe(LOCAL_CONFIG_PATH)

    mysql_cfg = dict(_DEFAULT_MYSQL)
    mysql_cfg.update(base.get("mysql") or {})
    mysql_cfg.update(override.get("mysql") or {})

    paths_cfg = dict(_DEFAULT_PATHS)
    paths_cfg.update(base.get("paths") or {})
    paths_cfg.update(override.get("paths") or {})

    return {"mysql": mysql_cfg, "paths": paths_cfg}


def get_mysql_config() -> dict:
    """获取 memberworkbench MySQL 连接配置（环境变量优先于 local.json）。"""
    cfg = dict(get_local_config()["mysql"])
    env_map = {
        "host": "MW_MYSQL_HOST",
        "port": "MW_MYSQL_PORT",
        "user": "MW_MYSQL_USER",
        "password": "MW_MYSQL_PASSWORD",
        "database": "MW_MYSQL_DB",
    }
    for key, env_key in env_map.items():
        val = os.environ.get(env_key)
        if val is not None and val != "":
            cfg[key] = int(val) if key == "port" else val
    cfg["port"] = int(cfg["port"])
    return cfg


def get_roster_root() -> str:
    """花名册源目录根路径。"""
    paths = get_local_config()["paths"]
    legacy = _read_json_safe(paths.get("legacy_source_config", ""))
    if legacy.get("根目录"):
        return legacy["根目录"]
    return paths["roster_root"]


def get_roster_file() -> str:
    """定位 员工花名册.xlsx（优先显式配置，其次交给 services.srcpaths 解析）。"""
    paths = get_local_config()["paths"]
    explicit = (paths.get("roster_file") or "").strip()
    if explicit:
        return explicit
    return srcpaths.roster_source(paths.get("legacy_source_config", ""))


def get_goods_dict_file() -> str:
    """定位 商品分类字典表.xlsx（优先显式配置，其次交给 services.srcpaths 解析）。"""
    paths = get_local_config()["paths"]
    explicit = (paths.get("goods_dict_file") or "").strip()
    if explicit:
        return explicit
    return srcpaths.source_path("商品分类字典表.xlsx",
                                paths.get("legacy_source_config", ""))


def get_qwkh_dir() -> str:
    """企业微信客户添加源目录（显式配置优先，其次 srcpaths 按会员数据导入根目录解析）。"""
    paths = get_local_config()["paths"]
    explicit = (paths.get("qwkh_dir") or "").strip()
    if explicit:
        return explicit
    return srcpaths.member_source("企业微信", paths.get("legacy_source_config", ""))


def get_data_converter_dir() -> str:
    """data-converter-tool 仓库根目录（数据源监测服务 51978 所在处）。

    显式配置优先（config/local.json paths.data_converter_dir），缺省用本机默认值。
    只用于「监测服务挂了时把它拉起」，不参与任何数据读写。
    """
    paths = get_local_config()["paths"]
    explicit = str(paths.get("data_converter_dir") or "").strip()
    if explicit:
        return explicit
    return _DEFAULT_PATHS["data_converter_dir"]


def get_govern_script() -> str:
    """花名册治理脚本路径：优先 local.json，其次仓库内 scripts/govern_person.py。

    注意：治理的**完整实现**是 scripts/govern_person.py（11 份源表合并、
    人事表在职/离职、门店/岗位编码、多部门/信息完整、冲突证据链）。
    services/roster_govern.py 是远端推上来的简化版本（只读花名册[新版本]），
    此处**故意不把它作为候选**，否则治理能力会被静默降级。
    """
    paths = get_local_config()["paths"]
    explicit = (paths.get("govern_script") or "").strip()
    if explicit:
        return explicit

    candidates = [
        os.path.join(BASE_DIR, "scripts", "govern_person.py"),
        os.path.join(TMP_DIR, "_govern_person.py"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return candidates[0]
