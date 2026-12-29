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
# 头像/昵称里的脱敏手机号（185******83）偶尔被 OCR 拼进部门/市场
_MASK_PHONE_RE = re.compile(r"\d{2,4}\*{2,}\d{2,4}")
# 部门名带这些词才被当作「市场/销售部门」：映射表里查不到时需要提醒补映射。
# 综合管培部、营运中心、生产中心等内勤部门不在映射表里是正常的，不提醒。
_MARKET_HINT_RE = re.compile(
    r"销售部|商超|OTC|市场部|营销部|商务部|省区|大区|特渠|KA|营业部|电商|渠道|区域")
_MARKET_MAP_CACHE = (None, None)


def _market_map_path():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, "configs", "市场映射-扩展.json")


def _market_map():
    """市场映射表（configs/市场映射-扩展.json）。

    按 mtime+size 缓存：用户补完映射表无需重启工作台即可生效（2026-12-29 要求），
    同时 missing_mapping 文件在主档重试时也能立即识别新映射。
    """
    global _MARKET_MAP_CACHE
    path = _market_map_path()
    try:
        st = os.stat(path)
        sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _MARKET_MAP_CACHE[0] == sig and _MARKET_MAP_CACHE[1] is not None:
        return _MARKET_MAP_CACHE[1]
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
        data = cfg.get("部门映射", cfg)
    except Exception:
        data = {}
    _MARKET_MAP_CACHE = (sig, data)
    return data


def _strip_mask(text):
    return _MASK_PHONE_RE.sub("", str(text or "")).strip()


def _split_segs(d):
    segs = [d]
    for sep in _DEPT_SEPS:
        if sep in d:
            nxt = []
            for seg in segs:
                nxt.extend(seg.split(sep))
            segs = nxt
    return [x.strip() for x in segs if x.strip()]


def _match_seg(seg, mm, concrete_keys):
    for key in (seg, seg + "部"):
        if key in mm and mm[key] not in ("", "职能部门"):
            return mm[key]
    for k in concrete_keys:
        if len(k) >= 4 and seg.startswith(k):
            return mm[k]
    return ""


def match_market(raw):
    """把市场/部门路径解析成映射表里的具体市场；解析不到返回 ""（不编造）。"""
    d = _strip_mask(raw)
    if not d:
        return ""
    mm = _market_map()
    concrete_keys = sorted((k for k, v in mm.items()
                            if v and v != "职能部门"), key=len, reverse=True)
    segs = _split_segs(d)
    if not segs:
        return ""
    leaf = segs[-1]
    hit = _match_seg(leaf, mm, concrete_keys)
    if hit:
        return hit
    if len(segs) > 1 and (leaf.endswith("组") or leaf.endswith("团队") or leaf.endswith("促销员")):
        for seg in reversed(segs[:-1]):
            hit = _match_seg(seg, mm, concrete_keys)
            if hit:
                return hit
    return ""


def resolve_dept(raw):
    """部门/组织路径 → 花名册里使用的部门名。

      1) 先看最后一段：命中市场映射（精确或市场别名开头，湖州销售部促销员组→湖州商务商超）；
      2) 最后一段是泛称「…组/团队」时向左找市场段；
      3) 都认不出时保留最后一段（营运中心-健康事业部-浙南森山国草处 → 浙南森山国草处）。
    「职能部门」不是有效市场，不参与替换。
    """
    d = _strip_mask(raw)
    if not d:
        return ""
    hit = match_market(d)
    if hit:
        return hit
    segs = _split_segs(d)
    return segs[-1] if segs else d


def market_mapping_missing(rec):
    """识别结果里「看起来是市场、但映射表里查不到」的值列表。

    - 显式「市场」字段非空且解析不到具体市场 → 缺映射；
    - 「部门」叶子名带销售/市场关键词但解析不到 → 缺映射；
    - 综合管培生部、营运中心等内勤部门不提醒（不在市场映射表属正常）。
    """
    out = []
    market = _strip_mask((rec or {}).get("市场"))
    if market and not match_market(market):
        out.append(market)
    dept = _strip_mask((rec or {}).get("部门"))
    if dept and not match_market(dept):
        segs = _split_segs(dept)
        leaf = segs[-1] if segs else dept
        if _MARKET_HINT_RE.search(leaf):
            out.append(leaf)
    dedup = []
    for x in out:
        if x not in dedup:
            dedup.append(x)
    return dedup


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
    # 部门：去掉误拼进来的脱敏手机号，再按市场映射表解析长路径
    out["部门"] = resolve_dept(out["部门"])
    out["市场"] = _strip_mask(out["市场"])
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
