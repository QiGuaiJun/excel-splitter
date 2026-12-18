# -*- coding: utf-8 -*-
"""手机号优先匹配。只读内存索引，不连库。"""
from collections import defaultdict

# 目标字段 -> 可接受的来源键列表（短名来自 normalize_record，长名来自 DB/测试）
FIELD_MAP = {
    "员工姓名": ["姓名", "员工姓名"],
    "手机号": ["手机号"],
    "所在部门": ["部门", "所在部门"],
    "归属市场": ["市场", "归属市场"],
    "岗位角色": ["岗位", "岗位角色"],
    "在职状态": ["在职状态"],
    "岗位编码": ["岗位编码"],
    "门店编码": ["门店编码"],
}


def build_roster_index(rows):
    by_phone, by_name, persons = {}, defaultdict(list), {}
    for r in rows:
        pid = r.get("id")
        persons[pid] = r
        ph = (r.get("手机号") or "").strip()
        nm = (r.get("员工姓名") or "").strip()
        if ph:
            by_phone[ph] = pid
        if nm:
            by_name[nm].append(pid)
    return {"by_phone": by_phone, "by_name": dict(by_name), "persons": persons}


def match_record(rec, idx):
    missing = rec.get("missing", [])
    if "姓名" in missing or "手机号" in missing:
        return {"action": "MISSING", "person_id": None, "old": {}, "new": {}, "missing": missing}
    phone = rec.get("手机号", "").strip()
    name = rec.get("姓名", "").strip()
    pid = idx["by_phone"].get(phone)
    action = "UPDATE"
    if pid is None:
        cands = idx["by_name"].get(name, [])
        if len(cands) == 1:
            pid = cands[0]
            action = "NEED_CHECK"
        else:
            return {"action": "NEW", "person_id": None, "old": {}, "new": dict(rec), "missing": []}
    old, new = {}, {}
    person = idx["persons"].get(pid, {})
    for dst, src_keys in FIELD_MAP.items():
        v = next((rec.get(k, "") for k in src_keys if rec.get(k, "")), "")
        if v and dst in person:
            old[dst] = person.get(dst, "")
            new[dst] = v
    return {"action": action, "person_id": pid, "old": old, "new": new, "missing": []}
