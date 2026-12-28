# -*- coding: utf-8 -*-
"""auto_ingest.paths() 路径解析测试（收敛到 srcpaths 前的安全网）。

认知审计 A7：auto_ingest 曾自己读 源目录配置.json 拼花名册路径，与
services/srcpaths.py 重复。本测试锁定 pending/done/src 的解析行为。
"""
import json

from services import auto_ingest as ai


def _cfg(tmp_path, **overrides):
    root = tmp_path / "根目录"
    d = {
        "根目录": str(root),
        "录入根目录": "人员信息录入",
        "待录入目录": "已录入",
        "已完成目录": "已完成",
        "主表目录": "花名册主表",
    }
    d.update(overrides)
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    return root, p


def test_paths_resolves_from_config(tmp_path, monkeypatch):
    """paths() 按配置拼出 pending/done/src 三个路径。"""
    root, cfg = _cfg(tmp_path)
    monkeypatch.setattr(ai.srcpaths, "CONFIG_PATH", str(cfg))
    pending, done, src = ai.paths()
    assert pending.endswith("人员信息录入\\已录入") or pending.endswith("人员信息录入/已录入")
    assert done.endswith("人员信息输入".replace("输入", "录入")) or "已完成" in done
    assert src.endswith("员工花名册.xlsx")


def test_paths_src_falls_back_to_root_when_main_subdir_missing(tmp_path, monkeypatch):
    """主表目录不存在时，src 回落到根目录下的 员工花名册.xlsx。"""
    root, cfg = _cfg(tmp_path)
    monkeypatch.setattr(ai.srcpaths, "CONFIG_PATH", str(cfg))
    # 不创建 花名册主表 子目录 → src 应回落根目录
    _, _, src = ai.paths()
    assert src.endswith("员工花名册.xlsx")
    assert "花名册主表" not in src, "主表目录不存在时应回落根目录"


def test_paths_uses_main_subdir_when_roster_exists(tmp_path, monkeypatch):
    """主表目录下的花名册文件存在时，src 用它。"""
    root, cfg = _cfg(tmp_path)
    monkeypatch.setattr(ai.srcpaths, "CONFIG_PATH", str(cfg))
    main = root / "花名册主表"
    main.mkdir(parents=True)
    (main / "员工花名册.xlsx").write_bytes(b"fake")
    _, _, src = ai.paths()
    assert "花名册主表" in src
