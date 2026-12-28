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
    OUTPUT_COLUMNS,
    HEALTH_CODE_AMBIGUOUS,
    HEALTH_CUSTOMER_UNIQUE,
    HEALTH_MANUAL,
    HEALTH_PHONE_DIRTY,
    HEALTH_RECEIVER_FALLBACK,
    HEALTH_RESIGNED,
    HEALTH_ROSTER_CONFLICT,
    HEALTH_SELF_UNIQUE,
    _build_row,
    _customer_market,
    _customer_roster_rec,
    _roster_code,
    _disambiguate_ticket_record,
    _display_market,
    _json_row,
    _load_ticket,
    _pick_roster,
    _reason_kind,
    _ticket_advisor_resigned,
    clean_phone,
    mask_phone,
    merge_health,
    next_month_start,
    parse_range,
    trim_amount,
)


class TestOutputColumns:
    """下载明细总表列结构（用户 m09677：末尾加健康值/原因）。"""

    def test_health_columns_present_at_end(self):
        assert OUTPUT_COLUMNS[:10] == [
            "健康顾问", "归属市场", "订单号", "商品名称", "订单创建时间",
            "买家姓名", "买家手机号", "订单抵用积分数", "商品实际成交金额", "购买属性",
        ]
        assert OUTPUT_COLUMNS[-2:] == ["健康值", "健康值原因"]

    def test_no_duplicate_columns(self):
        assert len(OUTPUT_COLUMNS) == len(set(OUTPUT_COLUMNS))


class TestMaskPhone:
    def test_11_digit(self):
        assert mask_phone("13812345678") == "138****5678"

    def test_not_11_digit_unchanged(self):
        # mask_phone 唯一实现在 services/masking.py（2026-12-28 去重）：
        # 不足 7 位整体打星；None 原样返回 None
        assert mask_phone("12345") == "*****"
        assert mask_phone("") == ""
        assert mask_phone(None) is None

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

    def test_user_redefined_scores(self):
        """用户 m09752 重新定义的完整原因→分值（精确覆盖最低分机制）。"""
        # 单条件
        assert merge_health([(100, "顾客小票唯一命中")])[0] == 85
        assert merge_health([(85, "收货人手机号兜底")])[0] == 90
        assert merge_health([(80, "多顾问最近一单")])[0] == 70
        assert merge_health([(60, "无法归属")])[0] == 0
        # 组合：顾问离职(60)+自购唯一(100) 按最低分本应60，但用户定义为65
        h, r = merge_health([(HEALTH_SELF_UNIQUE, "自购唯一命中"),
                             (HEALTH_RESIGNED, "顾问离职")])
        assert h == 65
        assert "顾问离职" in r and "自购唯一命中" in r
        # 组合顺序无关
        h2, _ = merge_health([(HEALTH_RESIGNED, "顾问离职"),
                              (HEALTH_SELF_UNIQUE, "自购唯一命中")])
        assert h2 == 65

    def test_undefined_combo_still_uses_min(self):
        """用户没定义的组合仍走最低分机制（带证据的花名册冲突）。"""
        h, _ = merge_health([(HEALTH_ROSTER_CONFLICT, "花名册冲突（证据X）"),
                             (HEALTH_RESIGNED, "顾问离职")])
        assert h == HEALTH_RESIGNED

    def test_all_self_purchase_combos_are_65(self):
        """用户 m09821：所有含自购的多条件组合统一 65（含带证据的冲突）。"""
        for other in [(HEALTH_ROSTER_CONFLICT, "花名册冲突（证据X）"),
                      (HEALTH_PHONE_DIRTY, "手机号脏")]:
            h, r = merge_health([(HEALTH_SELF_UNIQUE, "自购唯一命中"), other])
            assert h == 65, (other, h, r)
            assert "自购唯一命中" in r

    def test_pure_self_purchase_still_100(self):
        """单条件自购不受推广规则影响。"""
        assert merge_health([(HEALTH_SELF_UNIQUE, "自购唯一命中")])[0] == 100


class TestConflictReasonPassthrough:
    """用户 m03519：异常订单必须能说清"因为什么冲突"，不能只有四个字。"""

    def test_conflict_reason_carries_detail(self):
        """冲突原因带证据时，健康值原因里要能看到那句话。"""
        detail = "同一手机号对应多人:王娟/王娟(麦德龙)"
        health, reason = merge_health([
            (HEALTH_ROSTER_CONFLICT, "花名册冲突（%s）" % detail),
            (HEALTH_SELF_UNIQUE, "自购唯一命中"),
        ])
        # 含自购的组合按用户 m09821 推广规则统一 65（不再是冲突原子70）
        assert health == 65
        assert detail in reason

    def test_resigned_wins_but_detail_still_kept(self):
        """离职(60) 盖住冲突(70)，但冲突证据不能丢。"""
        detail = "人事表在职与离职记录并存(疑离职后复职)"
        health, reason = merge_health([
            (HEALTH_ROSTER_CONFLICT, "花名册冲突（%s）" % detail),
            (HEALTH_RESIGNED, "顾问离职"),
        ])
        assert health == 60
        assert detail in reason and "顾问离职" in reason


class TestRosterRecordShape:
    """_load_roster 从 dim_roster 切到 dim_person 后的记录结构约定。

    只校验纯结构逻辑，不连库：模拟 _load_roster 组装出的记录，确认
    _pick_roster 与健康值判定消费的字段都在。
    """

    def test_record_has_market_and_conflict_fields(self):
        rec = {
            "姓名": "张三", "部门": "湖州商务商超部", "市场": "湖州商务商超",
            "编码": "P0001", "角色": "专职", "在职状态": "在职",
            "是否冲突": 1, "冲突原因": "同号不同名：胡靖 与 胡美芳 共用手机号",
            "人员ID": 123,
        }
        assert rec["市场"] == "湖州商务商超"
        # 归属市场优先取「市场」
        market = (rec.get("市场") or "").strip() or rec["部门"]
        assert market == "湖州商务商超"

    def test_market_falls_back_to_department_when_empty(self):
        rec = {"部门": "湖州商务商超部", "市场": ""}
        market = (rec.get("市场") or "").strip() or rec["部门"]
        assert market == "湖州商务商超部"


class TestTicketAdvisorResigned:
    """小票顾问离职判定：同名多人时不能被一条「在职」盖掉离职者。"""

    def test_single_name_in_service(self):
        assert _ticket_advisor_resigned("张三", "湖州商务商超",
                                        {"张三": {"在职"}},
                                        {("张三", "湖州商务商超"): {"在职"}}) is False

    def test_single_name_resigned(self):
        assert _ticket_advisor_resigned("张三", "湖州商务商超",
                                        {"张三": {"离职"}},
                                        {("张三", "湖州商务商超"): {"离职"}}) is True

    def test_same_name_ambiguous_any_resigned_wins(self):
        # 旧逻辑：status_by_name["张三"]="在职" → 漏判离职
        statuses = {"张三": {"在职", "离职"}}
        by_market = {("张三", "上海市场"): {"离职"}, ("张三", "金华销售部"): {"在职"}}
        # 市场精确命中离职
        assert _ticket_advisor_resigned("张三", "上海市场", statuses, by_market) is True
        # 市场精确命中在职，但全局有同名离职 → 仍降级（宁可多提示）
        assert _ticket_advisor_resigned("张三", "金华销售部", statuses, by_market) is True

    def test_unknown_name_not_resigned(self):
        assert _ticket_advisor_resigned("查无此人", "湖州", {}, {}) is False

    def test_disambiguated_hit_overrides_name_level(self):
        """票面 P码/门店码已把同名人收敛到 1 条 → 按这条的状态判，不再按姓名保守口径。

        2026-12-06 实测：吴杭英(1在职1离职) 2362 张票、王娟 529 张、胡艳 565 张，
        票面编码其实精确指向在职的那个人，却因为「同名里有离职」被统一扣离职分。
        """
        statuses = {"吴杭英": {"在职", "离职"}}
        in_service = {"姓名": "吴杭英", "在职状态": "在职", "编码": "P0008640"}
        resigned = {"姓名": "吴杭英", "在职状态": "离职", "编码": "P0002184"}
        assert _ticket_advisor_resigned("吴杭英", "义乌销售部", statuses, {}, hit=in_service) is False
        assert _ticket_advisor_resigned("吴杭英", "百货特渠", statuses, {}, hit=resigned) is True

    def test_hit_without_status_falls_back_to_name_rule(self):
        """命中的记录状态是空 → 回落到姓名口径（宁可多提示）。"""
        statuses = {"李萍": {"在职", "离职"}}
        blank = {"姓名": "李萍", "在职状态": ""}
        assert _ticket_advisor_resigned("李萍", "宁波商务商超", statuses, {}, hit=blank) is True

    def test_no_hit_keeps_conservative_rule(self):
        """无法消歧（hit 为空）时行为不变，避免悄悄放宽阈值。"""
        statuses = {"李萍": {"在职", "离职"}}
        assert _ticket_advisor_resigned("李萍", "宁波商务商超", statuses, {}) is True


class TestReasonKind:
    """_reason_kind 把长串健康值原因归成筛选条上的主因。

    顺序很重要：一单可能同时「无法归属 + 手机号脏」，筛选条应该落在更严重的
    「无法归属」上，否则 38 条无法归属会被拆散到十几个小类里。
    """

    def test_unmatched_wins_over_everything(self):
        assert _reason_kind("无法归属+手机号脏") == "无法归属"

    def test_resigned_wins_over_conflict(self):
        assert _reason_kind("顾问离职+花名册冲突+自购唯一命中") == "顾问离职"

    def test_conflict_wins_over_multi(self):
        assert _reason_kind("花名册冲突+多顾问最近一单") == "花名册冲突"

    def test_single_kinds(self):
        assert _reason_kind("多顾问最近一单") == "多顾问"
        assert _reason_kind("收货人手机号兜底") == "收货人兜底"
        assert _reason_kind("手机号脏") == "手机号脏"
        assert _reason_kind("号码归属存疑") == "号码归属存疑"

    def test_unknown_and_empty_go_to_other(self):
        assert _reason_kind("自购唯一命中") == "其他"
        assert _reason_kind("") == "其他"
        assert _reason_kind(None) == "其他"


class TestDisplayMarket:
    """职能部门购买时显示真实部门，而不是笼统的「职能部门」（原「非市场」）。"""

    def test_nonmarket_shows_department(self):
        assert _display_market("职能部门", "用户运营部") == "用户运营部"
        assert _display_market("职能部门", "品牌部") == "品牌部"
        # 兼容历史值「非市场」
        assert _display_market("非市场", "用户运营部") == "用户运营部"

    def test_nonmarket_without_department_stays(self):
        assert _display_market("职能部门", "") == "职能部门"
        assert _display_market("职能部门", None) == "职能部门"
        assert _display_market("非市场", "") == "非市场"

    def test_real_market_unchanged(self):
        """市场岗仍显示标准市场名，汇总口径不变。"""
        assert _display_market("湖州商务商超", "湖州商务商超部") == "湖州商务商超"

    def test_empty_market_falls_back_to_department(self):
        assert _display_market("", "事业中心") == "事业中心"

    def test_both_empty(self):
        assert _display_market("", "") == ""


class TestJsonRow:
    """_json_row：datetime 必须落成本地时间字符串。

    Flask 默认把 datetime 序列化成 RFC822 的 GMT 串（"... GMT"），浏览器
    new Date() 再按本机时区转一次，界面时间会比真实时间晚 8 小时。之前
    运行历史显示「2026-12-02 00:42」而实际是「2026-12-01 16:42」就是这个原因。
    """

    def test_datetime_becomes_local_string(self):
        import datetime as _dt
        row = {"开始时间": _dt.datetime(2026, 12, 1, 16, 42, 9), "id": 3}
        out = _json_row(row)
        assert out["开始时间"] == "2026-12-01 16:42:09"
        assert out["id"] == 3

    def test_date_becomes_plain_date(self):
        import datetime as _dt
        assert _json_row({"d": _dt.date(2026, 11, 30)})["d"] == "2026-11-30"

    def test_none_and_empty(self):
        assert _json_row(None) is None
        assert _json_row({"a": None, "b": "x"}) == {"a": None, "b": "x"}


class _FakeCur:
    """_load_ticket 用的最小游标替身。"""
    def __init__(self, rows):
        self._rows = rows

    def execute(self, sql, params=None):
        pass

    def fetchall(self):
        return self._rows


class TestTicketAlias:
    """小票别名归一：小票上的数字后缀名统一显示成主档标准名（m07355/③）。"""

    def test_advisor_name_normalized(self):
        cur = _FakeCur([
            {"消费者手机号": "13812345678", "健康顾问": "余秀英1",
             "归属市场": "义乌销售部", "提单时间": "2026-11-01"},
            {"消费者手机号": "13812345678", "健康顾问": "毛仙英4",
             "归属市场": "杭州市区OTC", "提单时间": "2026-11-02"},
        ])
        alias = {"余秀英1": "余秀英", "余秀英4": "余秀英", "余秀英5": "余秀英",
                 "毛仙英1": "毛仙英", "毛仙英2": "毛仙英", "毛仙英4": "毛仙英"}
        ticket = _load_ticket(cur, alias)
        names = [x["顾问"] for x in ticket["13812345678"]]
        assert names == ["余秀英", "毛仙英"]

    def test_no_alias_keeps_original(self):
        cur = _FakeCur([
            {"消费者手机号": "13812345678", "健康顾问": "张三",
             "归属市场": "上海市场", "提单时间": "2026-11-01"},
        ])
        ticket = _load_ticket(cur, {})
        assert ticket["13812345678"][0]["顾问"] == "张三"

    def test_dirty_phone_skipped(self):
        cur = _FakeCur([
            {"消费者手机号": "12345", "健康顾问": "余秀英1",
             "归属市场": "义乌销售部", "提单时间": "2026-11-01"},
        ])
        ticket = _load_ticket(cur, {"余秀英1": "余秀英"})
        assert ticket == {}


class TestTicketCodeDisambiguation:
    """同市场同名：P码 → 门店编码 二级消歧（2026-12-06 检查报告）。"""

    def _roster(self):
        return {
            "李敏": [
                {"姓名": "李敏", "人员ID": 1, "编码": "P0000730", "门店编码": "T0004175", "市场": "杭州市区商务商超"},
                {"姓名": "李敏", "人员ID": 2, "编码": "P0011880", "门店编码": "T0020769", "市场": "上海市场"},
            ],
            "李萍": [
                {"姓名": "李萍", "人员ID": 3, "编码": "P0001971", "门店编码": "T0002437", "市场": "宁波商务商超"},
                {"姓名": "李萍", "人员ID": 4, "编码": "P0001971", "门店编码": "T0002437", "市场": "宁波商务商超"},
            ],
            # 同一人多号：人员ID相同，不应被当成「同名多人」
            "季莉萍": [
                {"姓名": "季莉萍", "人员ID": 5, "编码": "P0013039", "门店编码": "T0019570", "市场": "秀禾店"},
                {"姓名": "季莉萍", "人员ID": 5, "编码": "P0013039", "门店编码": "T0019570", "市场": "秀禾店"},
                {"姓名": "季莉萍", "人员ID": 5, "编码": "P0013039", "门店编码": "T0019570", "市场": "秀禾店"},
            ],
            "张三": [{"姓名": "张三", "人员ID": 6, "编码": "P0000001", "门店编码": "T0000001", "市场": "上海市场"}],
        }

    def test_pcode_disambiguates(self):
        rec = {"顾问": "李敏", "顾问编码": "P0011880", "门店编码": "T0020769"}
        hit = _disambiguate_ticket_record(rec, self._roster())
        assert hit and hit["市场"] == "上海市场"

    def test_store_code_disambiguates_when_pcode_missing(self):
        rec = {"顾问": "李敏", "顾问编码": "", "门店编码": "T0004175"}
        hit = _disambiguate_ticket_record(rec, self._roster())
        assert hit and hit["市场"] == "杭州市区商务商超"

    def test_same_pcode_same_store_returns_none(self):
        """用户 m08858：李萍同店同码两个真人保留 → None（无法区分，不取第一条）。"""
        rec = {"顾问": "李萍", "顾问编码": "P0001971", "门店编码": "T0002437"}
        assert _disambiguate_ticket_record(rec, self._roster()) is None

    def test_unique_name_returns_itself(self):
        rec = {"顾问": "张三", "顾问编码": "", "门店编码": ""}
        hit = _disambiguate_ticket_record(rec, self._roster())
        assert hit and hit["姓名"] == "张三"

    def test_one_person_multi_phone_not_ambiguous(self):
        """一人多号（人员ID相同）不应被判成同名多人（季莉萍3号）。"""
        rec = {"顾问": "季莉萍", "顾问编码": "P0013039", "门店编码": "T0019570"}
        hit = _disambiguate_ticket_record(rec, self._roster())
        assert hit is not None
        assert hit["市场"] == "秀禾店"

    def test_customer_market_uses_roster(self):
        """用户拍板：报表统一按主档市场，顾客单也用主档归属市场。"""
        rec = {"顾问": "杨月华", "市场": "杭州市区商务商超"}
        hit = {"姓名": "杨月华", "市场": "绍嘉湖OTC"}
        rbn = {"杨月华": [hit]}
        assert _customer_market(hit, rec, rbn) == "绍嘉湖OTC"

    def test_customer_market_unique_name_falls_back_to_roster(self):
        rec = {"顾问": "朱燕", "市场": "上海市场"}
        solo = {"姓名": "朱燕", "市场": "湖州商务商超", "人员ID": 1}
        assert _customer_market(None, rec, {"朱燕": [solo]}) == "湖州商务商超"

    def test_customer_market_ambiguous_keeps_ticket(self):
        """同名多人无法消歧时用票面市场兜底，不猜。"""
        rec = {"顾问": "李萍", "市场": "宁波商务商超"}
        two = [{"姓名": "李萍", "市场": "金华销售部", "人员ID": 1},
               {"姓名": "李萍", "市场": "宁波商务商超", "人员ID": 2}]
        assert _customer_market(None, rec, {"李萍": two}) == "宁波商务商超"


class TestCustomerCodePassthrough:
    """用户 m09535：顾客单「明明有人员编码却没显示」——顾客分支漏传 code。"""

    def test_unique_name_code(self):
        """主档唯一名有编码 → 顾客单必须带出编码。"""
        rec = {"顾问": "周美华", "市场": "上海市场"}
        solo = {"姓名": "周美华", "市场": "上海市场", "编码": "P0002652", "人员ID": 1}
        hit = _customer_roster_rec(None, rec, {"周美华": [solo]})
        assert _roster_code(hit) == "P0002652"

    def test_disambiguated_code(self):
        """消歧命中哪条主档，就用哪条的编码。"""
        rec = {"顾问": "李敏", "市场": "", "顾问编码": "P0011880", "门店编码": ""}
        rbn = {"李敏": [
            {"姓名": "李敏", "编码": "P0000730", "市场": "杭州市区商务商超", "人员ID": 1},
            {"姓名": "李敏", "编码": "P0011880", "市场": "上海市场", "人员ID": 2},
        ]}
        hit = _disambiguate_ticket_record(rec, rbn)
        assert _roster_code(hit) == "P0011880"

    def test_ambiguous_no_code(self):
        """无法消歧时不猜编码，与市场兜底一致。"""
        rec = {"顾问": "李萍", "市场": "宁波商务商超"}
        two = [{"姓名": "李萍", "编码": "P0001971", "市场": "宁波商务商超", "人员ID": 1},
               {"姓名": "李萍", "编码": "P0001971", "市场": "宁波商务商超", "人员ID": 2}]
        assert _roster_code(_customer_roster_rec(None, rec, {"李萍": two})) == ""

    def test_health_code_ambiguous_constant(self):
        assert HEALTH_CODE_AMBIGUOUS == 80
