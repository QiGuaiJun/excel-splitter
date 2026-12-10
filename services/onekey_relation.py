# -*- coding: utf-8 -*-
"""一键关系：上传任意 Excel/CSV → 识别手机号 → 匹配数据库 → 最左补 3 列。

规则（用户 2026-12-10 定稿）：
- 不清洗、不过滤、不去重：原文件每行 = 输出一行，所有列原样保留。
- 手机号识别：全列扫描 11 位手机号（1[3-9]xxxxxxxxx）；列名或内容都算，
  「买家姓名」等列里混着的手机号也一起纳入。
- 匹配：ads_analysis_result.买家手机号，一个手机号多笔取订单创建时间最近一笔的
  健康顾问/归属市场/健康值；匹配不到三列留空。
- 一行多个手机号：取从左到右第一个能匹配到库的，不展开多行。
- 输出：三列放在最左边；**始终输出 xlsx**（避免 CSV 在 Excel 里列错位/挤成一格），
  文件名以原始数据源命名（去原扩展名 + .xlsx）。
"""
import csv
import io
import os
import re

from db.memberworkbench import get_mw_connection
from services import fast_excel

NEW_COLS = ["健康顾问", "归属市场", "健康值"]
PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")


# ---------------------------------------------------------------------------
# 纯函数：手机号识别 / 匹配（可单测）
# ---------------------------------------------------------------------------
def find_phones_in_row(row):
    """从左到右扫描一行的所有单元格，返回去重后的手机号列表（保持出现顺序）。

    单元格里若含多个手机号（如 '张三 13800138000 / 13900139000'）也全部抓出。
    """
    found = []
    seen = set()
    for cell in row:
        if cell is None:
            continue
        for m in PHONE_RE.findall(str(cell)):
            if m not in seen:
                seen.add(m)
                found.append(m)
    return found


def match_phones(phones):
    """批量匹配：{手机号: {健康顾问,归属市场,健康值}}。

    一个手机号多笔订单取订单创建时间最近一笔；批量 IN 查询避免逐行查库。
    """
    uniq = list(dict.fromkeys(p for p in phones if p))
    if not uniq:
        return {}
    result = {}
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            for i in range(0, len(uniq), 500):
                chunk = uniq[i:i + 500]
                ph = ",".join(["%s"] * len(chunk))
                cur.execute(
                    "SELECT 买家手机号,健康顾问,归属市场,健康值,订单创建时间 "
                    "FROM ads_analysis_result WHERE 买家手机号 IN (%s) "
                    "ORDER BY 订单创建时间 DESC" % ph, chunk)
                for r in cur.fetchall():
                    phone = str(r["买家手机号"] or "").strip()
                    if phone and phone not in result:  # 已按时间倒序，第一条即最近
                        result[phone] = {
                            "健康顾问": r["健康顾问"] or "",
                            "归属市场": r["归属市场"] or "",
                            "健康值": r["健康值"],
                        }
    finally:
        conn.close()
    return result


def augment_rows(rows, matched):
    """给原始行（含表头）补 3 列到最左边。

    rows[0] 视为表头，插入新列名；数据行从左到右取第一个能匹配到的手机号。
    返回 (new_header, new_rows, stats)。
    """
    if not rows:
        return NEW_COLS[:], [], {"rows": 0, "matched": 0, "not_found": 0}
    header = [("" if c is None else str(c)) for c in rows[0]]
    # 若原表头已含这些列名，不重复添加（幂等）
    add = [c for c in NEW_COLS if c not in header]
    new_header = add + header
    new_rows = []
    matched_cnt = 0
    for row in rows[1:]:
        cells = [("" if c is None else c) for c in row]
        phones = find_phones_in_row(cells)
        hit = None
        for p in phones:
            if p in matched:
                hit = matched[p]
                break
        if hit:
            matched_cnt += 1
            prefix = [hit["健康顾问"], hit["归属市场"], hit["健康值"]]
        else:
            prefix = ["", "", ""]
        new_rows.append(prefix + cells)
    stats = {
        "rows": len(new_rows),
        "matched": matched_cnt,
        "not_found": len(new_rows) - matched_cnt,
    }
    return new_header, new_rows, stats


# ---------------------------------------------------------------------------
# 文件读写
# ---------------------------------------------------------------------------
def detect_delimiter(sample):
    """判断 CSV 分隔符（逗号 / 分号 / 制表符）。

    csv.Sniffer 对「中文 + 少量列」容易误判（尤其分号、制表符），这里按
    「首行各候选分隔符出现次数最多且每行数量一致」优先，Sniffer 兜底。
    """
    candidates = [",", ";", "\t"]
    lines = [ln for ln in sample.splitlines()[:20] if ln.strip()]
    if lines:
        first = lines[0]
        # 用 csv.reader 探测每种分隔符在第一行的字段数；要求 >1 且后续行一致
        best = None
        for d in candidates:
            try:
                counts = [len(next(csv.reader([ln], delimiter=d))) for ln in lines]
            except (csv.Error, StopIteration):
                continue
            if counts[0] > 1 and len(set(counts)) == 1:
                # 命中多行一致，取分隔次数最多的
                if best is None or counts[0] > best[1]:
                    best = (d, counts[0])
        if best:
            return best[0]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",".join(candidates)).delimiter
    except csv.Error:
        return ","


def read_table(path):
    """读 xlsx/xls/csv → rows（首行为表头）。CSV 自动判断逗号/制表符编码。"""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".csv", ".txt"):
        with open(path, "rb") as f:
            raw = f.read()
        text = None
        for enc in ("utf-8-sig", "gbk", "utf-8"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            text = raw.decode("utf-8", errors="replace")
        sample = text[:4096]
        delim = detect_delimiter(sample)
        return [list(r) for r in csv.reader(io.StringIO(text), delimiter=delim)]
    # Excel：取第一个 sheet
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        ws = wb[wb.sheetnames[0]]
        return [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()


def write_xlsx(header, rows):
    """用 xlsxwriter 流式写 xlsx 到 BytesIO。"""
    import xlsxwriter
    bio = io.BytesIO()
    wb = xlsxwriter.Workbook(bio, {"constant_memory": True})
    ws = wb.add_worksheet("结果")
    for j, h in enumerate(header):
        ws.write(0, j, h)
    for i, row in enumerate(rows, 1):
        for j, v in enumerate(row):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                ws.write_number(i, j, v)
            else:
                ws.write_string(i, j, "" if v is None else str(v))
    wb.close()
    bio.seek(0)
    return bio


def write_csv(header, rows):
    """写 UTF-8 BOM CSV（Excel 直接打开不乱码）。"""
    text = io.StringIO(newline="")
    w = csv.writer(text)
    w.writerow(header)
    for row in rows:
        w.writerow(["" if v is None else v for v in row])
    bio = io.BytesIO(("\ufeff" + text.getvalue()).encode("utf-8"))
    return bio


def process_file(path, source_name=None):
    """完整处理：读 → 匹配 → 补列 → 产出 xlsx buffer + 统计 + 文件名。

    始终输出 xlsx；文件名以原始数据源命名（去原扩展名 + .xlsx）。
    source_name 为上传时的原始文件名（含扩展名），path 为落盘临时文件路径。
    """
    rows = read_table(path)
    all_phones = []
    for row in rows[1:]:
        all_phones.extend(find_phones_in_row(row))
    matched = match_phones(all_phones)
    header, new_rows, stats = augment_rows(rows, matched)
    buf = write_xlsx(header, new_rows)
    raw_name = source_name or os.path.basename(path)
    stem = os.path.splitext(os.path.basename(raw_name))[0]
    # 兼容 Windows 保留字符，避免下载名非法
    for ch in '\\/:*?"<>|':
        stem = stem.replace(ch, "_")
    download_name = (stem or "一键关系结果") + ".xlsx"
    return buf, stats, download_name
