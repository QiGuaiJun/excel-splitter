# -*- coding: utf-8 -*-
"""OCR 回退路径：rapidocr 读图 → 文字行 → 正则分组 → 人员记录。

不依赖视觉模型；qwen2.5:7b 整理 JSON 不可靠（实测自作主张改字段），
所以用确定性正则解析。识别不到的字段留空，由界面提示补全（规则4）。
"""
import re
import json

from services.quick_extract import (FIELDS, PHONE_RE, normalize_record,
                                    market_mapping_missing, match_market)
from api.paths_config import MARKET_EXT_CONFIG_PATH

# OA 表单标签 → 字段（标签独立一行、值在下一行）
# 注意：故意不含「发起人」「交接人」——办手续的人不是要录入的本人。
OA_LABELS = {
    "姓名": "姓名", "员工姓名": "姓名", "离职促销名称": "姓名", "促销员名称": "姓名",
    # 健康顾问入职确认流程：标签叫「促销员姓名/促销员手机号」（"申请人"是办手续的人，故意不收）
    "促销员姓名": "姓名",
    "手机号码": "手机号", "手机号": "手机号", "电话": "手机号", "联系方式": "手机号",
    "促销员手机号": "手机号",
    "所在市场": "市场", "归属市场": "市场", "市场": "市场", "市场部": "市场",
    "促销员类型": "岗位", "岗位": "岗位", "岗位角色": "岗位", "职位": "岗位",
    "所在部门": "部门", "部门": "部门",
    "在职状态": "在职状态", "状态": "在职状态",
    "入职时间": "入职时间", "入职日期": "入职时间", "上岗日期": "入职时间",
    "离职时间": "离职时间", "离职日期": "离职时间",
    # 编码：OA 表单「促销员编号/终端编号」→ 花名册「岗位编码/门店编码」
    "促销员编号": "岗位编码", "岗位编码": "岗位编码",
    "终端编号": "门店编码", "终端编码": "门店编码", "门店编码": "门店编码",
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
    ("岗位编码", r"(?:岗位编码|促销员编号)[:：]\s*([A-Za-z0-9]+)"),
    ("门店编码", r"(?:门店编码|终端编号|终端编码)[:：]\s*([A-Za-z0-9]+)"),
]


# 这些字段的值可能跨多行（如长部门路径），需累积到下一个标签为止
MULTILINE_FIELDS = {"部门", "市场", "岗位"}
_PATH_SEPS = "-－—/\\"


def _has_sep(s):
    return any(c in s for c in _PATH_SEPS)


# 入职确认流程截图里，市场值（如「杭州郊县商务商超」）没有独立标签，夹在时间行后面。
# 只在「市场」字段完全没抓到时才用这个 fallback，抓含市场关键词、且明显不是表头/地址的行。
_MARKET_KW = re.compile(r"商超|OTC|销售部|市场|超市|大区|事业部")
# 终端名称/门店名（如「浙江家家福超市有限公司余姚富巷店」）含「超市」「店」，
# 不能当成市场。先排除公司/门店类词，再用映射表兜底确认市场名。
_MARKET_EXCLUDE = re.compile(r"名称|编码|类型|编号|地址|总部|有限|公司|商行|商贸|贸易|分店|门市|经营部")


def _known_market_names():
    """从市场映射配置读可识别的市场别名（键是部门/市场别名，值是标准市场）。"""
    try:
        with open(MARKET_EXT_CONFIG_PATH, encoding="utf-8") as f:
            cfg = json.load(f)
        mapping = cfg.get("部门映射", cfg)
        return {k for k, v in mapping.items() if str(v or "").strip() not in ("", "职能部门")}
    except Exception:
        return set()


def _market_candidate(lines, known, skip=()):
    # ① 先查市场映射表：页面里出现的标准市场/别名（如「宁波商务部」）直接认
    names = _known_market_names()
    if names:
        for ln in lines:
            s = (ln or "").strip()
            if not s or s in known or s in skip or len(s) > 20:
                continue
            if s in names:
                return s
    # ② 关键词兜底：只在映射表认不出时才用，且排除门店/公司名
    for ln in lines:
        s = (ln or "").strip()
        if not s or s in known or s in skip or len(s) > 20:
            continue
        if _MARKET_KW.search(s) and not _MARKET_EXCLUDE.search(s):
            return s
    return ""


def _normalize_phone(s):
    """把候选文本整理成标准 11 位手机号；不是手机号返回空字符串。

    兼容 +86/86 前缀、空格、连字符，以及文本里夹着号码的情况。
    """
    s = (s or "").strip()
    if not s:
        return ""
    cleaned = re.sub(r"^\+?86[\s\-]*", "", s).replace(" ", "").replace("-", "")
    if PHONE_RE.match(cleaned):
        return cleaned
    m = re.search(r"\+?86(1\d{10})", cleaned)
    if m and PHONE_RE.match(m.group(1)):
        return m.group(1)
    m = re.search(r"(?<!\d)1\d{10}(?!\d)", cleaned)
    return m.group(0) if m else ""


_NICK_LABELS = ("昵称", "微信昵称", "钉钉昵称")
_CN_NAME_RE = re.compile(r"^[\u4e00-\u9fa5·]{2,4}$")


def _nickname_hint(lines):
    """钉钉/企微档案页有「昵称」行；它是同一个人姓名的第二次 OCR，可用于纠正姓名错字。"""
    for i, line in enumerate(lines[:-1]):
        if (line or "").strip() in _NICK_LABELS:
            v = (lines[i + 1] or "").strip()
            if _CN_NAME_RE.match(v):
                return v
    return ""


def _near_same_name(a, b):
    """两个 2~4 位中文名只差一个字（OCR 错字）→ 视为同一人。"""
    if not a or not b or len(a) != len(b):
        return False
    if not (_CN_NAME_RE.match(a) and _CN_NAME_RE.match(b)):
        return False
    return sum(1 for x, y in zip(a, b) if x != y) <= 1


def _repeated_name_hint(lines, base):
    """钉钉档案页：左侧头像写名字后两字（如「增鑫」）、页面里还出现全名「段增鑫」，
    而「姓名」标签的 OCR 把生僻字读错（段增盘）时，用重复出现且头像能佐证的全名纠偏。
    全截图只有唯一候选才纠偏（2026-12-28 段增鑫 案例）。"""
    if not base:
        return ""
    stripped = [(x or "").strip() for x in lines]
    shorts = {x for x in stripped if x}
    cands = set()
    for x in stripped:
        if x and x != base and len(x) == len(base) and _near_same_name(x, base):
            if len(x) >= 3 and x[-2:] in shorts:
                cands.add(x)
    return next(iter(cands)) if len(cands) == 1 else ""


def lines_to_pairs(lines):
    """OA 表单：标签独立一行、值在下一行 → {字段: 值}。
    只取 OA_LABELS 里的标签；值行需不是另一个已知标签（避免把标签当值）。
    部门/市场/岗位等长路径字段会累积连续多行（到下一个标签为止）。
    """
    pairs = {}
    lines = [(x or "").strip() for x in lines]
    nick_hint = _nickname_hint(lines)
    raw_name_hint = ""
    for _i, _line in enumerate(lines[:-1]):
        if OA_LABELS.get(_line) == "姓名":
            raw_name_hint = lines[_i + 1].strip()
            break
    repeat_hint = _repeated_name_hint(lines, raw_name_hint)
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
        if field == "姓名":
            # 重复全名+头像佐证 > 昵称 > 原识别（都是同一人姓名的二次 OCR 证据）
            if repeat_hint:
                val = repeat_hint
            elif nick_hint and _near_same_name(val, nick_hint):
                val = nick_hint
        # 手机号栏的值常被 OCR 拆成多行误读（实测「自」「4」夹在真号码前），
        # 先在紧邻值行取标准 11 位号；取不到就在到下一个标签为止的窗口里找。
        if field == "手机号":
            phone = _normalize_phone(val)
            if not phone:
                for nxt in lines[i + 2:]:
                    if not nxt or nxt in known or nxt in _FORM_LABELS:
                        break
                    phone = _normalize_phone(nxt)
                    if phone:
                        break
            if not phone:
                continue  # 找不到合法号码就留空，交补读/人工，绝不写垃圾值
            val = phone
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
                # 钉钉员工档案页会在部门下方重复一行姓名（如「综合管培生部 / 嵇彦」），
                # 它不是部门路径的一部分，吞进去会把部门写成「综合管培生部嵇彦」。
                if nxt == pairs.get("姓名"):
                    break
                # 头像/昵称的脱敏手机号 185******83 不是部门路径的一部分（2026-12-29 韩慧仁）
                if "*" in nxt or re.fullmatch(r"[\d*]{5,}", nxt):
                    break
                if not (_has_sep(parts[-1]) or _has_sep(nxt)):
                    break
                parts.append(nxt)
            val = "".join(parts)
        pairs[field] = val
    # 市场没抓到时：从无标签行里找市场名（入职流程截图的市场值没有独立标签）
    # 标签的下一行是标签值（如终端名称→门店名），不能当成市场候选
    value_lines = set()
    for i, line in enumerate(lines[:-1]):
        if line in known or line in _FORM_LABELS:
            nxt = (lines[i + 1] or "").strip()
            if nxt:
                value_lines.add(nxt)
    if not pairs.get("市场"):
        cand = _market_candidate(lines, known, value_lines)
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


# 兜底要用的字段：只补「有标签、但值整行没读到」的，绝不凭空造值。
_RECOVER_FIELDS = {"姓名", "手机号", "部门", "市场", "岗位", "在职状态"}
# 右侧值单元格的裁剪留白（像素）。gap 是标签框右边到值框左边的空隙，
# 留太小会把标签本身或表格竖线带进去，导致裁出的长条被判定成「不是文字」。
_VALUE_GAP = 16
_VALUE_PAD_Y = 4
_VALUE_UPSCALE = 4


def _value_ok(field, text):
    """补读到的值是否可信。宁可留空交人工，也不要把表格线/标签当值写进主档。"""
    s = (text or "").strip()
    if not s or len(s) > 40:
        return False
    if s in OA_LABELS or s in _FORM_LABELS:
        return False
    if "：" in s or ":" in s:          # 明显是另一行「标签：值」
        return False
    if field == "姓名":
        if re.fullmatch(r"[\d\s\-./]+", s):   # 身份证号/编号
            return False
        if len(s) > 10:
            return False
    if field == "手机号":
        if not re.fullmatch(r"1\d{10}", re.sub(r"[\s\-+]|^86", "", s)):
            return False
    return True


def _read_right_value(img, engine, box):
    """把标签右侧的表格单元格裁出来单独识别。

    为什么需要：rapidocr 的检测头在整图上会把「单独一个短名字」的文本框漏掉
    （实测「促销员姓名 / 刘伟」这一整行值，全图 44 行文字里没有它），
    但把该单元格裁出来放大 4 倍单独识别就正确（刘伟）。
    所以这里只对「标签读到了、值没读到」的字段做定点补读。
    """
    try:
        from PIL import Image
    except ImportError:
        return ""
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    if not xs or not ys:
        return ""
    x0 = int(max(xs)) + _VALUE_GAP
    y0 = max(0, int(min(ys)) - _VALUE_PAD_Y)
    y1 = int(max(ys)) + _VALUE_PAD_Y
    if x0 >= img.width or y1 <= y0:
        return ""
    crop = img.crop((x0, y0, img.width, y1))
    crop = crop.resize((crop.width * _VALUE_UPSCALE, crop.height * _VALUE_UPSCALE),
                       Image.LANCZOS)
    try:
        out = engine(crop)
    except Exception:
        return ""
    texts = [it[1] for it in (out[0] or []) if len(it) >= 2 and (it[1] or "").strip()]
    return texts[0].strip() if texts else ""


def _recover_missing_values(path, engine, lines, boxes, recs):
    """标签行读到了、值行整行漏检 → 定点补读右侧单元格。

    只补 _RECOVER_FIELDS 里为空且能在图里定位到标签的字段。
    任何异常都不许冒泡：补读是加分项，失败了退回「人工补全」的既有行为。
    """
    if not recs or not lines or not boxes or len(lines) != len(boxes):
        return
    try:
        from PIL import Image
        img = Image.open(path)
        img.load()
    except Exception:
        return
    label_idx = {}
    for i, ln in enumerate(lines):
        f = OA_LABELS.get((ln or "").strip())
        if f in _RECOVER_FIELDS and f not in label_idx:
            label_idx[f] = i
    if not label_idx:
        return
    for r in recs:
        raw = {k: r.get(k, "") for k in FIELDS}
        changed = False
        for field, i in label_idx.items():
            if str(raw.get(field) or "").strip():
                continue
            val = _read_right_value(img, engine, boxes[i])
            if not _value_ok(field, val):
                continue
            raw[field] = val
            changed = True
        if changed:
            fixed = normalize_record(raw)
            r.update(fixed)



# ---------------------------------------------------------------------------
# 市场缺失：先定点复读 OCR 复核，再决定是否提醒补映射（2026-12-29 用户要求）
# ---------------------------------------------------------------------------
_RECHECK_LABELS = {
    "市场": ("所在市场", "归属市场", "市场", "市场部"),
    "部门": ("部门", "所在部门"),
}


def _recheck_crop_text(img, engine, box, multiline=False):
    """对识别出但映射表查不到的字段，裁出标签右侧区域放大复读一次。"""
    from PIL import Image
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    if not xs or not ys:
        return ""
    x0 = int(max(xs)) + _VALUE_GAP
    h = max(ys) - min(ys)
    pad = int(h * (1.6 if multiline else 0.6)) + _VALUE_PAD_Y
    y0 = max(0, int(min(ys)) - pad)
    y1 = min(img.height, int(max(ys)) + pad)
    if x0 >= img.width or y1 <= y0:
        return ""
    crop = img.crop((x0, y0, img.width, y1))
    crop = crop.resize((crop.width * 3, crop.height * 3), Image.LANCZOS)
    try:
        out = engine(crop)
    except Exception:
        return ""
    texts = [it[1].strip() for it in (out[0] or []) if len(it) >= 2 and (it[1] or "").strip()]
    if not texts:
        return ""
    return "".join(texts) if multiline else " ".join(texts)


def _recheck_unmapped_markets(path, engine, lines, boxes, recs):
    """识别到的市场/部门不在映射表时：复读该区域；仍查不到则挂 _mapping_missing 提醒。"""
    if not recs:
        return
    label_idx = {}
    for i, ln in enumerate(lines or []):
        key = (ln or "").strip()
        for field, labels in _RECHECK_LABELS.items():
            if key in labels and field not in label_idx:
                label_idx[field] = i
    img = None
    try:
        from PIL import Image
        if lines and boxes and len(lines) == len(boxes) and label_idx:
            img = Image.open(path)
            img.load()
    except Exception:
        img = None
    for r in recs:
        if not market_mapping_missing(r):
            r["_mapping_missing"] = []
            continue
        if img is not None:
            for field in ("市场", "部门"):
                val = str(r.get(field) or "").strip()
                if not val or val not in market_mapping_missing(r):
                    continue
                i = label_idx.get(field)
                if i is None:
                    continue
                cand = _recheck_crop_text(img, engine, boxes[i], multiline=(field == "部门"))
                if not cand:
                    continue
                trial = dict(r)
                trial[field] = cand
                fixed = normalize_record(trial)
                if not market_mapping_missing(fixed):
                    for k in FIELDS:
                        r[k] = fixed.get(k, "")
                    r["missing"] = fixed.get("missing", [])
        r["_mapping_missing"] = market_mapping_missing(r)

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
    boxes = [item[0] for item in rows if len(item) >= 2]
    recs = ocr_lines_to_records(lines)
    _recover_missing_values(path, engine, lines, boxes, recs)
    _recheck_unmapped_markets(path, engine, lines, boxes, recs)
    for r in recs:
        r["_ocr_lines"] = lines       # 原样带上，界面「全部原始信息」展示
    return recs
