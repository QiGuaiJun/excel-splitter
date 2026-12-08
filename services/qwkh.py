# -*- coding: utf-8 -*-
"""企微客户添加（qwkh）· 业务逻辑层。

全流程：自动挑最新源文件 → 按三条 Excel 公式补 4 列 → 全链路入库
（ods 输入 / dwd 处理 / ads 输出 / log 批次）→ 按配置导出 Excel。

规则来源 configs/企微客户添加.json（用户维护，改口径不改代码）。
纯函数（load_config / pick_latest / load_roster / load_stores / enrich /
fingerprint）不依赖数据库，可单测。
"""
import hashlib
import io
import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime

import openpyxl
import pandas as pd

from db.memberworkbench import get_mw_connection
from services.summary_builder import build_summary

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = r"D:\工作\森宇\资源文件\会员数据导入\企业微信"
ROSTER_PATH = r"D:\工作\森宇\资源文件\人员花名册\花名册主表\员工花名册.xlsx"
STORE_PATH = r"D:\工作\森宇\资源文件\人员花名册\花名册主表\商品分类字典表.xlsx"
CONFIG_PATH = os.path.join(BASE_DIR, "configs", "企微客户添加.json")

SHEET = "客户列表"
HEADER_ROW = 4           # 第 4 行是表头，第 5 行起数据
DATA_START = 5
NOT_FOUND = "未找到"
NO_STORE = "业务员"
SRC_GLOB = "企业微信客户添加记录*.xlsx"
# 原始 49 列（源文件表头即库列名，中文同名直拷）
RAW_COLUMNS = [
    "客户名称", "描述", "添加人", "添加人账号", "添加人所属部门", "添加时间", "来源",
    "手机", "企业", "邮箱", "地址", "职务", "电话",
] + ["标签组%d" % i for i in range(1, 37)]
# 输出 4 列（补在「添加人」之后）
ENRICH_COLUMNS = ["归属市场", "门店编码", "门店名称", "模糊市场"]


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------
def load_config(path=CONFIG_PATH):
    """读企微客户添加配置；返回 (keep_columns, summary_cfg)。"""
    with open(path, encoding="utf-8-sig") as f:
        cfg = json.load(f).get("config", {})
    keep = [str(c).strip() for c in (cfg.get("keep_columns") or []) if str(c).strip()]
    summary = cfg.get("summary") or {}
    return keep, summary


def pick_latest(src_dir=SRC_DIR):
    """挑目录里最新的源文件（跳过 ~$ 锁文件），返回绝对路径；没有返回 None。"""
    import glob
    files = [
        p for p in glob.glob(os.path.join(src_dir, SRC_GLOB))
        if os.path.isfile(p) and not os.path.basename(p).startswith("~$")
    ]
    if not files:
        return None
    return max(files, key=lambda p: os.path.getmtime(p))


def read_source(path):
    """读源文件「客户列表」sheet，返回原始行的 dict 列表（键=中文表头）。"""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        ws = wb[SHEET]
        rows = list(ws.iter_rows(min_row=DATA_START, values_only=True))
    finally:
        wb.close()
    result = []
    for r in rows:
        if not r or not r[0]:
            continue
        row = {}
        for i, col in enumerate(RAW_COLUMNS):
            v = r[i] if i < len(r) else None
            row[col] = "" if v is None else str(v).strip()
        result.append(row)
    return result


def load_roster(path=ROSTER_PATH):
    """读花名册[新版本]，返回 {姓名: [(所在部门, 门店编码), ...]}。"""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        ws = wb["新版本"]
        roster = defaultdict(list)
        for r in ws.iter_rows(min_row=2, values_only=True):
            dept = str(r[0] or "").strip()
            name = str(r[1] or "").strip()
            code = str(r[3] or "").strip()
            if name:
                roster[name].append((dept, code))
    finally:
        wb.close()
    return dict(roster)


def load_stores(path=STORE_PATH):
    """读商品字典[门店列表]，返回 (编码→名称, 51 个标准市场名)。"""
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    try:
        ws = wb["门店列表"]
        store_name = {}
        std = []
        for r in ws.iter_rows(min_row=2, values_only=True):
            code = str(r[0] or "").strip()
            name = str(r[1] or "").strip()
            if len(r) > 4:
                m = str(r[4] or "").strip()
                if m:
                    std.append(m)
            if code:
                store_name[code] = name
    finally:
        wb.close()
    std = [m for m in dict.fromkeys(std) if m]
    return store_name, std


def _enrich_one(adder, dept_path, roster, store_name, std_markets):
    """按三条公式补一行；返回 (模糊市场, 归属市场, 门店编码, 门店名称)。

    公式1 模糊市场: 花名册里「姓名=添加人 且 所在部门被 dept_path 包含」取最长部门
    公式2 归属市场: 51 个标准名里被模糊市场包含者取最长；查不到 NOT_FOUND
    公式3 门店编码: 花名册里「姓名=添加人 且 所在部门==归属市场」的编码；查不到 NOT_FOUND
    门店名称: 编码→门店列表；无编码 NO_STORE
    """
    adder = str(adder or "").strip()
    dp = str(dept_path or "")
    cands = roster.get(adder, [])

    # 公式1
    fuzzy = ""
    for d, _code in cands:
        if d and d in dp and len(d) > len(fuzzy):
            fuzzy = d

    # 公式2
    market = ""
    for m in std_markets:
        if m and m in fuzzy and len(m) > len(market):
            market = m
    if not market:
        market = NOT_FOUND

    # 公式3：市场整体查不到时编码写「未找到」（与桌面答案一致）；
    # 市场找到但该人无门店编码时留空；门店名称统一兜底「业务员」
    code = ""
    for d, cd in cands:
        if d == market and cd:
            code = cd
            break
    if market == NOT_FOUND and not code:
        code = NOT_FOUND

    sname = store_name.get(code, "") if code else ""
    if not sname:
        sname = NO_STORE
    return fuzzy, market, code, sname


def enrich(rows, roster, store_name, std_markets):
    """给每行补 4 列（纯函数，不改入参）。"""
    out = []
    for row in rows:
        fuzzy, market, code, sname = _enrich_one(
            row.get("添加人"), row.get("添加人所属部门"), roster, store_name, std_markets)
        new = dict(row)
        new["模糊市场"] = fuzzy
        new["归属市场"] = market
        new["门店编码"] = code
        new["门店名称"] = sname
        new["匹配状态"] = "匹配成功" if (code and code != NOT_FOUND) else NOT_FOUND
        out.append(new)
    return out


def fingerprint(name, mtime, nrows):
    """批次指纹 = sha1(文件名|修改时间|行数)[:16]。"""
    raw = "%s|%s|%s" % (name, mtime, nrows)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# 数据库
# ---------------------------------------------------------------------------
def _qident(s):
    """校验中文列名安全（防 SQL 注入）：只允许中英文/数字/括号/下划线/短横。"""
    s = str(s)
    if not re.fullmatch(r"[\w\u4e00-\u9fff（）()\-—·]+", s):
        raise ValueError("非法列名: %s" % s)
    return "`" + s + "`"


def init_tables(cur, keep_columns):
    """建/迁移四张表。ads 列按 keep_columns 动态对齐。"""
    ods_cols = ", ".join("%s TEXT" % _qident(c) for c in RAW_COLUMNS)
    cur.execute("""CREATE TABLE IF NOT EXISTS ods_qw_contact (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        批次号 VARCHAR(64) NOT NULL,
        %s,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        INDEX idx_qw_ods_batch (批次号)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""" % ods_cols)

    cur.execute("""CREATE TABLE IF NOT EXISTS dwd_qw_contact (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        批次号 VARCHAR(64) NOT NULL,
        客户名称 VARCHAR(255), 添加人 VARCHAR(128), 添加人账号 VARCHAR(128),
        添加人所属部门 TEXT, 添加时间 VARCHAR(64), 来源 VARCHAR(128),
        模糊市场 VARCHAR(128), 归属市场 VARCHAR(128), 门店编码 VARCHAR(64),
        门店名称 VARCHAR(255), 匹配状态 VARCHAR(32),
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        INDEX idx_qw_dwd_batch (批次号), INDEX idx_qw_dwd_market (归属市场)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")

    # ads 列：按 keep_columns 动态建列（索引引用的列必须建表时就存在）
    ads_cols = ", ".join("%s VARCHAR(512) NOT NULL DEFAULT ''" % _qident(c) for c in keep_columns)
    has_market = "归属市场" in keep_columns
    market_idx = ", INDEX idx_qw_ads_market (归属市场)" if has_market else ""
    cur.execute("""CREATE TABLE IF NOT EXISTS ads_qw_contact (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        批次号 VARCHAR(64) NOT NULL,
        %s,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        INDEX idx_qw_ads_batch (批次号)%s
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""" % (ads_cols, market_idx))
    # 配置以后改口径时补列
    cur.execute("SHOW COLUMNS FROM ads_qw_contact")
    have = {r["Field"] for r in cur.fetchall()}
    for c in keep_columns:
        if c not in have:
            cur.execute("ALTER TABLE ads_qw_contact ADD COLUMN %s VARCHAR(512) NOT NULL DEFAULT ''" % _qident(c))
    if has_market:
        cur.execute("SHOW INDEX FROM ads_qw_contact WHERE Key_name='idx_qw_ads_market'")
        if not cur.fetchone():
            cur.execute("CREATE INDEX idx_qw_ads_market ON ads_qw_contact (归属市场)")

    cur.execute("""CREATE TABLE IF NOT EXISTS log_qw_batch (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        批次号 VARCHAR(64) NOT NULL UNIQUE,
        指纹 VARCHAR(32) NOT NULL,
        文件名 VARCHAR(255) NOT NULL,
        文件修改时间 DATETIME,
        原始行数 INT NOT NULL DEFAULT 0,
        匹配成功数 INT NOT NULL DEFAULT 0,
        未找到数 INT NOT NULL DEFAULT 0,
        状态 VARCHAR(16) NOT NULL DEFAULT '运行中',
        错误信息 TEXT,
        开始时间 DATETIME,
        结束时间 DATETIME,
        耗时秒 INT NOT NULL DEFAULT 0,
        触发人 VARCHAR(64),
        INDEX idx_qw_log_fp (指纹), INDEX idx_qw_log_start (开始时间)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""")


def _write_ods(cur, batch_no, rows):
    cols = ["批次号"] + RAW_COLUMNS
    ph = ",".join(["%s"] * len(cols))
    sql = "INSERT INTO ods_qw_contact (%s) VALUES (%s)" % (
        ",".join(_qident(c) for c in cols), ph)
    cur.executemany(sql, [[batch_no] + [r.get(c, "") for c in RAW_COLUMNS] for r in rows])


def _write_dwd(cur, batch_no, rows):
    cols = ["批次号", "客户名称", "添加人", "添加人账号", "添加人所属部门", "添加时间", "来源",
            "模糊市场", "归属市场", "门店编码", "门店名称", "匹配状态"]
    ph = ",".join(["%s"] * len(cols))
    sql = "INSERT INTO dwd_qw_contact (%s) VALUES (%s)" % (
        ",".join(_qident(c) for c in cols), ph)
    cur.executemany(sql, [[batch_no] + [r.get(c, "") for c in cols[1:]] for r in rows])


def _write_ads(cur, batch_no, rows, keep_columns):
    cols = ["批次号"] + keep_columns
    ph = ",".join(["%s"] * len(cols))
    sql = "INSERT INTO ads_qw_contact (%s) VALUES (%s)" % (
        ",".join(_qident(c) for c in cols), ph)
    cur.executemany(sql, [[batch_no] + [str(r.get(c, "") or "") for c in keep_columns] for r in rows])


def run_batch(operator="管理员", path=None, src_dir=SRC_DIR):
    """跑一批。返回 {ok, batch_no, rows, matched, not_found, file, elapsed_sec}。"""
    t0 = time.time()
    keep, _summary = load_config()
    path = path or pick_latest(src_dir)
    if not path:
        return {"ok": False, "msg": "企业微信目录里没有找到源文件"}

    name = os.path.basename(path)
    mtime = datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M:%S")
    rows = read_source(path)
    if not rows:
        return {"ok": False, "msg": "源文件没有数据行"}
    roster = load_roster()
    store_name, std = load_stores()
    enriched = enrich(rows, roster, store_name, std)
    fp = fingerprint(name, mtime, len(rows))

    batch_no = "qwkh-%s-%s" % (datetime.now().strftime("%Y%m%d%H%M%S"), fp)
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            init_tables(cur, keep)
            # 同指纹重跑：覆盖该批次
            cur.execute("SELECT 批次号 FROM log_qw_batch WHERE 指纹=%s ORDER BY id DESC LIMIT 1", (fp,))
            old = cur.fetchone()
            if old:
                batch_no = old["批次号"]
                for t in ("ods_qw_contact", "dwd_qw_contact", "ads_qw_contact"):
                    cur.execute("DELETE FROM %s WHERE 批次号=%%s" % t, (batch_no,))
                cur.execute("""UPDATE log_qw_batch SET 文件名=%s, 文件修改时间=%s, 原始行数=%s,
                    匹配成功数=%s, 未找到数=%s, 状态='运行中', 错误信息=NULL, 开始时间=NOW(),
                    结束时间=NULL, 耗时秒=0, 触发人=%s WHERE 批次号=%s""",
                            (name, mtime, len(rows),
                             sum(1 for r in enriched if r["匹配状态"] == "匹配成功"),
                             sum(1 for r in enriched if r["匹配状态"] == NOT_FOUND),
                             operator, batch_no))
            else:
                cur.execute("""INSERT INTO log_qw_batch
                    (批次号,指纹,文件名,文件修改时间,原始行数,匹配成功数,未找到数,状态,开始时间,触发人)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,'运行中',NOW(),%s)""",
                            (batch_no, fp, name, mtime, len(rows),
                             sum(1 for r in enriched if r["匹配状态"] == "匹配成功"),
                             sum(1 for r in enriched if r["匹配状态"] == NOT_FOUND),
                             operator))
            _write_ods(cur, batch_no, enriched)
            _write_dwd(cur, batch_no, enriched)
            _write_ads(cur, batch_no, enriched, keep)
            cur.execute("""UPDATE log_qw_batch SET 状态='成功', 结束时间=NOW(), 耗时秒=%s
                           WHERE 批次号=%s""", (int(time.time() - t0), batch_no))
        conn.commit()
    except Exception as e:
        conn.rollback()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE log_qw_batch SET 状态='失败', 错误信息=%s, 结束时间=NOW() WHERE 批次号=%s",
                            (str(e)[:1000], batch_no))
            conn.commit()
        except Exception:
            pass
        return {"ok": False, "msg": "入库失败: %s" % e, "batch_no": batch_no}
    finally:
        conn.close()

    return {
        "ok": True, "batch_no": batch_no, "rows": len(rows), "file": name,
        "matched": sum(1 for r in enriched if r["匹配状态"] == "匹配成功"),
        "not_found": sum(1 for r in enriched if r["匹配状态"] == NOT_FOUND),
        "elapsed_sec": int(time.time() - t0),
    }


def fetch_rows(batch_no, page=1, size=50, kw="", market=""):
    """分页查 ads 明细。返回 (rows, total)。"""
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            where = ["批次号=%s"]
            args = [batch_no]
            if kw:
                where.append("(添加人 LIKE %s OR 门店名称 LIKE %s)")
                args += ["%%%s%%" % kw, "%%%s%%" % kw]
            if market:
                where.append("归属市场=%s")
                args.append(market)
            wsql = " AND ".join(where)
            cur.execute("SELECT COUNT(*) AS n FROM ads_qw_contact WHERE " + wsql, args)
            total = int(cur.fetchone()["n"])
            cur.execute("SELECT * FROM ads_qw_contact WHERE " + wsql +
                        " ORDER BY id LIMIT %s OFFSET %s", args + [int(size), (int(page) - 1) * int(size)])
            return cur.fetchall(), total
    finally:
        conn.close()


def fetch_summary(batch_no):
    """按配置的 summary 口径做汇总（复用 build_summary）。"""
    keep, scfg = load_config()
    if not scfg.get("enabled"):
        return []
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM ads_qw_contact WHERE 批次号=%s", (batch_no,))
            rows = cur.fetchall()
    finally:
        conn.close()
    if not rows:
        return []
    df = pd.DataFrame([{c: r.get(c, "") for c in keep} for r in rows])
    res = build_summary(df, scfg)
    return [] if res is None else res.to_dict("records")


def fetch_markets(batch_no):
    """该批次的归属市场下拉选项。"""
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT 归属市场 FROM ads_qw_contact WHERE 批次号=%s ORDER BY 归属市场", (batch_no,))
            return [r["归属市场"] for r in cur.fetchall()]
    finally:
        conn.close()


def fetch_logs(limit=20):
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM log_qw_batch ORDER BY id DESC LIMIT %s", (int(limit),))
            return cur.fetchall()
    finally:
        conn.close()


def _safe_sheet_name(name, used):
    """Excel sheet 名合法化：替换非法字符、截到 31 字、重名加序号。"""
    s = re.sub(r'[/\\?*\[\]:]', "_", str(name or "").strip()) or "未命名"
    s = s[:31]
    base, i = s, 2
    while s in used:
        suffix = "(%d)" % i
        s = base[:31 - len(suffix)] + suffix
        i += 1
    used.add(s)
    return s


def build_export_sheets(rows, keep, scfg):
    """按归属市场拆 sheet：[(sheet名, 明细rows, 汇总DataFrame), ...]。

    每个市场一个 sheet，sheet 内是该市场明细 + 该市场汇总（沿用配置口径）；
    归属市场=未找到 的记录集中到最后一个「未找到」sheet，一条不丢。
    sheet 顺序：有市场的按明细行数降序，未找到固定末尾。
    """
    groups = defaultdict(list)
    for r in rows:
        groups[str(r.get("归属市场") or "")].append(r)
    names = [n for n in groups if n != NOT_FOUND]
    names.sort(key=lambda n: -len(groups[n]))
    if NOT_FOUND in groups:
        names.append(NOT_FOUND)
    used, sheets = set(), []
    for n in names:
        detail = groups[n]
        df = pd.DataFrame([{c: r.get(c, "") for c in keep} for r in detail], columns=keep)
        summary = build_summary(df, scfg) if scfg.get("enabled") else None
        sheets.append((_safe_sheet_name(n, used), detail, summary))
    return sheets


def write_export_workbook(sheets):
    """把 [(sheet名, 明细rows, 汇总DataFrame)] 写成 Excel buffer。

    每个 sheet：上半段明细（表头加粗），空一行，下半段汇总（表头加粗）。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font

    keep, _ = load_config()
    wb = Workbook()
    wb.remove(wb.active)
    bold = Font(bold=True)
    for name, detail, summary in sheets:
        ws = wb.create_sheet(name)
        ws.append(keep)
        for c in ws[1]:
            c.font = bold
        for r in detail:
            ws.append([r.get(c, "") for c in keep])
        if summary is not None:
            ws.append([])
            cols = list(summary.columns)
            ws.append(cols)
            hr = ws.max_row
            for c in ws[hr]:
                c.font = bold
            for _, row in summary.iterrows():
                ws.append([row[c] for c in cols])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def export_excel(batch_no):
    """导出 Excel：按归属市场拆 sheet，每个 sheet 含该市场明细 + 汇总。"""
    keep, scfg = load_config()
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM ads_qw_contact WHERE 批次号=%s ORDER BY id", (batch_no,))
            rows = cur.fetchall()
    finally:
        conn.close()
    return write_export_workbook(build_export_sheets(rows, keep, scfg))
