# -*- coding: utf-8 -*-
"""api/warehouse.py 纯逻辑单测（不连库）。

背景：数据分发「从数仓选择数据表」原来读 3307 那张空的 data_sources
注册表，永远选不到表。现在改成列 3306 memberworkbench 的真实表。
这里锁住两个容易回归的点：
1. 表名白名单 —— 绝不能拼请求里的原始表名进 SQL；
2. 内部列剔除 —— id/批次号/created_at 不该出现在分发结果里。
"""
import pytest

from api.warehouse import _DROP_COLS, _NAMES, TABLES


class TestWarehouseWhitelist:
    def test_all_whitelisted_tables(self):
        expected = {
            "ads_analysis_result", "dws_order_matched", "dwd_order_cleaned",
            "ods_youzan_order", "dim_person", "dim_person_phone",
            "dim_ticket", "dim_goods_dict",
        }
        assert _NAMES == expected

    def test_tables_have_label_and_desc(self):
        for name, label, desc in TABLES:
            assert label and desc
            assert name in _NAMES

    def test_unknown_table_rejected(self):
        assert "data_sources" not in _NAMES
        assert "mysql" not in _NAMES
        assert "dim_roster" not in _NAMES  # 已删除的旧表不该出现

    def test_internal_columns_dropped(self):
        for c in ("id", "created_at", "updated_at", "批次号", "任务ID"):
            assert c in _DROP_COLS
        # 业务列不能被误删
        for c in ("订单号", "健康顾问", "归属市场", "买家手机号", "健康值"):
            assert c not in _DROP_COLS
