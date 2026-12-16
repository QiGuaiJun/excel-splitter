# -*- coding: utf-8 -*-
"""交差文件构建器（纯函数，无 MySQL / Flask 依赖）。

把分析结果（ads_analysis_result 的行）按「归属市场」拆成一份份交差文件的数据：
- 明细 11 列（含人员编码）；买家姓名按历史口径改写；手机号脱敏；金额去尾零。
- 汇总 4 列（健康顾问/订单数/抵用积分数合计/成交金额合计）+ 合计行。

历史口径（读真实交付文件 + 用户 m09262/m09265/m09268/m09271/m09306 拍板）：
- 自购单买家姓名 = 「{归属市场}-导购-{健康顾问}」（市场用完整归属市场名）
- 顾客单买家姓名 = 原样保留
- 手机号 = 前3后4（138****5678）
- 归属市场为空 → 归到「其他-无法归属」组，单独一个文件
- 人员编码空 → 留空（不猜）
"""
from __future__ import annotations

from collections import OrderedDict, defaultdict

from .masking import mask_phone

NO_MARKET = "其他-无法归属"   # 不能含斜杠，否则做文件名时会当成子目录

DETAIL_COLS = [
    "健康顾问", "人员编码", "归属市场", "订单号", "商品名称", "订单创建时间",
    "买家姓名", "买家手机号", "订单抵用积分数", "商品实际成交金额", "购买属性",
]
SUMMARY_COLS = ["健康顾问", "订单数", "抵用积分数合计", "成交金额合计"]


def format_delivery_amount(v):
    """金额去尾零：9.90→9.9，整数→不隐藏（如 60→60）。

    与 services/analysis_engine.py::trim_amount 是**两种语义**，刻意分开命名：
    本函数空值返回 ""（导出文件里留空）、最多 6 位小数去尾零；
    analysis_engine.trim_amount 空值返回 "0"、固定 1 位。2026-12-15 改名消除同名不同义。
    """
    if v is None or str(v).strip() == "":
        return ""
    s = str(v).strip()
    try:
        f = float(s)
    except ValueError:
        return s
    if f == int(f):
        return str(int(f))
    return ("%.6f" % f).rstrip("0").rstrip(".")


def group_market(row: dict) -> str:
    """归属市场分组键：空值归一到「其他/无法归属」。"""
    mk = str(row.get("归属市场") or "").strip()
    return mk if mk else NO_MARKET


def build_detail(row: dict) -> dict:
    """把一行 ads 结果转成明细 11 列 dict（已脱敏/改写/去尾零）。"""
    mk = str(row.get("归属市场") or "").strip()
    attr = str(row.get("购买属性") or "").strip()
    buyer = str(row.get("买家姓名") or "").strip()
    advisor = str(row.get("健康顾问") or "").strip()
    # 历史口径：自购单姓名写成「市场-导购-顾问」；顾客单原样。
    if attr == "自购" and advisor and mk:
        buyer_out = "%s-导购-%s" % (mk, advisor)
    else:
        buyer_out = buyer
    t = row.get("订单创建时间")
    created = str(t) if t is not None else ""
    return {
        "健康顾问": advisor,
        "人员编码": str(row.get("人员编码") or "").strip(),
        "归属市场": mk or NO_MARKET,
        "订单号": str(row.get("订单号") or "").strip(),
        "商品名称": str(row.get("商品名称") or "").strip(),
        "订单创建时间": created,
        "买家姓名": buyer_out,
        "买家手机号": mask_phone(row.get("买家手机号")),
        "订单抵用积分数": str(row.get("订单抵用积分数")
                          if row.get("订单抵用积分数") is not None else ""),
        "商品实际成交金额": format_delivery_amount(row.get("订单成交金额")),
        "购买属性": attr,
    }


def build_summary(details: list) -> list:
    """按健康顾问汇总，末行合计。返回 list[dict]（4 列）。"""
    acc = defaultdict(lambda: {"订单数": 0, "积分数": 0.0, "金额": 0.0})
    for d in details:
        adv = str(d.get("健康顾问") or "").strip() or "(空)"
        a = acc[adv]
        a["订单数"] += 1
        try:
            a["积分数"] += float(d.get("订单抵用积分数") or 0)
        except (ValueError, TypeError):
            pass
        try:
            a["金额"] += float(d.get("商品实际成交金额") or 0)
        except (ValueError, TypeError):
            pass

    def num(v):
        if v == int(v):
            return str(int(v))
        return ("%.6f" % v).rstrip("0").rstrip(".")

    rows = []
    # 按订单数降序、顾问名升序（与历史文件一致）
    for adv in sorted(acc, key=lambda k: (-acc[k]["订单数"], k)):
        a = acc[adv]
        rows.append({
            "健康顾问": adv,
            "订单数": str(a["订单数"]),
            "抵用积分数合计": num(a["积分数"]),
            "成交金额合计": num(a["金额"]),
        })
    tot_n = sum(a["订单数"] for a in acc.values())
    tot_p = sum(a["积分数"] for a in acc.values())
    tot_m = sum(a["金额"] for a in acc.values())
    rows.append({
        "健康顾问": "合计",
        "订单数": str(tot_n),
        "抵用积分数合计": num(tot_p),
        "成交金额合计": num(tot_m),
    })
    return rows


def detail_sort_key(d: dict):
    """明细排序键（用户 m09607）：按 健康顾问、购买属性、商品名称 升序。"""
    return (str(d.get("健康顾问") or ""), str(d.get("购买属性") or ""),
            str(d.get("商品名称") or ""))


def build_deliverables(rows: list, suffix: str = "") -> "OrderedDict[str, dict]":
    """主入口：rows=ads结果行 list[dict] → {市场名: {明细: [...], 汇总: [...]}}。

    suffix 用于文件名后缀（MMDD），由 API 层拼进文件名，这里只返回数据。
    明细按 健康顾问→购买属性→商品名称 升序（用户 m09607）。
    """
    groups = defaultdict(list)
    for r in rows:
        groups[group_market(r)].append(build_detail(r))
    out = OrderedDict()
    for mk in sorted(groups):
        details = sorted(groups[mk], key=detail_sort_key)
        out[mk] = {"明细": details, "汇总": build_summary(details)}
    return out
