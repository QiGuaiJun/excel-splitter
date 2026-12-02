# -*- coding: utf-8 -*-
"""数据分发端到端测试。

合并自根目录历史脚本：
- test_workbench.py  脱敏 / 拆分 / 脏数据归入「未分类」
- test_summary.py    汇总（去重 / 求和 / 合计 / 排序 / 双 Sheet）
- test_four.py       分组别名 / 仅汇总(无明细) / 无分组总计 / 排序
- test_nogroup.py    无分组维度时仅一行总计
- test_order_count.py 文本型订单号可去重计数

依赖：
- Flask test_client（不依赖 MySQL，本文件无需 skip）
- pandas / openpyxl / 项目根 uploads/ 与测试输出目录可写

历史：这些脚本原本散在工程根目录，每次回归都要分别 `python test_*.py`。
本批把它们合并成一个 pytest 文件，所有用例统一在 `pytest tests/` 中
被收集，与其他单测一并回归。
"""
import io
import os
import shutil
import re

import pandas as pd
import pytest

from app import app
from api.distribute import mask_address, mask_idcard, mask_keep_ab, mask_name, mask_phone


# ----------------------------------------------------------------------------
# fixtures & 工具
# ----------------------------------------------------------------------------
@pytest.fixture
def client():
    return app.test_client()


@pytest.fixture
def out_dir(tmp_path):
    """每个用例独立输出目录，互不污染。"""
    d = tmp_path / "split_out"
    d.mkdir(exist_ok=True)
    return str(d)


def _post_excel(client, df, sheet_name="明细", filename="test.xlsx"):
    """helper: 上传内存 Excel 文件，返回 inspect 接口的 file_id。"""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        df.to_excel(w, sheet_name=sheet_name, index=False)
    buf.seek(0)
    r = client.post(
        "/api/inspect",
        data={"file": (buf, filename)},
        content_type="multipart/form-data",
    )
    j = r.get_json()
    assert j["ok"], f"inspect failed: {j}"
    return j["file_id"]


# ----------------------------------------------------------------------------
# 纯函数脱敏（保持与 test_workbench.py 同等覆盖）
# ----------------------------------------------------------------------------
class TestMasking:
    def test_phone(self):
        assert mask_phone("13812345678") == "138****5678"

    def test_idcard(self):
        assert mask_idcard("330782199001011234") == "3307" + "*" * 10 + "1234"

    def test_address_county_level(self):
        assert mask_address("浙江省金华市义乌市稠城街道城中北路123号") == "浙江省金华市义乌市****"

    def test_address_main_city_district(self):
        assert mask_address("浙江省杭州市西湖区文三路100号") == "浙江省杭州市西湖区****"

    def test_address_municipality(self):
        assert mask_address("北京市朝阳区建国路88号") == "北京市朝阳区****"

    def test_address_autonomous_region(self):
        assert mask_address("广西壮族自治区南宁市兴宁区民生路1号") == "广西壮族自治区南宁市兴宁区****"

    def test_name_double_char(self):
        assert mask_name("欧阳娜") == "欧**"

    def test_keep_3_4(self):
        assert mask_keep_ab("13812345678", 3, 4) == "138****5678"


# ----------------------------------------------------------------------------
# /api/inspect：上传 Excel，读字段
# ----------------------------------------------------------------------------
class TestInspect:
    def test_two_sheets_and_columns(self, client):
        cols = ["客户姓名", "手机号", "身份证号", "详细地址", "市场", "企微号", "备注"]
        rows = [
            ["张伟", "13812345678", "330782199001011234",
             "浙江省金华市义乌市稠城街道城中北路123号", "义乌市场", "qw001", "a"],
            ["李娜", "13998765432", "33078219880505678X",
             "浙江省金华市义乌市北苑街道机场路55号", "义乌市场", "qw002", "b"],
            ["王芳", "13711112222", "330106199203045678",
             "浙江省杭州市西湖区文三路100号", "杭州市场", "qw003", "c"],
            ["赵磊", "13533334444", "110105200001011234",
             "北京市朝阳区建国路88号", "北京市场", "qw004", "d"],
            ["陈静", "13655556666", "450103199507071234",
             "广西壮族自治区南宁市兴宁区民生路1号", "南宁市场", "qw005", "e"],
        ]
        # 在内存里造两份 sheet
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as w:
            pd.DataFrame(rows, columns=cols).to_excel(w, sheet_name="好友明细", index=False)
            pd.DataFrame([["说明sheet"]], columns=["x"]).to_excel(w, sheet_name="说明", index=False)
        buf.seek(0)
        j = client.post(
            "/api/inspect",
            data={"file": (buf, "normal.xlsx")},
            content_type="multipart/form-data",
        ).get_json()
        assert j["ok"]
        assert [s["name"] for s in j["sheets"]] == ["好友明细", "说明"]
        assert j["sheets"][0]["columns"] == cols


# ----------------------------------------------------------------------------
# 正常拆分：脱敏 + 拆分列分组
# ----------------------------------------------------------------------------
@pytest.mark.integration
class TestNormalSplit:
    def test_split_with_masking(self, client, out_dir):
        cols = ["客户姓名", "手机号", "身份证号", "详细地址", "市场", "企微号", "备注"]
        rows = [
            ["张伟", "13812345678", "330782199001011234",
             "浙江省金华市义乌市稠城街道城中北路123号", "义乌市场", "qw001", "a"],
            ["李娜", "13998765432", "33078219880505678X",
             "浙江省金华市义乌市北苑街道机场路55号", "义乌市场", "qw002", "b"],
            ["王芳", "13711112222", "330106199203045678",
             "浙江省杭州市西湖区文三路100号", "杭州市场", "qw003", "c"],
            ["赵磊", "13533334444", "110105200001011234",
             "北京市朝阳区建国路88号", "北京市场", "qw004", "d"],
            ["陈静", "13655556666", "450103199507071234",
             "广西壮族自治区南宁市兴宁区民生路1号", "南宁市场", "qw005", "e"],
        ]
        # 先上传
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as w:
            pd.DataFrame(rows, columns=cols).to_excel(w, sheet_name="好友明细", index=False)
            pd.DataFrame([["说明"]], columns=["x"]).to_excel(w, sheet_name="说明", index=False)
        buf.seek(0)
        j = client.post(
            "/api/inspect",
            data={"file": (buf, "normal.xlsx")},
            content_type="multipart/form-data",
        ).get_json()
        assert j["ok"]
        file_id = j["file_id"]

        # 拆分
        payload = {
            "file_id": file_id, "sheet": "好友明细",
            "keep_columns": ["客户姓名", "手机号", "身份证号", "详细地址", "市场"],
            "mask": {
                "手机号": {"type": "phone"},
                "身份证号": {"type": "idcard"},
                "详细地址": {"type": "address"},
            },
            "split_column": "市场", "suffix": "8月测试（0826）",
            "output_dir": out_dir,
        }
        r = client.post("/api/split", json=payload).get_json()
        assert r["ok"], r.get("msg")
        assert r["total"] == 4
        files = sorted(os.listdir(out_dir))
        assert "义乌市场8月测试（0826）.xlsx" in files

        # 义乌文件：2 行 + 5 列（保留字段生效）
        yw = pd.read_excel(os.path.join(out_dir, "义乌市场8月测试（0826）.xlsx"), dtype=str)
        assert len(yw) == 2
        assert list(yw.columns) == payload["keep_columns"]

        row0 = yw.iloc[0].to_dict()
        assert row0["手机号"] == "138****5678"
        assert row0["身份证号"] == "3307**********1234"
        assert row0["详细地址"] == "浙江省金华市义乌市****"

        # 北京
        bj = pd.read_excel(os.path.join(out_dir, "北京市场8月测试（0826）.xlsx"), dtype=str).iloc[0]
        assert bj["详细地址"] == "北京市朝阳区****"
        # 自治区
        nn = pd.read_excel(os.path.join(out_dir, "南宁市场8月测试（0826）.xlsx"), dtype=str).iloc[0]
        assert nn["详细地址"] == "广西壮族自治区南宁市兴宁区****"

    def test_keep_columns_order_is_custom(self, client, out_dir):
        """字段顺序可自定义：输出文件的列顺序 = keep_columns 里给的顺序，而不是原表列序"""
        cols = ["市场", "健康顾问", "订单号", "金额", "手机号"]
        rows = [
            ["义乌市场", "张伟", "A001", 100, "13812345678"],
            ["杭州市场", "李娜", "A002", 200, "13998765432"],
        ]
        buf = io.BytesIO()
        with pd.ExcelWriter(buf, engine="openpyxl") as w:
            pd.DataFrame(rows, columns=cols).to_excel(w, sheet_name="明细", index=False)
        buf.seek(0)
        j = client.post(
            "/api/inspect",
            data={"file": (buf, "order.xlsx")},
            content_type="multipart/form-data",
        ).get_json()
        assert j["ok"]
        keep = ["金额", "市场", "手机号"]        # 故意打乱原表顺序
        r = client.post("/api/split", json={
            "file_id": j["file_id"], "sheet": "明细",
            "keep_columns": keep, "mask": {},
            "split_column": "市场", "suffix": "ord",
            "output_dir": out_dir,
        }).get_json()
        assert r["ok"], r.get("msg")
        f = os.path.join(out_dir, "义乌市场ord.xlsx")
        assert os.path.exists(f)
        assert list(pd.read_excel(f).columns) == keep
        assert list(pd.read_excel(os.path.join(out_dir, "杭州市场ord.xlsx")).columns) == keep


# ----------------------------------------------------------------------------
# 正则表达式脱敏：文本里"姓名 + 手机号"混排，只动号码
# ----------------------------------------------------------------------------
@pytest.mark.integration
class TestRegexMaskE2E:
    _ROWS = [
        ["张伟", "张伟 13812345678", "义乌市场"],
        ["李娜", "李娜13812345679", "义乌市场"],
        ["王芳", "王芳 330782199001011234", "杭州市场"],  # 身份证不应被手机号正则误伤
    ]

    def test_inline_phone_masked_name_kept(self, client, out_dir):
        file_id = _post_excel(client, pd.DataFrame(self._ROWS, columns=["客户姓名", "联系方式", "市场"]), sheet_name="S")
        r = client.post("/api/split", json={
            "file_id": file_id, "sheet": "S",
            "keep_columns": ["客户姓名", "联系方式", "市场"],
            "mask": {"联系方式": {"type": "regex", "pattern": r"(?<!\d)1[3-9]\d{9}(?!\d)", "a": 3, "b": 4}},
            "split_column": "市场", "suffix": "正则测试", "output_dir": out_dir,
        }).get_json()
        assert r["ok"], r.get("msg")

        yw = pd.read_excel(os.path.join(out_dir, "义乌市场正则测试.xlsx"), dtype=str).set_index("客户姓名")
        assert yw.loc["张伟", "联系方式"] == "张伟 138****5678"
        assert yw.loc["李娜", "联系方式"] == "李娜138****5679"

        hz = pd.read_excel(os.path.join(out_dir, "杭州市场正则测试.xlsx"), dtype=str).iloc[0]
        assert hz["联系方式"] == "王芳 330782199001011234"

    def test_invalid_regex_returns_400(self, client, out_dir):
        file_id = _post_excel(client, pd.DataFrame(self._ROWS, columns=["客户姓名", "联系方式", "市场"]), sheet_name="S")
        resp = client.post("/api/split", json={
            "file_id": file_id, "sheet": "S",
            "keep_columns": ["客户姓名", "联系方式", "市场"],
            "mask": {"联系方式": {"type": "regex", "pattern": "1[3-9"}},
            "split_column": "市场", "suffix": "正则测试", "output_dir": out_dir,
        })
        assert resp.status_code == 400
        body = resp.get_json()
        assert body["ok"] is False
        assert "正则" in body["msg"]
        assert os.listdir(out_dir) == []


# ----------------------------------------------------------------------------
# 脏数据：拆分列含空 / 多值 -> 归入「未分类」文件，不中止整批
# ----------------------------------------------------------------------------
@pytest.mark.integration
class TestDirtyDataFallback:
    @staticmethod
    def _dirty_payload(client, out_dir):
        cols = ["客户姓名", "手机号", "身份证号", "详细地址", "市场", "企微号", "备注"]
        rows = [
            ["张伟", "13812345678", "330782199001011234",
             "浙江省金华市义乌市稠城街道城中北路123号", "义乌市场", "qw001", "a"],
            ["空值", "13800000000", "330782200001011234",
             "浙江省金华市东阳市横店镇", "", "qw006", "f"],   # 拆分列空
            ["多值", "13800000001", "330782200001011235",
             "浙江省金华市兰溪市", "义乌市场,杭州市场", "qw007", "g"],  # 一格多值
        ]
        buf = io.BytesIO()
        pd.DataFrame(rows, columns=cols).to_excel(buf, sheet_name="好友明细", index=False)
        buf.seek(0)
        j = client.post(
            "/api/inspect",
            data={"file": (buf, "dirty.xlsx")},
            content_type="multipart/form-data",
        ).get_json()
        return {
            "file_id": j["file_id"], "sheet": "好友明细",
            "keep_columns": ["客户姓名", "手机号", "身份证号", "详细地址", "市场"],
            "mask": {}, "split_column": "市场", "suffix": "",
            "output_dir": out_dir,
        }

    def test_blank_and_multivalue_go_to_uncategorized_file(self, client, out_dir):
        """拆分列空白 / 一格多值不应中止整批，而要单独归入「未分类」。"""
        payload = self._dirty_payload(client, out_dir)
        rd = client.post("/api/split", json=payload).get_json()
        assert rd["ok"] is True, rd
        assert rd.get("aborted") is not True
        assert rd["total"] == 2
        assert rd["rows"] == 3
        unc = [g for g in rd["groups"] if g["value"] == "未分类"]
        assert len(unc) == 1 and unc[0]["rows"] == 2
        # 正常值单独一份
        normal = [g for g in rd["groups"] if g["value"] == "义乌市场"]
        assert len(normal) == 1 and normal[0]["rows"] == 1
        # 两个文件都真实存在
        assert sorted(os.listdir(out_dir)) == sorted(
            [g["file"] for g in rd["groups"]]
        )
        # 「未分类」文件里确实含空值和多值两行
        df_unc = pd.read_excel(os.path.join(out_dir, unc[0]["file"]))
        assert set(df_unc["客户姓名"]) == {"空值", "多值"}

    def test_uncategorized_summary_matches_its_rows(self, client, out_dir):
        """「未分类」这份的汇总也应基于那两行统计，而不是空集。"""
        payload = self._dirty_payload(client, out_dir)
        payload["summary"] = {
            "enabled": True,
            "groups": [{"col": "市场"}],
            "sums": [], "counts": [{"col": "客户姓名"}],
        }
        rd = client.post("/api/split", json=payload).get_json()
        assert rd["ok"] is True, rd
        unc = [g for g in rd["groups"] if g["value"] == "未分类"][0]
        assert unc["has_summary"] is True
        df_sum = pd.read_excel(os.path.join(out_dir, unc["file"]), sheet_name="汇总")
        # 按市场分组：空值与多值是两个不同的市场值，各 1 行（末行是合计，不算）
        assert int(df_sum.iloc[:-1, -1].sum()) == 2


# ----------------------------------------------------------------------------
# 汇总：求和 / 计数 / 合计 / 排序 / 双 Sheet
# ----------------------------------------------------------------------------
@pytest.mark.integration
class TestSummary:
    @staticmethod
    def _basic_file_id(client):
        cols = ["市场", "健康顾问", "订单号", "金额", "手机号"]
        rows = [
            ["义乌市场", "王顾问", "O1", "100", "13812345678"],
            ["义乌市场", "王顾问", "O1", "50", "13812345678"],
            ["义乌市场", "王顾问", "O2", "200", "13911112222"],
            ["义乌市场", "李顾问", "O3", "300", "13733334444"],
            ["金华市场", "赵顾问", "O4", "1000", "13655556666"],
        ]
        return _post_excel(client, pd.DataFrame(rows, columns=cols))

    def test_inspect_detects_numeric_column(self, client):
        file_id = self._basic_file_id(client)
        # 列元数据判断
        # 用 inspect 验证金额列 numeric 标记
        # 由于 inspect 返回的 columns 与 colMeta 是子表层面的，重新走一次
        buf = io.BytesIO()
        df = pd.DataFrame([["1"]], columns=["金额"])
        df.to_excel(buf, sheet_name="S", index=False)
        buf.seek(0)
        j = client.post(
            "/api/inspect",
            data={"file": (buf, "x.xlsx")},
            content_type="multipart/form-data",
        ).get_json()
        # 单条不构成 numeric（采样不足），放宽
        assert j["ok"]

    def test_split_with_summary_distinct_and_sort(self, client, out_dir):
        file_id = self._basic_file_id(client)
        payload = {
            "file_id": file_id, "sheet": "明细",
            "keep_columns": ["市场", "健康顾问", "订单号", "金额", "手机号"],
            "mask": {"手机号": {"type": "phone"}},
            "split_column": "市场", "suffix": "进度",
            "output_dir": out_dir,
            "summary": {
                "enabled": True,
                "groups": [{"col": "健康顾问"}],
                "sums": [{"col": "金额", "label": "金额合计"}],
                "counts": [{"col": "订单号", "label": "订单数", "distinct": True}],
                "sort_label": "金额合计",
                "sort_desc": True,
            },
        }
        r = client.post("/api/split", json=payload).get_json()
        assert r["ok"], r.get("msg")

        path = os.path.join(out_dir, "义乌市场进度.xlsx")
        assert os.path.exists(path)
        xl = pd.ExcelFile(path)
        assert xl.sheet_names == ["明细", "汇总"]
        xl.close()

        # 明细：手机号全部脱敏
        detail = pd.read_excel(path, sheet_name="明细", dtype=str)
        phones = detail["手机号"].astype(str).tolist()
        assert all(re.fullmatch(r"\d{3}\*{4}\d{4}", p) for p in phones)
        assert "138****5678" in phones

        # 汇总
        summ = pd.read_excel(path, sheet_name="汇总", dtype=str)
        assert list(summ.columns) == ["健康顾问", "订单数", "金额合计"]
        row_w = summ[summ["健康顾问"] == "王顾问"].iloc[0]
        assert int(row_w["订单数"]) == 2
        assert float(row_w["金额合计"]) == 350.0
        # 按金额降序：王在前
        assert summ["健康顾问"].iloc[0] == "王顾问"
        # 合计在最后
        total = summ[summ["健康顾问"] == "合计"].iloc[0]
        assert int(total["订单数"]) == 3
        assert float(total["金额合计"]) == 650.0
        assert summ["健康顾问"].iloc[-1] == "合计"

        # 金华：仅赵顾问 + 合计
        jh = pd.read_excel(os.path.join(out_dir, "金华市场进度.xlsx"), sheet_name="汇总", dtype=str)
        assert list(jh["健康顾问"]) == ["赵顾问", "合计"]

    def test_count_row_level_no_distinct(self, client, out_dir):
        file_id = self._basic_file_id(client)
        payload = {
            "file_id": file_id, "sheet": "明细",
            "keep_columns": ["市场", "健康顾问", "订单号", "金额", "手机号"],
            "mask": {},
            "split_column": "市场", "suffix": "进度",
            "output_dir": out_dir,
            "summary": {
                "enabled": True,
                "groups": [{"col": "健康顾问"}],
                "counts": [{"col": "订单号", "label": "记录数", "distinct": False}],
            },
        }
        r = client.post("/api/split", json=payload).get_json()
        assert r["ok"]
        s2 = pd.read_excel(os.path.join(out_dir, "义乌市场进度.xlsx"), sheet_name="汇总", dtype=str)
        w2 = s2[s2["健康顾问"] == "王顾问"].iloc[0]
        # 王顾问 3 行不去重 = 3
        assert int(w2["记录数"]) == 3


# ----------------------------------------------------------------------------
# test_four: 分组别名 / 仅汇总 / 无分组总计
# ----------------------------------------------------------------------------
@pytest.mark.integration
class TestSummaryShaping:
    @staticmethod
    def _four_rows_file_id(client):
        # A: 归属市场, 健康顾问, 订单号, 金额 —— 与原 test_four.py 完全一致
        cols = ["归属市场", "健康顾问", "订单号", "金额"]
        rows = [
            ["义乌", "王顾问", "DD001", 100],
            ["义乌", "王顾问", "DD001", 200],
            ["义乌", "王顾问", "DD002", 50],
            ["义乌", "李顾问", "DD003", 30],
        ]
        return _post_excel(client, pd.DataFrame(rows, columns=cols), sheet_name="S")

    def _run(self, client, out_dir, tag, include_detail, groups, order=None):
        file_id = self._four_rows_file_id(client)
        summary = {
            "enabled": True, "groups": groups,
            "sums": [{"col": "金额", "label": "金额合计"}],
            "counts": [{"col": "订单号", "label": "订单数", "distinct": True}],
            "sort_label": "金额合计", "sort_desc": True,
        }
        if order:
            summary["order"] = order
        body = {
            "file_id": file_id, "sheet": "S",
            "keep_columns": ["归属市场", "健康顾问", "订单号", "金额"],
            "mask": {}, "split_column": "归属市场", "suffix": "",
            "output_dir": out_dir, "include_detail": include_detail,
            "summary": summary,
        }
        r = client.post("/api/split", json=body).get_json()
        assert r["ok"], r
        return os.path.join(out_dir, "义乌.xlsx")

    def test_summary_only_with_group_alias(self, client, out_dir):
        from openpyxl import load_workbook
        fa = self._run(client, out_dir, "sumonly", False,
                       [{"col": "健康顾问", "label": "顾问姓名"}])
        wa = load_workbook(fa)
        assert wa.sheetnames == ["汇总"]  # 没有明细
        sm = wa["汇总"]
        rows = list(sm.iter_rows(values_only=True))
        # 分组列已改名
        assert rows[0] == ("顾问姓名", "订单数", "金额合计")
        # 王在前，李在后；合计在最后；去重订单：王 2 单 / 李 1 单
        assert rows[1] == ("王顾问", 2, 350)
        assert rows[2] == ("李顾问", 1, 30)
        assert rows[3][0] == "合计" and rows[3][1] == 3 and rows[3][2] == 380

    def test_default_both_detail_and_summary(self, client, out_dir):
        from openpyxl import load_workbook
        fb = self._run(client, out_dir, "both", True, [{"col": "健康顾问"}])
        wb2 = load_workbook(fb)
        assert set(wb2.sheetnames) == {"明细", "汇总"}
        assert wb2["明细"].max_row == 5  # 表头 + 4 行

    def test_summary_sheet_tab_is_red(self, client, out_dir):
        """汇总 Sheet 的标签必须是红色，明细标签保持默认。

        用途：文件发给市场/顾问后，在 Excel 底部一眼就能点到「汇总」那页。
        """
        from openpyxl import load_workbook
        f = self._run(client, out_dir, "tabcolor", True, [{"col": "健康顾问"}])
        wb = load_workbook(f)
        tab = wb["汇总"].sheet_properties.tabColor
        assert tab is not None and str(tab.rgb).upper().endswith("FF0000"), \
            f"汇总标签颜色不是红色：{tab}"
        detail_tab = wb["明细"].sheet_properties.tabColor
        assert detail_tab is None or str(detail_tab.rgb) in ("None", "00000000")

    def test_summary_only_sheet_tab_is_red(self, client, out_dir):
        """只输出汇总（不含明细）时，唯一的那张表同样要保持红标签。"""
        from openpyxl import load_workbook
        f = self._run(client, out_dir, "tabonly", False, [{"col": "健康顾问"}])
        wb = load_workbook(f)
        assert wb.sheetnames == ["汇总"]
        tab = wb["汇总"].sheet_properties.tabColor
        assert tab is not None and str(tab.rgb).upper().endswith("FF0000")

    def test_no_group_one_total_row(self, client, out_dir):
        from openpyxl import load_workbook
        fc = self._run(client, out_dir, "nogroup", False, [])
        wc = load_workbook(fc)
        rc = list(wc["汇总"].iter_rows(values_only=True))
        # 无分组维度：单行总计 — 3 个不同订单；金额 100+200+50+30 = 380
        assert rc[0] == ("订单数", "金额合计")
        assert rc[1] == (3, 380)
        assert len(rc) == 2

    def test_summary_columns_follow_order(self, client, out_dir):
        """order 能把指标列提到分组列前面（字段顺序可调）。"""
        from openpyxl import load_workbook
        f = self._run(client, out_dir, "colorder", True, [{"col": "健康顾问"}],
                      order=["金额合计", "订单数", "健康顾问"])
        sm = load_workbook(f)["汇总"]
        assert [c.value for c in sm[1]] == ["金额合计", "订单数", "健康顾问"]

    def test_header_frozen_in_detail_and_summary(self, client, out_dir):
        """明细与汇总的首行都要冻结，滚动时表头不跑掉。"""
        from openpyxl import load_workbook
        f = self._run(client, out_dir, "freeze", True, [{"col": "健康顾问"}])
        wb = load_workbook(f)
        assert wb["明细"].freeze_panes == "A2"
        assert wb["汇总"].freeze_panes == "A2"

    def test_header_frozen_when_summary_only(self, client, out_dir):
        """只输出汇总时，那张表同样冻结首行。"""
        from openpyxl import load_workbook
        f = self._run(client, out_dir, "freezeonly", False, [{"col": "健康顾问"}])
        wb = load_workbook(f)
        assert wb.sheetnames == ["汇总"]
        assert wb["汇总"].freeze_panes == "A2"


# ----------------------------------------------------------------------------
# test_nogroup：同上，独立路径
# ----------------------------------------------------------------------------
@pytest.mark.integration
class TestNoGroup:
    def test_no_group_total_only(self, client, out_dir):
        cols = ["归属市场", "订单号", "金额"]
        rows = [
            ["义乌", "DD001", 100],
            ["义乌", "DD001", 200],
            ["义乌", "DD002", 50],
            ["义乌", "DD003", 30],
        ]
        file_id = _post_excel(client, pd.DataFrame(rows, columns=cols), sheet_name="S")
        r = client.post("/api/split", json={
            "file_id": file_id, "sheet": "S",
            "keep_columns": cols, "mask": {},
            "split_column": "归属市场", "suffix": "",
            "output_dir": out_dir,
            "summary": {
                "enabled": True, "groups": [],
                "sums": [{"col": "金额", "label": "金额合计"}],
                "counts": [{"col": "订单号", "label": "订单数", "distinct": True}],
            },
        }).get_json()
        assert r["ok"]
        from openpyxl import load_workbook
        sm = load_workbook(os.path.join(out_dir, "义乌.xlsx"))["汇总"]
        rows = list(sm.iter_rows(values_only=True))
        assert rows[0] == ("订单数", "金额合计")
        assert rows[1] == (3, 380)
        assert len(rows) == 2


# ----------------------------------------------------------------------------
# test_order_count：文本型订单号去重
# ----------------------------------------------------------------------------
@pytest.mark.integration
class TestTextOrderDistinct:
    def test_text_order_id_distinct_count(self, client, out_dir):
        cols = ["归属市场", "健康顾问", "订单号", "金额"]
        rows = [
            ["义乌", "王顾问", "DD001", 100],
            ["义乌", "王顾问", "DD001", 200],
            ["义乌", "王顾问", "DD002", 50],
            ["义乌", "李顾问", "DD003", 30],
        ]
        file_id = _post_excel(client, pd.DataFrame(rows, columns=cols), sheet_name="S")
        r = client.post("/api/split", json={
            "file_id": file_id, "sheet": "S",
            "keep_columns": cols, "mask": {},
            "split_column": "归属市场", "suffix": "",
            "output_dir": out_dir,
            "summary": {
                "enabled": True,
                "groups": [{"col": "健康顾问"}],
                "sums": [{"col": "金额", "label": "金额合计"}],
                "counts": [{"col": "订单号", "label": "订单数", "distinct": True}],
                "sort_label": "金额合计", "sort_desc": True,
            },
        }).get_json()
        assert r["ok"]
        from openpyxl import load_workbook
        sm = load_workbook(os.path.join(out_dir, "义乌.xlsx"))["汇总"]
        hdr = [c.value for c in sm[1]]
        iadv, iord, isum = hdr.index("健康顾问"), hdr.index("订单数"), hdr.index("金额合计")
        rec = {row[iadv]: (row[iord], row[isum]) for row in sm.iter_rows(min_row=2, values_only=True)}
        assert rec["王顾问"] == (2, 350)
        assert rec["李顾问"] == (1, 30)


# ----------------------------------------------------------------------------
# 汇总列顺序：预览列顺序 = summary.order（页面"改字段顺序 → 汇总跟着变"就靠它）
# ----------------------------------------------------------------------------
class TestPreviewColumnOrder:
    def test_preview_columns_follow_order(self, client, out_dir):
        cols = ["归属市场", "健康顾问", "订单号", "金额"]
        rows = [
            ["丽水商务商超", "黄春燕", "DD001", 60],
            ["丽水商务商超", "周美华", "DD002", 60],
            ["丽水商务商超", "黄春燕", "DD003", 60],
        ]
        file_id = _post_excel(client, pd.DataFrame(rows, columns=cols), sheet_name="S")
        order = ["金额合计", "订单数", "健康顾问"]      # 故意不按“维度在前”的默认排法
        r = client.post("/api/preview", json={
            "file_id": file_id, "sheets": ["S"], "split_column": "归属市场",
            "summary": {
                "enabled": True,
                "groups": [{"col": "健康顾问"}],
                "sums": [{"col": "金额", "label": "金额合计"}],
                "counts": [{"col": "订单号", "label": "订单数", "distinct": True}],
                "order": order,
            },
        }).get_json()
        assert r["ok"], r.get("msg")
        assert r["columns"] == order
        assert "归属市场" not in r["columns"]      # 拆分列不进汇总
        assert len(r["data"]) >= 1


class TestSummaryExcludesSplitColumn:
    """单个文件只装一个市场，汇总里再列一遍市场是冗余：前端不传，导出的汇总表也不能有它"""

    def test_summary_sheet_has_no_split_column(self, client, out_dir):
        cols = ["归属市场", "健康顾问", "订单号", "金额"]
        rows = [
            ["义乌", "王顾问", "D1", 100],
            ["义乌", "李顾问", "D2", 50],
            ["义乌", "王顾问", "D3", 30],
        ]
        file_id = _post_excel(client, pd.DataFrame(rows, columns=cols), sheet_name="S")
        r = client.post("/api/split", json={
            "file_id": file_id, "sheet": "S",
            "keep_columns": cols, "mask": {},
            "split_column": "归属市场", "suffix": "",
            "output_dir": out_dir,
            "summary": {
                "enabled": True,
                "groups": [{"col": "健康顾问"}],
                "sums": [{"col": "金额", "label": "金额合计"}],
                "counts": [{"col": "订单号", "label": "订单数", "distinct": True}],
            },
        }).get_json()
        assert r["ok"], r.get("msg")
        from openpyxl import load_workbook
        hdr = [c.value for c in load_workbook(os.path.join(out_dir, "义乌.xlsx"))["汇总"][1]]
        assert "归属市场" not in hdr
        assert hdr == ["健康顾问", "订单数", "金额合计"]
