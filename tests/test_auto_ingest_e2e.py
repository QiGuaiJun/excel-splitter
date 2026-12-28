# -*- coding: utf-8 -*-
"""端到端（隔离）：临时目录 + 合成花名册 + 真实截图 + 治理打桩，验证完整流水线不碰真实数据。"""
import json
import os
import shutil
import openpyxl
import pytest
from services import auto_ingest

REAL_SHOT = r"D:\工作\森宇\资源文件\人员花名册\人员信息录入\已完成\3.png"


@pytest.mark.skipif(not os.path.exists(REAL_SHOT), reason="历史截图不存在，跳过端到端")
def test_e2e_pipeline(tmp_path, monkeypatch):
    root = tmp_path / "root"
    main = root / "花名册主表"
    inroot = root / "人员信息录入"
    pending = inroot / "已录入"
    done = inroot / "已完成"
    for d in (main, pending, done):
        os.makedirs(d, exist_ok=True)

    # 合成花名册（新版本 sheet，空表）
    xlsx = main / "员工花名册.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "新版本"
    hdr = ["所在部门", "员工姓名", "手机号码", "门店编码", "岗位编码",
           "岗位角色", "在职状态", "是否多部门", "是否信息完整"]
    ws.append(hdr)
    wb.save(xlsx)

    # 临时配置
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({
        "根目录": str(root), "主表目录": "花名册主表",
        "录入根目录": "人员信息录入", "待录入目录": "已录入", "已完成目录": "已完成",
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(auto_ingest.srcpaths, "CONFIG_PATH", str(cfg))

    # 治理打桩（不跑真实治理）
    gov = []
    monkeypatch.setattr(auto_ingest, "_run_governance",
                        lambda: gov.append(1) or (True, "治理成功(test)"))
    # 变更追踪打桩（不写真实审计库）
    monkeypatch.setattr(auto_ingest, "_audit_quick_records",
                        lambda recs, voucher_note="": None)

    # 放入一张真实截图（黄馨漪）
    shutil.copy2(REAL_SHOT, pending / "3.png")

    r = auto_ingest.auto_ingest_tick()
    assert r["written"] == 1 and r["moved"] == 1, r
    assert len(gov) == 1, "一批只治理一次"

    # 已完成目录出现正确命名文件
    done_files = os.listdir(done)
    assert len(done_files) == 1
    name = done_files[0]
    assert name.startswith("20") and "黄馨漪" in name and "综合管培生部" in name
    assert name.endswith("成功.png"), name

    # 花名册追加了一行
    wb2 = openpyxl.load_workbook(xlsx)
    ws2 = wb2["新版本"]
    assert ws2.max_row == 2
    assert ws2.cell(row=2, column=2).value == "黄馨漪"
    assert ws2.cell(row=2, column=3).value == "17774071577"
    assert [f for f in os.listdir(pending) if not f.startswith(".")] == [], "已录入的截图应清空"

    # 状态里不再有该文件
    st = auto_ingest.load_ingest_state(str(pending))
    assert "3.png" not in st
