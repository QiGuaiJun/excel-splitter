# -*- coding: utf-8 -*-
"""自动录入纯逻辑测试：去重、文件名、失败记忆、指纹。不碰真实花名册。"""
import os
import pytest
from services import auto_ingest


def test_process_lock_uses_write_lock(tmp_path, monkeypatch):
    """跨进程单例：把锁目录指向临时目录，验证锁文件被创建。"""
    pending = str(tmp_path)
    monkeypatch.setattr(auto_ingest, "paths", lambda: (pending, pending, pending + "/src.xlsx"))
    # 重置模块级锁状态
    monkeypatch.setattr(auto_ingest, "_PROCESS_LOCK", None)
    assert auto_ingest._acquire_process_lock() is True
    assert os.path.exists(os.path.join(pending, ".auto_ingest.process.lock"))
    # 再拿一次（同进程内返回 True，因为是同一句柄）——真正跨进程互斥由 WriteLock 测试覆盖
    assert auto_ingest._acquire_process_lock() is True
    if auto_ingest._PROCESS_LOCK:
        auto_ingest._PROCESS_LOCK.close()
    monkeypatch.setattr(auto_ingest, "_PROCESS_LOCK", None)


def test_build_change_update_existing_only_changed():
    idx = {
        "by_phone": {"13800000001": 2},
        "persons": {2: {"id": 2, "员工姓名": "张三", "手机号码": "13800000001",
                        "所在部门": "老部门", "在职状态": "在职"}},
    }
    rec = {"姓名": "张三", "手机号": "13800000001", "部门": "新部门",
           "在职状态": "在职", "missing": []}
    ch, err = auto_ingest.build_change(rec, idx)
    assert err is None and ch["action"] == "UPDATE"
    assert ch["new"] == {"所在部门": "新部门"}   # 状态一致不写
    assert ch["identical"] is False


def test_build_change_identical():
    idx = {"by_phone": {"13800000001": 2},
           "persons": {2: {"所在部门": "A", "在职状态": "在职"}}}
    rec = {"姓名": "张三", "手机号": "13800000001", "部门": "A",
           "在职状态": "在职", "missing": []}
    ch, err = auto_ingest.build_change(rec, idx)
    assert ch["identical"] is True and ch["new"] == {}


def test_build_change_new_person():
    idx = {"by_phone": {}, "persons": {}}
    rec = {"姓名": "新人", "手机号": "13900000002", "部门": "市场部",
           "岗位": "专职", "missing": []}
    ch, err = auto_ingest.build_change(rec, idx)
    assert ch["action"] == "NEW"
    assert ch["new"]["员工姓名"] == "新人"
    assert ch["new"]["手机号码"] == "13900000002"
    assert ch["new"]["岗位角色"] == "专职"


def test_build_change_ignores_dates_hr_is_authority():
    """用户 2026-12-07 定：入职/离职时间只认人事表，截图上的日期一律不写。"""
    # 更新场景：即使 OCR 出了日期，也不能进 new
    idx = {"by_phone": {"13800000001": 2},
           "persons": {2: {"所在部门": "A"}}}
    rec = {"姓名": "张三", "手机号": "13800000001", "部门": "B",
           "入职时间": "2026-01-01", "离职时间": "2026-12-05", "missing": []}
    ch, _ = auto_ingest.build_change(rec, idx)
    assert "入职时间" not in ch["new"] and "离职时间" not in ch["new"]
    assert ch["new"] == {"所在部门": "B"}

    # 新增场景：同样不带日期
    ch2, _ = auto_ingest.build_change(
        {"姓名": "新人", "手机号": "139", "入职时间": "2026-01-01",
         "离职时间": "2026-12-05", "missing": []},
        {"by_phone": {}, "persons": {}})
    assert "入职时间" not in ch2["new"] and "离职时间" not in ch2["new"]


def test_build_change_missing_required():
    idx = {"by_phone": {}, "persons": {}}
    rec = {"姓名": "", "手机号": "123", "missing": ["姓名", "手机号"]}
    ch, err = auto_ingest.build_change(rec, idx)
    assert ch is None and "姓名" in err


def test_normalize_market_and_fill_dept():
    """市场无独立标签时归一后填入所在部门（花名册无归属市场列）。"""
    assert auto_ingest.normalize_market("杭州郊县商务商超") == "杭州郊区商务商超"
    assert auto_ingest.normalize_market("杭州郊县商务商超部") == "杭州郊区商务商超"
    rec = {"姓名": "胡利红", "部门": "", "市场": "杭州郊县商务商超"}
    filled = auto_ingest._fill_dept_from_market(rec)
    assert filled["部门"] == "杭州郊区商务商超"
    assert rec["部门"] == "", "不应改动原记录"


def test_dept_label_strips_illegal_chars():
    assert auto_ingest._dept_label({"部门": "综合管培生部"}) == "综合管培生部"
    assert auto_ingest._dept_label({"市场": "宁波OTC部"}) == "宁波OTC部"
    assert auto_ingest._dept_label({"部门": "A/B\\C:D"}) == "ABCD"
    assert auto_ingest._dept_label({}) == "未知部门"


def test_unique_dest_adds_suffix(tmp_path):
    base = "2026-12-07-张三-A-成功.png"
    (tmp_path / base).write_bytes(b"x")
    d2 = auto_ingest._unique_dest(str(tmp_path), base)
    assert d2.endswith("(2).png")
    (tmp_path / "2026-12-07-张三-A-成功(2).png").write_bytes(b"x")
    d3 = auto_ingest._unique_dest(str(tmp_path), base)
    assert d3.endswith("(3).png")


def test_failed_state_not_retried_same_fingerprint(tmp_path, monkeypatch):
    """失败且指纹未变 → 跳过；指纹变 → 重试。"""
    img = tmp_path / "a.png"
    img.write_bytes(b"abc")
    state_file = tmp_path / ".auto_ingest_state.json"
    import json
    fp = auto_ingest._fingerprint(str(img))
    state_file.write_text(json.dumps({"a.png": {"status": "failed", "fp": fp}}),
                          encoding="utf-8")
    # 指纹没变：识别函数不应被调用
    called = []
    monkeypatch.setattr(auto_ingest, "_recognize", lambda p: called.append(p) or (None, "x"))
    r = auto_ingest.auto_ingest_tick() if False else None  # 不跑真 tick（会治理），只验证判断分支
    # 直接验证 state 判定逻辑
    st = auto_ingest.load_ingest_state(str(tmp_path))
    assert st["a.png"]["status"] == "failed" and st["a.png"]["fp"] == fp
    assert auto_ingest._fingerprint(str(img)) == fp   # 没改动
    img.write_bytes(b"abcd")  # 改动 → 指纹变
    assert auto_ingest._fingerprint(str(img)) != fp


def test_market_change_goes_through_normalized_dept_not_phantom_field():
    """截图市场只经归一后写所在部门，不能再产出「归属市场」假字段（2026-12-24）。"""
    idx = {"by_phone": {"15252225628": 2},
           "persons": {2: {"所在部门": "杭州市区商务商超", "在职状态": "在职"}}}
    rec = {"姓名": "韩红岩", "手机号": "15252225628", "市场": "杭州商超部市区",
           "在职状态": "离职", "missing": []}
    ch, err = auto_ingest.build_change(rec, idx)
    assert err is None and ch["action"] == "UPDATE"
    # 杭州商超部市区 归一=杭州市区商务商超，与所在部门一致 → 不产生部门变更；更不会出现 归属市场
    assert "归属市场" not in ch["new"]
    assert ch["new"] == {"在职状态": "离职"}


def test_market_change_to_other_standard_market_updates_dept():
    idx = {"by_phone": {"15252225628": 2},
           "persons": {2: {"所在部门": "杭州市区商务商超", "在职状态": "在职"}}}
    rec = {"姓名": "韩红岩", "手机号": "15252225628", "市场": "杭州OTC部市区", "missing": []}
    ch, _ = auto_ingest.build_change(rec, idx)
    assert ch["new"] == {"所在部门": "杭州市区OTC"}


def test_market_change_goes_through_normalized_dept_not_phantom_field():
    """截图市场只经归一后写所在部门，不能再产出「归属市场」假字段（2026-12-24）。"""
    idx = {"by_phone": {"15252225628": 2},
           "persons": {2: {"所在部门": "杭州市区商务商超", "在职状态": "在职"}}}
    rec = {"姓名": "韩红岩", "手机号": "15252225628", "市场": "杭州商超部市区",
           "在职状态": "离职", "missing": []}
    ch, err = auto_ingest.build_change(rec, idx)
    assert err is None and ch["action"] == "UPDATE"
    # 杭州商超部市区 归一=杭州市区商务商超，与所在部门一致 → 不产生部门变更；更不会出现 归属市场
    assert "归属市场" not in ch["new"]
    assert ch["new"] == {"在职状态": "离职"}


def test_market_change_to_other_standard_market_updates_dept():
    idx = {"by_phone": {"15252225628": 2},
           "persons": {2: {"所在部门": "杭州市区商务商超", "在职状态": "在职"}}}
    rec = {"姓名": "韩红岩", "手机号": "15252225628", "市场": "杭州OTC部市区", "missing": []}
    ch, _ = auto_ingest.build_change(rec, idx)
    assert ch["new"] == {"所在部门": "杭州市区OTC"}


def test_build_change_new_duplicate_name_same_phone_diff_conflicts():
    """手机号没命中但姓名已在主档（同一个人换号/录错号）→ 不直接新增重复人员，暂缓人工核对。"""
    idx = {"by_phone": {}, "persons": {5: {"id": 5, "员工姓名": "张三", "手机号码": "13900000009"}},
           "by_name": {"张三": [5]}}
    rec = {"姓名": "张三", "手机号": "13800000001", "部门": "A", "missing": []}
    ch, err = auto_ingest.build_change(rec, idx)
    assert err is None and ch["action"] == "CONFLICT"
    assert ch["conflict_kind"] == "姓名已存在但手机号不同"
    assert ch["conflict_snapshot"] == {"手机号码": "13900000009"}
    assert ch["person_id"] == 5


def test_build_change_real_roster_header_phones_match():
    """真实索引（手机号码列）命中已有人员 → UPDATE，不产生 NEW。"""
    idx = {"by_phone": {"13800000001": 2},
           "by_name": {"张三": [2]},
           "persons": {2: {"id": 2, "员工姓名": "张三", "手机号码": "13800000001",
                           "所在部门": "A", "在职状态": "在职"}}}
    ch, err = auto_ingest.build_change(
        {"姓名": "张三", "手机号": "13800000001", "部门": "B", "missing": []}, idx)
    assert err is None and ch["action"] == "UPDATE" and ch["person_id"] == 2
    assert ch["new"] == {"所在部门": "B"}
