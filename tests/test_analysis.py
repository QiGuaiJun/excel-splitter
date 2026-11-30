# -*- coding: utf-8 -*-
"""analysis 模块纯函数单元测试。

只覆盖不依赖 MySQL 的纯函数：
- mask_phone 手机号脱敏
- trim_amount 金额去尾零
- clean_phone 手机号清洗
- next_month_start 下月起点
- _build_row 结果行构造
- _pick_roster 花名册多记录择优

不测 _run_jfqjg / 路由（依赖真实 memberworkbench 数据）。
"""
import pytest

from api.analysis import (
    HEALTH_CUSTOMER_UNIQUE,
    HEALTH_MANUAL,
    HEALTH_PHONE_DIRTY,
    HEALTH_RECEIVER_FALLBACK,
    HEALTH_RESIGNED,
    HEALTH_ROSTER_CONFLICT,
    HEALTH_SELF_UNIQUE,
    _build_row,
    _pick_roster,
    clean_phone,
    mask_phone,
    merge_health,
    next_month_start,
    parse_range,
    trim_amount,
)


class TestMaskPhone:
    def test_11_digit(self):
        assert mask_phone("13812345678") == "138****5678"

    def test_not_11_digit_unchanged(self):
        assert mask_phone("12345") == "12345"
        assert mask_phone("") == ""
        assert mask_phone(None) == ""

    def test_strips_whitespace(self):
        assert mask_phone(" 13812345678 ") == "138****5678"


class TestTrimAmount:
    def test_drop_trailing_zero(self):
        assert trim_amount("9.90") == "9.9"

    def test_integer_value(self):
        assert trim_amount("9.00") == "9"
        assert trim_amount("203.0") == "203"

    def test_none_or_bad(self):
        assert trim_amount(None) == "0"
        assert trim_amount("abc") == "0"


class TestCleanPhone:
    def test_strips_tab_newline_space(self):
        p, dirty = clean_phone("\t13812345678\n")
        assert p == "13812345678"
        assert dirty is False

    def test_dirty_short_or_nondigit(self):
        assert clean_phone("138123") == ("138123", True)
        assert clean_phone("1381234567a") == ("1381234567a", True)

    def test_none(self):
        assert clean_phone(None) == ("", True)


class TestNextMonthStart:
    def test_normal(self):
        assert next_month_start("2026-11") == "2026-12-01 00:00:00"

    def test_december_rollover(self):
        assert next_month_start("2026-12") == "2027-01-01 00:00:00"


class TestParseRange:
    def test_single_month(self):
        assert parse_range("2026-11") == (
            "2026-11-01 00:00:00", "2026-12-01 00:00:00", "2026-11")

    def test_range(self):
        assert parse_range("2026-10~2026-11") == (
            "2026-10-01 00:00:00", "2026-12-01 00:00:00", "2026-10~2026-11")

    def test_end_before_start(self):
        with pytest.raises(ValueError):
            parse_range("2026-11~2026-10")

    def test_empty(self):
        with pytest.raises(ValueError):
            parse_range("")


class TestPickRoster:
    def test_prefer_on_duty(self):
        matched = [
            {"在职状态": "离职", "姓名": "A"},
            {"在职状态": "在职", "姓名": "B"},
        ]
        assert _pick_roster(matched)["姓名"] == "B"

    def test_fallback_first_when_none_on_duty(self):
        matched = [{"在职状态": "离职", "姓名": "A"}]
        assert _pick_roster(matched)["姓名"] == "A"


class TestBuildRow:
    def _order(self):
        return {
            "订单号": "E1",
            "买家姓名": "张三",
            "买家手机号": "13812345678",
            "商品数量": "1",
            "订单创建时间": "2026-11-01 10:00:00",
            "商品实际成交金额": "9.90",
            "商品名称": "红参饮",
            "订单抵用积分数": "50",
        }

    def test_manual_row(self):
        row = _build_row(self._order(), "E1", "李四", "", "自购",
                         HEALTH_MANUAL, "人工干预", 1, code="P001")
        assert row["健康顾问"] == "李四"
        assert row["是否人工干预"] == 1
        # ADS 层不脱敏：手机号存完整、金额存原始值
        assert row["买家手机号"] == "13812345678"
        assert row["订单成交金额"] == "9.90"
        assert row["人员编码"] == "P001"

    def test_phone_with_tab_cleaned_but_not_masked(self):
        o = self._order()
        o["买家手机号"] = "\t13812345678"
        row = _build_row(o, "E1", "李四", "", "自购",
                         HEALTH_MANUAL, "人工干预", 1)
        # 去制表符，但不脱敏
        assert row["买家手机号"] == "13812345678"

    def test_manual_row_keeps_market_and_purchase(self):
        """问题1回归：人工干预行必须保留归属市场 / 购买属性，不能写成空串。"""
        row = _build_row(self._order(), "E1", "李四", "湖州商务商超", "顾客",
                         HEALTH_MANUAL, "人工干预", 1)
        assert row["归属市场"] == "湖州商务商超"
        assert row["购买属性"] == "顾客"


class TestMergeHealth:
    """问题2回归：多个降级条件同时成立时取最低分，原因全部保留。"""

    def test_single_flag(self):
        assert merge_health([(HEALTH_SELF_UNIQUE, "自购唯一命中")]) == (
            HEALTH_SELF_UNIQUE, "自购唯一命中")

    def test_conflict_and_resigned_takes_lower(self):
        """既离职又冲突 → 取离职的 60，不是冲突的 70。"""
        health, reason = merge_health([
            (HEALTH_ROSTER_CONFLICT, "花名册冲突"),
            (HEALTH_RESIGNED, "顾问离职"),
        ])
        assert health == HEALTH_RESIGNED == 60
        assert "花名册冲突" in reason and "顾问离职" in reason

    def test_three_flags_all_reasons_kept(self):
        health, reason = merge_health([
            (HEALTH_RECEIVER_FALLBACK, "收货人手机号兜底"),
            (HEALTH_ROSTER_CONFLICT, "花名册冲突"),
            (HEALTH_RESIGNED, "顾问离职"),
        ])
        assert health == 60
        assert reason.count("+") == 2

    def test_phone_dirty_lowest(self):
        health, _ = merge_health([
            (HEALTH_CUSTOMER_UNIQUE, "顾客小票唯一命中"),
            (HEALTH_PHONE_DIRTY, "手机号脏"),
        ])
        assert health == HEALTH_PHONE_DIRTY == 65

    def test_empty_defaults_to_self_unique(self):
        assert merge_health([]) == (HEALTH_SELF_UNIQUE, "自购唯一命中")
