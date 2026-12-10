# -*- coding: utf-8 -*-
"""分析任务 API：点「开始分析」跑一条链路（体检→过滤→清洗→匹配→打分→写库）。

「积分加钱购」是第一个实现的分析类型。每个分析类型 = 一个函数 + analysis 表一行。
逻辑在代码里（不建规则引擎），结果写 memberworkbench 的 ads_analysis_result /
dws_order_matched / log_manual_override。

连接走 db.memberworkbench（3306 memberworkbench），不复用 db.connection.py（3307）。
"""
import io
import sys
import time
from collections import defaultdict
from datetime import datetime, date

from flask import Blueprint, jsonify, request, send_file

from db.memberworkbench import get_mw_connection

bp = Blueprint("analysis", __name__)


def _new_batch_no(task_key):
    """批次号：yyyymmddHHMMSS-任务键，唯一索引兜底。"""
    return "%s-%s" % (datetime.now().strftime("%Y%m%d%H%M%S"), task_key)


def _reason_kind(reason):
    """把完整健康值原因归成一个「主因」，供异常工作台的筛选条使用。

    「顾问离职+花名册冲突+自购唯一命中」这种多条件串，按最严重的那个归类。
    排序原则：无法归属 > 顾问离职 > 花名册冲突 > 多顾问 > 收货人兜底 > 手机号脏。
    """
    s = str(reason or "")
    if "无法归属" in s:
        return "无法归属"
    if "顾问离职" in s:
        return "顾问离职"
    if "花名册冲突" in s:
        return "花名册冲突"
    if "多顾问" in s:
        return "多顾问"
    if "无法区分" in s:
        return "无法区分"
    if "收货人" in s:
        return "收货人兜底"
    if "手机号脏" in s:
        return "手机号脏"
    if "号码归属存疑" in s:
        return "号码归属存疑"
    return "其他"

# 产出列顺序：前 10 列 m00645 定死不变，末尾追加「健康值/健康值原因」（用户 m09677）。
OUTPUT_COLUMNS = [
    "健康顾问", "归属市场", "订单号", "商品名称", "订单创建时间",
    "买家姓名", "买家手机号", "订单抵用积分数", "商品实际成交金额", "购买属性",
    "健康值", "健康值原因",
]


# ---------------------------------------------------------------------------
# 纯函数（可单测）
# ---------------------------------------------------------------------------
def mask_phone(p):
    """手机号脱敏：前3位****后4位。"""
    p = (p or "").strip()
    if len(p) == 11:
        return p[:3] + "****" + p[-4:]
    return p


def trim_amount(v):
    """金额去尾零：9.90 -> 9.9，9.00 -> 9。"""
    if v is None:
        return "0"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "0"
    if f == int(f):
        return str(int(f))
    return f"{f:.1f}"


def clean_phone(v):
    """清洗手机号：去制表符/换行/空格，返回 (归一后手机号, 是否脏)。"""
    if v is None:
        return "", True
    s = str(v).strip()
    s = s.replace("\t", "").replace("\n", "").replace("\r", "").replace(" ", "")
    if len(s) != 11 or not s.isdigit():
        return s, True
    return s, False


def next_month_start(month):
    """YYYY-MM -> 下月 YYYY-MM-01 00:00:00。"""
    y, m = int(month[:4]), int(month[5:7])
    if m == 12:
        return f"{y + 1}-01-01 00:00:00"
    return f"{y}-{m + 1:02d}-01 00:00:00"


def parse_range(month):
    """把时间范围参数解析成 (start, end_exclusive, label)。

    接受两种形式：
    - "YYYY-MM"          单月（兼容旧接口）
    - "YYYY-MM~YYYY-MM"  自定义区间（起~止，闭区间）

    start 形如 "YYYY-MM-01 00:00:00"，end_exclusive 为终止月下月 1 号，
    label 直接回传原文用于写库（时间区间列）。
    """
    m = (month or "").strip()
    if not m:
        raise ValueError("时间范围为空")
    if "~" in m:
        parts = m.split("~")
        if len(parts) != 2:
            raise ValueError("时间范围格式应为 YYYY-MM~YYYY-MM")
        start_m = parts[0].strip()
        end_m = parts[1].strip()
        datetime.strptime(start_m, "%Y-%m")
        datetime.strptime(end_m, "%Y-%m")
        # 起止月顺序校验：end 不得早于 start
        if end_m < start_m:
            raise ValueError("结束月份早于开始月份")
        return f"{start_m}-01 00:00:00", next_month_start(end_m), m
    # 单月
    datetime.strptime(m, "%Y-%m")
    return f"{m}-01 00:00:00", next_month_start(m), m


# 健康值档位（b12 / m00549 定义；m09752 用户重新定义分值）
HEALTH_MANUAL = 100          # 人工干预
HEALTH_SELF_UNIQUE = 100     # 自购手机号唯一命中（未改）
HEALTH_CUSTOMER_UNIQUE = 85  # 顾客小票唯一命中：100 → 85（用户 m09752）
HEALTH_RECEIVER_FALLBACK = 90 # 收货人手机号兜底：85 → 90（用户 m09752，比顾客唯一还高）
HEALTH_MULTI_RECENT = 70     # 多顾问最近一单：80 → 70（用户 m09752，降为异常线）
HEALTH_CODE_AMBIGUOUS = 80   # 同市场同名无法区分（用户 m08858，未改）
HEALTH_ROSTER_CONFLICT = 70  # 花名册冲突（异常，未改）
HEALTH_PHONE_DIRTY = 65      # 手机号脏（异常，未改）
HEALTH_RESIGNED = 60         # 顾问离职无接手（异常，未改）
HEALTH_UNMATCHED = 0         # 无法归属：60 → 0（用户 m09752「完全无效」）
HEALTH_THRESHOLD = 70        # ≤70 标异常（用户 m09752 确认保持）

# 用户 m09752 在《健康值原因-重新定义.xlsx》①表填的「完整原因 → 新分值」，
# 作为**精确定义优先**；表里没列出的组合仍走原来的「取最低原子分」机制。
# 为什么需要它：用户给「顾问离职+自购唯一命中」定 65 分，高于离职原子 60 分，
# 单纯取最低算不出 65，所以完整原因的定义要能覆盖最低分机制。
_HEALTH_COMBO_DEFS = {
    "自购唯一命中": 100,
    "顾客小票唯一命中": 85,
    "收货人手机号兜底": 90,
    "多顾问最近一单": 70,
    "无法归属": 0,
    "顾问离职+自购唯一命中": 65,
    "顾问离职+顾客小票唯一命中": 60,
    "顾问离职+收货人手机号兜底": 60,
}
# key 用排序后的原因串，保证「A+B」与「B+A」都能命中，不受 flag 顺序影响
HEALTH_COMBO_SCORES = {
    "+".join(sorted(k.split("+"))): v for k, v in _HEALTH_COMBO_DEFS.items()
}


def _atomic_reason(label):
    """原因文字 → 原子名（去掉「花名册冲突（证据）」括号里的证据部分）。"""
    s = (label or "").strip()
    p = s.find("（")
    return s[:p].strip() if p > 0 else s


def merge_health(flags):
    """把多个已成立的降级条件合并成 (健康值, 原因)。

    flags 是 [(分数, 原因文字), ...]。
    - 若完整原因串命中用户 m09752/m09821 的精确定义 → 用定义分值（覆盖最低分机制）；
    - 未列组合：用户 m09821 推广规则「所有含自购的多条件组合统一=65」；
      （纯「自购唯一命中」单条件仍=100）
    - 其余取最低原子分（最严重档），原因全部保留用 `+` 连接（m00549）。
    """
    if not flags:
        return HEALTH_SELF_UNIQUE, "自购唯一命中"
    ordered = sorted(flags, key=lambda x: x[0])
    reason = "+".join(label for _, label in ordered)
    atoms = [_atomic_reason(label) for _, label in ordered]
    # 精确定义命中（key 用排序原子名，兼容带证据的原因文字与顺序差异）
    key = "+".join(sorted(atoms))
    if key in HEALTH_COMBO_SCORES:
        return HEALTH_COMBO_SCORES[key], reason
    # 推广规则：含「自购唯一命中」的多条件组合统一 65（用户 m09821）
    if len(atoms) > 1 and "自购唯一命中" in atoms:
        return 65, reason
    return ordered[0][0], reason


# ---------------------------------------------------------------------------
# 数据读取（一次拉进内存）
# ---------------------------------------------------------------------------
def _load_roster(cur):
    """dim_person（+dim_person_phone）-> ({手机号: [记录...]}, {姓名: 在职状态})。

    数据源自 2026-12-01 起从旧的 dim_roster 切到治理后的 dim_person：
    - 一人多号：经 dim_person_phone 展开，同一个人的多个号都指向同一份记录；
    - 冲突信息：带上是否冲突 / 待裁决冲突数 / 冲突原因（用于健康值 70 与异常说明）；
    - 在职状态缺失的人，status_by_name 里记空串，不参与"离职"降级判断。
    """
    roster = defaultdict(list)
    status_by_name = defaultdict(set)          # {姓名: {在职状态...}}，不再折叠成单值
    status_by_name_market = defaultdict(set)   # {(姓名,归属市场): {在职状态...}}，消歧用

    # 只有「仍未裁决」的冲突才算真冲突；用户已裁决过的一律不再降级
    # （同名多人里 112 条是用户确认"确实是两个人"，属已解决，不该报冲突）。
    conflict_cnt = defaultdict(int)
    conflict_txt = defaultdict(list)
    cur.execute(
        "SELECT 涉及人员ID, 冲突类型, 冲突详情 FROM dim_person_conflict "
        "WHERE 待裁决 = 1"
    )
    for r in cur.fetchall():
        pid = r["涉及人员ID"]
        conflict_cnt[pid] += 1
        if len(conflict_txt[pid]) < 2:
            conflict_txt[pid].append(
                "%s：%s" % (r["冲突类型"] or "", (r["冲突详情"] or "")[:120])
            )

    # 「号码归属存疑」（用户判"以主档为准"、无法确认辅助表那侧是否真错）单独标出来，
    # 命中的订单按冲突同档处理，但原因写明"号码归属存疑"，便于用户区分。
    doubt_txt = {}
    try:
        cur.execute(
            "SELECT 识别姓名, 原话 FROM cfg_person_decision "
            "WHERE 置信度 = '疑似' AND 规则类型 = '号码归属'"
        )
        for r in cur.fetchall():
            nm = (r["识别姓名"] or "").strip()
            if nm:
                doubt_txt[nm] = "号码归属存疑：" + (r["原话"] or "")[:100]
    except Exception:
        doubt_txt = {}

    cur.execute(
        "SELECT p.id, p.员工姓名, p.所在部门, p.归属市场, p.岗位编码, p.门店编码, p.岗位角色, "
        "       p.在职状态, ph.手机号 "
        "FROM dim_person p LEFT JOIN dim_person_phone ph ON ph.人员ID = p.id"
    )
    for r in cur.fetchall():
        name = (r["员工姓名"] or "").strip()
        if name:
            st = (r["在职状态"] or "").strip()
            # 保留同名者的全部状态，并按市场细分，交给 _ticket_advisor_resigned 处理。
            # 不再「只要有一条在职就算在职」——那会漏掉同名的离职顾问。
            status_by_name[name].add(st)
            status_by_name_market[(name, (r["归属市场"] or "").strip())].add(st)
        p, dirty = clean_phone(r["手机号"])
        if dirty:
            continue
        pid = r["id"]
        reasons = list(conflict_txt.get(pid, []))
        if name in doubt_txt:
            reasons.append(doubt_txt[name])
        roster[p].append({
            "姓名": r["员工姓名"], "部门": r["所在部门"], "市场": r["归属市场"],
            "编码": r["岗位编码"], "门店编码": r["门店编码"], "角色": r["岗位角色"],
            "在职状态": r["在职状态"],
            "是否冲突": 1 if reasons else 0,
            "冲突原因": "；".join(reasons),
            "人员ID": pid,
        })
    return roster, status_by_name, status_by_name_market


def _load_ticket_alias(cur):
    """cfg_person_decision[小票别名] -> {小票上的名字: 主档标准名}。

    用户 m07356 指令：小票上的数字后缀名（余秀英1/4/5、毛仙英1/2/4）也算别名，
    分析时统一显示主名；否则顾问离职状态按小票名查主档会查不到。
    """
    amap = {}
    try:
        cur.execute(
            "SELECT 识别姓名, 目标值 FROM cfg_person_decision WHERE 规则类型='小票别名'"
        )
        for r in cur.fetchall():
            a = (r["识别姓名"] or "").strip()
            b = (r["目标值"] or "").strip()
            if a and b:
                amap[a] = b
    except Exception:
        amap = {}
    return amap


def _load_ticket(cur, alias=None):
    """dim_ticket -> {手机号: [记录...]}，只收 11 位干净手机号。

    alias: 小票别名映射（_load_ticket_alias），把顾问名归一到主档标准名。
    """
    if alias is None:
        alias = _load_ticket_alias(cur)
    ticket = defaultdict(list)
    cur.execute(
        "SELECT 消费者手机号, 健康顾问, 健康顾问编码, 门店编码, 归属市场, 提单时间 "
        "FROM dim_ticket"
    )
    for r in cur.fetchall():
        p, dirty = clean_phone(r["消费者手机号"])
        if dirty:
            continue
        advisor = (r["健康顾问"] or "").strip()
        advisor = alias.get(advisor, advisor)
        ticket[p].append({
            "顾问": advisor, "市场": r["归属市场"],
            "顾问编码": (r.get("健康顾问编码") or "").strip(),
            "门店编码": (r.get("门店编码") or "").strip(),
            "提单时间": r["提单时间"],
        })
    return ticket


def _load_override(cur):
    """log_manual_override -> {订单号: {顾问, 市场, 属性}}（同订单多条取最后一条）。

    人工干预只锁"订单号→顾问"这一对（m00545 用户定死），但为了重跑时不丢失
    归属市场 / 购买属性，这里把改前上下文一并带上（改前市场为空的旧记录，
    回落到 dws_order_matched 里已有的市场）。
    """
    cur.execute(
        "SELECT o.订单号, o.新顾问, o.改前市场, o.改前购买属性, "
        "       m.归属市场 AS 现市场, m.购买属性 AS 现属性 "
        "FROM log_manual_override o "
        "LEFT JOIN dws_order_matched m ON m.订单号 = o.订单号 "
        "ORDER BY o.id"
    )
    ov = {}
    for r in cur.fetchall():
        market = (r["改前市场"] or "").strip() or (r["现市场"] or "").strip()
        purchase = (r["改前购买属性"] or "").strip() or (r["现属性"] or "").strip()
        ov[r["订单号"]] = {
            "顾问": r["新顾问"] or "",
            "市场": market,
            "属性": purchase,
        }
    return ov


def _pick_roster(matched):
    """花名册多记录时：在职优先，否则取第一条。"""
    for m in matched:
        if m["在职状态"] == "在职":
            return m
    return matched[0]


def _disambiguate_ticket_record(rec, roster_by_name):
    """按 P 码 → 门店编码对「同市场同名」的多条主档记录消歧（2026-12-06 检查报告）。

    背景：李敏(上海)、王娟(上海) 各有 2 人在同一市场，票面自带「健康顾问编码(P码)」
    和「门店编码」，100% 有值，可精确定位到某一条主档记录。
    - 一级：票面 P码 命中主档 岗位编码 → 唯一则采用。
    - 二级：票面 门店编码 命中主档 门店编码 → 唯一则采用。
    - 都不唯一（如同店同码的李萍两条）→ 返回 None，由调用方记「无法区分」80分，
      绝不取第一条、不按姓名猜（用户 m08858：李萍两个真人保留）。

    rec 需带 顾问编码/门店编码 字段（来自 _load_ticket）。
    roster_by_name: {姓名: [主档记录...]}，记录需带 编码/门店编码/姓名/市场/在职状态。
    """
    name = (rec.get("顾问") or "").strip()
    sibs = roster_by_name.get(name, [])
    # roster 是按手机号建索引的：同一人多个号会出现多条记录。
    # 必须先按 人员ID 去重，否则「一人多号」会被误判成「同名多人」。
    seen_pid = set()
    uniq = []
    for r in sibs:
        pid = r.get("人员ID")
        key = pid if pid else ("name", r.get("编码"), r.get("门店编码"), r.get("市场"))
        if key in seen_pid:
            continue
        seen_pid.add(key)
        uniq.append(r)
    sibs = uniq
    if len(sibs) <= 1:
        return sibs[0] if sibs else None
    code = (rec.get("顾问编码") or "").strip()
    store = (rec.get("门店编码") or "").strip()

    def uniq(rows):
        return rows[0] if len(rows) == 1 else None

    # 一级：P码（岗位编码）
    if code:
        hit = uniq([r for r in sibs if (r.get("编码") or "").strip() == code])
        if hit:
            return hit
    # 二级：门店编码
    if store:
        hit = uniq([r for r in sibs if (r.get("门店编码") or "").strip() == store])
        if hit:
            return hit
    return None   # 同店同码/多码命中多人 → 无法区分


def _customer_roster_rec(hit, rec, roster_by_name):
    """顾客单定位到的主档记录（与市场消歧同一口径）。
    - 有消歧 hit → 用它；
    - 无 hit 但主档该姓名只有 1 人 → 用该人；
    - 同名多人无法消歧 → None（不猜）。
    归属市场与「人员编码」都从这条记录取，保证二者一致。
    """
    src = hit
    if src is None:
        sibs = roster_by_name.get((rec.get("顾问") or "").strip(), [])
        pids = set(r.get("人员ID") for r in sibs if r.get("人员ID"))
        pool = pids or set(range(len(sibs)))
        if len(pool) == 1 and sibs:
            src = sibs[0]
    return src


def _customer_market(hit, rec, roster_by_name):
    """顾客单归属市场（2026-12-06 用户拍板：统一按主档市场）。

    - 有消歧后的主档记录 → 用主档归属市场；
    - 无消歧但主档该姓名只有 1 人 → 用该人市场；
    - 同名多人无法消歧 → 用票面小票市场兜底（不猜）。
    小票市场本身是历史事实，不改写库里数据。
    """
    src = _customer_roster_rec(hit, rec, roster_by_name)
    mk = (src.get("市场") or "").strip() if src else ""
    return mk or (rec.get("市场") or "").strip()


def _roster_code(rec):
    """从主档记录取人员编码；没有则返回空串。"""
    return (rec.get("编码") or "").strip() if rec else ""


def _ticket_advisor_resigned(name, market, status_by_name, status_by_name_market=None,
                             hit=None):
    """判断小票顾问是否已离职。

    背景（2026-12-06 检查报告）：旧实现 `status_by_name` 一个名字只存一个状态，
    且「只要有一条在职就算在职」。114 个同名组里，同名的离职顾问会被判成在职，
    直接少扣「顾问离职 60 分」。

    规则（按可信度从高到低）：
    1. hit 唯一命中（票面 P码/门店码已把同名人收敛到 1 条主档记录）→ 直接用这条
       记录的「在职状态」。这是最准的：2026-12-06 实测 8113 张票因为「同名里有
       一个离职」被误扣 60 分，而票面编码其实精确指向在职的那个人
       （吴杭英 2362 票、朱月华 1125 票、王娟 529 票、胡艳 565 票…）。
    2. hit 为空/状态为空 → 回落姓名口径：姓名只有一个状态就直接用；
       同名多状态则「有离职即判离职」（宁可多提示不可漏判）。
    说明：检查报告实测 90 人「小票市场≠主档市场」，所以 (姓名,市场) 并不能
    可靠消歧，市场只作辅助证据，不单独作为「在职」的豁免依据。
    """
    if hit is not None:
        st = (hit.get("在职状态") or "").strip()
        if st in ("在职", "离职"):
            return st == "离职"
    name = (name or "").strip()
    statuses = set(status_by_name.get(name, set()))
    if len(statuses) == 1:
        return next(iter(statuses)) == "离职"
    # 无该姓名记录 → 不判离职；同名多状态 → 有离职即降级
    if not statuses:
        return False
    return "离职" in statuses


def _display_market(market, dept):
    """职能部门（归属市场=职能部门）显示真实部门名，不新增列。

    归属市场列对市场岗仍是标准市场名（用于汇总）；但职能部门（生产中心/品牌部/
    用户运营部…）在映射表里统一归「职能部门」（原「非市场」，2026-12-03 改名），
    订单上只写「职能部门」用户看不出到底哪个部门买的。按用户 2026-12-02 决定：
    这种情况直接显示部门名。
    """
    m = (market or "").strip()
    d = (dept or "").strip()
    if m in ("非市场", "职能部门"):   # 兼容历史值
        return d or m
    if not m and d:
        return d
    return m


def _build_row(o, order_no, consultant, market, purchase, health, reason,
               manual, code=""):
    """构造 ads_analysis_result 一行（dict）。

    ADS 层不脱敏：手机号存清洗后的完整值、金额存原始值；
    脱敏在「数据分发」步骤才做。
    """
    buyer_phone, _ = clean_phone(o["买家手机号"])
    return {
        "订单号": order_no,
        "健康顾问": consultant,
        "归属市场": market,
        "购买属性": purchase,
        "健康值": health,
        # 冲突详情带完整证据链，可能很长；库里 健康值原因 已加宽到 varchar(1024)，
        # 这里再兜一次底，避免极端情况下 (1406, Data too long) 让整批分析失败。
        "健康值原因": (reason or "")[:1000],
        "是否人工干预": manual,
        "买家姓名": o["买家姓名"] or "",
        "人员编码": code,
        "买家手机号": buyer_phone,
        "商品数量": o["商品数量"] or "",
        "订单创建时间": o["订单创建时间"],
        "订单成交金额": o["商品实际成交金额"],
        "商品名称": o["商品名称"] or "",
        "订单抵用积分数": o["订单抵用积分数"] or 0,
    }


# ---------------------------------------------------------------------------
# 分析：积分加钱购
# ---------------------------------------------------------------------------
def _run_jfqjg(cur, range_arg, roster, ticket, override, status_by_name=None,
               status_by_name_market=None, on_step=None):
    """积分加钱购：过滤→清洗→匹配→打分。

    range_arg 为时间范围字符串（"YYYY-MM" 或 "YYYY-MM~YYYY-MM"）。
    status_by_name / status_by_name_market 用于小票命中后判断顾问是否已离职，
    都是 set 值：前者按姓名、后者按 (姓名,归属市场) 收集同名者的全部状态，
    交给 _ticket_advisor_resigned 消歧，避免同名在职者盖掉离职者。
    on_step(步骤名, 进度%)：可选，用于把进度实时写进 analysis_batch 供前端轮询。
    返回 (results, stats, dwd_rows)：
    - results：ADS 层结果行（不脱敏）
    - stats：统计
    - dwd_rows：DWD 层（过滤后 + 手机号清洗）的行，逐条写 dwd_order_cleaned
    """
    status_by_name = status_by_name or {}
    status_by_name_market = status_by_name_market or {}
    step = on_step or (lambda *a, **k: None)

    # 姓名 → 部门：自购从命中记录直接取；顾客（小票命中）按顾问姓名在这里回查，
    # 供 _display_market 把「非市场」替换成真实部门名（2026-12-02 用户决定）。
    dept_by_name = {}
    roster_by_name = defaultdict(list)   # 同市场同名消歧用（P码→门店码）
    for recs in roster.values():
        for rec in recs:
            nm = (rec.get("姓名") or "").strip()
            dp = (rec.get("部门") or "").strip()
            if nm and dp and nm not in dept_by_name:
                dept_by_name[nm] = dp
            if nm:
                roster_by_name[nm].append(rec)

    start, end_exclusive, label = parse_range(range_arg)
    step("读取订单", 15)
    cur.execute(
        """
        SELECT o.订单号, o.商品名称, o.订单状态, o.订单创建时间,
               o.买家姓名, o.买家手机号, o.收货人提货人, o.收货人手机号,
               o.订单抵用积分数, o.商品实际成交金额, o.商品数量,
               d.一级分类
        FROM ods_youzan_order o
        JOIN dim_goods_dict d ON o.商品名称 = d.商品名称
        WHERE d.一级分类 = '积分加钱购'
          AND o.订单状态 != '已关闭'
          AND o.订单创建时间 >= %s
          AND o.订单创建时间 < %s
        """,
        (start, end_exclusive),
    )
    orders = cur.fetchall()

    # 问题3：字典里查不到商品名 → 这些订单会被 JOIN 静默丢弃。
    # 单独统计出来，写进运行历史，避免"漏单无感知"。
    cur.execute(
        """
        SELECT COUNT(*) AS cnt FROM ods_youzan_order o
        LEFT JOIN dim_goods_dict d ON o.商品名称 = d.商品名称
        WHERE d.商品名称 IS NULL
          AND o.订单状态 != '已关闭'
          AND o.订单创建时间 >= %s
          AND o.订单创建时间 < %s
        """,
        (start, end_exclusive),
    )
    unmatched_goods = int(cur.fetchone()["cnt"] or 0)

    results = []
    dwd_rows = []
    stats = {"总数": len(orders), "自购": 0, "顾客": 0, "异常": 0,
             "无法归属": 0, "商品未识别": unmatched_goods}

    for o in orders:
        order_no = o["订单号"]
        buyer, buyer_dirty = clean_phone(o["买家手机号"])
        receiver, receiver_dirty = clean_phone(o["收货人手机号"])
        phone_dirty = buyer_dirty or receiver_dirty

        # DWD 层：过滤后的订单 + 清洗后的手机号（不脱敏，脱敏留给分发）
        dwd_rows.append({
            "订单号": order_no,
            "商品名称": o["商品名称"] or "",
            "订单状态": o["订单状态"],
            "订单创建时间": o["订单创建时间"],
            "买家姓名": o["买家姓名"] or "",
            "买家手机号": buyer,
            "收货人提货人": o["收货人提货人"] or "",
            "收货人手机号": receiver,
            "订单抵用积分数": o["订单抵用积分数"] or 0,
            "商品实际成交金额": o["商品实际成交金额"],
            "一级分类": o["一级分类"],
            "手机号是否脏": 1 if phone_dirty else 0,
        })

        # 人工干预优先（问题1修复：保留改前的归属市场 / 购买属性，不再清空）
        if order_no in override:
            ov = override[order_no]
            consultant = ov["顾问"]
            market = _display_market(ov["市场"], dept_by_name.get((consultant or "").strip(), ""))
            purchase = ov["属性"] or "自购"
            results.append(_build_row(o, order_no, consultant, market, purchase,
                                      HEALTH_MANUAL, "人工干预", 1))
            stats["自购" if purchase == "自购" else "顾客"] += 1
            continue

        # 自购判定：买家优先，收货人兜底
        buyer_roster = roster.get(buyer, [])
        receiver_roster = roster.get(receiver, [])
        source = None
        matched = None
        if buyer_roster:
            source = "买家"
            matched = buyer_roster
        elif receiver_roster:
            source = "收货人"
            matched = receiver_roster

        if matched:
            conflict = len(matched) > 1 or any(m["是否冲突"] for m in matched)
            rec = _pick_roster(matched)
            consultant = rec["姓名"]
            # 归属市场优先取治理后的「归属市场」，为空才回落部门
            raw_market = (rec.get("市场") or "").strip() or rec["部门"]
            market = _display_market(raw_market, rec.get("部门"))
            code = rec["编码"]
            is_resigned = rec["在职状态"] == "离职"

            # 问题2修复：多种降级条件同时成立时取最低分（最严重），
            # 原因全部合并保留（用户要求「提醒时要加冲突原因」）。
            # 旧逻辑是 if/elif 只取一个，"既离职又冲突"会被冲突(70)盖住离职(60)。
            flags = []
            if conflict:
                # 用户 m03519：不能只写「花名册冲突」四个字，要带具体证据
                detail = (rec.get("冲突原因") or "").strip()
                flags.append((HEALTH_ROSTER_CONFLICT,
                              "花名册冲突（%s）" % detail if detail else "花名册冲突"))
            if is_resigned:
                flags.append((HEALTH_RESIGNED, "顾问离职"))
            if source == "收货人":
                flags.append((HEALTH_RECEIVER_FALLBACK, "收货人手机号兜底"))
            else:
                flags.append((HEALTH_SELF_UNIQUE, "自购唯一命中"))
            # 手机号脏：命中所用那一侧的手机号本身不干净
            if (buyer_dirty and source == "买家") or (receiver_dirty and source == "收货人"):
                flags.append((HEALTH_PHONE_DIRTY, "手机号脏"))

            health, reason = merge_health(flags)

            results.append(_build_row(o, order_no, consultant, market, "自购",
                                      health, reason, 0, code))
            stats["自购"] += 1
            if health <= HEALTH_THRESHOLD:
                stats["异常"] += 1
            continue

        # 顾客判定：小票（买家优先，收货人兜底）
        buyer_ticket = ticket.get(buyer, [])
        receiver_ticket = ticket.get(receiver, [])
        t = buyer_ticket if buyer_ticket else receiver_ticket
        if t:
            if len(set(x["顾问"] for x in t)) > 1:
                t_sorted = sorted(t, key=lambda x: str(x["提单时间"]), reverse=True)
                rec = t_sorted[0]
                flags = [(HEALTH_MULTI_RECENT, "多顾问最近一单")]
            else:
                rec = t[0]
                flags = [(HEALTH_CUSTOMER_UNIQUE, "顾客小票唯一命中")]
            # 2026-12-06：同市场同名二级消歧（P码→门店码）。
            # 主档里同名人>1 时，用票面编码定位到唯一一条；P码+门店码都指向多人
            # （如同店同码的李萍）→ 落「无法区分」80分，不猜、不取第一条。
            hit = _disambiguate_ticket_record(rec, roster_by_name)
            # 同样按人员ID去重后再判断是不是真的「同名多人」
            _sibs = roster_by_name.get((rec.get("顾问") or "").strip(), [])
            _pids = set(r.get("人员ID") for r in _sibs if r.get("人员ID"))
            _n_people = len(_pids) if _pids else len(_sibs)
            if hit is None and _n_people > 1:
                flags.append((HEALTH_CODE_AMBIGUOUS,
                              "同市场同名无法区分（P码%s/门店%s均指向多人）" %
                              (rec.get("顾问编码") or "空", rec.get("门店编码") or "空")))
                consultant = (rec["顾问"] or "").strip()
                cvm = _display_market(_customer_market(hit, rec, roster_by_name),
                                      dept_by_name.get(consultant, ""))
                # 人员编码：与市场同口径，优先从消歧到的主档记录取（用户 m09535：有编码却没显示）
                _cust_rec = _customer_roster_rec(hit, rec, roster_by_name)
                _code = _roster_code(_cust_rec)
                health, reason = merge_health(flags)
                results.append(_build_row(o, order_no, consultant, cvm, "顾客",
                                          health, reason, 0, _code))
                stats["顾客"] += 1
                if health <= HEALTH_THRESHOLD:
                    stats["异常"] += 1
                continue
            # hit 唯一命中时不必改顾问名（票面已是标准名）；离职判定直接用命中的
            # 那条主档记录的状态——按姓名保守口径会把「同名在职者」的票也算成离职。
            # 无法区分（hit 为空）时已在上面按 80 分单独处理，不会走到这里。
            if _ticket_advisor_resigned(rec["顾问"], rec["市场"],
                                        status_by_name, status_by_name_market,
                                        hit=hit):
                flags.append((HEALTH_RESIGNED, "顾问离职"))
            if (not buyer_ticket) and receiver_dirty:
                flags.append((HEALTH_PHONE_DIRTY, "手机号脏"))
            health, reason = merge_health(flags)
            consultant = (rec["顾问"] or "").strip()
            cvm = _display_market(_customer_market(hit, rec, roster_by_name),
                                  dept_by_name.get(consultant, ""))
            _cust_rec = _customer_roster_rec(hit, rec, roster_by_name)
            _code = _roster_code(_cust_rec)
            results.append(_build_row(o, order_no, rec["顾问"], cvm, "顾客",
                                      health, reason, 0, _code))
            stats["顾客"] += 1
            if health <= HEALTH_THRESHOLD:
                stats["异常"] += 1
        else:
            results.append(_build_row(o, order_no, "", "", "",
                                      HEALTH_UNMATCHED, "无法归属", 0))
            stats["无法归属"] += 1
            stats["异常"] += 1

    step("匹配完成", 70)
    return results, stats, dwd_rows


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------
@bp.route("/analysis/tasks", methods=["GET"])
def list_tasks():
    """分析任务清单。"""
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            # 幂等 seed：内置任务键确保分析清单里始终可见（DB 驱动但自愈）
            for key, name in (("qwkh", "企微客户添加"), ("okrel", "一键关系")):
                cur.execute("SELECT id FROM analysis WHERE 任务键=%s", (key,))
                if not cur.fetchone():
                    cur.execute("INSERT INTO analysis (任务键,名称,是否启用) VALUES (%s,%s,1)",
                                (key, name))
                    conn.commit()
            cur.execute("SELECT * FROM analysis ORDER BY id")
            rows = cur.fetchall()
        return jsonify({"ok": True, "data": [_json_row(r) for r in rows]})
    finally:
        conn.close()


@bp.route("/analysis/run", methods=["POST"])
def run_analysis():
    """运行一个分析任务。JSON: {task_key, month, operator?}。

    month 支持 "YYYY-MM" 或 "YYYY-MM~YYYY-MM"。
    每次调用 = 一个批次（analysis_batch），进度/步骤/耗时/失败都留痕，
    前端用 GET /analysis/progress?batch=... 轮询。
    """
    data = request.get_json(force=True, silent=True) or {}
    task_key = (data.get("task_key") or "").strip()
    month = (data.get("month") or "").strip()
    operator = (data.get("operator") or "").strip() or "管理员"
    if not task_key or not month:
        return jsonify({"ok": False, "msg": "缺少 task_key 或 month"}), 400

    try:
        start, end_exclusive, label = parse_range(month)
    except ValueError as e:
        return jsonify({"ok": False, "msg": f"month 格式错误：{e}"}), 400

    if task_key != "jfqjg":
        return jsonify({"ok": False, "msg": f"任务 {task_key} 尚未实现"}), 400

    batch_no = _new_batch_no(task_key)
    t0 = time.time()

    # 批次与进度用独立连接（autocommit），否则主事务未提交前前端轮询看不到进度
    pconn = get_mw_connection()
    pconn.autocommit(True)
    pcur = pconn.cursor()

    def progress(step, pct, status="运行中", extra=None):
        """把进度写进 analysis_batch（前端轮询这个）。"""
        try:
            pcur.execute(
                "UPDATE analysis_batch SET 当前步骤=%s, 进度=%s, 状态=%s, 耗时秒=%s WHERE 批次号=%s",
                (step, max(0, min(100, int(pct))), status, int(time.time() - t0), batch_no))
            if extra:
                cols = ",".join("%s=%%s" % k for k in extra)
                pcur.execute("UPDATE analysis_batch SET " + cols + " WHERE 批次号=%s",
                             tuple(extra.values()) + (batch_no,))
        except Exception:
            pass  # 进度写不进去不能影响分析本身

    try:
        pcur.execute(
            "INSERT INTO analysis_batch (批次号,任务ID,时间区间,开始时间,状态,当前步骤,进度,触发人)"
            " VALUES (%s,%s,%s,NOW(),'运行中','启动',2,%s)",
            (batch_no, task_key, label, operator))
    except Exception as e:
        pcur.close()
        pconn.close()
        return jsonify({"ok": False, "msg": f"创建批次失败：{e}"}), 500

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            progress("源数据体检", 5)

            # 源数据体检：确认关键表存在
            for t in ("ods_youzan_order", "dim_goods_dict", "dim_person", "dim_person_phone",
                      "dim_ticket"):
                cur.execute(
                    "SELECT COUNT(*) AS cnt FROM information_schema.tables "
                    "WHERE table_schema='memberworkbench' AND table_name=%s", (t,))
                if cur.fetchone()["cnt"] == 0:
                    raise RuntimeError(f"源表 {t} 不存在")

            # 规则快照：把这次用的花名册/字典/判断规则版本记下来，事后可复现
            progress("加载规则", 10)
            cur.execute("SELECT COUNT(*) c FROM dim_person")
            n_person = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) c FROM dim_goods_dict")
            n_goods = int(cur.fetchone()["c"])
            cur.execute("SELECT COUNT(*) c FROM cfg_person_decision")
            n_rule = int(cur.fetchone()["c"])
            snapshot = f"花名册{n_person}人/字典{n_goods}行/判断{n_rule}条"

            roster, status_by_name, status_by_name_market = _load_roster(cur)
            ticket = _load_ticket(cur)
            override = _load_override(cur)

            results, stats, dwd_rows = _run_jfqjg(
                cur, month, roster, ticket, override, status_by_name, status_by_name_market,
                on_step=progress)

            progress("清洗入库", 75)
            # DWD 层：先删同区间旧数据，再写清洗后明细
            cur.execute(
                "DELETE FROM dwd_order_cleaned "
                "WHERE 订单创建时间 >= %s AND 订单创建时间 < %s",
                (start, end_exclusive))
            for d in dwd_rows:
                cur.execute(
                    "INSERT INTO dwd_order_cleaned "
                    "(订单号, 商品名称, 订单状态, 订单创建时间, 买家姓名, 买家手机号, "
                    " 收货人提货人, 收货人手机号, 订单抵用积分数, 商品实际成交金额, "
                    " 一级分类, 手机号是否脏) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (d["订单号"], d["商品名称"], d["订单状态"], d["订单创建时间"],
                     d["买家姓名"], d["买家手机号"], d["收货人提货人"],
                     d["收货人手机号"], d["订单抵用积分数"],
                     d["商品实际成交金额"], d["一级分类"], d["手机号是否脏"]))

            progress("写入结果", 88)
            # ADS 层：订单号唯一 —— 一个订单永远只有一条当前结论。
            # 不再按「任务+区间」删旧，改为按订单号 upsert：重复跑同一批订单只会更新，
            # 不会在不同区间下各存一份（这是之前「114 单存两遍」的根因）。
            for r in results:
                cur.execute(
                    "INSERT INTO ads_analysis_result "
                    "(任务ID, 批次号, 时间区间, 健康值, 健康值原因, 是否人工干预, 订单号, "
                    " 健康顾问, 归属市场, 购买属性, 买家姓名, 人员编码, 买家手机号, 商品数量, "
                    " 订单创建时间, 订单成交金额, 商品名称, 订单抵用积分数) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                    "ON DUPLICATE KEY UPDATE "
                    "任务ID=VALUES(任务ID), 批次号=VALUES(批次号), 时间区间=VALUES(时间区间), "
                    "健康值=VALUES(健康值), 健康值原因=VALUES(健康值原因), "
                    "是否人工干预=VALUES(是否人工干预), 健康顾问=VALUES(健康顾问), "
                    "归属市场=VALUES(归属市场), 购买属性=VALUES(购买属性), "
                    "买家姓名=VALUES(买家姓名), 人员编码=VALUES(人员编码), "
                    "买家手机号=VALUES(买家手机号), 商品数量=VALUES(商品数量), "
                    "订单创建时间=VALUES(订单创建时间), 订单成交金额=VALUES(订单成交金额), "
                    "商品名称=VALUES(商品名称), 订单抵用积分数=VALUES(订单抵用积分数)",
                    (task_key, batch_no, label, r["健康值"], r["健康值原因"], r["是否人工干预"],
                     r["订单号"], r["健康顾问"], r["归属市场"], r["购买属性"],
                     r["买家姓名"], r["人员编码"], r["买家手机号"], r["商品数量"],
                     r["订单创建时间"], r["订单成交金额"], r["商品名称"],
                     r["订单抵用积分数"]))

            # 同步写 dws_order_matched（订单号唯一，upsert）
            for r in results:
                cur.execute(
                    "INSERT INTO dws_order_matched "
                    "(订单号, 健康顾问, 归属市场, 购买属性, 健康值, 健康值原因, 是否人工干预) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s) "
                    "ON DUPLICATE KEY UPDATE "
                    "健康顾问=VALUES(健康顾问), 归属市场=VALUES(归属市场), "
                    "购买属性=VALUES(购买属性), 健康值=VALUES(健康值), "
                    "健康值原因=VALUES(健康值原因), 是否人工干预=VALUES(是否人工干预)",
                    (r["订单号"], r["健康顾问"], r["归属市场"], r["购买属性"],
                     r["健康值"], r["健康值原因"], r["是否人工干预"]))

            # 清理「本次区间内、但这一批没产出的」陈旧结论：
            # 订单已经从 ODS 里消失（退货/撤销/商品改分类），旧结论不能留在库里斯混。
            # 只动本区间 + 本任务，且排除本批次已写的行，不影响其他区间与其他任务。
            cur.execute(
                "DELETE FROM ads_analysis_result "
                "WHERE 任务ID=%s AND 批次号<>%s "
                "  AND 订单创建时间 >= %s AND 订单创建时间 < %s",
                (task_key, batch_no, start, end_exclusive))
            stale_deleted = cur.rowcount

            # 更新最后运行时间
            cur.execute(
                "UPDATE analysis SET 最后运行时间=NOW() WHERE 任务键=%s", (task_key,))

        conn.commit()

        elapsed = int(time.time() - t0)
        # 运行历史（成功）
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO analysis_run_log "
                "(任务ID, 批次号, 时间区间, 开始时间, 结束时间, 耗时秒, 订单总数, 自购, 顾客, "
                " 异常, 无法归属, 商品未识别, 状态, 当前步骤, 进度) "
                "VALUES (%s,%s,%s,%s,NOW(),%s,%s,%s,%s,%s,%s,%s,'成功','完成',100)",
                (task_key, batch_no, label, datetime.fromtimestamp(t0), elapsed,
                 stats.get("总数", 0), stats.get("自购", 0), stats.get("顾客", 0),
                 stats.get("异常", 0), stats.get("无法归属", 0), stats.get("商品未识别", 0)))
        conn.commit()

        progress("完成", 100, "成功", {
            "结束时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "订单总数": stats.get("总数", 0),
            "异常数": stats.get("异常", 0),
            "规则快照": snapshot,
        })

        return jsonify({"ok": True, "data": {
            "stats": stats, "rows": len(results), "batch_no": batch_no,
            "elapsed_sec": elapsed, "snapshot": snapshot,
            "stale_deleted": stale_deleted}})

    except Exception as e:
        conn.rollback()
        err = str(e)[:1000]
        elapsed = int(time.time() - t0)
        # 失败也必须留痕 —— 之前只在成功路径写日志，失败从运行历史里彻底消失
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO analysis_run_log "
                    "(任务ID, 批次号, 时间区间, 开始时间, 结束时间, 耗时秒, 状态, 当前步骤, "
                    " 进度, 错误信息) "
                    "VALUES (%s,%s,%s,%s,NOW(),%s,'失败','失败',0,%s)",
                    (task_key, batch_no, label, datetime.fromtimestamp(t0), elapsed, err))
            conn.commit()
        except Exception:
            pass
        progress("失败", 0, "失败", {"错误信息": err,
                                    "结束时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
        return jsonify({"ok": False, "msg": err, "batch_no": batch_no}), 500
    finally:
        conn.close()
        try:
            pcur.close()
            pconn.close()
        except Exception:
            pass


@bp.route("/analysis/result", methods=["GET"])
def get_result():
    """查询结果。query: task_key(必填), month 或 batch（二选一）

    - month="YYYY-MM" / "YYYY-MM~YYYY-MM"：按订单创建时间落在该区间查当前结论。
      （结果表已改成订单号唯一，不能再按「时间区间」列过滤，那列只是"最后碰它的批次区间"）
    - batch="批次号"：查这一批跑了哪些订单
    """
    task_key = (request.args.get("task_key") or "").strip()
    month = (request.args.get("month") or "").strip()
    batch = (request.args.get("batch") or "").strip()
    if not task_key:
        return jsonify({"ok": False, "msg": "缺少 task_key"}), 400
    if not month and not batch:
        return jsonify({"ok": False, "msg": "缺少 month 或 batch"}), 400

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            if batch:
                cur.execute(
                    "SELECT * FROM ads_analysis_result "
                    "WHERE 任务ID=%s AND 批次号=%s ORDER BY 健康值 DESC, 订单号",
                    (task_key, batch))
            else:
                try:
                    start, end_exclusive, _label = parse_range(month)
                except ValueError as e:
                    return jsonify({"ok": False, "msg": f"month 格式错误：{e}"}), 400
                cur.execute(
                    "SELECT * FROM ads_analysis_result "
                    "WHERE 任务ID=%s AND 订单创建时间 >= %s AND 订单创建时间 < %s "
                    "ORDER BY 健康值 DESC, 订单号",
                    (task_key, start, end_exclusive))
            rows = cur.fetchall()
        return jsonify({"ok": True, "data": [_json_row(r) for r in rows], "total": len(rows)})
    finally:
        conn.close()


def _json_row(row):
    """把一行 dict 里的 datetime/date 转成本地时间字符串。

    Flask 默认会把 datetime 序列化成 RFC822 的 GMT 串（"Tue, 01 Dec 2026 16:42:09 GMT"），
    浏览器 new Date() 会按 +8 时区再转一次，界面上就变成 00:42 —— 比真实时间晚了 8 小时。
    这里统一输出本机时区的 "YYYY-MM-DD HH:MM:SS"。
    """
    if not row:
        return row
    out = {}
    for k, v in row.items():
        if isinstance(v, datetime):
            out[k] = v.strftime("%Y-%m-%d %H:%M:%S")
        elif isinstance(v, date):
            out[k] = v.strftime("%Y-%m-%d")
        else:
            out[k] = v
    return out


@bp.route("/analysis/progress", methods=["GET"])
def get_progress():
    """查批次进度（前端轮询）。query: batch（批次号）或 latest=1&task_key=..."""
    batch = (request.args.get("batch") or "").strip()
    task_key = (request.args.get("task_key") or "").strip()

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            if batch:
                cur.execute("SELECT * FROM analysis_batch WHERE 批次号=%s", (batch,))
                row = cur.fetchone()
            else:
                cur.execute("SELECT * FROM analysis_batch "
                            "WHERE 任务ID=%s ORDER BY id DESC LIMIT 1", (task_key,))
                row = cur.fetchone()
        if not row:
            return jsonify({"ok": False, "msg": "批次不存在"}), 404
        return jsonify({"ok": True, "data": _json_row(row)})
    finally:
        conn.close()


@bp.route("/analysis/batches", methods=["GET"])
def list_batches():
    """批次列表（运行历史，可点开看详情）。query: task_key(可选), limit"""
    task_key = (request.args.get("task_key") or "").strip()
    try:
        limit = min(int(request.args.get("limit", 50)), 200)
    except ValueError:
        limit = 50

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            if task_key:
                cur.execute("SELECT * FROM analysis_batch WHERE 任务ID=%s "
                            "ORDER BY id DESC LIMIT %s", (task_key, limit))
            else:
                cur.execute("SELECT * FROM analysis_batch ORDER BY id DESC LIMIT %s", (limit,))
            rows = cur.fetchall()
        return jsonify({"ok": True, "data": [_json_row(r) for r in rows]})
    finally:
        conn.close()


@bp.route("/analysis/exceptions", methods=["GET"])
def list_exceptions():
    """异常工作台：全库所有 ≤70 分订单（订单号唯一，不按任务/区间组织）。

    query: 可选 market / consultant / reason / limit
    返回 {rows, total, by_reason, by_market}，前端用来做筛选条。
    """
    market = (request.args.get("market") or "").strip()
    consultant = (request.args.get("consultant") or "").strip()
    reason = (request.args.get("reason") or "").strip()
    try:
        limit = min(int(request.args.get("limit", 500)), 2000)
    except ValueError:
        limit = 500

    conds = ["健康值 <= %s"]
    args = [HEALTH_THRESHOLD]
    if market:
        conds.append("归属市场=%s")
        args.append(market)
    if consultant:
        conds.append("健康顾问=%s")
        args.append(consultant)
    if reason:
        conds.append("健康值原因 LIKE %s")
        args.append("%" + reason + "%")
    where = " AND ".join(conds)

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 订单号, 健康顾问, 归属市场, 购买属性, 健康值, 健康值原因, "
                "       是否人工干预, 买家姓名, 订单创建时间, 商品名称, 批次号 "
                "FROM ads_analysis_result WHERE " + where +
                " ORDER BY 健康值 ASC, 订单创建时间 DESC LIMIT %s",
                args + [limit])
            rows = cur.fetchall()
            cur.execute("SELECT COUNT(*) c FROM ads_analysis_result WHERE 健康值 <= %s",
                        (HEALTH_THRESHOLD,))
            total = int(cur.fetchone()["c"])
            # 原因按「主因」归类，而不是按完整原因串分组 ——
            # 「顾问离职+花名册冲突+自购唯一命中」这类会碎成几十个标签，筛选条没法用。
            cur.execute(
                "SELECT 健康值原因 FROM ads_analysis_result WHERE 健康值 <= %s",
                (HEALTH_THRESHOLD,))
            kind_cnt = {}
            for x in cur.fetchall():
                k = _reason_kind(x["健康值原因"])
                kind_cnt[k] = kind_cnt.get(k, 0) + 1
            by_reason = [{"原因": k, "数": v}
                         for k, v in sorted(kind_cnt.items(), key=lambda kv: -kv[1])]
            cur.execute(
                "SELECT 归属市场 AS m, COUNT(*) c FROM ads_analysis_result "
                "WHERE 健康值 <= %s GROUP BY 归属市场 ORDER BY c DESC", (HEALTH_THRESHOLD,))
            by_market = [{"市场": x["m"] or "（空）", "数": int(x["c"])} for x in cur.fetchall()]
        return jsonify({"ok": True, "data": {
            "rows": [_json_row(r) for r in rows], "total": total, "matched": len(rows),
            "by_reason": by_reason, "by_market": by_market}})
    finally:
        conn.close()


@bp.route("/analysis/override", methods=["POST"])
def manual_override():
    """人工改订单顾问关系。JSON: {order_no, new_consultant, operator}

    写 log_manual_override（留痕），更新 dws_order_matched 和
    ads_analysis_result 里该订单的顾问 + 健康值=100 + 是否人工干预=1。
    """
    data = request.get_json(force=True, silent=True) or {}
    order_no = (data.get("order_no") or "").strip()
    new_consultant = (data.get("new_consultant") or "").strip()
    operator = (data.get("operator") or "").strip() or "管理员"
    if not order_no or not new_consultant:
        return jsonify({"ok": False, "msg": "缺少 order_no 或 new_consultant"}), 400

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            # 查原顾问 + 原市场 + 原购买属性（留痕，并供重跑时还原）
            cur.execute(
                "SELECT 健康顾问, 归属市场, 购买属性 FROM dws_order_matched WHERE 订单号=%s",
                (order_no,))
            row = cur.fetchone()
            if row:
                old_consultant = row["健康顾问"] or ""
                old_market = row["归属市场"] or ""
                old_purchase = row["购买属性"] or ""
            else:
                # dws 里还没有（首次干预），回落到 ads 结果
                cur.execute(
                    "SELECT 健康顾问, 归属市场, 购买属性 FROM ads_analysis_result "
                    "WHERE 订单号=%s ORDER BY id DESC LIMIT 1", (order_no,))
                row2 = cur.fetchone()
                old_consultant = (row2["健康顾问"] or "") if row2 else ""
                old_market = (row2["归属市场"] or "") if row2 else ""
                old_purchase = (row2["购买属性"] or "") if row2 else ""

            # 记录干预（同订单覆盖留痕：靠 id 自增 + created_at 天然保留历史行）
            cur.execute(
                "INSERT INTO log_manual_override "
                "(订单号, 原顾问, 改前市场, 改前购买属性, 新顾问, 操作人) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (order_no, old_consultant, old_market, old_purchase,
                 new_consultant, operator))

            # 更新 dws_order_matched；若无则插一条（订单号唯一）
            # 保留原市场/购买属性（问题1修复：不再写成空串）
            cur.execute(
                "INSERT INTO dws_order_matched "
                "(订单号, 健康顾问, 归属市场, 购买属性, 健康值, 健康值原因, 是否人工干预) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) "
                "ON DUPLICATE KEY UPDATE "
                "健康顾问=VALUES(健康顾问), 健康值=VALUES(健康值), "
                "健康值原因=VALUES(健康值原因), 是否人工干预=VALUES(是否人工干预)",
                (order_no, new_consultant, old_market, old_purchase,
                 100, "人工干预", 1))

            # 更新 ads_analysis_result（只改顾问与健康值，市场/属性保持原样）
            cur.execute(
                "UPDATE ads_analysis_result SET 健康顾问=%s, 健康值=100, "
                "健康值原因='人工干预', 是否人工干预=1 WHERE 订单号=%s",
                (new_consultant, order_no))
        conn.commit()
        return jsonify({"ok": True, "data": {
            "order_no": order_no, "old_consultant": old_consultant,
            "new_consultant": new_consultant}})
    except Exception as e:
        conn.rollback()
        return jsonify({"ok": False, "msg": str(e)}), 500
    finally:
        conn.close()


@bp.route("/analysis/sync-status", methods=["GET"])
def sync_status():
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 维度类型, 文件名, 文件修改时间, 行数, 状态, created_at "
                "FROM log_sync ORDER BY id DESC LIMIT 20")
            rows = cur.fetchall()
        return jsonify({"ok": True, "data": [_json_row(r) for r in rows]})
    finally:
        conn.close()


@bp.route("/analysis/sources-overview", methods=["GET"])
def sources_overview():
    """数据采集页：展示 memberworkbench 数仓各维度源的数据情况。

    返回 4 个维度源（花名册/商品字典/小票/有赞订单）的行数、关键统计、
    最新同步时间（取自 log_sync）。
    """
    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            def _count(table):
                cur.execute(f"SELECT COUNT(*) AS c FROM {table}")
                return int(cur.fetchone()["c"])

            def _latest(dim):
                cur.execute(
                    "SELECT 维度类型, 文件名, 行数, 状态, created_at "
                    "FROM log_sync WHERE 维度类型=%s ORDER BY id DESC LIMIT 1", (dim,))
                return cur.fetchone()

            # 花名册（2026-12-01 起读治理后的 dim_person，不再是旧的 dim_roster）
            cur.execute("SELECT 在职状态, COUNT(*) AS c FROM dim_person GROUP BY 在职状态")
            roster_st = {r["在职状态"] or "空": int(r["c"]) for r in cur.fetchall()}
            roster_stats = [{"k": "在职", "v": roster_st.get("在职", 0)},
                            {"k": "离职", "v": roster_st.get("离职", 0)},
                            {"k": "状态待定", "v": roster_st.get("空", 0)}]
            roster_count = _count("dim_person")

            # 商品字典
            cur.execute("SELECT COUNT(DISTINCT 一级分类) AS c FROM dim_goods_dict")
            goods_cat = int(cur.fetchone()["c"])
            goods_count = _count("dim_goods_dict")

            # 小票
            cur.execute("SELECT MIN(提单时间) AS mn, MAX(提单时间) AS mx, "
                        "COUNT(DISTINCT 消费者手机号) AS p FROM dim_ticket")
            t = cur.fetchone()
            ticket_count = _count("dim_ticket")

            # 有赞订单
            cur.execute("SELECT MIN(订单创建时间) AS mn, MAX(订单创建时间) AS mx FROM ods_youzan_order")
            y = cur.fetchone()
            cur.execute("SELECT 订单状态, COUNT(*) AS c FROM ods_youzan_order GROUP BY 订单状态")
            yz_st = {r["订单状态"] or "空": int(r["c"]) for r in cur.fetchall()}
            youzan_count = _count("ods_youzan_order")

            def _fmt_t(v):
                if v is None:
                    return "—"
                s = str(v)
                return s[:10]  # 日期部分 YYYY-MM-DD

            def _sync(dim):
                r = _latest(dim)
                if not r:
                    return None
                return {"维度类型": r["维度类型"], "文件名": r["文件名"],
                        "行数": r["行数"], "状态": r["状态"],
                        "created_at": str(r["created_at"]) if r["created_at"] else ""}

            ticket_mn, ticket_mx = _fmt_t(t["mn"]), _fmt_t(t["mx"])
            youzan_mn, youzan_mx = _fmt_t(y["mn"]), _fmt_t(y["mx"])

            # 数据最新日期：这个源里数据本身覆盖到哪一天（不是同步时间）
            data = [
                {"表名": "dim_person", "名称": "人员主档（花名册）", "行数": roster_count,
                 "统计": roster_stats, "同步": _sync("花名册"), "最新日期": "—"},
                {"表名": "dim_goods_dict", "名称": "商品字典", "行数": goods_count,
                 "统计": [{"k": "一级分类数", "v": goods_cat}], "同步": _sync("商品字典"),
                 "最新日期": "—"},
                {"表名": "dim_ticket", "名称": "线下小票", "行数": ticket_count,
                 "统计": [{"k": "时间范围", "v": f"{ticket_mn} ~ {ticket_mx}"},
                          {"k": "唯一手机号", "v": int(t["p"])}], "同步": _sync("小票"),
                 "最新日期": ticket_mx},
                {"表名": "ods_youzan_order", "名称": "有赞订单", "行数": youzan_count,
                 "统计": [{"k": "时间范围", "v": f"{youzan_mn} ~ {youzan_mx}"},
                          {"k": "已完成", "v": yz_st.get("已完成", 0)},
                          {"k": "已关闭", "v": yz_st.get("已关闭", 0)},
                          {"k": "待发货", "v": yz_st.get("待发货", 0)},
                          {"k": "已发货", "v": yz_st.get("已发货", 0)}],
                 "同步": _sync("有赞订单"), "最新日期": youzan_mx},
            ]
        return jsonify({"ok": True, "data": data})
    finally:
        conn.close()


@bp.route("/analysis/run-log", methods=["GET"])
def run_log():
    """查询运行历史。query: task_key(可选), month(时间区间，可选), limit"""
    task_key = (request.args.get("task_key") or "").strip()
    month = (request.args.get("month") or "").strip()
    try:
        limit = min(int(request.args.get("limit", 50)), 200)
    except ValueError:
        limit = 50

    conds = []
    args = []
    if task_key:
        conds.append("任务ID=%s")
        args.append(task_key)
    if month:
        conds.append("时间区间=%s")
        args.append(month)
    where = ("WHERE " + " AND ".join(conds)) if conds else ""

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"SELECT r.*, a.名称 AS 任务名称 FROM analysis_run_log r "
                f"LEFT JOIN analysis a ON a.任务键 = r.任务ID {where} "
                "ORDER BY r.id DESC LIMIT %s",
                args + [limit])
            rows = cur.fetchall()
        return jsonify({"ok": True, "data": [_json_row(r) for r in rows]})
    finally:
        conn.close()


@bp.route("/analysis/download", methods=["GET"])
def download_result():
    """下载某任务某区间明细总表（CSV：前10列固定顺序 + 末尾健康值/健康值原因；不脱敏，用户 m09719）。

    query: task_key, month 或 batch
    """
    task_key = (request.args.get("task_key") or "").strip()
    month = (request.args.get("month") or "").strip()
    batch = (request.args.get("batch") or "").strip()
    if not task_key or (not month and not batch):
        return jsonify({"ok": False, "msg": "缺少 task_key 或 month/batch"}), 400

    conn = get_mw_connection()
    try:
        with conn.cursor() as cur:
            if batch:
                cur.execute(
                    "SELECT * FROM ads_analysis_result "
                    "WHERE 任务ID=%s AND 批次号=%s ORDER BY 健康顾问, 订单号",
                    (task_key, batch))
            else:
                start, end_exclusive, _label = parse_range(month)
                cur.execute(
                    "SELECT * FROM ads_analysis_result "
                    "WHERE 任务ID=%s AND 订单创建时间 >= %s AND 订单创建时间 < %s "
                    "ORDER BY 健康顾问, 订单号",
                    (task_key, start, end_exclusive))
            rows = cur.fetchall()
    finally:
        conn.close()

    # 映射到 10 列产出（列名对齐）
    col_map = {
        "健康顾问": "健康顾问", "归属市场": "归属市场", "订单号": "订单号",
        "商品名称": "商品名称", "订单创建时间": "订单创建时间",
        "买家姓名": "买家姓名", "买家手机号": "买家手机号",
        "订单抵用积分数": "订单抵用积分数",
        "商品实际成交金额": "订单成交金额",
        "购买属性": "购买属性",
        "健康值": "健康值", "健康值原因": "健康值原因",
    }
    buf = io.StringIO()
    buf.write(",".join(OUTPUT_COLUMNS) + "\n")
    for r in rows:
        vals = []
        for c in OUTPUT_COLUMNS:
            src = col_map[c]
            v = r.get(src)
            if c == "买家手机号":
                # 用户 m09719：明细总表不脱敏，ADS 存完整号就原样输出。
                v = v if v is not None else ""
            elif c == "商品实际成交金额":
                v = trim_amount(v)         # 下载时去尾零（ADS 存的是原始值）
            elif c == "订单创建时间" and v:
                v = str(v)
            vals.append(str(v if v is not None else ""))
        # 简单 CSV 转义（字段含逗号/引号）
        buf.write(",".join(
            '"' + v.replace('"', '""') + '"' if ("," in v or '"' in v or "\n" in v) else v
            for v in vals) + "\n")

    output = buf.getvalue()
    buf.close()
    return send_file(
        io.BytesIO(output.encode("utf-8-sig")),
        mimetype="text/csv",
        as_attachment=True,
        download_name=f"{task_key}_{month}_明细.csv",
    )

