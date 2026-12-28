# -*- coding: utf-8 -*-
"""
花名册治理 —— 合并 11 份源表 → dim_person / dim_person_phone / dim_person_conflict
用法：
    python _govern_person.py --dry    只读，不写库
    python _govern_person.py --write  写库（先备份旧表改名 _bak_YYYYMMDD）

【项目规则】详见 docs/项目规则-花名册治理.md。--write 前必过三关口：
  ① --dry 看人数/字段差异 ② 与历史产出对账 ③ 备份表已建。
  宁可留空不可猜补：源表无直接证据的字段（编码/状态等）不自动填。
  写库末尾会调用 person_decision.apply_decisions 重放判断记忆，勿绕过。
"""
import sys
import os
import re
import json
import glob
import argparse
import datetime
import hashlib
from collections import defaultdict
from collections import Counter
import openpyxl
import pandas as pd
import pymysql

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = r"D:\工作\森宇\资源文件\人员花名册"
# 统一源目录配置：子目录优先、根目录兜底（用户 2026-12-07 重新分类了文件夹）。
# 配置在 D:\ProjectDevelopment\源目录配置.json，与 data-converter 共用。
_SRC_CFG_PATH = r"D:\ProjectDevelopment\源目录配置.json"
try:
    _SRC_CFG = json.load(open(_SRC_CFG_PATH, encoding="utf-8"))
    BASE_DIR = _SRC_CFG.get("根目录", BASE_DIR)
    _SUB_MAIN = _SRC_CFG.get("主表目录", "")
    _SUB_AUX = _SRC_CFG.get("辅助表目录", "")
    _SUB_HR = _SRC_CFG.get("人事表目录", "")
except Exception:
    _SUB_MAIN = _SUB_AUX = _SUB_HR = ""

# --source 指定的显式花名册路径（调用方如 services/roster_govern.trigger_governance
# 会把「源文件路径」传进来）。为空时按配置解析，行为与历史一致。
_SOURCE_OVERRIDE = ""


def _find_src(filename):
    """按配置找源文件：主表/辅助表/人事表子目录优先，找不到回根目录。

    filename 为员工花名册.xlsx 且调用方显式指定了 --source 时，优先用指定路径。
    """
    if _SOURCE_OVERRIDE and filename == "员工花名册.xlsx":
        return _SOURCE_OVERRIDE
    dirs = [d for d in (_SUB_MAIN, _SUB_AUX, _SUB_HR) if d]
    for d in dirs:
        p = os.path.join(BASE_DIR, d, filename)
        if os.path.exists(p):
            return p
    return os.path.join(BASE_DIR, filename)


def _hr_date_key(path):
    """人事表文件名日期排序键：健康顾问人事26.12.18.xlsx → (2026, 12, 18)。

    不能按路径字符串排序：字符串里 "26.12.7" > "26.12.18"（'7' > '1'），
    会把 12 月 7 日的旧表当成最新（2026-12-24 发现：最新 26.12.18 存在却一直在读 26.12.7）。
    """
    name = os.path.basename(path)
    m = re.search(r"健康顾问人事(\d{2,4})\.(\d{1,2})\.(\d{1,2})", name)
    if not m:
        return (0, 0, 0, name)
    y = int(m.group(1))
    y = y + 2000 if y < 100 else y
    return (y, int(m.group(2)), int(m.group(3)), name)


def _glob_hr():
    """glob 人事表：人事表子目录优先，其次根目录；按文件名里的日期升序返回。"""
    out = []
    for d in (_SUB_HR, ""):
        out.extend(glob.glob(os.path.join(BASE_DIR, d, "健康顾问人事*.xlsx")))
    return sorted(set(out), key=_hr_date_key)


MW = dict(host="127.0.0.1", port=3306, user="root", password="123456",
          database="memberworkbench", charset="utf8mb4")
MKT = json.load(open(r"D:\ProjectDevelopment\excel-splitter\configs\市场映射-扩展.json", encoding="utf-8"))["部门映射"]

ROLE_CONSULTANT = {"兼职", "专职", "半专", "明兼"}


# ---------------------------------------------------------------- 工具
# 手机号明确录入错误（用户 m08218 拍板）：顾胜利 1315759726o → 13157597260（字母 o 是 0 的误录，
# 正确号未被占用）。只在源表该人该号上做这一处更正，不推广到其他号码。
PHONE_FIXES = {"1315759726o": "13157597260"}

# 姓名后缀影子人（检查报告 + 用户 m08218 拍板）：源表用数字/括号区分同一人，
# 治理时不能当新人建独立档。影子名映射到权威主名，辅助表遇到影子名时按主名处理（只补号不新建）。
SHADOW_ALIAS = {"何素琴1": "何素琴", "季卫东1": "季卫东", "徐斌1": "徐斌",
                "谢红英(绍兴)": "谢红英", "陈勇(宁波)": "陈勇",
                # 用户 m10039：能归为别名的怪名（老版本花名册同手机号13587352808）
                "卜依玲（个人）": "卜依玲"}

# 三空记录剔除（用户 m08218 拍板「一起剔除」，含宋永琴/成陈骏）：
# 无手机号 + 无在职状态 + 无岗位角色 = 脏记录/测试/非人名，不进主档。
SKIP_TRIPLE_EMPTY = True


def norm_phone(v):
    if v is None:
        return ""
    if isinstance(v, float):
        if v != v:
            return ""
        if v == int(v):
            v = int(v)
    s = str(v).strip().replace("\t", "").replace("\n", "").replace("\r", "").replace(" ", "")
    if s.endswith(".0"):
        s = s[:-2]
    if s.lower() in ("nan", "none", "nat"):
        return ""
    return PHONE_FIXES.get(s, s)


def is_triple_empty(phone, status, role):
    """三空=无手机号+无在职状态+无岗位角色（用户 m08218 拍板剔除：脏/测试/非人名）。"""
    return SKIP_TRIPLE_EMPTY and not phone and not (status or "").strip() and not (role or "").strip()


def clean_date(v):
    if v is None:
        return ""
    if isinstance(v, (datetime.datetime, datetime.date)):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    if not s or s.lower() in ("nan", "none", "nat"):
        return ""
    m = re.match(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", s)
    if m:
        return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"^(\d{4})(\d{2})(\d{2})$", s)
    if m:
        return "%s-%s-%s" % (m.group(1), m.group(2), m.group(3))
    return ""


def norm_name(v):
    s = str(v or "").strip().replace(" ", "")
    return SHADOW_ALIAS.get(s, s)   # 后缀影子名归一到主名（用户 m08218 拍板）


def norm_dept(raw):
    """部门名 → 标准市场名。支持长路径按 / 切段倒序找第一个能命中的段。"""
    d = str(raw or "").strip()
    if not d:
        return "", False
    if d in MKT:
        return MKT[d], True
    if "/" in d:
        for seg in reversed([s.strip() for s in d.split("/") if s.strip()]):
            if seg in MKT:
                return MKT[seg], True
    # 去「部」再试
    core = d[:-1] if d.endswith("部") else d
    if core in MKT:
        return MKT[core], True
    return "职能部门", False


def load_xlsx(path, sheet, header_row=0):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    if sheet not in wb.sheetnames:
        wb.close()
        return []
    ws = wb[sheet]
    rows, hdr = [], None
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if i < header_row:
            continue
        if hdr is None:
            hdr = [str(c).strip() if c is not None else "" for c in row]
            continue
        d = {k: v for k, v in zip(hdr, row)}
        if any(v not in (None, "") for v in d.values()):
            rows.append(d)
    wb.close()
    return rows


# ---------------------------------------------------------------- 1. 底表
def read_base():
    """员工花名册[新版本] → 人员基本盘"""
    rows = load_xlsx(_find_src("员工花名册.xlsx"), "新版本")
    people = {}
    for r in rows:
        nm = norm_name(r.get("员工姓名"))
        ph = norm_phone(r.get("手机号码"))
        if not nm and not ph:
            continue
        role = str(r.get("岗位角色") or "").strip()
        status = str(r.get("在职状态") or "").strip()
        if is_triple_empty(ph, status, role):
            continue
        key = (nm, ph)
        if key in people:
            continue
        dept_raw = str(r.get("所在部门") or "").strip()
        people[key] = {
            "name": nm, "phone": ph, "dept_raw": dept_raw,
            "门店编码": str(r.get("门店编码") or "").strip(),
            "岗位编码": str(r.get("岗位编码") or "").strip(),
            "岗位角色": role,
            "在职状态": status,
            "是否多部门": str(r.get("是否多部门") or "").strip(),
            "是否信息完整": str(r.get("是否信息完整") or "").strip(),
            "source": "员工花名册.xlsx[新版本]",
        }
    return people


# ---------------------------------------------------------------- 2. 人事表
def read_hr():
    files = _glob_hr()
    files = [f for f in files if not os.path.basename(f).startswith("~$")]
    if not files:
        return {}, ""
    path = files[-1]
    on, off = {}, {}
    for r in load_xlsx(path, "在职"):
        ph = norm_phone(r.get("手机号码"))
        if not ph:
            continue
        on.setdefault(ph, []).append({
            "name": norm_name(r.get("促销员名称")),
            "dept": str(r.get("市场1") or "").strip(),
            "岗位": str(r.get("岗位") or "").strip(),
            "状态": str(r.get("状态") or "").strip(),
            "入职": clean_date(r.get("入职时间")),
        })
    for r in load_xlsx(path, "离职"):
        ph = norm_phone(r.get("手机号码"))
        if not ph:
            continue
        # 注意：离职 sheet 的「促销员名称」存编码、「促销员编码」存姓名，两列反
        off.setdefault(ph, []).append({
            "name": norm_name(r.get("促销员编码")),
            "dept": str(r.get("市场1") or "").strip(),
            "岗位": str(r.get("岗位") or "").strip(),
            "状态": str(r.get("状态") or "").strip(),
            "入职": clean_date(r.get("入职时间")),
            "离职": clean_date(r.get("离职时间")),
        })
    return {"on": on, "off": off}, os.path.basename(path)


# ---------------------------------------------------------------- 3. 辅助表
def read_aux():
    out = []
    specs = [
        ("总部职工花名册.xlsx", "Sheet1", 0, "姓名", "一级部门", "联系方式"),
        ("有限体系花名册0727.xlsx", "Sheet1", 1, "姓名", "四级部门", "联系方式"),
        ("销售中心人员名单(0901).xlsx", "Sheet1", 0, "姓名", "部门", "联系方式"),
        ("销售中心业代主管汇总表0113.xlsx", "Sheet1", 1, "姓名", "四级部门", "联系方式"),
    ]
    for fn, sh, hr, nc, dc, pc in specs:
        p = _find_src(fn)
        if not os.path.exists(p):
            continue
        for r in load_xlsx(p, sh, hr):
            ph = norm_phone(r.get(pc))
            nm = norm_name(r.get(nc))
            if not nm or is_triple_empty(ph, "", ""):   # 辅助表无状态/岗位：无号即三空，剔除
                continue
            out.append({"name": nm, "dept": str(r.get(dc) or "").strip(),
                        "phone": ph, "src": fn})
    # 信息匹配表 .xls
    p = _find_src("信息匹配表.xls")
    if os.path.exists(p):
        df = pd.read_excel(p, sheet_name="花名册", dtype=str)
        for r in df.to_dict("records"):
            ph = norm_phone(r.get("手机号") or r.get("手机号码"))
            nm = norm_name(r.get("姓名"))
            if not nm or is_triple_empty(ph, "", ""):
                continue
            out.append({"name": nm,
                        "dept": str(r.get("市场") or "").strip(),
                        "phone": ph,
                        "src": "信息匹配表.xls[花名册]"})
    return out


# ---------------------------------------------------------------- 4. P 码
def read_codes():
    """健康顾问编码.xlsx[人员编码]：无表头，列0=姓名 列1=P码"""
    p = _find_src("健康顾问编码.xlsx")
    m = {}
    if not os.path.exists(p):
        return m
    wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
    ws = wb["人员编码"] if "人员编码" in wb.sheetnames else wb[wb.sheetnames[0]]
    for row in ws.iter_rows(values_only=True):
        if not row or len(row) < 2:
            continue
        nm = norm_name(row[0])
        code = str(row[1] or "").strip()
        if nm and code and re.match(r"^P\d+$", code):
            m.setdefault(nm, set()).add(code)
    wb.close()
    return m


# ---------------------------------------------------------------- 补充岗位角色来源
def read_extra_roles():
    """读三份此前未接入的源表，取「岗位/新岗位」字段，按姓名归集。
    返回 {姓名: set(岗位)}。只做记录，不判断——判断在 build() 里按规则4严格筛。
    - 销售中心花名册.xlsx[Sheet1]：姓名 + 岗位
    - 健康顾问人事*.xlsx[岗位调整]：促销员编码=姓名(两列反) + 调换岗位(新岗位)
    - 健康顾问人事*.xlsx[终端调整]：姓名 + (无岗位列，仅作人名锚点，不提供岗位)
    """
    roles = defaultdict(set)
    # 销售中心花名册
    p = _find_src("销售中心花名册.xlsx")
    if os.path.exists(p):
        for r in load_xlsx(p, "Sheet1", 0):
            nm = norm_name(r.get("姓名"))
            role = str(r.get("岗位") or "").strip()
            if nm and role:
                roles[nm].add(role)
    # 人事表 岗位调整（促销员编码列其实是姓名；调换岗位是新岗位）
    for f in reversed(_glob_hr()):
        try:
            wb = openpyxl.load_workbook(f, read_only=True, data_only=True)
        except Exception:
            continue
        if "岗位调整" in wb.sheetnames:
            for r in load_xlsx(f, "岗位调整", 0):
                nm = norm_name(r.get("促销员编码")) or norm_name(r.get("促销员名称"))
                role = str(r.get("调换岗位") or "").strip()
                if nm and role:
                    roles[nm].add(role)
        wb.close()
        break   # 只用最新一份人事表
    return roles


# ---------------------------------------------------------------- 主流程
def _build_stat(persons, conflicts, base_cnt, aux_new, aux_second, aux_status_fixed,
                role_filled, aux_skip, hr_hit, hr_name):
    """汇总 build() 的统计 dict（纯计算，认知审计阶段2从 build 抽出，便于单测）。"""
    phmap = {}
    for p in persons:
        for ph in p["phones"]:
            phmap.setdefault(ph, []).append(p["pid"])
    stat = {
        "底表入库": base_cnt,
        "辅助表补录新人": aux_new,
        "辅助表补第二号": aux_second,
        "辅助表补录后补定状态": aux_status_fixed,
        "补空岗位角色": role_filled,
        "辅助表跳过": aux_skip,
        "人员总数": len(persons),
        "手机号总数": sum(len(p["phones"]) for p in persons),
        "唯一手机号": len(phmap),
        "人事表匹配": hr_hit,
    }
    from collections import Counter
    stat["在职状态"] = dict(Counter(p["status"] or "(空)" for p in persons))
    stat["职能部门"] = sum(1 for p in persons if p["market"] == "职能部门")
    stat["部门归一失败"] = sum(1 for p in persons if not p["dept_ok"])
    stat["健康顾问(岗位角色)"] = sum(1 for p in persons if p["岗位角色"] in ROLE_CONSULTANT)
    stat["冲突"] = dict(Counter(c["type"] for c in conflicts))
    return stat


def build():
    base = read_base()
    hr, hr_name = read_hr()
    aux = read_aux()
    codes = read_codes()

    # --- 按手机号建索引
    by_phone = {}          # phone -> person_id
    by_name = {}           # name -> [pid]
    persons = []           # [{pid, ...}]
    conflicts = []

    def new_person(name, phone, dept_raw, source, status="", hire="", leave="", **kw):
        pid = len(persons) + 1
        market, ok = norm_dept(dept_raw)
        own_phone = phone
        if phone and phone in by_phone:
            # 手机号已被别人占用 → 这个人不重复持有该号，记冲突
            other = persons[by_phone[phone] - 1]
            conflicts.append({
                "type": "同号不同名", "pid": by_phone[phone], "phone": phone,
                "detail": "手机号 %s 出现两次且姓名不同：先入库的是「%s」（部门 %s、来源 %s），"
                          "后出现的是「%s」（部门 %s、来源 %s）。已保留前者持有该号，"
                          "后者不重复占用。请确认是同名录入差异（如错别字/加后缀），"
                          "还是离职后号码被新人复用。"
                          % (phone, other["name"], other["dept_raw"] or "空", other["source"],
                             name, dept_raw or "空", source),
            })
            own_phone = ""
        persons.append({
            "pid": pid, "name": name, "dept_raw": dept_raw, "market": market,
            "dept_ok": ok, "status": status, "hire": hire, "leave": leave,
            "门店编码": kw.get("门店编码", ""), "岗位编码": kw.get("岗位编码", ""),
            "岗位角色": kw.get("岗位角色", ""), "是否多部门": kw.get("是否多部门", ""),
            "是否信息完整": kw.get("是否信息完整", ""), "source": source,
            "phones": [own_phone] if own_phone else [],
        })
        if own_phone:
            by_phone[own_phone] = pid
        if name:
            by_name.setdefault(name, []).append(pid)
        return pid

    # 1) 底表优先入库
    # 规则：姓名在主表唯一 → 该姓名所有手机号合成一个人；
    #       姓名在主表重名   → 每条(姓名,手机)各自成一个人，并标「同名多人待裁决」。
    from collections import Counter as _C
    name_rows = {}   # name -> [(name, phone), ...]
    for (nm, ph) in base:
        name_rows.setdefault(nm, []).append((nm, ph))

    dup_names = {nm for nm, rs in name_rows.items() if nm and len(rs) > 1}
    for nm, rs in name_rows.items():
        if nm in dup_names:
            for (_, ph) in rs:
                r = base[(nm, ph)]
                pid = new_person(nm, ph, r["dept_raw"], r["source"],
                                 status=r["在职状态"],
                                 门店编码=r["门店编码"], 岗位编码=r["岗位编码"],
                                 岗位角色=r["岗位角色"],
                                 是否多部门=r["是否多部门"],
                                 是否信息完整=r["是否信息完整"])
                persons[pid - 1]["base_rows"] = [r]
            continue
        # 姓名唯一，把该姓名的所有手机号合成一个人
        first = rs[0][1]
        r0 = base[(nm, first)]
        pid = new_person(nm, first, r0["dept_raw"], r0["source"], status=r0["在职状态"],
                         门店编码=r0["门店编码"], 岗位编码=r0["岗位编码"],
                         岗位角色=r0["岗位角色"], 是否多部门=r0["是否多部门"],
                         是否信息完整=r0["是否信息完整"])
        persons[pid - 1]["base_rows"] = [r0]
        for (_, ph) in rs[1:]:
            if ph and ph not in persons[pid - 1]["phones"] and ph not in by_phone:
                persons[pid - 1]["phones"].append(ph)
                by_phone[ph] = pid
            rr = base[(nm, ph)]
            persons[pid - 1]["base_rows"].append(rr)
            if rr["dept_raw"] and r0["dept_raw"] and rr["dept_raw"] != r0["dept_raw"]:
                conflicts.append({
                    "type": "同一人不同部门", "pid": pid, "phone": ph,
                    "detail": "员工花名册里同一人（%s）登记了两个部门：手机 %s→「%s」，手机 %s→「%s」；"
                              "已以第一条「%s」为准，未自动覆盖。请确认他到底属于哪个部门。"
                              % (nm, first, r0["dept_raw"], ph, rr["dept_raw"], r0["dept_raw"]),
                })

    base_cnt = len(persons)

    # 2) 人事表定在职状态 + 入职/离职时间
    hr_hit = {"在职": 0, "离职": 0, "并存": 0, "查无": 0}
    for p in persons:
        ps = p["phones"]
        base_status = (p["status"] or "").strip()   # 员工花名册里写的在职状态
        on = [x for ph in ps for x in hr["on"].get(ph, [])]
        off = [x for ph in ps for x in hr["off"].get(ph, [])]
        who = "%s（手机 %s）" % (p["name"], "、".join(ps) if ps else "空")

        if on and off:
            p["status"] = ""            # 用户拍板：并存留空
            hr_hit["并存"] += 1
            on_txt = "；".join("在职记录：入职 %s、岗位 %s、市场 %s" % (
                x["入职"] or "空", x["岗位"] or "空", x["dept"] or "空") for x in on[:3])
            off_txt = "；".join("离职记录：入职 %s、离职 %s、岗位 %s、市场 %s" % (
                x["入职"] or "空", x["离职"] or "空", x["岗位"] or "空", x["dept"] or "空") for x in off[:3])
            conflicts.append({
                "type": "人事表在职离职并存", "pid": p["pid"], "phone": ps[0] if ps else "",
                "detail": "人事表里 %s 同时挂着在职与离职两条记录（在职 %d 条、离职 %d 条），"
                          "无法判断现职状态，已留空。%s。%s。"
                          % (who, len(on), len(off), on_txt, off_txt),
            })
        elif on:
            p["status"] = "在职"
            hr_hit["在职"] += 1
        elif off:
            p["status"] = "离职"
            hr_hit["离职"] += 1
        else:
            hr_hit["查无"] += 1

        p["hire"] = (on or off)[0]["入职"] if (on or off) else ""
        p["leave"] = off[-1]["离职"] if off else ""
        if p["status"] == "在职":
            p["leave"] = ""

        # 第 4 类冲突：员工花名册与人事表的状态不一致
        if base_status and p["status"] and base_status != p["status"]:
            ev = []
            if on:
                ev.append("人事表在职记录：入职 %s、岗位 %s、市场 %s" % (
                    on[0]["入职"] or "空", on[0]["岗位"] or "空", on[0]["dept"] or "空"))
            if off:
                ev.append("人事表离职记录：入职 %s、离职 %s、岗位 %s、市场 %s" % (
                    off[0]["入职"] or "空", off[0]["离职"] or "空",
                    off[0]["岗位"] or "空", off[0]["dept"] or "空"))
            conflicts.append({
                "type": "花名册与人事表状态不一致", "pid": p["pid"], "phone": ps[0] if ps else "",
                "detail": "员工花名册写「%s」，人事表写「%s」；%s。已按人事表为准。"
                          % (base_status, p["status"], "；".join(ev) or "人事表无细节字段"),
            })

    # 3) 辅助表补录纯新人（只补手机号+纯新人，部门只做参考）
    aux_new = 0
    aux_second = 0
    aux_skip = 0
    base_names = {p["name"] for p in persons if p["name"]}
    for a in aux:
        nm, ph = a["name"], a["phone"]
        if not nm:
            aux_skip += 1
            continue
        if nm in base_names:
            # 已有此人 → 只补第二手机号
            pids = [p["pid"] for p in persons if p["name"] == nm]
            if len(pids) == 1 and ph and ph not in persons[pids[0] - 1]["phones"]:
                if ph not in by_phone:
                    persons[pids[0] - 1]["phones"].append(ph)
                    by_phone[ph] = pids[0]
                    aux_second += 1
                else:
                    owner = persons[by_phone[ph] - 1]
                    conflicts.append({
                        "type": "同号不同名", "pid": pids[0], "pid2": by_phone[ph], "phone": ph,
                        "detail": "辅助表「%s」里 %s 登记的手机号 %s，与主档里 %s 已是同一个号；"
                                  "两边姓名不一致，未合并，请确认是否为同一人。"
                                  % (a["src"], nm, ph, owner["name"]),
                    })
                    aux_skip += 1
            else:
                aux_skip += 1
            continue
        if ph and ph in by_phone:
            owner = persons[by_phone[ph] - 1]
            conflicts.append({
                "type": "同号不同名", "pid": by_phone[ph], "phone": ph,
                "detail": "辅助表「%s」里有个新人 %s，手机号 %s 与主档里 %s 重复；"
                          "因姓名不同未合并，请确认是否为同一人（或号码填错）。"
                          % (a["src"], nm, ph, owner["name"]),
            })
            aux_skip += 1
            continue
        new_person(nm, ph, a["dept"], "辅助表补录:" + a["src"], status="")
        base_names.add(nm)
        aux_new += 1

    # 3.5) 辅助表补录者补定状态（修顺序 bug）：
    # 补录在人事表定状态之后执行，导致 843 人状态全空，其中 7 人号码本可在人事表命中。
    # 这里对「状态仍空」的补录人员，按号码再查一次人事表定状态。
    aux_status_fixed = 0
    for p in persons:
        if p["status"] or not p["source"].startswith("辅助表补录"):
            continue
        on = [x for ph in p["phones"] for x in hr["on"].get(ph, [])]
        off = [x for ph in p["phones"] for x in hr["off"].get(ph, [])]
        if on and not off:
            p["status"] = "在职"; aux_status_fixed += 1
        elif off and not on:
            p["status"] = "离职"; aux_status_fixed += 1
        # on and off（并存）保持空，符合用户拍板
        if on or off:
            p["hire"] = (on or off)[0]["入职"]
            p["leave"] = off[-1]["离职"] if off else ""
            if p["status"] == "在职":
                p["leave"] = ""

    # 3.6) 补空岗位角色（用户 m08599「需要改动」；规则4：姓名唯一 + 源表恰好1个岗位）
    # 来源：销售中心花名册 / 人事表岗位调整。重名或源多岗位一律不猜。
    extra_roles = read_extra_roles()
    role_filled = 0
    name_count = defaultdict(int)
    for p in persons:
        name_count[p["name"]] += 1
    for p in persons:
        if p["岗位角色"] or not p["name"]:
            continue
        if name_count[p["name"]] != 1:      # 主档重名，不猜
            continue
        roles = extra_roles.get(p["name"], set())
        if len(roles) == 1:                 # 源表恰好一个岗位，直接采信（有明确记录）
            p["岗位角色"] = next(iter(roles))  # 是否健康顾问在写库时由岗位角色重算
            role_filled += 1

    # 4) 同名多人待裁决
    for nm, pids in by_name.items():
        if not nm or len(pids) <= 1:
            continue
        detail_parts = []
        for i in pids:
            pp = persons[i - 1]
            detail_parts.append("%s（部门 %s、手机 %s、状态 %s、来源 %s）" % (
                pp["name"], pp["dept_raw"] or "空",
                "、".join(pp["phones"]) if pp["phones"] else "无手机号",
                pp["status"] or "空", pp["source"]))
        conflicts.append({
            "type": "同名多人待裁决", "pid": pids[0], "phone": "",
            "detail": "「%s」这个名字下有 %d 条记录，手机号不同（或部分无手机号），"
                      "无法自动判定是同一个人换了号、还是两个同名不同人，故拆成多条未合并：%s。"
                      "请指出哪几条应合并为同一人。" % (nm, len(pids), "；".join(detail_parts)[:400]),
        })

    # 5) 同号多人
    phmap = {}
    for p in persons:
        for ph in p["phones"]:
            phmap.setdefault(ph, []).append(p["pid"])
    for ph, pids in phmap.items():
        if len(pids) > 1:
            detail_parts = ["%s（部门 %s、状态 %s、来源 %s）" % (
                persons[i - 1]["name"], persons[i - 1]["dept_raw"] or "空",
                persons[i - 1]["status"] or "空", persons[i - 1]["source"]) for i in pids]
            conflicts.append({
                "type": "同号多人", "pid": pids[0], "phone": ph,
                "detail": "手机号 %s 被 %d 个人共同登记：%s。手机号应是唯一的，"
                          "可能是离职后号码被新人复用，或其中一人号码填错。"
                          % (ph, len(pids), "；".join(detail_parts)),
            })

    # 6) 人员编号 —— 用户 2026-12-03 决定不再使用此字段：源表按姓名配 P 码，
    # 重名的人会共用同一个 P 码（64 组 147 人），具有误导性，一律留空。
    # 注意：岗位编码也不是唯一键（7 组 14 人重复：6 组重名共用 + P0011810 周菊英/杨慧华两个不同人），
    # 因此「编号统一以岗位编码为准」不成立。唯一可对外引用的稳定锚点是 dim_person.业务键。
    for p in persons:
        p["人员编号"] = ""

    # 7) 统计（纯计算逻辑抽到 _build_stat，便于单测）
    stat = _build_stat(persons, conflicts, base_cnt, aux_new, aux_second,
                       aux_status_fixed, role_filled, aux_skip, hr_hit, hr_name)

    fail_dept = Counter(p["dept_raw"] for p in persons if not p["dept_ok"])
    return persons, conflicts, stat, fail_dept, hr_name


BAK_KEEP_RECENT = 2  # *_bak_ 备份表保留最近 N 次；更早的在治理成功后清理


def prune_old_bak_tables(cur, database, keep=BAK_KEEP_RECENT):
    """清理历史治理备份表：只保留最近 keep 个时间戳的 *_bak_，其余 DROP。

    回滚只用得到本次 stamp（见 main() 异常恢复段），更早的备份永远不会被代码读取；
    不清理会每次治理新增 3 张表、无限堆积（2026-12-28 审计：129 张备份占了 207MB）。
    返回被 DROP 的表名列表（按字母序）。
    """
    cur.execute(
        "SELECT TABLE_NAME FROM information_schema.tables "
        "WHERE table_schema=%s AND ("
        "TABLE_NAME REGEXP '^dim_person_bak_[0-9_]+$' OR "
        "TABLE_NAME REGEXP '^dim_person_phone_bak_[0-9_]+$' OR "
        "TABLE_NAME REGEXP '^dim_person_conflict_bak_[0-9_]+$')",
        (database,))
    rows = cur.fetchall() or []
    tables = []
    for row in rows:
        name = row["TABLE_NAME"] if isinstance(row, dict) else row[0]
        tables.append(name)
    stamps = {t.split("_bak_", 1)[1] for t in tables}
    keep_set = set(sorted(stamps, reverse=True)[:max(int(keep), 1)])
    dropped = []
    for name in sorted(tables):
        if name.split("_bak_", 1)[1] in keep_set:
            continue
        cur.execute("DROP TABLE IF EXISTS `%s`" % name)
        dropped.append(name)
    return dropped


def main():
    global _SOURCE_OVERRIDE
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--source", default="", help="可选：显式指定员工花名册.xlsx 路径")
    args = ap.parse_args()
    if args.source:
        _SOURCE_OVERRIDE = args.source

    persons, conflicts, stat, fail_dept, hr_name = build()

    print("=" * 90)
    print("花名册治理结果" + ("（写库）" if args.write else "（只读 dry-run，不写库）"))
    print("=" * 90)
    for k, v in stat.items():
        print("  %-22s %s" % (k, v))
    print()
    print("部门归一失败 Top15:")
    for d, c in fail_dept.most_common(15):
        print("    %-26s %d" % (d, c))

    if not args.write:
        print()
        print("冲突明细前 20 条:")
        for c in conflicts[:20]:
            print("  [%s] pid=%s %s  %s" % (c["type"], c["pid"], c["phone"], c["detail"][:70]))
        print()
        print("（加 --write 才会写库）")
        return

    # ---------------- 变更追踪：治理前快照 + 开批次（用户 2026-12-07 要求）
    # 快照反映"改造前"（含上一轮判断重放后的状态），改造后用 diff_and_log 算出净变化，
    # 把合并/状态/市场校正等所有字段级改动写进统一变更明细。日志写失败不影响治理本身。
    try:
        sys.path.insert(0, r"D:\ProjectDevelopment\excel-splitter")
        from services import roster_audit as ra
        sid = ra.take_snapshot(source="治理前")
        bid = ra.start_batch(ra.SRC_GOVERN,
                             summary="花名册治理（重建+判断重放）",
                             voucher="人事表:%s" % hr_name)
    except Exception:
        sid, bid, ra = None, None, None

    # ---------------- 写库
    conn = pymysql.connect(**MW, autocommit=False, cursorclass=pymysql.cursors.DictCursor)
    cur = conn.cursor()
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    # 可重复执行：先把上次残留的 _bak 删掉，再给现有正式表改名
    for t in ("dim_person", "dim_person_phone", "dim_person_conflict"):
        cur.execute("DROP TABLE IF EXISTS `%s_bak_%s`" % (t, stamp))
        cur.execute("SELECT COUNT(*) AS c FROM information_schema.tables WHERE table_schema=%s AND table_name=%s",
                    (MW["database"], t))
        if cur.fetchone()["c"]:
            cur.execute("RENAME TABLE `%s` TO `%s_bak_%s`" % (t, t, stamp))

    cur.execute("""
    CREATE TABLE dim_person (
      id BIGINT AUTO_INCREMENT PRIMARY KEY,
      业务键 VARCHAR(32) NOT NULL DEFAULT '' COMMENT '稳定锚点：姓名+号码+入职+来源哈希，重建不随id平移',
      员工姓名 VARCHAR(64) NOT NULL DEFAULT '',
      人员编号 VARCHAR(32) NOT NULL DEFAULT '',
      所在部门 VARCHAR(128) NOT NULL DEFAULT '',
      归属市场 VARCHAR(64) NOT NULL DEFAULT '',
      岗位角色 VARCHAR(128) NOT NULL DEFAULT '',
      在职状态 VARCHAR(16) NOT NULL DEFAULT '',
      入职时间 DATE NULL,
      离职时间 DATE NULL,
      门店编码 VARCHAR(32) NOT NULL DEFAULT '',
      岗位编码 VARCHAR(32) NOT NULL DEFAULT '',
      是否多部门 VARCHAR(16) NOT NULL DEFAULT '',
      是否信息完整 VARCHAR(16) NOT NULL DEFAULT '',
      是否健康顾问 TINYINT NOT NULL DEFAULT 0,
      来源表 VARCHAR(128) NOT NULL DEFAULT '',
      首次入库 TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      最后更新 TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
      UNIQUE KEY uk_bizkey (业务键),
      KEY idx_name (员工姓名), KEY idx_market (归属市场), KEY idx_status (在职状态)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='人员主档（花名册治理后）'
    """)
    cur.execute("""
    CREATE TABLE dim_person_phone (
      id BIGINT AUTO_INCREMENT PRIMARY KEY,
      人员ID BIGINT NOT NULL,
      手机号 VARCHAR(32) NOT NULL,
      生效起 DATE NULL,
      生效止 DATE NULL,
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      UNIQUE KEY uk_phone (手机号),
      KEY idx_pid (人员ID)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='人员手机号（一人多号）'
    """)
    cur.execute("""
    CREATE TABLE dim_person_conflict (
      id BIGINT AUTO_INCREMENT PRIMARY KEY,
      涉及人员ID BIGINT NOT NULL DEFAULT 0,
      涉及手机号 VARCHAR(32) NOT NULL DEFAULT '',
      冲突类型 VARCHAR(32) NOT NULL DEFAULT '',
      冲突详情 VARCHAR(1024) NOT NULL DEFAULT '',
      待裁决 TINYINT NOT NULL DEFAULT 1,
      裁决结果 VARCHAR(128) NOT NULL DEFAULT '',
      裁决人 VARCHAR(64) NOT NULL DEFAULT '',
      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
      KEY idx_type (冲突类型), KEY idx_pid (涉及人员ID)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='人员冲突待裁决'
    """)

    def biz_key(p):
        """稳定业务键：取内在属性（姓名+号码集合+入职+来源）哈希，不与自增id挂钩。
        别处源表增删导致 id 平移时，此键不变；只有本人属性真变了才变。"""
        raw = "|".join([p["name"], ",".join(sorted(p["phones"])), p["hire"] or "", p["source"]])
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]

    rows_p, rows_ph, rows_cf = [], [], []
    for p in persons:
        # 用户 2026-12-03 口径：市场岗「所在部门」统一成标准市场名（两列一致）；
        # 职能岗（归属市场=职能部门）保留真实部门名。
        dept_out = p["market"] if p["market"] and p["market"] != "职能部门" else p["dept_raw"]
        rows_p.append((
            biz_key(p), p["name"], p["人员编号"], dept_out, p["market"], p["岗位角色"],
            p["status"], p["hire"] or None, p["leave"] or None,
            p["门店编码"], p["岗位编码"], p["是否多部门"], p["是否信息完整"],
            1 if p["岗位角色"] in ROLE_CONSULTANT else 0, p["source"],
        ))
    for p in persons:
        for ph in p["phones"]:
            rows_ph.append((p["pid"], ph, p["hire"] or None,
                            p["leave"] or None))
    for c in conflicts:
        rows_cf.append((c["pid"], c["phone"], c["type"], (c["detail"] or "")[:1000]))

    cur.executemany("""INSERT INTO dim_person
      (业务键,员工姓名,人员编号,所在部门,归属市场,岗位角色,在职状态,入职时间,离职时间,
       门店编码,岗位编码,是否多部门,是否信息完整,是否健康顾问,来源表)
      VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", rows_p)
    cur.executemany("INSERT INTO dim_person_phone (人员ID,手机号,生效起,生效止) VALUES (%s,%s,%s,%s)", rows_ph)
    cur.executemany("""INSERT INTO dim_person_conflict
      (涉及人员ID,涉及手机号,冲突类型,冲突详情) VALUES (%s,%s,%s,%s)""", rows_cf)
    # 说明：上面的 RENAME TABLE 会隐式提交，无法靠 rollback 撤销。
    # 所以下面重建+重放失败时，不能只 rollback，必须显式从 *_bak 恢复。
    conn.commit()

    for t in ("dim_person", "dim_person_phone", "dim_person_conflict"):
        cur.execute("SELECT COUNT(*) AS c FROM `%s`" % t)
        print("  %-22s %d 行" % (t, cur.fetchone()["c"]))

    # ---------------- 重放用户判断（cfg_person_decision）
    # 重建会清空所有人工判断，这里把记忆表里的规则重新执行一遍（用户 m04034 要求）。
    # 与重建同事务：任何一步失败 → 整体 rollback → 旧主档仍在、新主档被撤销，不留半成品。
    try:
        sys.path.insert(0, r"D:\ProjectDevelopment\excel-splitter")
        from services.person_decision import apply_decisions
        print()
        print("重放判断记忆...")
        stat2 = apply_decisions(cur)
        for k, v in stat2.items():
            print("  %-12s %s" % (k, v))
        conn.commit()
    except Exception as exc:
        conn.rollback()
        print("  [错误] 重放判断记忆失败：%s" % exc)
        # RENAME 已隐式提交，rollback 撤销不了重建；显式从备份恢复（回滚点用秒级 stamp，
        # 不会被同日重跑 DROP 掉）。
        print("  正在从 *_bak_%s 恢复旧主档..." % stamp)
        try:
            for t in ("dim_person", "dim_person_phone", "dim_person_conflict"):
                bak = "%s_bak_%s" % (t, stamp)
                cur.execute("SELECT COUNT(*) AS c FROM information_schema.tables "
                            "WHERE table_schema=%s AND table_name=%s", (MW["database"], bak))
                if cur.fetchone()["c"]:
                    cur.execute("DROP TABLE IF EXISTS `%s`" % t)
                    cur.execute("RENAME TABLE `%s` TO `%s`" % (bak, t))
            conn.commit()
            print("  旧主档已恢复。")
        except Exception as exc2:
            conn.rollback()
            print("  [严重] 恢复失败：%s；备份 *_bak_%s 仍在，请手工恢复。" % (exc2, stamp))
        cur.close(); conn.close()
        raise   # 非零退出，不允许"半成品 + 退出0"

    cur.close(); conn.close()
    print("写库完成。旧表已改名为 *_bak_%s" % stamp)

    # ---------------- 变更追踪：治理后对比快照，写明细 + 结案
    if ra is not None and sid is not None:
        try:
            n = ra.diff_and_log(sid, bid, source=ra.SRC_GOVERN, operator="治理脚本")
            ra.end_batch(bid, status=ra.ST_OK, total=n, ok=n, fail=0,
                         summary="花名册治理：净变化 %d 个字段" % n)
            print("  变更追踪：记录 %d 处字段变化（批次 %s）" % (n, bid))
        except Exception as exc:
            print("  [警告] 变更追踪写入失败（不影响治理结果）：%s" % exc)
            if bid:
                ra.end_batch(bid, status=ra.ST_PART, summary="变更追踪写入失败")

    # ---------------- 清理历史备份表：只保留最近 BAK_KEEP_RECENT 次（2026-12-28）
    # 放在最后且独立连接/异常吞掉：清理失败不能影响已经成功的治理结果。
    try:
        conn2 = pymysql.connect(**MW, autocommit=True, cursorclass=pymysql.cursors.DictCursor)
        try:
            with conn2.cursor() as pcur:
                dropped = prune_old_bak_tables(pcur, MW["database"])
            if dropped:
                print("  清理历史备份表 %d 张（保留最近 %d 次 *_bak_）" % (len(dropped), BAK_KEEP_RECENT))
        finally:
            conn2.close()
    except Exception as exc:
        print("  [警告] 清理历史备份表失败（不影响治理结果）：%s" % exc)


if __name__ == "__main__":
    main()
