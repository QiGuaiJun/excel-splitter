# -*- coding: utf-8 -*-
"""编码补录（用户 2026-12-18）：促销员编号→岗位编码、终端编号→门店编码。

覆盖：
- 识别：OA 表单标签一行值一行 + 同行「标签:值」两种格式；
- 写库映射：识别短名 → 花名册表头；
- 冲突拦截：主档编码为空→补录、一致→无变化、不一致→整条暂缓；
- 自动重试：主档编码被改后冲突解除。
"""
import json
import os
import openpyxl
import pytest

from services import auto_ingest, quick_extract, quick_ocr, quick_write


# ---------- 识别层 ----------

def test_oa_form_labels_to_codes():
    """OA 离职流程：促销员编号/终端编号 标签独立一行、值在下一行。"""
    lines = [
        "促销员编号", "P0012163",
        "离职促销名称", "杜雅芬",
        "手机号码", "13735382072",
        "终端编号", "T0005015",
        "终端名称", "浙江三江购物有限公司嵊州分公司",
    ]
    pairs = quick_ocr.lines_to_pairs(lines)
    assert pairs.get("岗位编码") == "P0012163"
    assert pairs.get("门店编码") == "T0005015"
    assert pairs.get("姓名") == "杜雅芬"
    assert pairs.get("手机号") == "13735382072"


def test_inline_code_patterns():
    """同行格式：岗位编码: P0012163 / 终端编号: T0005015。"""
    lines = ["姓名: 杜雅芬", "手机号: 13735382072",
             "促销员编号: P0012163", "终端编号: T0005015"]
    recs = quick_ocr.ocr_lines_to_records(lines)
    assert recs and recs[0]["岗位编码"] == "P0012163"
    assert recs[0]["门店编码"] == "T0005015"


def test_normalize_record_keeps_codes_and_aliases():
    """别名归一 + FIELDS 含编码字段。"""
    assert "岗位编码" in quick_extract.FIELDS and "门店编码" in quick_extract.FIELDS
    rec = quick_extract.normalize_record({
        "姓名": "杜雅芬", "手机号": "13735382072",
        "促销员编号": "P0012163", "终端编号": "T0005015",
    })
    assert rec["岗位编码"] == "P0012163"
    assert rec["门店编码"] == "T0005015"
    # 表格列名（长名）也认
    rec2 = quick_extract.normalize_record({"岗位编码": "P1", "门店编码": "T1"})
    assert (rec2["岗位编码"], rec2["门店编码"]) == ("P1", "T1")


def test_map_to_headers_includes_codes():
    mapped = quick_write.map_to_headers({"岗位编码": "P1", "门店编码": "T1"})
    assert mapped["岗位编码"] == "P1" and mapped["门店编码"] == "T1"


# ---------- 冲突拦截 ----------

def _idx(person):
    return {"by_phone": {"13735382072": 2}, "persons": {2: person}}


def _rec(p_code="P0012163", s_code="T0005015"):
    return {"姓名": "杜雅芬", "手机号": "13735382072", "missing": [],
            "岗位编码": p_code, "门店编码": s_code,
            "部门": "绍兴商超部", "市场": "绍兴商超部", "岗位": "兼职", "在职状态": "离职"}


def test_conflict_when_master_code_differs():
    """主档编码与截图不一致 → 整条 CONFLICT 暂缓。"""
    person = {"员工姓名": "杜雅芬", "手机号码": "13735382072",
              "岗位编码": "P0099999", "门店编码": "T0005015"}
    change, err = auto_ingest.build_change(_rec(), _idx(person))
    assert err is None
    assert change["action"] == "CONFLICT"
    assert any(c["字段"] == "岗位编码" and c["截图值"] == "P0012163"
               and c["主档值"] == "P0099999" for c in change["conflicts"])
    assert change["code_snapshot"]["岗位编码"] == "P0099999"


def test_no_conflict_when_master_code_empty():
    """主档编码为空 → 补录，不算冲突。"""
    person = {"员工姓名": "杜雅芬", "手机号码": "13735382072",
              "岗位编码": "", "门店编码": ""}
    change, err = auto_ingest.build_change(_rec(), _idx(person))
    assert err is None and change["action"] == "UPDATE"
    assert change["new"]["岗位编码"] == "P0012163"
    assert change["new"]["门店编码"] == "T0005015"


def test_no_conflict_when_codes_match():
    """主档编码与截图一致 → 无编码变化。"""
    person = {"员工姓名": "杜雅芬", "手机号码": "13735382072",
              "岗位编码": "P0012163", "门店编码": "T0005015"}
    change, err = auto_ingest.build_change(_rec(), _idx(person))
    assert err is None and change["action"] == "UPDATE"
    assert "岗位编码" not in change["new"] and "门店编码" not in change["new"]


def test_detect_code_conflict_case_insensitive():
    """编码比对大小写不敏感（p0012163 == P0012163）。"""
    assert auto_ingest.detect_code_conflict(
        {"岗位编码": "p0012163", "门店编码": "t0005015"},
        {"岗位编码": "P0012163", "门店编码": "T0005015"}) == []


def test_new_person_gets_codes():
    """手机号没命中 → 新人，编码写进 NEW。"""
    idx = {"by_phone": {}, "persons": {}}
    change, err = auto_ingest.build_change(_rec(), idx)
    assert err is None and change["action"] == "NEW"
    assert change["new"]["岗位编码"] == "P0012163"
    assert change["new"]["门店编码"] == "T0005015"


# ---------- 姓名冲突拦截（用户 2026-12-21）----------

def test_conflict_when_name_differs():
    """手机号命中但姓名不一致 → 整条 CONFLICT 暂缓，提示人工核对。"""
    person = {"员工姓名": "张三", "手机号码": "13735382072",
              "岗位编码": "P0012163", "门店编码": "T0005015"}
    change, err = auto_ingest.build_change(_rec(), _idx(person))  # 截图姓名=杜雅芬
    assert err is None
    assert change["action"] == "CONFLICT"
    assert change["conflict_kind"] == "姓名不一致"
    assert any(c["字段"] == "员工姓名" and c["截图值"] == "杜雅芬"
               and c["主档值"] == "张三" for c in change["conflicts"])
    # 快照记的是主档姓名，供改主档后自动重试比对
    assert change["conflict_snapshot"]["员工姓名"] == "张三"


def test_name_and_code_conflict_combined():
    """姓名和编码都不一致 → 合并冲突，kind=姓名/编码不一致。"""
    person = {"员工姓名": "张三", "手机号码": "13735382072",
              "岗位编码": "P0099999", "门店编码": "T0005015"}
    change, err = auto_ingest.build_change(_rec(), _idx(person))
    assert err is None and change["action"] == "CONFLICT"
    assert change["conflict_kind"] == "姓名/编码不一致"
    fields = {c["字段"] for c in change["conflicts"]}
    assert "员工姓名" in fields and "岗位编码" in fields
    assert set(change["conflict_snapshot"]) == {"员工姓名", "岗位编码"}


def test_no_name_conflict_when_master_name_empty():
    """主档姓名为空 → 不判姓名冲突，正常 UPDATE。"""
    person = {"员工姓名": "", "手机号码": "13735382072",
              "岗位编码": "P0012163", "门店编码": "T0005015"}
    change, err = auto_ingest.build_change(_rec(), _idx(person))
    assert err is None and change["action"] == "UPDATE"


def test_no_name_conflict_when_names_match():
    """姓名一致 → 正常 UPDATE，不产生冲突。"""
    person = {"员工姓名": "杜雅芬", "手机号码": "13735382072",
              "岗位编码": "P0012163", "门店编码": "T0005015"}
    change, err = auto_ingest.build_change(_rec(), _idx(person))
    assert err is None and change["action"] == "UPDATE"
    assert auto_ingest.detect_name_conflict(_rec(), person) == []


def test_detect_name_conflict_empty_shot():
    """截图姓名为空 → 不判冲突（无法比对）。"""
    assert auto_ingest.detect_name_conflict(
        {"姓名": ""}, {"员工姓名": "张三"}) == []
