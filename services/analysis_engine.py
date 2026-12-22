# -*- coding: utf-8 -*-
"""分析引擎核心纯函数与健康值打分规则（从 api/analysis.py 抽离）。"""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


# 产出列顺序：前 10 列固定不变，末尾追加「健康值/健康值原因」。
OUTPUT_COLUMNS = [
    "健康顾问", "归属市场", "订单号", "商品名称", "订单创建时间",
    "买家姓名", "买家手机号", "订单抵用积分数", "商品实际成交金额", "购买属性",
    "健康值", "健康值原因",
]


def _reason_kind(reason):
    """把完整健康值原因归成一个「主因」，供异常工作台的筛选条使用。

    排序原则：无法归属 > 顾问离职 > 花名册冲突 > 多顾问 > 无法区分 > 收货人兜底 > 手机号脏 > 号码归属存疑。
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


def mask_phone(p):
    """手机号脱敏：前3位****后4位。"""
    p = (p or "").strip()
    if len(p) == 11:
        return p[:3] + "****" + p[-4:]
    return p


def trim_amount(v):
    """全仓统一金额格式（唯一实现）：四舍五入保留 1 位小数，整数不带小数点，空值/非法返回 "0"。

    示例：9.90 -> "9.9"，9.00 -> "9"，9.95 -> "10"，None/"" -> "0"。
    2026-12-15 裁决第 5 项：金额统一为「数值输出、整数不带小数点、有小数保留 1 位
    （四舍五入用 Decimal ROUND_HALF_UP，避免 float 9.95 这种二进制误差）、空值输出 0」。
    """
    if v is None:
        return "0"
    s = str(v).strip()
    if not s:
        return "0"
    try:
        d = Decimal(s)
        if not d.is_finite():
            return "0"
    except (InvalidOperation, TypeError, ValueError):
        return "0"
    q = d.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if q == q.to_integral_value():
        return str(int(q))
    return format(q, "f")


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
        if end_m < start_m:
            raise ValueError("结束月份早于开始月份")
        return f"{start_m}-01 00:00:00", next_month_start(end_m), m
    datetime.strptime(m, "%Y-%m")
    return f"{m}-01 00:00:00", next_month_start(m), m


# 健康值档位
HEALTH_MANUAL = 100
HEALTH_SELF_UNIQUE = 100
HEALTH_CUSTOMER_UNIQUE = 85
HEALTH_RECEIVER_FALLBACK = 90
HEALTH_MULTI_RECENT = 70
HEALTH_CODE_AMBIGUOUS = 80
HEALTH_ROSTER_CONFLICT = 70
HEALTH_PHONE_DIRTY = 65
HEALTH_RESIGNED = 60
HEALTH_UNMATCHED = 0
HEALTH_THRESHOLD = 70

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
HEALTH_COMBO_SCORES = {
    "+".join(sorted(k.split("+"))): v for k, v in _HEALTH_COMBO_DEFS.items()
}


def _atomic_reason(label):
    """原因文字 → 原子名（去掉「花名册冲突（证据）」括号里的证据部分）。"""
    s = (label or "").strip()
    p = s.find("（")
    return s[:p].strip() if p > 0 else s


def merge_health(flags):
    """把多个已成立的降级条件合并成 (健康值, 原因)。"""
    if not flags:
        return HEALTH_SELF_UNIQUE, "自购唯一命中"
    ordered = sorted(flags, key=lambda x: x[0])
    reason = "+".join(label for _, label in ordered)
    atoms = [_atomic_reason(label) for _, label in ordered]
    key = "+".join(sorted(atoms))
    if key in HEALTH_COMBO_SCORES:
        return HEALTH_COMBO_SCORES[key], reason
    if len(atoms) > 1 and "自购唯一命中" in atoms:
        return 65, reason
    return ordered[0][0], reason
