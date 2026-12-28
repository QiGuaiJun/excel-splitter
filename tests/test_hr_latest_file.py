# -*- coding: utf-8 -*-
"""人事表最新文件选择：按文件名里的日期数值排序，不能按字符串排序。

2026-12-24 发现：健康顾问人事26.12.18.xlsx 已存在，却因 "26.12.7" > "26.12.18"
一直选到 26.12.7。2026-12-28 阶段1 收敛为唯一实现 services/srcpaths.py::hr_date_key/hr_files，
govern_person 与 data-converter 都委托它。
"""
import json
import os

from services import srcpaths


def test_hr_date_key_orders_by_numeric_date():
    names = [
        "健康顾问人事26.11.25.xlsx",
        "健康顾问人事26.12.6.xlsx",
        "健康顾问人事26.12.7.xlsx",
        "健康顾问人事26.12.11.xlsx",
        "健康顾问人事26.12.15.xlsx",
        "健康顾问人事26.12.18.xlsx",
    ]
    ordered = sorted(names, key=lambda n: srcpaths.hr_date_key("/tmp/" + n))
    assert ordered == names
    assert srcpaths.hr_date_key("/tmp/健康顾问人事26.12.18.xlsx") > srcpaths.hr_date_key("/tmp/健康顾问人事26.12.7.xlsx")


def test_hr_files_returns_chronological_order_and_skips_lock(tmp_path):
    hr_dir = tmp_path / "人事表"
    hr_dir.mkdir()
    for n in ("健康顾问人事26.12.7.xlsx", "健康顾问人事26.12.11.xlsx",
              "健康顾问人事26.12.18.xlsx", "~$健康顾问人事26.12.18.xlsx"):
        (hr_dir / n).write_bytes(b"x")
    cfg = tmp_path / "paths.json"
    cfg.write_text(json.dumps({"roster_root": str(tmp_path), "hr_dir": "人事表"}), encoding="utf-8")
    files = [os.path.basename(f) for f in srcpaths.hr_files(str(cfg))]
    assert files == ["健康顾问人事26.12.7.xlsx", "健康顾问人事26.12.11.xlsx", "健康顾问人事26.12.18.xlsx"]
    assert os.path.basename(srcpaths.latest_hr_file(str(cfg))) == "健康顾问人事26.12.18.xlsx"


def test_govern_person_delegates_to_srcpaths():
    """govern_person 不再自带排序实现，_glob_hr 直接等同 srcpaths.hr_files。"""
    import importlib.util
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("govern_person_hr_test2", root / "scripts" / "govern_person.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod._glob_hr() == srcpaths.hr_files()
    assert mod._hr_date_key("/x/健康顾问人事26.12.18.xlsx") == srcpaths.hr_date_key("/x/健康顾问人事26.12.18.xlsx")
