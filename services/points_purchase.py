# -*- coding: utf-8 -*-
"""积分加钱购核心数据加载、消歧与匹配流水线（从 api/analysis.py 抽离）。"""
from collections import defaultdict

from services.analysis_engine import (
    HEALTH_CODE_AMBIGUOUS,
    HEALTH_CUSTOMER_UNIQUE,
    HEALTH_MANUAL,
    HEALTH_MULTI_RECENT,
    HEALTH_PHONE_DIRTY,
    HEALTH_RECEIVER_FALLBACK,
    HEALTH_RESIGNED,
    HEALTH_ROSTER_CONFLICT,
    HEALTH_SELF_UNIQUE,
    HEALTH_THRESHOLD,
    HEALTH_UNMATCHED,
    clean_phone,
    merge_health,
    parse_range,
    trim_amount,
)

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
