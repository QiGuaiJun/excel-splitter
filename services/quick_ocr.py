# -*- coding: utf-8 -*-
"""OCR 回退路径：rapidocr 读图 → 文字行 → 正则分组 → 人员记录。

不依赖视觉模型；qwen2.5:7b 整理 JSON 不可靠（实测自作主张改字段），
所以用确定性正则解析。识别不到的字段留空，由界面提示补全（规则4）。
"""
import re

from services.quick_extract import normalize_record

# OA 表单标签 → 字段（标签独立一行、值在下一行）
# 注意：故意不含「发起人」「交接人」——办手续的人不是要录入的本人。
OA_LABELS = {
    "姓名": "姓名", "员工姓名": "姓名", "离职促销名称": "姓名", "促销员名称": "姓名",
    # 健康顾问入职确认流程：标签叫「促销员姓名/促销员手机号」（"申请人"是办手续的人，故意不收）
    "促销员姓名": "姓名",
    "手机号码": "手机号", "手机号": "手机号", "电话": "手机号", "联系方式": "手机号",
    "促销员手机号": "手机号",
    "所在市场": "市场", "归属市场": "市场", "市场": "市场",
    "促销员类型": "岗位", "岗位": "岗位", "岗位角色": "岗位", "职位": "岗位",
    "所在部门": "部门", "部门": "部门",
    "在职状态": "在职状态", "状态": "在职状态",
    "入职时间": "入职时间", "入职日期": "入职时间", "上岗日期": "入职时间",
    "离职时间": "离职时间", "离职日期": "离职时间",
}

# 所有表单标签（不只 OA_LABELS 里映射到字段的那些）。
# 值行若是这些标签之一，说明该字段其实没有值 —— 绝不能把下一个标签当成值。
# 典型故障：截图里「离职促销名称」后紧跟「身份证号」（姓名栏空），
# 旧逻辑因「身份证号」不在 OA_LABELS 而把它当成了姓名。
_FORM_LABELS = {
    "流程编号", "申请人", "发起时间", "申请时间", "所在市场", "门店类型",
    "补岗说明", "离职补岗时间", "促销员编号", "终端编号", "终端编码", "终端名称",
    "身份证号", "身份证住址", "学历", "原工作品牌", "上传附件", "附件",
    "第一天上班确认事项", "是否进行工具指导", "是否进行资料交接",
    "交接人编号", "交接促销名称", "激活Windows",
}

FIELD_PATTERNS = [
    ("姓名", r"姓\s*名[:：]\s*([^\s，,；;]+)"),
    ("手机号", r"(?:手机(?:号|号码)?|电话|联系方式)[:：]\s*([0-9+\-]{7,20})"),
    ("部门", r"(?:所在)?部门[:：]\s*([^\s，,；;]+)"),
    ("市场", r"(?:归属)?市场[:：]\s*([^\s，,；;]+)"),
    ("岗位", r"(?:岗位|岗位角色|角色)[:：]\s*([^\s，,；;]+)"),
    ("在职状态", r"(?:在职状态|状态)[:：]\s*(在职|离职|试用|待定)?"),
    ("入职时间", r"入职(?:时间|日期)?[:：]\s*([\d\-/.年月日]+)"),
    ("离职时间", r"离职(?:时间|日期)?[:：]\s*([\d\-/.年月日]+)"),
]


# 这些字段的值可能跨多行（如长部门路径），需累积到下一个标签为止
MULTILINE_FIELDS = {"部门", "市场", "岗位"}
_PATH_SEPS = "-－—/\\"


def _has_sep(s):
    return any(c in s for c in _PATH_SEPS)


# 入职确认流程截图里，市场值（如「杭州郊县商务商超」）没有独立标签，夹在时间行后面。
# 只在「市场」字段完全没抓到时才用这个 fallback，抓含市场关键词、且明显不是表头/地址的行。
_MARKET_KW = re.compile(r"商超|OTC|销售部|市场|超市|大区|事业部")
_MARKET_EXCLUDE = re.compile(r"名称|编码|类型|编号|地址|总部|类型")


def _market_candidate(lines, known):
    for ln in lines:
        s = (ln or "").strip()
        if not s or s in known or len(s) > 20:
            continue
        if _MARKET_KW.search(s) and not _MARKET_EXCLUDE.search(s):
            return s
    return ""


def lines_to_pairs(lines):
    """OA 表单：标签独立一行、值在下一行 → {字段: 值}。
    只取 OA_LABELS 里的标签；值行需不是另一个已知标签（避免把标签当值）。
    部门/市场/岗位等长路径字段会累积连续多行（到下一个标签为止）。
    """
    pairs = {}
    lines = [(x or "").strip() for x in lines]
    known = set(OA_LABELS.keys())
    for i, line in enumerate(lines[:-1]):
        field = OA_LABELS.get(line)
        if not field:
            continue
        val = lines[i + 1].strip()
        if val in known or val in _FORM_LABELS or not val:  # 下一个是标签或空 → 该字段无值
            continue
        # 值不能是纯数字长串（身份证号等）——尤其姓名字段，避免标签错位时串到身份证号
        if field == "姓名" and re.fullmatch(r"\d{8,}", val):
            continue
        # 一个截图只一个人：姓名字段取第一个有效值（避免"交接促销名称"覆盖）
        if field in ("姓名", "手机号") and field in pairs:
            continue
        if field in MULTILINE_FIELDS:
            # 累积连续行到下一个已知标签/空行为止；只吞「含路径分隔符」的续行，
            # 避免把下面无标签的说明文字误并进岗位（如 OA 截图里的终端名称）。
            parts = [val]
            for nxt in lines[i + 2:]:
                if not nxt or nxt in known:
                    break
                if not (_has_sep(parts[-1]) or _has_sep(nxt)):
                    break
                parts.append(nxt)
            val = "".join(parts)
        pairs[field] = val
    # 市场没抓到时：从无标签行里找市场名（入职流程截图的市场值没有独立标签）
    if not pairs.get("市场"):
        cand = _market_candidate(lines, known)
        if cand:
            pairs["市场"] = cand
    # 有离职时间没有在职状态 → 判离职
    if pairs.get("离职时间") and not pairs.get("在职状态"):
        pairs["在职状态"] = "离职"
    # 入职流程（有上岗日期/入职时间、无离职）→ 视为在职
    if not pairs.get("在职状态") and (pairs.get("入职时间") or pairs.get("上岗日期")):
        pairs["在职状态"] = "在职"
    return pairs


def group_ocr_lines(lines):
    """按「姓名：」行分组。非姓名行（标题等）归到当前组；组外内容丢弃。"""
    groups, cur = [], None
    for line in lines:
        line = (line or "").strip()
        if not line:
            continue
        if re.match(r"姓\s*名[:：]", line):
            if cur:
                groups.append(cur)
            cur = [line]
        elif cur is not None:
            cur.append(line)
    if cur:
        groups.append(cur)
    return groups


def parse_group(group):
    raw = {}
    for field, pat in FIELD_PATTERNS:
        for line in group:
            m = re.search(pat, line)
            if m:
                raw[field] = (m.group(1) or "").strip()
                break
    return normalize_record(raw)


def ocr_lines_to_records(lines):
    # ① 同行格式（姓名：张三 / 手机号：...）
    groups = group_ocr_lines(lines)
    if groups:
        return [parse_group(g) for g in groups]
    # ② OA 表单格式（标签一行、值一行）
    pairs = lines_to_pairs(lines)
    if pairs.get("姓名") or pairs.get("手机号"):
        return [normalize_record(pairs)]
    return []


def recognize_image(path):
    """完整回退链路：rapidocr 读图 → 文字行 → 记录。
    延迟 import，未安装时给出明确提示（不崩在 import 阶段）。
    每条记录附带 _ocr_lines（OCR 读到的全部原始文字行），供界面展示「识别到的所有信息」。
    """
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as e:
        raise RuntimeError("缺少 rapidocr-onnxruntime，请先 pip install rapidocr-onnxruntime") from e
    engine = RapidOCR()
    out = engine(path)
    rows = out[0] or []
    lines = [item[1] for item in rows if len(item) >= 2]
    recs = ocr_lines_to_records(lines)
    for r in recs:
        r["_ocr_lines"] = lines       # 原样带上，界面「全部原始信息」展示
    return recs
