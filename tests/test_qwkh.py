# -*- coding: utf-8 -*-
"""企微客户添加（qwkh）单元测试。

纯函数不依赖 DB / 外部文件；桌面答案回归测试在答案文件存在时才跑。
"""
import os
import sys

import pytest

from services import qwkh


class TestFingerprint:
    def test_same_inputs_same_fp(self):
        assert qwkh.fingerprint("a.xlsx", "2026-12-08 10:00:00", 100) == \
               qwkh.fingerprint("a.xlsx", "2026-12-08 10:00:00", 100)

    def test_different_inputs_different_fp(self):
        fp1 = qwkh.fingerprint("a.xlsx", "2026-12-08 10:00:00", 100)
        fp2 = qwkh.fingerprint("a.xlsx", "2026-12-08 10:00:00", 101)
        fp3 = qwkh.fingerprint("b.xlsx", "2026-12-08 10:00:00", 100)
        assert fp1 != fp2 and fp1 != fp3 and len(fp1) == 16


class TestLoadConfig:
    def test_real_config(self):
        keep, summary = qwkh.load_config()
        assert keep == ["添加人", "归属市场", "门店编码", "门店名称", "添加时间", "来源"]
        assert summary.get("enabled") is True
        assert [g["col"] for g in summary["groups"]] == ["添加人", "门店名称"]
        assert summary["counts"][0]["label"] == "企微好友数"
        assert summary["sort_desc"] is True

    def test_custom_config(self, tmp_path):
        import json
        p = tmp_path / "cfg.json"
        p.write_text(json.dumps({"config": {"keep_columns": ["A", "B"], "summary": {"enabled": False}}}),
                     encoding="utf-8")
        keep, summary = qwkh.load_config(str(p))
        assert keep == ["A", "B"] and summary["enabled"] is False


class TestEnrichOne:
    """用迷你花名册/门店表验证三条公式，不依赖真实文件。"""

    @pytest.fixture
    def mini(self):
        roster = {
            "蔡晓春": [("台州商务商超", "T0021522"), ("营运中心", "T9999999")],
            "张三": [("杭州市区商务商超", "T001")],
            "同名": [("湖州商务商超", "T002"), ("湖州OTC", "T003")],
            "无码": [("上海市场", "")],
        }
        stores = {"T0021522": "台州恩泽", "T002": "湖州浙北", "T003": "湖州OTC店", "T001": "杭州大厦"}
        std = ["台州商务商超", "杭州市区商务商超", "湖州商务商超", "湖州OTC", "上海市场", "用户运营部"]
        return roster, stores, std

    def test_normal_match(self, mini):
        roster, stores, std = mini
        r = qwkh._enrich_one("蔡晓春", "森山/事业中心/商务商超领航部/台州商务商超/专职", roster, stores, std)
        assert r == ("台州商务商超", "台州商务商超", "T0021522", "台州恩泽")

    def test_longest_dept_match(self, mini):
        """同名多条时取被长路径包含的最长部门。"""
        roster, stores, std = mini
        dp = "森山/事业中心/商务商超领航部/湖州商务商超/专职/湖州OTC"
        fuzzy, market, code, sname = qwkh._enrich_one("同名", dp, roster, stores, std)
        assert fuzzy == "湖州商务商超"  # 两个部门都在dp里，取先出现的更长者；长度相同时取第一条
        assert market == "湖州商务商超" and code == "T002"

    def test_market_found_but_no_code(self, mini):
        roster, stores, std = mini
        fuzzy, market, code, sname = qwkh._enrich_one("无码", "森山/上海市场/专职", roster, stores, std)
        assert fuzzy == market == "上海市场"
        assert code == "" and sname == qwkh.NO_STORE

    def test_unknown_adder(self, mini):
        roster, stores, std = mini
        fuzzy, market, code, sname = qwkh._enrich_one("不存在的人", "森山/台州商务商超", roster, stores, std)
        assert fuzzy == ""
        assert market == qwkh.NOT_FOUND
        assert code == qwkh.NOT_FOUND
        assert sname == qwkh.NO_STORE

    def test_enrich_returns_new_dicts(self, mini):
        roster, stores, std = mini
        rows = [{"添加人": "蔡晓春", "添加人所属部门": "森山/台州商务商超/专职", "客户名称": "X"}]
        out = qwkh.enrich(rows, roster, stores, std)
        assert "归属市场" in out[0] and "归属市场" not in rows[0]
        assert out[0]["匹配状态"] == "匹配成功"


class TestDesktopAnswerRegression:
    """用用户桌面「已完成」文件逐格校验全量命中率；文件不在则 skip。"""

    TPL = r"C:\Users\Administrator\Desktop\企业微信客户添加记录2026-12-08（已完成）.xlsx"

    @pytest.mark.skipif(not os.path.exists(TPL), reason="桌面答案文件不存在")
    def test_all_four_columns_match(self):
        import openpyxl
        wb = openpyxl.load_workbook(self.TPL, data_only=True, read_only=True)
        ws = wb["客户列表"]
        hdr = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
        ix = {h: i for i, h in enumerate(hdr)}
        ans = {}
        for r in ws.iter_rows(min_row=2, values_only=True):
            k = (str(r[ix["客户名称"]] or "").strip(), str(r[ix["添加人"]] or "").strip(),
                 str(r[ix["添加时间"]] or "").strip())
            ans[k] = tuple(str(r[ix[c]] or "").strip()
                           for c in ["归属市场", "门店编码", "门店名称", "模糊市场"])
        wb.close()

        rows = qwkh.read_source(qwkh.pick_latest())
        roster = qwkh.load_roster()
        stores, std = qwkh.load_stores()
        enriched = qwkh.enrich(rows, roster, stores, std)

        cols = ["归属市场", "门店编码", "门店名称", "模糊市场"]
        ok = {c: 0 for c in cols}; total = 0
        for r in enriched:
            k = (r["客户名称"], r["添加人"], r["添加时间"])
            exp = ans.get(k)
            if not exp:
                continue
            total += 1
            for i, c in enumerate(cols):
                if str(r[c] or "").strip() == exp[i]:
                    ok[c] += 1
        assert total > 11000
        for c in cols:
            assert ok[c] / total >= 0.999, "%s 命中率不足: %d/%d" % (c, ok[c], total)


class TestBuildExportSheets:
    """导出按市场拆 sheet：纯函数分组 + 组内汇总，不依赖 DB。"""

    @pytest.fixture
    def cfg(self):
        return qwkh.load_config()

    @pytest.fixture
    def rows(self):
        def r(adder, market):
            return {"添加人": adder, "归属市场": market, "门店编码": "T1",
                    "门店名称": "某门店", "添加时间": "2026/12/07 20:23", "来源": "扫一扫"}
        return [
            r("蔡晓春", "台州商务商超"), r("蔡晓春", "台州商务商超"), r("张三", "台州商务商超"),
            r("李四", "上海市场"), r("李四", "上海市场"),
            r("森山健康管家1号", qwkh.NOT_FOUND), r("森山健康管家2号", qwkh.NOT_FOUND),
            r("森山-小森", qwkh.NOT_FOUND),
        ]

    def test_splits_by_market_with_not_found_last(self, rows, cfg):
        keep, scfg = cfg
        sheets = qwkh.build_export_sheets(rows, keep, scfg)
        assert [x[0] for x in sheets] == ["台州商务商超", "上海市场", qwkh.NOT_FOUND]

    def test_detail_rows_conserved(self, rows, cfg):
        keep, scfg = cfg
        sheets = qwkh.build_export_sheets(rows, keep, scfg)
        assert sum(len(x[1]) for x in sheets) == 8

    def test_each_sheet_summary_total_equals_its_detail(self, rows, cfg):
        keep, scfg = cfg
        for name, detail, summary in qwkh.build_export_sheets(rows, keep, scfg):
            total = summary[summary["添加人"] == "合计"]
            assert len(total) == 1, name
            assert int(total.iloc[0]["企微好友数"]) == len(detail), name

    def test_sheet_name_is_excel_safe(self, cfg):
        keep, scfg = cfg
        bad = "市场A/跨店*B?['" + "很长" * 20
        rows = [{"添加人": "x", "归属市场": bad, "门店编码": "", "门店名称": "业务员",
                 "添加时间": "t", "来源": "s"}]
        name = qwkh.build_export_sheets(rows, keep, scfg)[0][0]
        assert len(name) <= 31
        assert not (set('/\\*?[]:') & set(name))


class TestWriteExportWorkbook:
    def test_workbook_has_one_sheet_per_market(self):
        keep, scfg = qwkh.load_config()
        rows = [
            {"添加人": "蔡晓春", "归属市场": "台州商务商超", "门店编码": "T1",
             "门店名称": "店", "添加时间": "t", "来源": "s"},
            {"添加人": "森山健康管家1号", "归属市场": qwkh.NOT_FOUND, "门店编码": "",
             "门店名称": "业务员", "添加时间": "t", "来源": "s"},
        ]
        sheets = qwkh.build_export_sheets(rows, keep, scfg)
        buf = qwkh.write_export_workbook(sheets)
        import openpyxl
        wb = openpyxl.load_workbook(buf, data_only=True)
        assert wb.sheetnames == ["台州商务商超", qwkh.NOT_FOUND]
        assert wb["台州商务商超"].max_row >= 5
        wb.close()


def test_module_imports():
    """保证服务层可被 import（防止语法/依赖错误漏检）。"""
    assert callable(qwkh.run_batch)
    assert callable(qwkh.export_excel)


def test_read_source_keeps_rows_with_blank_customer_name(tmp_path):
    """客户名称为空但其它列有值的行不能丢（2026-12-22：7658 行只读到 7652）。"""
    import openpyxl
    p = tmp_path / "企业微信客户添加记录2026-12-22.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "客户列表"
    ws.append(["1.说明"])
    ws.append(["2.说明"])
    ws.append(["3.说明"])
    ws.append(["客户名称", "描述", "添加人", "添加人账号", "添加人所属部门", "添加时间", "来源"])
    ws.append(["张三", "", "小森", "XiaoSen", "某部门", "2026/12/21 20:00", "扫一扫"])
    ws.append(["", "", "小森", "XiaoSen", "某部门", "2026/12/21 19:00", "管理员分配"])
    ws.append(["   ", "", "小森", "XiaoSen", "某部门", "2026/12/21 18:00", "管理员分配"])
    ws.append(["", "", "", "", "", "", ""])  # 整行全空：跳过
    ws.append(["李四", "", "小森", "XiaoSen", "某部门", "2026/12/21 17:00", "扫一扫"])
    wb.save(p)

    rows = qwkh.read_source(str(p))
    assert len(rows) == 4
    assert [r["添加时间"] for r in rows] == [
        "2026/12/21 20:00", "2026/12/21 19:00", "2026/12/21 18:00", "2026/12/21 17:00"]
    assert rows[1]["客户名称"] == ""
    assert rows[1]["添加人"] == "小森"


def test_read_source_keeps_rows_with_blank_customer_name(tmp_path):
    """客户名称为空但其它列有值的行不能丢（2026-12-22：7658 行只读到 7652）。"""
    import openpyxl
    p = tmp_path / "企业微信客户添加记录2026-12-22.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "客户列表"
    ws.append(["1.说明"])
    ws.append(["2.说明"])
    ws.append(["3.说明"])
    ws.append(["客户名称", "描述", "添加人", "添加人账号", "添加人所属部门", "添加时间", "来源"])
    ws.append(["张三", "", "小森", "XiaoSen", "某部门", "2026/12/21 20:00", "扫一扫"])
    ws.append(["", "", "小森", "XiaoSen", "某部门", "2026/12/21 19:00", "管理员分配"])
    ws.append(["   ", "", "小森", "XiaoSen", "某部门", "2026/12/21 18:00", "管理员分配"])
    ws.append(["", "", "", "", "", "", ""])  # 整行全空：跳过
    ws.append(["李四", "", "小森", "XiaoSen", "某部门", "2026/12/21 17:00", "扫一扫"])
    wb.save(p)

    rows = qwkh.read_source(str(p))
    assert len(rows) == 4
    assert [r["添加时间"] for r in rows] == [
        "2026/12/21 20:00", "2026/12/21 19:00", "2026/12/21 18:00", "2026/12/21 17:00"]
    assert rows[1]["客户名称"] == ""
    assert rows[1]["添加人"] == "小森"
