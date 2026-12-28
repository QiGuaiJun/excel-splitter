# -*- coding: utf-8 -*-
"""字段提取与规范化：图片走 Ollama，表格直接按列读。
必填=姓名+手机号；手机号必须 11 位且 1 开头，否则标 missing。
"""
import json
import os
import re
import pandas as pd

PHONE_RE = re.compile(r"^1\d{10}$")
FIELDS = ["姓名", "手机号", "部门", "市场", "岗位", "在职状态", "入职时间", "离职时间",
          "岗位编码", "门店编码"]
COL_ALIASES = {
    "名字": "姓名", "员工姓名": "姓名", "name": "姓名",
    "电话": "手机号", "联系方式": "手机号", "手机号码": "手机号", "phone": "手机号",
    "所属部门": "部门", "所在部门": "部门", "dept": "部门",
    "归属市场": "市场", "market": "市场",
    "角色": "岗位", "岗位角色": "岗位",
    "状态": "在职状态", "status": "在职状态",
    "入职日期": "入职时间", "离职日期": "离职时间",
    # OA 离职/入职流程截图里的编码（用户 2026-12-18 要求补录）
    "促销员编号": "岗位编码", "岗位编码": "岗位编码",
    "终端编号": "门店编码", "终端编码": "门店编码", "门店编码": "门店编码",
}


# 组织长路径分隔符（钉钉/企微部门路径常见）
_DEPT_SEPS = ("-", "－", "—", "/", "\\")
_MARKET_MAP_CACHE = None


def _market_map():
    """市场映射表（configs/市场映射-扩展.json）；只用于把长部门路径解析成标准市场名。"""
    global _MARKET_MAP_CACHE
    if _MARKET_MAP_CACHE is None:
        try:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            with open(os.path.join(root, "configs", "市场映射-扩展.json"), encoding="utf-8") as f:
                cfg = json.load(f)
            _MARKET_MAP_CACHE = cfg.get("部门映射", cfg)
        except Exception:
            _MARKET_MAP_CACHE = {}
    return _MARKET_MAP_CACHE


def resolve_dept(raw):
    """部门/组织路径 → 花名册里使用的部门名（2026-12-28 童美凤：湖州销售部促销员组 误判）。

    规则：
      1) 先看路径最后一段（真正的叶子部门）：精确命中市场映射，或该段以标准市场别名开头
         （湖州销售部促销员组 → 湖州销售部 → 湖州商务商超）。
      2) 最后一段只是「…组/团队」这类泛称时，再往左找一段市场别名
         （商务商超领航部-湖州销售部-促销员组 → 湖州销售部 → 湖州商务商超）。
      3) 都认不出时保留最后一段（营运中心-健康事业部-浙南森山国草处 → 浙南森山国草处；
         …-事业中心-综合管培生部 → 综合管培生部）。
    「职能部门」不是有效市场，不参与替换（上海KA 这类保留原文）。
    """
    d = str(raw or "").strip()
    if not d:
        return ""
    mm = _market_map()
    concrete_keys = sorted((k for k, v in mm.items()
                            if v and v != "职能部门"), key=len, reverse=True)
    segs = [d]
    for sep in _DEPT_SEPS:
        if sep in d:
            nxt = []
            for seg in segs:
                nxt.extend(seg.split(sep))
            segs = nxt
    segs = [x.strip() for x in segs if x.strip()]
    if not segs:
        return d

    def _match(seg):
        for key in (seg, seg + "部"):
            if key in mm and mm[key] not in ("", "职能部门"):
                return mm[key]
        for k in concrete_keys:
            if len(k) >= 4 and seg.startswith(k):
                return mm[k]
        return ""

    leaf = segs[-1]
    hit = _match(leaf)
    if hit:
        return hit
    # 叶子是泛称小组/团队时，向左找市场段（不能把父级职能部门/中心当叶子，见 杨亚炳 案例）
    if len(segs) > 1 and (leaf.endswith("组") or leaf.endswith("团队") or leaf.endswith("促销员")):
        for seg in reversed(segs[:-1]):
            hit = _match(seg)
            if hit:
                return hit
    return leaf


def _clean(v):
    if v is None:
        return ""
    s = str(v).strip().replace("\t", "").replace("\n", "")
    return "" if s.lower() in ("nan", "none", "nat") else s


def normalize_record(raw):
    out = {k: _clean(raw.get(k, "")) for k in FIELDS}
    # 别名回填：调用方可能直接传「促销员编号」「终端编号」「员工姓名」等别名 key
    # （表格路径在 extract_from_table 已映射，这里兜住 vision/直接构造的场景）。
    for alias, canonical in COL_ALIASES.items():
        if canonical in out and not out[canonical] and alias in raw:
            v = _clean(raw.get(alias))
            if v:
                out[canonical] = v
    out["姓名"] = out["姓名"].replace(" ", "")
    # 手机号：去 +86 国家码与分隔符（+86-17774071577 → 17774071577）
    ph = re.sub(r"^\+?86[\s\-]*", "", out["手机号"])
    out["手机号"] = ph.replace(" ", "").replace("-", "")
    # 部门：组织长路径优先解析出标准市场（商务商超领航部-湖州销售部-湖州销售部促销员组
    # → 湖州商务商超）；认不出市场再取最后一段（…-事业中心-综合管培生部 → 综合管培生部）
    out["部门"] = resolve_dept(out["部门"])
    missing = []
    if not out["姓名"]:
        missing.append("姓名")
    if not PHONE_RE.match(out["手机号"]):
        missing.append("手机号")
    out["missing"] = missing
    return out


def extract_from_table(path):
    if path.lower().endswith(".csv"):
        df = pd.read_csv(path, dtype=str)
    else:
        df = pd.read_excel(path, dtype=str)
    records = []
    for row in df.to_dict("records"):
        mapped = {}
        for k, v in row.items():
            key = COL_ALIASES.get(str(k).strip(), str(k).strip())
            if key in FIELDS:
                mapped[key] = v
        records.append(normalize_record(mapped))
    return records
