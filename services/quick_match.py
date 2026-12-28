# -*- coding: utf-8 -*-
"""手机号优先匹配。只读内存索引，不连库。"""
from collections import defaultdict

# 目标字段 -> 可接受的来源键列表（短名来自 normalize_record，长名来自 DB/测试）
# 手机号是匹配主键，不放进可更新字段（与自动录入一致：补录/确认不静默改手机号）。
FIELD_MAP = {
    "员工姓名": ["姓名", "员工姓名"],
    "所在部门": ["部门", "所在部门"],
    "归属市场": ["市场", "归属市场"],
    "岗位角色": ["岗位", "岗位角色"],
    "在职状态": ["在职状态"],
    "岗位编码": ["岗位编码"],
    "门店编码": ["门店编码"],
}

# 花名册表头里手机号列叫「手机号码」；有些测试/旧数据用「手机号」，两边都认。
# 2026-12-28 实测：原来只读 r.get("手机号")，真实花名册 0 人进 by_phone，
# 手动快速录入永远匹配不到人（UPDATE 从来没有发生）。
def _phone_of(row):
    return str(row.get("手机号码") or row.get("手机号") or "").strip()


def build_roster_index(rows):
    by_phone, by_name, persons = {}, defaultdict(list), {}
    for r in rows:
        pid = r.get("id")
        persons[pid] = r
        ph = _phone_of(r)
        nm = str(r.get("员工姓名") or "").strip()
        if ph:
            by_phone[ph] = pid
        if nm:
            by_name[nm].append(pid)
    return {"by_phone": by_phone, "by_name": dict(by_name), "persons": persons}


def match_record(rec, idx):
    missing = rec.get("missing", [])
    if "姓名" in missing or "手机号" in missing:
        return {"action": "MISSING", "person_id": None, "old": {}, "new": {},
                "missing": missing, "identical": False}
    phone = str(rec.get("手机号", "") or "").strip()
    name = str(rec.get("姓名", "") or "").strip()
    pid = idx["by_phone"].get(phone)
    action = "UPDATE"
    if pid is None:
        cands = idx.get("by_name", {}).get(name, [])
        if len(cands) == 1:
            pid = cands[0]
            action = "NEED_CHECK"
        else:
            return {"action": "NEW", "person_id": None, "old": {}, "new": dict(rec),
                    "missing": [], "identical": False}
    person = idx["persons"].get(pid, {})
    # old 返回完整主档行（界面「原始」行要显示未变化字段）；new 只放真正变化的字段，
    # 避免确认时把相同值也重写一遍 / 界面把「空 → 同值」当成变更。
    old = dict(person)
    new = {}
    for dst, src_keys in FIELD_MAP.items():
        v = next((rec.get(k, "") for k in src_keys if rec.get(k, "")), "")
        if not v or dst not in person:
            continue
        ov = person.get(dst, "")
        if str(ov or "").strip() == str(v).strip():
            continue
        new[dst] = v
    return {"action": action, "person_id": pid, "old": old, "new": new,
            "missing": [], "identical": not new}
