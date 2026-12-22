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
import threading
import time
from collections import defaultdict
from datetime import datetime

import openpyxl
import pandas as pd

from db.memberworkbench import get_mw_connection
from services import srcpaths
from services.fast_excel import (
    HAS_XLSXWRITER,
    _cell_to_str,
    read_rows_fast,
    write_multi_sheet_buffer,
)
from services.summary_builder import build_summary

# 维表文件 (path, mtime_ns, size) 内存缓存，避免每次跑批重读花名册/门店字典表
_DIM_CACHE: dict = {}
_DIM_CACHE_LOCK = threading.Lock()


def _file_sig(path: str):
    try:
        st = os.stat(path)
        return (os.path.abspath(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return None

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 源路径统一由 services.srcpaths 解析（以前这里硬编码三个绝对路径，
# 与源目录配置各存一份，是「同一信息多个出处」的典型）。
SRC_DIR = srcpaths.member_source("企业微信")
ROSTER_PATH = srcpaths.source_path("员工花名册.xlsx")
STORE_PATH = srcpaths.source_path("商品分类字典表.xlsx")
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
    """读源文件「客户列表」sheet，返回原始行的 dict 列表（键=中文表头）。

    跳过「整行全空」的行。不能只按首列（客户名称）判空：客户名称为空但添加人/时间等
    其它列有值的行是真实记录（如管理员分配的客户）——2026-12-22 实测源文件 7658 行，
    按首列过滤只剩 7652 行，丢了 6 条。
    """
    rows = read_rows_fast(path, SHEET, min_row=DATA_START)
    result = []
    ncols = len(RAW_COLUMNS)
    for r in rows:
        if not r:
            continue
        cells = [
            (_cell_to_str(r[i]).strip() if i < len(r) else "")
            for i in range(ncols)
        ]
        if not any(cells):
            continue
        result.append(dict(zip(RAW_COLUMNS, cells)))
    return result


def load_roster(path=ROSTER_PATH):
    """读花名册[新版本]，返回 {姓名: [(所在部门, 门店编码), ...]}（带 mtime 缓存）。"""
    sig = _file_sig(path)
    if sig is not None:
        with _DIM_CACHE_LOCK:
            cached = _DIM_CACHE.get(("roster", sig))
            if cached is not None:
                return cached
    rows = read_rows_fast(path, "新版本", min_row=2)
    roster = defaultdict(list)
    for r in rows:
        if not r or len(r) < 2:
            continue
        dept = _cell_to_str(r[0]).strip()
        name = _cell_to_str(r[1]).strip()
        code = _cell_to_str(r[3]).strip() if len(r) > 3 else ""
        if name:
            roster[name].append((dept, code))
    res = dict(roster)
    if sig is not None:
        with _DIM_CACHE_LOCK:
            _DIM_CACHE[("roster", sig)] = res
    return res


def load_stores(path=STORE_PATH):
    """读商品字典[门店列表]，返回 (编码→名称, 51 个标准市场名)（带 mtime 缓存）。"""
    sig = _file_sig(path)
    if sig is not None:
        with _DIM_CACHE_LOCK:
            cached = _DIM_CACHE.get(("stores", sig))
            if cached is not None:
                return cached
    rows = read_rows_fast(path, "门店列表", min_row=2)
    store_name = {}
    std = []
    for r in rows:
        if not r:
            continue
        code = _cell_to_str(r[0]).strip() if len(r) > 0 else ""
        name = _cell_to_str(r[1]).strip() if len(r) > 1 else ""
        if len(r) > 4:
            m = _cell_to_str(r[4]).strip()
            if m:
                std.append(m)
        if code:
            store_name[code] = name
    std = [m for m in dict.fromkeys(std) if m]
    res = (store_name, std)
    if sig is not None:
        with _DIM_CACHE_LOCK:
            _DIM_CACHE[("stores", sig)] = res
    return res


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
    """给每行补 4 列（纯函数，不改入参）。

    批内按 (添加人, 添加人所属部门) 记忆化，并将标准市场按长度降序排好，
    首次命中即最长匹配，将 O(N*M) 重复扫描坍缩为唯一人员-部门组合数。
    """
    sorted_markets = sorted((m for m in std_markets if m), key=len, reverse=True)
    fuzzy_cache = {}
    pair_cache = {}

    def _resolve_market(fuzzy):
        m = fuzzy_cache.get(fuzzy)
        if m is not None:
            return m
        for cand in sorted_markets:
            if cand in fuzzy:
                fuzzy_cache[fuzzy] = cand
                return cand
        fuzzy_cache[fuzzy] = NOT_FOUND
        return NOT_FOUND

    out = []
    for row in rows:
        adder_raw = row.get("添加人")
        dp_raw = row.get("添加人所属部门")
        key = (adder_raw, dp_raw)
        hit = pair_cache.get(key)
        if hit is None:
            adder = str(adder_raw or "").strip()
            dp = str(dp_raw or "")
            cands = roster.get(adder, ())
            fuzzy = ""
            for d, _code in cands:
                if d and d in dp and len(d) > len(fuzzy):
                    fuzzy = d
            market = _resolve_market(fuzzy) if fuzzy else NOT_FOUND
            code = ""
            for d, cd in cands:
                if d == market and cd:
                    code = cd
                    break
            if market == NOT_FOUND and not code:
                code = NOT_FOUND
            sname = (store_name.get(code, "") if code else "") or NO_STORE
            status = "匹配成功" if (code and code != NOT_FOUND) else NOT_FOUND
            hit = (fuzzy, market, code, sname, status)
            pair_cache[key] = hit
        fuzzy, market, code, sname, status = hit
        new = dict(row)
        new["模糊市场"] = fuzzy
        new["归属市场"] = market
        new["门店编码"] = code
        new["门店名称"] = sname
        new["匹配状态"] = status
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
            # 覆盖式入库（用户 2026-12-22 明确：企微数据录入是「覆盖」不是「追加」）：
            # 每份源文件都是全量快照，ods/dwd/ads 三表只保留本次最新批次，
            # 历史批次全部清掉（以前按批次累积，4 个批次叠成 38280 行，重复 5 倍）。
            for t in ("ods_qw_contact", "dwd_qw_contact", "ads_qw_contact"):
                cur.execute("DELETE FROM %s WHERE 批次号<>%%s" % t, (batch_no,))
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


def _summary_needed_cols(keep, scfg):
    """提取汇总真正用到的列集合，避免无关列进入 DataFrame 构造。"""
    if not scfg or not scfg.get("enabled"):
        return []
    cols = []
    for g in (scfg.get("groups") or []):
        c = g.get("col")
        if c and c in keep and c not in cols:
            cols.append(c)
    for item in (scfg.get("sums") or []) + (scfg.get("counts") or []):
        c = item.get("col")
        if c and c in keep and c not in cols:
            cols.append(c)
    return cols


def fetch_summary(batch_no):
    """按配置的 summary 口径做汇总：优先下推 SQL 只查汇总所需列，避免 SELECT * 搬运全表。"""
    keep, scfg = load_config()
    if not scfg.get("enabled"):
        return []
    needed = _summary_needed_cols(keep, scfg) or keep
    select_sql = ", ".join(_qident(c) for c in needed)
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT {select_sql} FROM ads_qw_contact WHERE 批次号=%s",
                (batch_no,),
            )
            rows = cur.fetchall()
    finally:
        conn.close()
    if not rows:
        return []
    df = pd.DataFrame(rows, columns=needed)
    res = build_summary(df, scfg)
    return [] if res is None else res.to_dict("records")


def fetch_markets(batch_no):
    """该批次的归属市场下拉选项。"""
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT 归属市场 FROM ads_qw_contact WHERE 批次号=%s ORDER BY 归属市场", (batch_no,))
            return [r["归属市场"] for r in cur.fetchall()]
    except Exception as e:
        if getattr(e, "args", None) and e.args[0] == 1146:
            return []
        raise
    finally:
        conn.close()


def fetch_logs(limit=20):
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM log_qw_batch ORDER BY id DESC LIMIT %s", (int(limit),))
            return cur.fetchall()
    except Exception as e:
        if getattr(e, "args", None) and e.args[0] == 1146:
            return []
        raise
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
    do_sum = bool(scfg and scfg.get("enabled"))
    sum_cols = _summary_needed_cols(keep, scfg) if do_sum else []
    for n in names:
        detail = groups[n]
        if do_sum and sum_cols:
            # 仅提取汇总所需列构 DataFrame，避免把几十列明细全拷贝一遍
            df = pd.DataFrame(
                {c: [r.get(c, "") for r in detail] for c in sum_cols},
                columns=sum_cols,
            )
            summary = build_summary(df, scfg)
        else:
            summary = None
        sheets.append((_safe_sheet_name(n, used), detail, summary))
    return sheets


def write_export_workbook(sheets):
    """把 [(sheet名, 明细rows, 汇总DataFrame)] 写成 Excel buffer。

    每个 sheet：上半段明细（表头加粗），空一行，下半段汇总（表头加粗）。
    优先使用 xlsxwriter constant_memory 流式写盘，提速 5x-10x。
    """
    keep, _ = load_config()
    if HAS_XLSXWRITER:
        return write_multi_sheet_buffer(sheets, keep)

    from openpyxl import Workbook
    from openpyxl.styles import Font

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


# ---------------------------------------------------------------------------
# 明细总表 + 交差文件（与积分加钱购「下载明细总表 / 生成交差文件」对齐，2026-12-22）
# ---------------------------------------------------------------------------
_QW_DETAIL_SHEET = "明细"
_QW_SUMMARY_SHEET = "汇总"


def fetch_batch_rows(batch_no):
    """按批次读 ads 明细（列 = keep_columns），按写入顺序。"""
    keep, _ = load_config()
    cols = ", ".join(_qident(c) for c in keep)
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT %s FROM ads_qw_contact WHERE 批次号=%%s ORDER BY id" % cols,
                (batch_no,))
            return cur.fetchall()
    finally:
        conn.close()


def build_detail_csv(rows, keep):
    """明细总表 CSV（UTF-8-SIG）：全部明细行，表头=keep_columns，不脱敏。"""
    import csv
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(keep)
    for r in rows:
        writer.writerow(["" if r.get(c) is None else str(r.get(c)) for c in keep])
    return buf.getvalue().encode("utf-8-sig")


def export_detail_csv(batch_no):
    """取某批次全部明细，返回 CSV 字节。"""
    keep, _ = load_config()
    return build_detail_csv(fetch_batch_rows(batch_no), keep)


def build_delivery_groups(rows, keep, scfg):
    """交差文件分组：复用 build_export_sheets → [(市场, 明细rows, 汇总records), ...]。"""
    groups = []
    for name, detail, summary in build_export_sheets(rows, keep, scfg):
        records = [] if summary is None else summary.to_dict("records")
        groups.append((name, detail, records))
    return groups


def _qw_safe_filename(name):
    return re.sub(r'[\\/:*?"<>|]', "_", str(name or "").strip()) or "未命名"


def _qw_excel_number(val):
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return val
    s = str(val).strip()
    if not s:
        return ""
    try:
        f = float(s)
        return int(f) if f == int(f) else f
    except (ValueError, TypeError):
        return val


def _qw_display_width(s):
    s = str(s or "")
    return sum(2 if ord(ch) > 127 else 1 for ch in s)


def _qw_autofit(ws):
    from openpyxl.utils import get_column_letter
    for col in ws.columns:
        letter = get_column_letter(col[0].column)
        width = max((_qw_display_width(c.value) for c in col), default=4)
        ws.column_dimensions[letter].width = min(max(width + 2, 8), 44)
    ws.freeze_panes = "A2"


def write_delivery_group(out_dir, market, detail, summary_records, keep, suffix):
    """写单个市场的交差 xlsx（明细 + 汇总 两个 sheet，汇总合计行标色），返回文件名。"""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    head_fill = PatternFill("solid", fgColor="1D1D1F")
    head_font = Font(color="FFFFFF", bold=True, size=11)
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    total_fill = PatternFill("solid", fgColor="FFF3E0")

    wb = Workbook()
    ws = wb.active
    ws.title = _QW_DETAIL_SHEET
    ws.append(keep)
    for c in ws[1]:
        c.fill = head_fill
        c.font = head_font
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = border
    for r in detail:
        ws.append([r.get(c, "") for c in keep])
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.border = border
            cell.alignment = Alignment(vertical="center")
    _qw_autofit(ws)

    ws2 = wb.create_sheet(_QW_SUMMARY_SHEET)
    ws2.sheet_properties.tabColor = "FFFF0000"
    sum_cols = list(summary_records[0].keys()) if summary_records else ["添加人", "门店名称", "企微好友数"]
    ws2.append(sum_cols)
    for c in ws2[1]:
        c.fill = head_fill
        c.font = head_font
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = border
    num_cols = {"企微好友数"}
    for rec in summary_records:
        ws2.append([
            _qw_excel_number(rec.get(c)) if c in num_cols else rec.get(c, "")
            for c in sum_cols
        ])
    for row in ws2.iter_rows(min_row=2):
        for cell in row:
            cell.border = border
            cell.alignment = Alignment(vertical="center")
    if ws2.max_row >= 2:
        for c in ws2[ws2.max_row]:
            c.fill = total_fill
            c.font = Font(bold=True)
    _qw_autofit(ws2)

    fname = "%s-企微客户添加明细（%s）.xlsx" % (_qw_safe_filename(market), suffix)
    wb.save(os.path.join(out_dir, fname))
    return fname


def write_delivery_files(out_dir, batch_no, suffix=None):
    """生成企微客户添加交差文件：每个归属市场一个 xlsx，写入 out_dir。

    与积分加钱购交差文件同结构（明细 sheet + 汇总 sheet、红色汇总页签、合计行标色）。
    返回 (files, total_rows)。
    """
    keep, scfg = load_config()
    rows = fetch_batch_rows(batch_no)
    if not rows:
        return [], 0
    suffix = (suffix or "").strip() or datetime.now().strftime("%m%d")
    files, total = [], 0
    for market, detail, summary_records in build_delivery_groups(rows, keep, scfg):
        fname = write_delivery_group(out_dir, market, detail, summary_records, keep, suffix)
        files.append({"市场": market, "行数": len(detail), "文件名": fname})
        total += len(detail)
    return files, total


# ---------------------------------------------------------------------------
# 待处理自动闭环（data-converter 检测变更 → log_sync 待处理 → 本模块 tick 自动跑批）
# ---------------------------------------------------------------------------
QW_STATE_FILE = os.path.join(BASE_DIR, "data", "qwkh_watch_state.json")
QW_STABLE_SECONDS = 30


def check_pending():
    """返回企业微信「待处理」的 log_sync id 列表。"""
    try:
        conn = get_mw_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM log_sync WHERE 维度类型='企业微信' AND 状态='待处理' ORDER BY id")
                return [r["id"] for r in cur.fetchall()]
        finally:
            conn.close()
    except Exception:
        return []


def _qw_is_stable(src, now=None, stable=QW_STABLE_SECONDS):
    """源文件修改时间已过稳定期且无 ~$ 锁文件。now 可注入（测试用）。"""
    try:
        if os.path.exists(os.path.join(os.path.dirname(src), "~$" + os.path.basename(src))):
            return False
        now = now if now is not None else datetime.now().timestamp()
        return (now - os.path.getmtime(src)) >= stable
    except Exception:
        return False


def _qw_load_state(path=None):
    path = path or QW_STATE_FILE
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return {}


def _qw_save_state(st, path=None):
    path = path or QW_STATE_FILE
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        json.dump(st, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    except Exception:
        pass


def mark_qw_done():
    """把企业微信待处理的 log_sync 翻成成功。返回条数，异常 -1。"""
    try:
        conn = get_mw_connection()
        conn.autocommit(True)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE log_sync SET 状态='成功', "
                    "错误信息='企微客户添加已自动入库，批次入 ods/dwd/ads_qw_contact' "
                    "WHERE 维度类型='企业微信' AND 状态='待处理'")
                return cur.rowcount
        finally:
            conn.close()
    except Exception:
        return -1


def qwkh_tick(src=None, state_path=None, now=None, stable=QW_STABLE_SECONDS):
    """单轮：有待处理的企微文件 → 等稳定 → 跑 run_batch → 翻状态。

    返回 status dict（同 roster_watch.tick 的口径，便于统一日志）。
    """
    src = src or os.path.join(SRC_DIR, "企业微信客户添加记录*.xlsx")
    ids = check_pending()
    if not ids:
        return {"status": "idle"}
    # 找到源目录里最新的匹配文件
    import glob
    files = [p for p in glob.glob(src) if not os.path.basename(p).startswith("~$")]
    if not files:
        return {"status": "no_file", "ids": ids}
    latest = max(files, key=os.path.getmtime)
    now = now if now is not None else datetime.now().timestamp()
    st = _qw_load_state(state_path)
    fp = "|".join(str(i) for i in ids)
    if st.get("done_fp") == fp:
        return {"status": "idle", "ids": ids}
    if not _qw_is_stable(latest, now, stable):
        return {"status": "waiting", "ids": ids, "file": os.path.basename(latest)}
    res = run_batch(path=latest)
    if not res.get("ok"):
        if st.get("failed_fp") != fp:
            st["failed_fp"] = fp
            _qw_save_state(st, state_path)
        return {"status": "failed", "ids": ids, "error": res.get("msg", "")}
    n = mark_qw_done()
    _qw_save_state({"done_fp": fp, "mark_pending": n < 0}, state_path)
    return {"status": "done", "ids": ids, "marked": n,
            "batch_no": res.get("batch_no"), "rows": res.get("rows")}
