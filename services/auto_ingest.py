# -*- coding: utf-8 -*-
"""后台自动录入：盯『人员信息录入\\已录入』，OCR→去重→写花名册→批量治理→改名移入『已完成』。

挂在 excel-splitter(18765) 的后台线程里实时扫描（几秒级）。
设计要点（用户 2026-12-07 拍板）：
- 无人值守：识别后直接入库，不经人工核对；OCR 准确率已用 4 张历史截图验证。
- 去重：手机号命中现有人员→只更新截图里有且不一致的字段；完全相同→跳过仍算成功。
- 失败留原地：任何一步失败，截图留在『已录入』不删，写日志 + 记住指纹（不重复刷日志）；
  用户改了/换了图（指纹变）才重试。
- 批量治理：一批全部写完后只跑一次治理（重放判断记忆，刷新主档）。
- 命名：YYYY-MM-DD-姓名-部门原文-成功.png；重名加 (2)、(3)，绝不覆盖。
- 两种截图都支持：员工档案（3.png）/ OA离职流程（2.png），自动判断。
"""
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

sys.stdout.reconfigure(encoding="utf-8")

from api.paths_config import MARKET_EXT_CONFIG_PATH
from services import quick_extract, srcpaths

PY = sys.executable
IMG_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
SCAN_SECONDS = 5
# 失败重试退避：识别/写库失败不再同指纹永久跳过；60s → 120s → … 上限 30 分钟。
# （2026-12-28：PixPin_2026-12-28.png 因 xlsx 被锁写库失败后永远不重试，关掉 Excel 也不会恢复）
FAIL_RETRY_BASE_SECONDS = 60
FAIL_RETRY_MAX_SECONDS = 1800

# 后台线程状态（供 status 端点读）
STATE = {
    "running": False, "last_tick": "", "last_result": "",
    "processed": 0, "failed": 0, "last_error": "",
}
_lock = threading.Lock()

# 去重时可更新的字段（不含姓名/手机号本身，避免误覆盖主档身份字段）
# 注：入职/离职时间不在其中——按用户 2026-12-07 定的规则，日期权威来源只有人事表，
#     截图上 OCR 出来的入职/离职日期一律忽略（花名册源文件也没有这两列）。
UPDATE_FIELDS = ["所在部门", "岗位角色", "在职状态", "岗位编码", "门店编码"]
# 识别短名 → 更新字段（短名来自 normalize_record）
# 注意：花名册 xlsx 没有「归属市场」列（只有所在部门，归属市场由治理从所在部门算）。
# 截图上的「市场」由 _fill_dept_from_market() 归一成标准市场名后写入「部门」→「所在部门」。
# 以前这里还映射了 "市场": "归属市场"，commit 时找不到该列静默丢弃，却在变更记录里
# 记成「成功」（2026-12-23 韩红岩：归属市场 ""→"杭州商超部市区" 假变更，2026-12-24 删除）。
_SHORT_TO_HEADER = {
    "部门": "所在部门", "岗位": "岗位角色",
    "在职状态": "在职状态",
    # 编码：一致或主档为空时补录（冲突拦截见 detect_code_conflict）
    "岗位编码": "岗位编码", "门店编码": "门店编码",
    # "入职时间"/"离职时间" 故意不映射：只认人事表，见上方说明
}

# 编码字段（短名 → 花名册表头）：与主档比对时只认这几个，不一致整条暂缓。
_CODE_FIELDS = [("岗位编码", "岗位编码"), ("门店编码", "门店编码")]


def detect_code_conflict(rec, person):
    """检测截图编码与主档编码是否冲突（用户 2026-12-18）。

    规则：主档该编码为空 → 允许补录（不算冲突）；
          主档有值且与截图值不同 → 冲突（整条暂不录入）。
    返回冲突列表 [{字段, 截图值, 主档值}, ...]，无冲突返回 []。
    """
    conflicts = []
    for short, header in _CODE_FIELDS:
        shot = str(rec.get(short, "") or "").strip()
        if not shot:
            continue
        master = str(person.get(header, "") or "").strip()
        if master and master.upper() != shot.upper():
            conflicts.append({"字段": header, "截图值": shot, "主档值": master})
    return conflicts


def detect_name_conflict(rec, person):
    """检测截图姓名与主档姓名是否冲突（用户 2026-12-21）。

    场景：手机号命中已有人员，但截图姓名与主档姓名不同 → 可能是手机号换人
    （号码回收再分配），静默写库会把新人的岗位/部门记到旧人名下、旧姓名还留着。
    故暂缓录入、提示人工核对，主档姓名被人工改对后自动重试。

    规则：截图姓名为空 → 不判断（缺截图姓名无法比对）；
         主档姓名为空 → 不判断（缺主档姓名无法比对）；
         两者都有且不一致 → 冲突。
    返回冲突列表 [{字段, 截图值, 主档值}, ...]，无冲突返回 []。
    """
    shot = str(rec.get("姓名", "") or "").strip()
    if not shot:
        return []
    master = str(person.get("员工姓名", "") or "").strip()
    if not master:
        return []
    if master != shot:
        return [{"字段": "员工姓名", "截图值": shot, "主档值": master}]
    return []


# 市场归一：花名册只有「所在部门」列没有「归属市场」列，治理脚本从「所在部门」算市场。
# OA 入职/离职截图常常只有市场、没有部门 → 需把归一后的标准市场名写进「所在部门」，
# 否则治理 norm_dept() 认不出会误判成「职能部门」。
def _load_market_map():
    try:
        with open(MARKET_EXT_CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        return cfg.get("部门映射", cfg)
    except Exception:
        return {}


_MARKET_MAP = _load_market_map()


def normalize_market(value):
    """截图市场名 → 标准市场名（与治理脚本 norm_dept 口径一致）。认不出则原样返回。"""
    v = str(value or "").strip()
    if not v:
        return ""
    if v in _MARKET_MAP:
        return _MARKET_MAP[v]
    # 裸名try加「部」后缀（杭州郊县商务商超 → 杭州郊县商务商超部）
    if (v + "部") in _MARKET_MAP:
        return _MARKET_MAP[v + "部"]
    # 长路径按 / 切段倒序找
    for seg in reversed([s.strip() for s in v.split("/") if s.strip()]):
        if seg in _MARKET_MAP:
            return _MARKET_MAP[seg]
        if (seg + "部") in _MARKET_MAP:
            return _MARKET_MAP[seg + "部"]
    return v


def _fill_dept_from_market(rec):
    """部门为空但抓到市场时，把归一后的标准市场名填进「部门」→ 落到花名册「所在部门」。"""
    if not str(rec.get("部门") or "").strip() and str(rec.get("市场") or "").strip():
        rec = dict(rec)
        rec["部门"] = normalize_market(rec["市场"])
    return rec


def paths():
    """从统一配置解析 (待录入目录, 已完成目录, 员工花名册.xlsx)。

    路径唯一来源：services/srcpaths（config/paths.json），不再自己读外部 JSON。
    """
    pending, done = srcpaths.entry_dirs()
    return pending, done, srcpaths.roster_source()


def _state_file(pending):
    return os.path.join(pending, ".auto_ingest_state.json")


def _log_file(pending):
    return os.path.join(pending, ".auto_ingest.log")


def _log(pending, msg):
    line = "%s %s" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with open(_log_file(pending), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    print("[auto_ingest]", line, flush=True)


def _fingerprint(path):
    st = os.stat(path)
    return "%d_%d" % (st.st_size, int(st.st_mtime))


def _mapping_sig():
    """市场映射表指纹：mapping_missing 文件只有映射表变了才会自动重试。"""
    try:
        st = os.stat(MARKET_EXT_CONFIG_PATH)
        return "%d_%d" % (st.st_mtime_ns, st.st_size)
    except OSError:
        return ""


def load_ingest_state(pending):
    """读已录入目录的 .auto_ingest_state.json（统一经 services/json_state）。"""
    from services.json_state import load_json
    return load_json(_state_file(pending), {})


def save_ingest_state(pending, state):
    """写已录入目录的 .auto_ingest_state.json（统一经 services/json_state）。"""
    from services.json_state import save_json
    if not save_json(_state_file(pending), state):
        _log(pending, "保存状态失败")


def _mark_failed(state, fn, fp, error):
    """记失败状态并安排下次重试时间（指数退避，手感上等于「过一会儿自动再试」）。"""
    prev = state.get(fn) or {}
    attempts = int(prev.get("attempts") or 0) + 1
    delay = min(FAIL_RETRY_BASE_SECONDS * (2 ** (attempts - 1)), FAIL_RETRY_MAX_SECONDS)
    now = datetime.datetime.now()
    state[fn] = {"status": "failed", "fp": fp, "error": error,
                 "attempts": attempts,
                 "retry_at": now.timestamp() + delay,
                 "time": now.isoformat()}


def _name_index(idx):
    """{姓名: [person_id,...]}；兼容测试/旧索引没带 by_name 的情况。"""
    existing = idx.get("by_name")
    if isinstance(existing, dict):
        return existing
    out = {}
    for pid, person in (idx.get("persons") or {}).items():
        nm = str((person or {}).get("员工姓名") or "").strip()
        if nm:
            out.setdefault(nm, []).append(pid)
    return out


def build_change(rec, idx):
    """按手机号+姓名去重，产出写库变更。返回 (change or None, error)。"""
    rec = _fill_dept_from_market(rec)   # 部门空但有市场 → 归一后填入所在部门
    missing = rec.get("missing", [])
    if "姓名" in missing or "手机号" in missing:
        return None, "必填字段缺失：%s" % "、".join(missing)
    phone = rec.get("手机号", "").strip()
    name = rec.get("姓名", "").strip()
    pid = idx["by_phone"].get(phone)
    if pid is not None:
        # 同人：只更新截图里有、且与主档不一致的字段（不动姓名/手机号）
        person = idx["persons"].get(pid, {})
        # 冲突拦截（用户 2026-12-18 编码 / 2026-12-21 姓名）：
        # 截图与主档的姓名或编码不一致 → 整条暂不录入，交人工改主档后自动重试。
        # 主档编码为空时允许补录，不算冲突；姓名/编码任一方为空也不判姓名冲突。
        conflicts = detect_name_conflict(rec, person) + detect_code_conflict(rec, person)
        if conflicts:
            has_name = any(c["字段"] == "员工姓名" for c in conflicts)
            has_code = any(c["字段"] != "员工姓名" for c in conflicts)
            conflict_kind = ("姓名/编码不一致" if has_name and has_code
                             else "姓名不一致" if has_name else "编码不一致")
            shot_codes = {h: str(rec.get(s, "") or "").strip()
                          for s, h in _CODE_FIELDS if str(rec.get(s, "") or "").strip()}
            snapshot = {c["字段"]: c["主档值"] for c in conflicts}
            return {"action": "CONFLICT", "conflicts": conflicts,
                    "conflict_kind": conflict_kind,
                    "conflict_snapshot": snapshot,
                    "code_snapshot": snapshot,  # 兼容旧 state/调用方
                    "shot_codes": shot_codes, "person_id": pid,
                    "label": name or str(person.get("员工姓名") or "").strip()}, None
        new, old = {}, {}
        for short, header in _SHORT_TO_HEADER.items():
            v = rec.get(short, "").strip()
            ov = str(person.get(header) or "").strip()
            if v and v != ov:
                new[header] = v
                old[header] = ov
        return {"action": "UPDATE", "person_id": pid, "new": new, "old": old,
                "label": name or str(person.get("员工姓名") or "").strip(),
                "identical": not new}, None
    # 手机号没命中，但同名的人已在主档 → 可能是同一人换号/录错号，不能直接新增成重复人员。
    # 暂缓并提示人工核对（主档手机号/姓名变了会自动重试，与编码冲突同一套机制）。
    same_name = _name_index(idx).get(name) or []
    if same_name:
        pid0 = same_name[0]
        person0 = (idx.get("persons") or {}).get(pid0, {})
        existing_phone = str(person0.get("手机号码") or person0.get("手机号") or "").strip()
        conflicts = [{"字段": "手机号码", "截图值": phone, "主档值": existing_phone}]
        return {"action": "CONFLICT", "conflicts": conflicts,
                "conflict_kind": "姓名已存在但手机号不同",
                "conflict_snapshot": {"手机号码": existing_phone},
                "code_snapshot": {"手机号码": existing_phone},
                "shot_codes": {}, "person_id": pid0, "label": name}, None
    # 手机号没命中、姓名也不重名 → 新人
    vals = {header: rec.get(short, "").strip() for short, header in _SHORT_TO_HEADER.items()
            if rec.get(short, "").strip()}
    vals["员工姓名"] = name
    vals["手机号码"] = phone
    return {"action": "NEW", "new": vals, "label": name, "identical": False}, None


def _dept_label(rec):
    """文件名里的部门段：部门原文优先，OA截图取市场，兜底未知部门。"""
    d = (rec.get("部门") or rec.get("市场") or "").strip() or "未知部门"
    # Windows 文件名非法字符
    return re.sub(r'[\\/:*?"<>|]', "", d)


def _unique_dest(done, base):
    """同名加序号 (2)(3)，绝不覆盖。"""
    dest = os.path.join(done, base)
    if not os.path.exists(dest):
        return dest
    stem, ext = os.path.splitext(base)
    n = 2
    while True:
        cand = os.path.join(done, "%s(%d)%s" % (stem, n, ext))
        if not os.path.exists(cand):
            return cand
        n += 1


def _recognize(path):
    """识别一张截图，返回 (rec, error, engine)。

    rapidocr 主方案；缺必填字段时 Qwen3-VL 兜底。engine 供变更记录留痕。
    """
    from services import image_recognizer
    recs, engine = image_recognizer.recognize(path)
    if not recs:
        return None, "未识别到任何记录", engine
    # 一条截图只应有一个人；取第一条（image_recognizer 已做 normalize）
    return recs[0], None, engine


def _audit_quick_records(records, voucher_note=""):
    """把本轮快速录入的结果写进统一变更追踪（批次+明细）。

    records: list of dict(name, phone, action, new, old, result, fail_reason, voucher)
    """
    try:
        from services import roster_audit as ra
        bid = ra.start_batch(ra.SRC_QUICK, voucher=voucher_note)
        ok = fail = 0
        for rec in records:
            result = rec.get("result", ra.R_OK)
            engine = rec.get("engine", "")
            if result == ra.R_OK:
                ok += 1
            else:
                fail += 1
            action = rec.get("action", "")
            if action == "NEW":
                ctype, old, new = ra.CT_ADD, "", "新增人员"
            elif action in ("UPDATE", "NEED_CHECK"):
                # 每个变化字段记一条
                newd = rec.get("new") or {}
                oldd = rec.get("old") or {}
                if not newd:
                    ra.add_change(bid, rec.get("name", ""), rec.get("phone", ""),
                                  "整人", "", "无变化（跳过）", ra.CT_MOD, result,
                                  rec.get("fail_reason", ""),
                                  source=ra.SRC_QUICK, voucher=rec.get("voucher", ""),
                                  engine=engine)
                    continue
                for field, nv in newd.items():
                    ra.add_change(bid, rec.get("name", ""), rec.get("phone", ""),
                                  field, oldd.get(field, ""), nv, ra.CT_MOD, result,
                                  rec.get("fail_reason", ""),
                                  source=ra.SRC_QUICK, voucher=rec.get("voucher", ""),
                                  engine=engine)
                continue
            else:
                ctype, old, new = ra.CT_MOD, rec.get("old", ""), rec.get("new", "")
            ra.add_change(bid, rec.get("name", ""), rec.get("phone", ""),
                          rec.get("field", "整人"), old, new, ctype, result,
                          rec.get("fail_reason", ""),
                          source=ra.SRC_QUICK, voucher=rec.get("voucher", ""),
                          engine=engine)
        status = ra.ST_OK if fail == 0 else (ra.ST_PART if ok else ra.ST_FAIL)
        ra.end_batch(bid, status=status, total=ok + fail, ok=ok, fail=fail)
        return bid
    except Exception:
        return None


def _run_governance():
    """跑一次治理（统一走 services.roster_govern.run_governance）。返回 (ok, msg)。"""
    from services.roster_govern import run_governance
    return run_governance("auto_ingest")


def _finish_written_files(pending, done, written_pending, state, result):
    """已写库未治理的文件：补治理→移动，不重复写库（原 tick 第一段）。"""
    ok, msg = _run_governance()
    _log(pending, "补治理（%d 张已写库）: %s" % (len(written_pending), msg))
    if ok:
        for fn in written_pending:
            rec = state[fn].get("rec", {})
            label = state[fn].get("label") or rec.get("姓名") or "未知"
            base = "%s-%s-%s-成功%s" % (
                datetime.date.today().isoformat(), label, _dept_label(rec),
                os.path.splitext(fn)[1])
            dest = _unique_dest(done, base)
            try:
                shutil.move(os.path.join(pending, fn), dest)
                result["moved"] += 1
                state.pop(fn, None)
            except Exception as e:
                _log(pending, "移动失败 %s: %s" % (fn, e))
    else:
        for fn in written_pending:
            state[fn]["error"] = msg
        result["failed"] += len(written_pending)
    save_ingest_state(pending, state)


def _plan_one_file(fn, state, source, pending, result, audit_records, roster_idx):
    """单文件：识别→去重→冲突判定→产出 plan。返回 (plan, roster_idx) 或 None。"""
    fp = _fingerprint(os.path.join(pending, fn))
    prev = state.get(fn, {})
    if prev.get("status") == "failed" and prev.get("fp") == fp:
        retry_at = float(prev.get("retry_at") or 0)
        if datetime.datetime.now().timestamp() < retry_at:
            result["skipped"] += 1   # 退避期内不重复打日志；到点后自动重试
            return None
    # 冲突暂缓：截图指纹没变时，只有主档被人工改过才重试；否则跳过不刷日志。
    if prev.get("status") == "conflict" and prev.get("fp") == fp:
        if roster_idx is None:
            roster_idx = _build_index(source)
        person = roster_idx["persons"].get(prev.get("person_id"), {})
        snapshot = prev.get("conflict_snapshot", {}) or prev.get("code_snapshot", {}) or {}
        unchanged = all(
            str(person.get(h, "") or "").strip().upper() == str(v or "").strip().upper()
            for h, v in snapshot.items())
        if unchanged:
            result["skipped"] += 1
            return None
        _log(pending, "冲突文件主档已变更，重新处理: %s" % fn)
    # 缺市场映射暂缓：映射表没更新就跳过；用户补完映射后自动重试（无需改图）
    if prev.get("status") == "mapping_missing" and prev.get("fp") == fp:
        if prev.get("mapping_sig") == _mapping_sig():
            result["skipped"] += 1
            return None
        _log(pending, "市场映射表已更新，重新处理: %s" % fn)
    rec, err, engine = _recognize(os.path.join(pending, fn))
    if err:
        _log(pending, "识别失败 %s: %s" % (fn, err))
        _mark_failed(state, fn, fp, err)
        audit_records.append({"name": "", "phone": "", "action": "",
                              "result": "失败", "fail_reason": "识别失败: " + err,
                              "voucher": fn, "engine": engine})
        result["failed"] += 1
        return None
    # 识别出的市场/部门不在映射表：OCR 复核已在 quick_ocr 内做过；仍查不到 → 暂缓并提醒补映射
    misses = rec.get("_mapping_missing") or quick_extract.market_mapping_missing(rec)
    if misses:
        msg = ("市场映射表缺少：%s（已复核 OCR，不是识别错误；请在 configs/市场映射-扩展.json "
               "补充该市场，保存后会自动重试）") % "、".join(misses)
        _log(pending, "缺市场映射 %s: %s" % (fn, msg))
        state[fn] = {"status": "mapping_missing", "fp": fp, "error": msg,
                     "mapping_missing": misses, "mapping_sig": _mapping_sig(),
                     "label": (rec.get("姓名") or "").strip(),
                     "time": datetime.datetime.now().isoformat()}
        audit_records.append({"name": (rec.get("姓名") or "").strip(),
                              "phone": (rec.get("手机号") or "").strip(),
                              "action": "", "result": "失败", "fail_reason": msg,
                              "voucher": fn, "engine": engine})
        result["failed"] += 1
        return None
    if roster_idx is None:
        roster_idx = _build_index(source)
    change, err = build_change(rec, roster_idx)
    if err:
        _log(pending, "去重失败 %s: %s" % (fn, err))
        _mark_failed(state, fn, fp, err)
        audit_records.append({"name": (rec.get("姓名") or "").strip(),
                              "phone": (rec.get("手机号") or "").strip(),
                              "action": "", "result": "失败",
                              "fail_reason": "去重失败: " + err, "voucher": fn,
                              "engine": engine})
        result["failed"] += 1
        return None
    if change.get("action") == "CONFLICT":
        conflict_plan = _record_conflict(fn, fp, rec, change, engine, state, pending,
                                         result, audit_records)
        return None
    rec["_engine"] = engine
    state[fn] = {"status": "planning", "fp": fp, "label": change["label"],
                 "rec": {k: rec.get(k, "") for k in ("姓名", "部门", "市场")},
                 "time": datetime.datetime.now().isoformat()}
    return (fn, fp, rec, change), roster_idx


def _record_conflict(fn, fp, rec, change, engine, state, pending, result, audit_records):
    """姓名/编码冲突：整条暂缓，记 conflict 状态+快照+审计，留原地。"""
    conflicts = change["conflicts"]
    kind = change.get("conflict_kind", "编码不一致")
    reason = kind + "（暂不录入，请人工核对主档后自动重试）：" + "；".join(
        "%s 截图=%s 主档=%s" % (c["字段"], c["截图值"], c["主档值"])
        for c in conflicts)
    _log(pending, "%s，暂缓 %s: %s" % (kind, fn, reason))
    state[fn] = {"status": "conflict", "fp": fp, "error": reason,
                 "person_id": change["person_id"],
                 "conflict_snapshot": change["conflict_snapshot"],
                 "code_snapshot": change["code_snapshot"],
                 "conflict_kind": kind,
                 "shot_codes": change["shot_codes"],
                 "label": change["label"],
                 "time": datetime.datetime.now().isoformat()}
    audit_records.append({"name": change["label"],
                          "phone": (rec.get("手机号") or "").strip(),
                          "action": "CONFLICT", "result": "失败", "field": kind,
                          "fail_reason": reason, "voucher": fn,
                          "engine": engine})
    result["failed"] += 1


def _commit_plans(plans, state, pending, source, result, audit_records):
    """批量写库 + 标记 written 相位。返回 False 表示写库失败（调用方应结束本轮）。"""
    from services import quick_write
    changes = [p[3] for p in plans if not p[3].get("identical")]
    if changes:
        r = quick_write.apply_changes(changes, source)
        if not r["ok"]:
            err = r["error"]
            _log(pending, "写库失败: %s" % err)
            for fn, fp, rec, change in plans:
                _mark_failed(state, fn, fp, err)
                audit_records.append({"name": (rec.get("姓名") or "").strip(),
                                      "phone": (rec.get("手机号") or "").strip(),
                                      "action": change.get("action", ""),
                                      "result": "失败", "fail_reason": "写库失败: " + err,
                                      "voucher": fn, "engine": rec.get("_engine", "")})
                result["failed"] += 1
            _audit_quick_records(audit_records, voucher_note=r["backup_path"])
            save_ingest_state(pending, state)
            return False
        result["written"] = len(changes)
        _log(pending, "写库成功 %d 条（备份 %s）" % (len(changes), r["backup_path"]))
        for fn, fp, rec, change in plans:
            audit_records.append({
                "name": change.get("label") or (rec.get("姓名") or "").strip(),
                "phone": (rec.get("手机号") or "").strip(),
                "action": change.get("action", ""),
                "new": change.get("new", {}), "old": change.get("old", {}),
                "result": "成功",
                "voucher": fn,
                "engine": rec.get("_engine", ""),
            })
    # 标记 written 相位（下次 tick 若治理失败从这里续，不重复写库）
    for fn, fp, rec, change in plans:
        state[fn]["phase"] = "written"
        state[fn]["status"] = "written"
    save_ingest_state(pending, state)
    return True


def _finalize_plans(plans, state, pending, done, result, audit_records):
    """批量治理 + 改名移动 + 审计留痕。"""
    ok, msg = _run_governance()
    _log(pending, "治理: %s" % msg)
    if not ok:
        for fn, fp, rec, change in plans:
            state[fn]["error"] = msg
            audit_records.append({"name": change.get("label") or (rec.get("姓名") or "").strip(),
                                  "phone": (rec.get("手机号") or "").strip(),
                                  "action": change.get("action", ""),
                                  "result": "失败", "fail_reason": "治理失败: " + msg,
                                  "voucher": fn, "engine": rec.get("_engine", "")})
        result["failed"] += len(plans)
        _audit_quick_records(audit_records, voucher_note="治理失败")
        save_ingest_state(pending, state)
        return
    # 全流程成功：一次性写全部明细
    _audit_quick_records(audit_records, voucher_note="自动录入完成")
    for fn, fp, rec, change in plans:
        label = change["label"] or "未知"
        base = "%s-%s-%s-成功%s" % (
            datetime.date.today().isoformat(), label, _dept_label(rec),
            os.path.splitext(fn)[1])
        dest = _unique_dest(done, base)
        try:
            shutil.move(os.path.join(pending, fn), dest)
            result["moved"] += 1
            state.pop(fn, None)
            _log(pending, "完成 %s → %s" % (fn, os.path.basename(dest)))
        except Exception as e:
            _log(pending, "移动失败 %s: %s" % (fn, e))
            state[fn]["error"] = "移动失败: %s" % e
    save_ingest_state(pending, state)


def auto_ingest_tick():
    """单轮扫描处理（编排器）。返回本轮结果 dict。

    认知审计 A1：原为 200 行 God function，现拆为 4 个阶段函数 + 编排。
    各阶段函数只做自己那一段，行为与原实现逐行一致；状态机相位仍由 state 承载。
    """
    pending, done, source = paths()
    result = {"scanned": 0, "written": 0, "moved": 0, "failed": 0, "skipped": 0}
    if not os.path.isdir(pending):
        return result
    os.makedirs(done, exist_ok=True)
    state = load_ingest_state(pending)
    files = [f for f in sorted(os.listdir(pending))
             if os.path.splitext(f)[1].lower() in IMG_EXT and not f.startswith("~$")]
    result["scanned"] = len(files)
    if not files:
        return result

    # 已写库但治理未完成的文件：先只补治理，避免重复写库
    written_pending = [f for f in files if state.get(f, {}).get("phase") == "written"]
    if written_pending:
        _finish_written_files(pending, done, written_pending, state, result)
        return result

    # 新文件：识别 + 去重（每个文件一个 plan 或 None）
    plans, audit_records = [], []
    roster_idx = None  # 批内只构建一次花名册索引
    for fn in files:
        plan = _plan_one_file(fn, state, source, pending, result, audit_records, roster_idx)
        if plan is not None:
            plans.append(plan[0])
            roster_idx = plan[1]  # 索引可能在本文件中首次构建，带回来复用

    if not plans:
        # 有失败（识别/去重）也要留痕
        if audit_records:
            _audit_quick_records(audit_records, voucher_note="识别/去重阶段")
        save_ingest_state(pending, state)
        return result

    # 批量写库 → 治理 → 移动
    if not _commit_plans(plans, state, pending, source, result, audit_records):
        return result
    _finalize_plans(plans, state, pending, done, result, audit_records)
    return result


def _build_index(source):
    from services.source_reader import read_roster_rows
    idx = read_roster_rows(source, with_row_id=True)
    by_phone, persons, by_name = {}, {}, {}
    for r in idx:
        pid = r.get("id")
        persons[pid] = r
        ph = str(r.get("手机号码") or r.get("手机号") or "").strip()
        if ph:
            by_phone[ph] = pid
        nm = str(r.get("员工姓名") or "").strip()
        if nm:
            by_name.setdefault(nm, []).append(pid)
    return {"by_phone": by_phone, "persons": persons, "by_name": by_name}


def _auto_tick_worker():
    """执行一轮自动录入并更新 STATE。放在独立线程：视觉模型兜底可达约 2 分钟，
    不能把待治理/企微自动闭环一起拖住（2026-12-28 阶段2 优化）。"""
    try:
        r = auto_ingest_tick()
        STATE["last_tick"] = datetime.datetime.now().isoformat(timespec="seconds")
        STATE["last_result"] = r
        STATE["processed"] += r.get("moved", 0)
        STATE["failed"] += r.get("failed", 0)
    except Exception as e:
        STATE["last_error"] = str(e)[:300]
        try:
            _log(paths()[0], "tick 异常: %s" % e)
        except Exception:
            pass


def loop(stop_event=None):
    """后台线程主循环。

    待治理 + 企微自闭环留在本线程每 5 秒执行；自动录入 tick 放独立工作线程
    （同一时刻只允许一个在跑，由 _tick_thread.is_alive() 保证），这样单张截图的
    Qwen3-VL 兜底即使跑 2 分钟，也不影响待治理/企微文件及时处理。
    """
    STATE["running"] = True
    _log(paths()[0], "自动录入监测已启动（每 %d 秒）" % SCAN_SECONDS)
    tick_thread = None
    while stop_event is None or not stop_event.is_set():
        # 待治理自动闭环：人工直接改 Excel 花名册后，data-converter 落「待治理」信号，
        # 这里等文件稳定后自动跑治理写库（与自动录入写库共用治理锁，串行不并发）。
        try:
            from services import roster_watch
            wr = roster_watch.roster_watch_tick()
            if wr.get("status") in ("governed", "governed_again", "failed"):
                _log(paths()[0], "待治理自动处理: %s ids=%s %s" % (
                    wr.get("status"), wr.get("ids"), wr.get("error", "")))
        except Exception as we:
            _log(paths()[0], "待治理自动处理异常: %s" % we)

        # 企微客户添加自动闭环：data-converter 发现企业微信源文件变更落「待处理」
        # 日志，这里等文件稳定后自动跑 qwkh.run_batch 入库并翻状态。
        try:
            from services import qwkh
            qr = qwkh.qwkh_tick()
            if qr.get("status") in ("done", "failed", "no_file"):
                _log(paths()[0], "企微客户添加自动处理: %s ids=%s %s" % (
                    qr.get("status"), qr.get("ids"), qr.get("error", "")))
        except Exception as qe:
            _log(paths()[0], "企微客户添加自动处理异常: %s" % qe)

        # 自动录入 tick：独立线程，避免长识别阻塞上面的轻量闭环
        if tick_thread is None or not tick_thread.is_alive():
            tick_thread = threading.Thread(target=_auto_tick_worker, daemon=True,
                                           name="auto-ingest-tick")
            tick_thread.start()
        time.sleep(SCAN_SECONDS)
    STATE["running"] = False


# 跨进程单例锁：防止两个 app.py 进程各起一个 auto_ingest 线程，
# 同时读同一张截图、写同一个花名册/状态文件（曾导致 xlsx 字节交错损坏 BadZipFile）。
_PROCESS_LOCK = None


def _acquire_process_lock():
    """进程级独占锁，持锁到进程退出。拿不到说明已有另一个进程在跑自动录入。"""
    global _PROCESS_LOCK
    if _PROCESS_LOCK is not None:
        return True
    pending, _, _ = paths()
    lock_path = os.path.join(pending, ".auto_ingest.process.lock")
    try:
        os.makedirs(pending, exist_ok=True)
        fh = open(lock_path, "a+b")
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        _PROCESS_LOCK = fh
        return True
    except Exception:
        try:
            fh.close()
        except Exception:
            pass
        return False


def start():
    """启动后台线程（daemon，随服务退出）。跨进程幂等：只允许一个进程运行。"""
    if STATE["running"]:
        return False
    if not _acquire_process_lock():
        _log(paths()[0], "跳过启动：另一个进程已在运行自动录入（跨进程单例锁被占用）")
        return False
    t = threading.Thread(target=loop, daemon=True, name="auto-ingest")
    t.start()
    return True
