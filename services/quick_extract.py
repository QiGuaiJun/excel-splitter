# -*- coding: utf-8 -*-
"""字段提取与规范化：图片走 Ollama，表格直接按列读。
必填=姓名+手机号；手机号必须 11 位且 1 开头，否则标 missing。
"""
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
    # 部门：企业/组织长路径取最后一段（浙江森山生物科技有限公司-事业中心-综合管培生部 → 综合管培生部）
    d = out["部门"]
    for sep in ("-", "－", "—", "/", "\\"):
        if sep in d:
            d = d.split(sep)[-1].strip()
    out["部门"] = d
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
