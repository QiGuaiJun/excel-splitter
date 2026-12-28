# -*- coding: utf-8 -*-
"""一键关系：上传任意 Excel/CSV → 识别手机号 → 匹配数据库 → 最左补 3 列。

规则（用户 2026-12-10 定稿）：
- 不清洗、不过滤、不去重：原文件每行 = 输出一行，所有列原样保留。
- 手机号识别：全列扫描 11 位手机号（1[3-9]xxxxxxxxx）；列名或内容都算，
  「买家姓名」等列里混着的手机号也一起纳入。
- 匹配（2026-12-10 用户三点口径）：结果表 AND 花名册都要查，健康值按积分加钱购
  （jfqjg）逻辑现算。三层，优先级 ads > 花名册 > 小票：
    1) ads_analysis_result：跑过分析的号，取最近一笔的顾问/市场/健康值（原行为）；
    2) 花名册 dim_person_phone→dim_person：顾问自购号，顾问=号码归属人本人，
       市场=主档归属市场，健康值按 jfqjg 自购口径（100/冲突+自购65/离职+自购65）；
    3) 小票 dim_ticket：顾客号，85 唯一 / 70 多顾问最近一单，含离职、同名消歧。
  三层都没有 → 三列留空（项目规则4：宁可留空不可猜补）。
- 一行多个手机号：取从左到右第一个能匹配到库的，不展开多行。
- 输出：三列放在最左边；**始终输出 xlsx**（避免 CSV 在 Excel 里列错位/挤成一格），
  文件名以原始数据源命名（去原扩展名 + .xlsx）。
"""
import csv
import io
import os
import re
from collections import defaultdict

from db.memberworkbench import get_mw_connection
from services import fast_excel

# 复用积分加钱购的健康值口径，避免两处常量/合并规则漂移。
# 认知审计 A5：这些符号的真实出处都在 services 层（analysis_engine / points_purchase），
# 此前经 api.analysis 二次转发形成 services→api→services 环。改为直接从权威出处导入。
from services.analysis_engine import (
    HEALTH_CODE_AMBIGUOUS,
    HEALTH_CUSTOMER_UNIQUE,
    HEALTH_MULTI_RECENT,
    HEALTH_RESIGNED,
    HEALTH_ROSTER_CONFLICT,
    HEALTH_SELF_UNIQUE,
    clean_phone,
    merge_health,
    trim_amount,
)
from services.points_purchase import (
    _customer_market,
    _disambiguate_ticket_record,
    _display_market,
    _pick_roster,
    _ticket_advisor_resigned,
)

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


def _load_roster_for_relation(cur):
    """手机号 → 花名册记录（与 api.analysis._load_roster 同口径）。

    只加载匹配所需字段；未裁决冲突（待裁决=1）计入冲突标记，
    一人多号经 dim_person_phone 展开指向同一份主档记录。
    """
    conflict_cnt = defaultdict(int)
    conflict_txt = defaultdict(list)
    cur.execute("SELECT 涉及人员ID,冲突类型,冲突详情 FROM dim_person_conflict "
                "WHERE 待裁决=1")
    for r in cur.fetchall():
        pid = r["涉及人员ID"]
        conflict_cnt[pid] += 1
        if len(conflict_txt[pid]) < 2:
            conflict_txt[pid].append(
                "%s：%s" % (r["冲突类型"] or "", (r["冲突详情"] or "")[:120]))
    roster = defaultdict(list)
    cur.execute(
        "SELECT p.id, p.员工姓名, p.所在部门, p.归属市场, p.岗位编码, p.门店编码, "
        "       p.岗位角色, p.在职状态, ph.手机号 "
        "FROM dim_person p LEFT JOIN dim_person_phone ph ON ph.人员ID=p.id")
    for r in cur.fetchall():
        phone, dirty = clean_phone(r["手机号"])
        if dirty or not phone:
            continue
        pid = r["id"]
        reasons = conflict_txt.get(pid, [])
        roster[phone].append({
            "姓名": r["员工姓名"], "部门": r["所在部门"], "市场": r["归属市场"],
            "编码": r["岗位编码"], "门店编码": r["门店编码"], "角色": r["岗位角色"],
            "在职状态": r["在职状态"],
            "是否冲突": 1 if reasons else 0,
            "冲突原因": "；".join(reasons),
            "人员ID": pid,
        })
    return roster


def _load_ticket_for_relation(cur, alias=None):
    """手机号 → 小票记录（与 api.analysis._load_ticket 同口径）。"""
    if alias is None:
        alias = {}
        try:
            cur.execute("SELECT 识别姓名,目标值 FROM cfg_person_decision "
                        "WHERE 规则类型='小票别名'")
            for r in cur.fetchall():
                a = (r["识别姓名"] or "").strip()
                b = (r["目标值"] or "").strip()
                if a and b:
                    alias[a] = b
        except Exception:
            alias = {}
    ticket = defaultdict(list)
    cur.execute("SELECT 消费者手机号,健康顾问,健康顾问编码,门店编码,归属市场,提单时间 "
                "FROM dim_ticket")
    for r in cur.fetchall():
        phone, dirty = clean_phone(r["消费者手机号"])
        if dirty or not phone:
            continue
        advisor = (r["健康顾问"] or "").strip()
        advisor = alias.get(advisor, advisor)
        ticket[phone].append({
            "顾问": advisor, "市场": r["归属市场"],
            "顾问编码": (r.get("健康顾问编码") or "").strip(),
            "门店编码": (r.get("门店编码") or "").strip(),
            "提单时间": r["提单时间"],
        })
    return ticket


def _health_from_roster(matched):
    """顾问自购号：号码归属人本人=顾问，按 jfqjg 自购口径算健康值。"""
    conflict = len(matched) > 1 or any(m["是否冲突"] for m in matched)
    rec = _pick_roster(matched)
    consultant = rec["姓名"] or ""
    raw_market = (rec.get("市场") or "").strip() or (rec.get("部门") or "")
    market = _display_market(raw_market, rec.get("部门"))
    flags = []
    if conflict:
        detail = (rec.get("冲突原因") or "").strip()
        flags.append((HEALTH_ROSTER_CONFLICT,
                      "花名册冲突（%s）" % detail if detail else "花名册冲突"))
    if (rec.get("在职状态") or "").strip() == "离职":
        flags.append((HEALTH_RESIGNED, "顾问离职"))
    flags.append((HEALTH_SELF_UNIQUE, "自购唯一命中"))
    health, reason = merge_health(flags)
    return {"健康顾问": consultant, "归属市场": market,
            "健康值": health, "健康值原因": reason}


def _health_from_ticket(t, roster_by_name, status_by_name, status_by_name_market, dept_by_name):
    """顾客号：按 jfqjg 小票口径算健康值（唯一85/多顾问70，含离职、同名消歧）。"""
    if len(set(x["顾问"] for x in t)) > 1:
        t_sorted = sorted(t, key=lambda x: str(x["提单时间"]), reverse=True)
        rec = t_sorted[0]
        flags = [(HEALTH_MULTI_RECENT, "多顾问最近一单")]
    else:
        rec = t[0]
        flags = [(HEALTH_CUSTOMER_UNIQUE, "顾客小票唯一命中")]
    hit = _disambiguate_ticket_record(rec, roster_by_name)
    sibs = roster_by_name.get((rec.get("顾问") or "").strip(), [])
    pids = set(r.get("人员ID") for r in sibs if r.get("人员ID"))
    n_people = len(pids) if pids else len(sibs)
    if hit is None and n_people > 1:
        flags.append((HEALTH_CODE_AMBIGUOUS,
                      "同市场同名无法区分（P码%s/门店%s均指向多人）" %
                      (rec.get("顾问编码") or "空", rec.get("门店编码") or "空")))
        consultant = (rec["顾问"] or "").strip()
        market = _display_market(_customer_market(hit, rec, roster_by_name),
                                 dept_by_name.get(consultant, ""))
        health, reason = merge_health(flags)
        return {"健康顾问": consultant, "归属市场": market,
                "健康值": health, "健康值原因": reason}
    if _ticket_advisor_resigned(rec["顾问"], rec["市场"], status_by_name,
                                status_by_name_market, hit=hit):
        flags.append((HEALTH_RESIGNED, "顾问离职"))
    health, reason = merge_health(flags)
    consultant = (rec["顾问"] or "").strip()
    market = _display_market(_customer_market(hit, rec, roster_by_name),
                             dept_by_name.get(consultant, ""))
    return {"健康顾问": consultant, "归属市场": market,
            "健康值": health, "健康值原因": reason}


def match_phones(phones):
    """批量匹配：{手机号: {健康顾问,归属市场,健康值,健康值原因,匹配层}}。

    三层优先级 ads > 花名册 > 小票（用户 2026-12-10 三点口径）。
    ads 取最近一笔；花名册按 jfqjg 自购口径现算；小票按 jfqjg 顾客口径现算。
    匹配层 只用于落库追溯（值：ads / 花名册 / 小票），不参与匹配计算。
    """
    uniq = list(dict.fromkeys(p for p in phones if p))
    if not uniq:
        return {}
    result = {}
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            # 第1层：ads_analysis_result（跑过分析的号，原行为）
            for i in range(0, len(uniq), 500):
                chunk = uniq[i:i + 500]
                ph = ",".join(["%s"] * len(chunk))
                cur.execute(
                    "SELECT 买家手机号,健康顾问,归属市场,健康值,健康值原因,订单创建时间 "
                    "FROM ads_analysis_result WHERE 买家手机号 IN (%s) "
                    "ORDER BY 订单创建时间 DESC" % ph, chunk)
                for r in cur.fetchall():
                    phone = str(r["买家手机号"] or "").strip()
                    if phone and phone not in result:  # 已按时间倒序，第一条即最近
                        result[phone] = {
                            "健康顾问": r["健康顾问"] or "",
                            "归属市场": r["归属市场"] or "",
                            "健康值": r["健康值"],
                            "健康值原因": r.get("健康值原因") or "",
                            "匹配层": "ads",
                        }

            # 剩余未命中号 → 花名册 / 小票
            missing = [p for p in uniq if p not in result]
            if missing:
                roster = _load_roster_for_relation(cur)
                ticket = _load_ticket_for_relation(cur)
                roster_by_name = defaultdict(list)
                dept_by_name = {}
                status_by_name = defaultdict(set)
                status_by_name_market = defaultdict(set)
                for recs in roster.values():
                    for rec in recs:
                        nm = (rec.get("姓名") or "").strip()
                        st = (rec.get("在职状态") or "").strip()
                        dp = (rec.get("部门") or "").strip()
                        if nm:
                            status_by_name[nm].add(st)
                            status_by_name_market[(nm, (rec.get("市场") or "").strip())].add(st)
                            if dp and nm not in dept_by_name:
                                dept_by_name[nm] = dp
                            roster_by_name[nm].append(rec)
                for p in missing:
                    if roster.get(p):
                        result[p] = _health_from_roster(roster[p])
                        result[p]["匹配层"] = "花名册"
                    elif ticket.get(p):
                        result[p] = _health_from_ticket(
                            ticket[p], roster_by_name, status_by_name,
                            status_by_name_market, dept_by_name)
                        result[p]["匹配层"] = "小票"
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
# 读 ods 全量订单 → 匹配 → 结果表行（用户 m13802/m13804/m13806 口径）
# ---------------------------------------------------------------------------
# 一键关系读库时只看这两列手机号（ods_youzan_order 里本来也只有这两列；
# 导出文件还多「分销员手机号/专属导购手机号」，那两列没入库，改读库后取不到）。
ODS_PHONE_COLS = ("买家手机号", "收货人手机号")

ODS_SELECT = """
    SELECT 订单号, 商品名称, 订单状态, 订单创建时间, 买家姓名,
           买家手机号, 收货人手机号, 订单抵用积分数, 商品实际成交金额,
           商品数量, 订单商品总件数
    FROM ods_youzan_order
    ORDER BY 订单号, id
"""


def load_ods_orders(cur):
    """读出 ods_youzan_order 全部订单行（不过滤状态/品类，用户口径）。"""
    cur.execute(ODS_SELECT)
    return list(cur.fetchall())


def _phones_of_order(rec):
    """从一笔订单行里取候选手机号（买家优先，收货人次之，去重保序）。"""
    found = []
    for col in ODS_PHONE_COLS:
        raw = rec.get(col)
        if raw is None:
            continue
        for m in PHONE_RE.findall(str(raw)):
            if m not in found:
                found.append(m)
    return found


def build_result_rows(orders, matched, batch_no, task_key="okrel"):
    """把 ods 订单行 + 匹配结果组装成 ads_onekey_relation_result 的行（list[dict]）。

    - 一行 = 一笔订单商品行（ods 里同订单可能多行商品，商品不同各自成行；
      同订单同商品在 ods 内实测无重复，因此 (订单号,商品名称) 可做唯一键）。
    - 匹配不到的行也保留（用户口径：订单全部保留、不过滤），三列留空、健康值 0。
    - 3 列取自「买家手机号优先、收货人次之」第一个能匹配到库的号。
    """
    rows = []
    for rec in orders:
        hit = None
        hit_phone = ""
        for p in _phones_of_order(rec):
            if p in matched:
                hit = matched[p]
                hit_phone = p
                break
        buyer_phone = ""
        for m in PHONE_RE.findall(str(rec.get("买家手机号") or "")):
            buyer_phone = m
            break
        rows.append({
            "任务ID": task_key,
            "批次号": batch_no,
            "时间区间": "全部",
            "健康值": int(hit["健康值"]) if hit else 0,
            "健康值原因": ((hit.get("健康值原因") or "") if hit else "无法归属")[:1000],
            "是否人工干预": 0,
            "订单号": rec.get("订单号") or "",
            "健康顾问": (hit.get("健康顾问") or "") if hit else "",
            "归属市场": (hit.get("归属市场") or "") if hit else "",
            "购买属性": _purchase_attr(hit),
            "买家姓名": rec.get("买家姓名") or "",
            "人员编码": "",
            "买家手机号": buyer_phone,
            "商品数量": str(rec.get("商品数量") or ""),
            "订单创建时间": rec.get("订单创建时间"),
            "订单成交金额": rec.get("商品实际成交金额") or 0,
            "商品名称": rec.get("商品名称") or "",
            "订单抵用积分数": int(rec.get("订单抵用积分数") or 0),
            "渠道": "",
            "订单状态": rec.get("订单状态") or "",
            "来源手机号": hit_phone,
            "匹配层": (hit.get("匹配层") or "") if hit else "",
        })
    return rows


def _purchase_attr(hit):
    """购买属性：花名册层=自购，其余=顾客；未命中留空。"""
    if not hit:
        return ""
    return "自购" if hit.get("匹配层") == "花名册" else "顾客"


INSERT_SQL = """
    INSERT INTO ads_onekey_relation_result
        (任务ID, 批次号, 时间区间, 健康值, 健康值原因, 是否人工干预, 订单号,
         健康顾问, 归属市场, 购买属性, 买家姓名, 人员编码, 买家手机号,
         商品数量, 订单创建时间, 订单成交金额, 商品名称, 订单抵用积分数,
         渠道, 订单状态, 来源手机号, 匹配层)
    VALUES (%(任务ID)s, %(批次号)s, %(时间区间)s, %(健康值)s, %(健康值原因)s,
            %(是否人工干预)s, %(订单号)s, %(健康顾问)s, %(归属市场)s, %(购买属性)s,
            %(买家姓名)s, %(人员编码)s, %(买家手机号)s, %(商品数量)s,
            %(订单创建时间)s, %(订单成交金额)s, %(商品名称)s, %(订单抵用积分数)s,
            %(渠道)s, %(订单状态)s, %(来源手机号)s, %(匹配层)s)
    ON DUPLICATE KEY UPDATE
        批次号=VALUES(批次号), 时间区间=VALUES(时间区间), 健康值=VALUES(健康值),
        健康值原因=VALUES(健康值原因), 健康顾问=VALUES(健康顾问),
        归属市场=VALUES(归属市场), 购买属性=VALUES(购买属性),
        买家姓名=VALUES(买家姓名), 买家手机号=VALUES(买家手机号),
        商品数量=VALUES(商品数量), 订单创建时间=VALUES(订单创建时间),
        订单成交金额=VALUES(订单成交金额), 商品名称=VALUES(商品名称),
        订单抵用积分数=VALUES(订单抵用积分数), 订单状态=VALUES(订单状态),
        来源手机号=VALUES(来源手机号), 匹配层=VALUES(匹配层)
"""


def write_result_rows(cur, rows, chunk=500):
    """批量 upsert 到 ads_onekey_relation_result。调用方负责事务。"""
    for i in range(0, len(rows), chunk):
        cur.executemany(INSERT_SQL, rows[i:i + chunk])
    return len(rows)


def run_from_ods(conn, batch_no, task_key="okrel"):
    """一键关系主流程：读 ods 全量 → 三层匹配 → 组装 → 写结果表。

    返回 stats（rows/matched/not_found/orders）。
    """
    with conn.cursor() as cur:
        orders = load_ods_orders(cur)
        phones = []
        seen = set()
        for rec in orders:
            for p in _phones_of_order(rec):
                if p not in seen:
                    seen.add(p)
                    phones.append(p)
        matched = match_phones(phones)
        rows = build_result_rows(orders, matched, batch_no, task_key)
        write_result_rows(cur, rows)
    conn.commit()
    hit = sum(1 for r in rows if r["健康顾问"] or r["健康值"])
    return {
        "rows": len(rows),
        "matched": hit,
        "not_found": len(rows) - hit,
        "orders": len({r["订单号"] for r in rows}),
        "phones": len(phones),
        "phones_matched": len(matched),
        "batch": batch_no,
    }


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

    保留此函数供「上传文件」路径与历史单测使用；一键关系主流程已改为
    run_from_ods + export_result_xlsx（读库直出）。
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


# 导出列必须与积分加钱购的输出列**完全一致**（用户 2026-12-11：
# 「下载明细字段需要和积分加钱购的输出字段保持统一」）。
# 这里以左值为对外列名（= api.analysis.OUTPUT_COLUMNS 的每一项），
# 右值为本表里的实际字段名（金额在结果表里叫 订单成交金额）。
# 顺序也照抄 jfqjg：三列结论不在最左，而是 健康值/健康值原因 收尾。
EXPORT_COLUMNS = [
    ("健康顾问", "健康顾问"),
    ("归属市场", "归属市场"),
    ("订单号", "订单号"),
    ("商品名称", "商品名称"),
    ("订单创建时间", "订单创建时间"),
    ("买家姓名", "买家姓名"),
    ("买家手机号", "买家手机号"),
    ("订单抵用积分数", "订单抵用积分数"),
    ("商品实际成交金额", "订单成交金额"),
    ("购买属性", "购买属性"),
    ("健康值", "健康值"),
    ("健康值原因", "健康值原因"),
]


def export_result_xlsx(cur, batch_no, max_rows=500000):
    """从 ads_onekey_relation_result 按批次导出 xlsx（流式，全量入库产物）。

    列与排序都对齐积分加钱购的 /analysis/download：
    - 列：api.analysis.OUTPUT_COLUMNS（12 列，健康值/健康值原因 收尾）；
    - 排序：健康顾问, 订单号；
    - 金额：去尾零（trim_amount），与 jfqjg 下载值一致。
    返回 (BytesIO, 行数)。
    """
    header = [h for h, _ in EXPORT_COLUMNS]
    fields = ", ".join("`%s`" % f for _, f in EXPORT_COLUMNS)
    cur.execute(
        "SELECT %s FROM ads_onekey_relation_result WHERE 批次号=%%s "
        "ORDER BY 健康顾问, 订单号 LIMIT %%s" % fields, (batch_no, max_rows))
    rows = cur.fetchall()

    bio = io.BytesIO()
    import xlsxwriter
    wb = xlsxwriter.Workbook(bio, {"constant_memory": True})
    ws = wb.add_worksheet("结果")
    for j, h in enumerate(header):
        ws.write(0, j, h)
    for i, rec in enumerate(rows, 1):
        for j, (col, f) in enumerate(EXPORT_COLUMNS):
            v = rec.get(f)
            if col == "商品实际成交金额":
                # 与 jfqjg 下载一致：金额去尾零（9.90 -> 9.9，9.00 -> 9）
                txt = trim_amount(v)
                try:
                    ws.write_number(i, j, float(txt))
                except ValueError:
                    ws.write_string(i, j, txt)
                continue
            if v is None:
                ws.write_string(i, j, "")
            elif isinstance(v, (int, float)) and not isinstance(v, bool):
                ws.write_number(i, j, v)
            else:
                ws.write_string(i, j, str(v))
    wb.close()
    bio.seek(0)
    return bio, len(rows)


def result_batch_stats(cur, batch_no):
    """结果表按批次统计（供 analyze 回传前端）。

    注意：别名不能用 rows —— ROWS 是 MySQL 8 保留字（1064 语法错）。
    """
    cur.execute(
        "SELECT COUNT(*) AS n_rows, COUNT(DISTINCT 订单号) AS n_orders, "
        "       SUM(CASE WHEN 健康值 > 0 THEN 1 ELSE 0 END) AS n_matched "
        "FROM ads_onekey_relation_result WHERE 批次号=%s", (batch_no,))
    r = cur.fetchone() or {}
    n_rows = int(r.get("n_rows") or 0)
    matched = int(r.get("n_matched") or 0)
    return {
        "rows": n_rows,
        "orders": int(r.get("n_orders") or 0),
        "matched": matched,
        "not_found": n_rows - matched,
        "batch": batch_no,
    }
