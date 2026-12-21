# -*- coding: utf-8 -*-
"""govern_person.build() 抽出的统计函数测试（纯数据，不碰源表/DB）。

认知审计阶段 2：拆 build() 前先补测试安全网。_build_stat 只做纯计算，
输入 persons/conflicts 等内存数据，输出统计 dict，无 IO 副作用。
"""
import importlib.util
from pathlib import Path

import pytest

# govern_person.py 在 scripts/ 下且非包，用 importlib 加载
ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("govern_person", ROOT / "scripts" / "govern_person.py")
gp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gp)


def _person(pid, name, phones=None, status="", market="X", dept_ok=True, role=""):
    return {"pid": pid, "name": name, "phones": phones or [], "status": status,
            "market": market, "dept_ok": dept_ok, "岗位角色": role,
            "dept_raw": "部门-" + name}


def test_govern_module_has_counter_import():
    """build() 里要用 Counter 汇总部门归一失败；曾因抽出 _build_stat 时把 import 一起移走
    导致 --write 在 build() 末尾 NameError（2026-12-21）。这里锁定模块级 import。"""
    from collections import Counter
    assert gp.Counter is Counter


def test_build_stat_counts_persons_phones_status():
    persons = [
        _person(1, "张三", ["13800000001", "13800000002"], status="在职"),
        _person(2, "李四", ["13900000001"], status="离职"),
        _person(3, "王五", [], status=""),  # 无手机号
    ]
    conflicts = [
        {"type": "同号不同名", "pid": 1, "phone": "13800000001", "detail": "x"},
        {"type": "同号不同名", "pid": 2, "phone": "13800000002", "detail": "y"},
    ]
    st = gp._build_stat(persons, conflicts, 3, 0, 0, 0, 0, 0,
                        {"在职": 1, "离职": 1, "并存": 0, "查无": 1}, "hr.xlsx")
    assert st["人员总数"] == 3
    assert st["手机号总数"] == 3
    assert st["唯一手机号"] == 3
    assert st["冲突"]["同号不同名"] == 2
    assert st["在职状态"]["在职"] == 1 and st["在职状态"]["(空)"] == 1
    assert st["人事表匹配"]["查无"] == 1


def test_build_stat_market_and_dept_failures():
    persons = [
        _person(1, "张三", ["13800000001"], market="职能部门", dept_ok=False),
        _person(2, "李四", ["13900000001"], market="X", dept_ok=True, role="专职"),
    ]
    st = gp._build_stat(persons, [], 1, 0, 0, 0, 0, 0,
                        {"在职": 0, "离职": 0, "并存": 0, "查无": 2}, "hr.xlsx")
    assert st["职能部门"] == 1
    assert st["部门归一失败"] == 1
    assert st["健康顾问(岗位角色)"] == 1  # "专职" 在 ROLE_CONSULTANT 中


def test_build_stat_matches_original_inline_logic():
    """抽取后输出与原内联统计逐键一致（防行为漂移）。"""
    from collections import Counter
    persons = [
        _person(1, "张三", ["13800000001", "13800000002"], status="在职", role="兼职"),
        _person(2, "李四", ["13900000001"], status="离职", market="职能部门", dept_ok=False),
        _person(3, "王五", [], status=""),
    ]
    conflicts = [{"type": "同号不同名"}, {"type": "同名多人待裁决"}, {"type": "同号不同名"}]
    hr_hit = {"在职": 1, "离职": 1, "并存": 0, "查无": 1}
    base_cnt, aux_new, aux_second, aux_fixed, role_filled, aux_skip = 3, 0, 0, 0, 1, 0

    phmap = {}
    for p in persons:
        for ph in p["phones"]:
            phmap.setdefault(ph, []).append(p["pid"])
    expected = {
        "底表入库": base_cnt, "辅助表补录新人": aux_new, "辅助表补第二号": aux_second,
        "辅助表补录后补定状态": aux_fixed, "补空岗位角色": role_filled,
        "辅助表跳过": aux_skip, "人员总数": len(persons),
        "手机号总数": sum(len(p["phones"]) for p in persons),
        "唯一手机号": len(phmap), "人事表匹配": hr_hit,
    }
    expected["在职状态"] = dict(Counter(p["status"] or "(空)" for p in persons))
    expected["职能部门"] = sum(1 for p in persons if p["market"] == "职能部门")
    expected["部门归一失败"] = sum(1 for p in persons if not p["dept_ok"])
    expected["健康顾问(岗位角色)"] = sum(1 for p in persons if p["岗位角色"] in gp.ROLE_CONSULTANT)
    expected["冲突"] = dict(Counter(c["type"] for c in conflicts))

    actual = gp._build_stat(persons, conflicts, base_cnt, aux_new, aux_second,
                            aux_fixed, role_filled, aux_skip, hr_hit, "hr.xlsx")
    assert actual == expected
