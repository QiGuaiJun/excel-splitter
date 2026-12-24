# -*- coding: utf-8 -*-
"""人事表最新文件选择：按文件名里的日期数值排序，不能按字符串排序。

2026-12-24 发现：健康顾问人事26.12.18.xlsx 已存在，却因 "26.12.7" > "26.12.18"
一直选到 26.12.7；data-converter 与治理脚本同口径一起修。
"""
import importlib.util
import os


def _load_govern():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "scripts", "govern_person.py")
    spec = importlib.util.spec_from_file_location("govern_person_hr_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_hr_date_key_orders_by_numeric_date():
    g = _load_govern()
    names = [
        "健康顾问人事26.11.25.xlsx",
        "健康顾问人事26.12.6.xlsx",
        "健康顾问人事26.12.7.xlsx",
        "健康顾问人事26.12.11.xlsx",
        "健康顾问人事26.12.15.xlsx",
        "健康顾问人事26.12.18.xlsx",
    ]
    ordered = sorted(names, key=lambda n: g._hr_date_key("/tmp/" + n))
    assert ordered == names
    assert g._hr_date_key("/tmp/健康顾问人事26.12.18.xlsx") > g._hr_date_key("/tmp/健康顾问人事26.12.7.xlsx")


def test_glob_hr_returns_chronological_order(tmp_path, monkeypatch):
    g = _load_govern()
    for n in ("健康顾问人事26.12.18.xlsx", "健康顾问人事26.12.7.xlsx", "健康顾问人事26.12.11.xlsx"):
        (tmp_path / n).write_bytes(b"x")
    monkeypatch.setattr(g, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(g, "_SUB_HR", "")
    files = [os.path.basename(f) for f in g._glob_hr()]
    assert files == ["健康顾问人事26.12.7.xlsx", "健康顾问人事26.12.11.xlsx", "健康顾问人事26.12.18.xlsx"]
