# -*- coding: utf-8 -*-
"""OCR 回退路径：rapidocr 读图 → 文字行 → 正则分组 → 人员记录。

不依赖视觉模型；qwen2.5:7b 整理 JSON 不可靠（实测自作主张改字段），
所以用确定性正则解析。识别不到的字段留空，由界面提示补全（规则4）。
"""
import re

from services.quick_extract import normalize_record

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
    return [parse_group(g) for g in group_ocr_lines(lines)]


def recognize_image(path):
    """完整回退链路：rapidocr 读图 → 文字行 → 记录。
    延迟 import，未安装时给出明确提示（不崩在 import 阶段）。
    """
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as e:
        raise RuntimeError("缺少 rapidocr-onnxruntime，请先 pip install rapidocr-onnxruntime") from e
    engine = RapidOCR()
    out = engine(path)
    rows = out[0] or []
    lines = [item[1] for item in rows if len(item) >= 2]
    return ocr_lines_to_records(lines)
