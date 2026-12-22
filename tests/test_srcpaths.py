# -*- coding: utf-8 -*-
"""源目录解析唯一出处 · 单测。

来历：_source_path() 曾在 api/quickentry.py 与 services/roster_watch.py
各有一份副本（只差一行 import），是「检测 A、治理 B」那类事故的温床。
"""
import json
import os

import pytest

from services import srcpaths


def _cfg(tmp_path, **kw):
    p = tmp_path / "源目录配置.json"
    p.write_text(json.dumps(kw, ensure_ascii=False), encoding="utf-8")
    return str(p)


def test_prefers_subdir_when_file_exists(tmp_path):
    """子目录里有文件 → 用子目录的（用户 2026-12-07 的分类布局）。"""
    root = tmp_path / "roster"
    (root / "花名册主表").mkdir(parents=True)
    f = root / "花名册主表" / "员工花名册.xlsx"
    f.write_bytes(b"x")
    cfg = _cfg(tmp_path, 根目录=str(root), 主表目录="花名册主表")
    assert srcpaths.source_path("员工花名册.xlsx", cfg) == str(f)


def test_falls_back_to_root_when_subdir_missing(tmp_path):
    """子目录没有 → 回根目录（兼容用户把文件放在分类前的位置）。"""
    root = tmp_path / "roster"
    root.mkdir()
    cfg = _cfg(tmp_path, 根目录=str(root), 主表目录="花名册主表")
    assert srcpaths.source_path("员工花名册.xlsx", cfg) == str(root / "员工花名册.xlsx")


def test_falls_back_to_root_when_no_config(tmp_path):
    """配置读不到也不能崩，回默认根目录。"""
    got = srcpaths.source_path("员工花名册.xlsx", str(tmp_path / "nope.json"))
    assert got.endswith("员工花名册.xlsx")
    assert "人员花名册" in got


def test_aux_subdir_also_tried(tmp_path):
    """辅助表子目录里的文件也能被解析到（商品分类字典表就在这）。"""
    root = tmp_path / "roster"
    (root / "花名册辅助表").mkdir(parents=True)
    f = root / "花名册辅助表" / "人员编码.xlsx"
    f.write_bytes(b"x")
    cfg = _cfg(tmp_path, 根目录=str(root), 主表目录="花名册主表",
               辅助表目录="花名册辅助表")
    assert srcpaths.source_path("人员编码.xlsx", cfg) == str(f)


def test_roster_source_is_employee_roster(tmp_path):
    root = tmp_path / "roster"
    root.mkdir()
    cfg = _cfg(tmp_path, 根目录=str(root), 主表目录="")
    assert srcpaths.roster_source(cfg).endswith("员工花名册.xlsx")


def test_member_source_reads_config(tmp_path):
    """会员数据导入下的目录也走配置，不再硬编码（原 services/qwkh.py:46-48）。"""
    cfg = _cfg(tmp_path, 会员数据导入根目录=r"D:\some\member")
    got = srcpaths.member_source("企业微信", cfg)
    assert got == os.path.join(r"D:\some\member", "企业微信")


def test_member_source_falls_back_without_config(tmp_path):
    got = srcpaths.member_source("企业微信", str(tmp_path / "nope.json"))
    assert got.endswith("企业微信")
    assert "会员数据导入" in got


def test_qwkh_paths_match_hardcoded_defaults():
    """qwkh 的三个路径解析结果必须与历史硬编码值一致（行为不变）。"""
    from services import qwkh

    assert qwkh.SRC_DIR.endswith(r"会员数据导入\企业微信")
    assert qwkh.ROSTER_PATH.endswith("员工花名册.xlsx")
    assert qwkh.STORE_PATH.endswith("商品分类字典表.xlsx")
    # 仅在部署了外部真实源目录的生产机上校验文件存在，避免跨机开发空目录误报
    if os.path.isdir(qwkh.SRC_DIR):
        assert os.path.exists(qwkh.SRC_DIR)
    if os.path.isfile(qwkh.ROSTER_PATH):
        assert os.path.exists(qwkh.ROSTER_PATH)
    if os.path.isfile(qwkh.STORE_PATH):
        assert os.path.exists(qwkh.STORE_PATH)


def test_only_one_definition_in_repo():
    """全仓只允许 services/srcpaths.py 一处解析源目录。

    这里直接数 `def` 出现次数（不比较函数体）——因为「两份实现只差一行
    import」正是真实发生过的形态，按函数体比对是抓不到的。
    """
    import re
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    offenders = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in {".git", ".venv", "node_modules", "__pycache__",
                                    "tmp", "acceptance", "archive", "runtime",
                                    ".pytest_cache", "tests"}]
        rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
        if rel_dir.startswith("tools"):
            continue
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            p = os.path.join(dirpath, fn)
            try:
                t = open(p, encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            for m in re.finditer(r"^\s*def\s+_source_path\s*\(", t, re.M):
                offenders.append("%s:%d" % (os.path.relpath(p, root).replace("\\", "/"),
                                            t[:m.start()].count("\n") + 1))
    assert offenders == [], ("_source_path 仍有副本，应改用 services.srcpaths: %s"
                             % offenders)
