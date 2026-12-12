# -*- coding: utf-8 -*-
"""阶段 1 止血重构回归测试：统一配置中心、无硬编码路径与建库脚本校验。"""
import os
from pathlib import Path

from api import paths_config
from db.init_memberworkbench import SCHEMA_PATH, _split_sql_statements


ROOT = Path(__file__).resolve().parent.parent


def test_no_hardcoded_legacy_project_dir_in_code():
    """api/ 与 services/ 中不应再硬编码旧机目录 D:\\ProjectDevelopment\\excel-splitter。"""
    for folder in ("api", "services", "db"):
        for py in (ROOT / folder).rglob("*.py"):
            text = py.read_text(encoding="utf-8")
            assert r"D:\ProjectDevelopment\excel-splitter" not in text, (
                f"{py.relative_to(ROOT)} 仍硬编码了旧目录 D:\\ProjectDevelopment\\excel-splitter"
            )


def test_unified_paths_resolve_inside_current_repo():
    assert Path(paths_config.BASE_DIR).resolve() == ROOT.resolve()
    assert Path(paths_config.MARKET_EXT_CONFIG_PATH).is_file()
    # 治理实现是 scripts/govern_person.py（11 份源表合并 + 人事表在职状态，
    # 用户 2026-12-12 拍板「以本地版本为准」）。services/roster_govern.py
    # 只是分发器，不实现治理，所以不能作为候选——否则治理能力会被静默降级。
    assert Path(paths_config.get_govern_script()).name == "govern_person.py"
    assert Path(paths_config.get_govern_script()).is_file()


def test_mysql_config_respects_env_override(monkeypatch):
    monkeypatch.setenv("MW_MYSQL_HOST", "10.0.0.9")
    monkeypatch.setenv("MW_MYSQL_PORT", "3308")
    monkeypatch.setenv("MW_MYSQL_DB", "custom_mw")
    cfg = paths_config.get_mysql_config()
    assert cfg["host"] == "10.0.0.9"
    assert cfg["port"] == 3308
    assert cfg["database"] == "custom_mw"


def test_memberworkbench_schema_contains_all_core_tables():
    assert os.path.isfile(SCHEMA_PATH)
    sql = Path(SCHEMA_PATH).read_text(encoding="utf-8")
    stmts = _split_sql_statements(sql)
    assert len(stmts) >= 20
    for tbl in (
        "dim_person", "dim_person_phone", "dim_person_conflict",
        "cfg_person_decision", "log_person_fix", "dim_goods_dict",
        "dim_ticket", "ods_youzan_order", "dwd_order_cleaned",
        "dws_order_matched", "ads_analysis_result", "analysis",
        "analysis_batch", "analysis_run_log", "log_sync",
        "log_manual_override", "log_roster_batch", "log_roster_change",
        "roster_snapshot",
    ):
        assert f"CREATE TABLE IF NOT EXISTS `{tbl}`" in sql


def test_no_legacy_3307_modules_remain():
    """废弃的 3307 双轨模块（sources/collect/logs/dao/connection）应已彻底清理。"""
    removed = [
        "api/sources.py", "api/collect.py", "api/logs.py",
        "db/connection.py", "db/dao.py", "db/init_db.py", "db/schema.sql",
    ]
    for rel in removed:
        assert not (ROOT / rel).exists(), f"废弃文件仍存在：{rel}"

