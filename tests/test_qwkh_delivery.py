# -*- coding: utf-8 -*-
"""企微客户添加：下载明细总表 + 生成交差文件（与积分加钱购对齐，2026-12-22）。

纯函数/本地临时目录测试，不依赖 MySQL。
"""
import csv
import io

from services import qwkh


def _row(adder, market, store="某门店", code="T1", t="2026/12/21 10:00", src="扫一扫"):
    return {"添加人": adder, "归属市场": market, "门店编码": code,
            "门店名称": store, "添加时间": t, "来源": src}


class TestDetailCsv:
    def test_csv_columns_bom_and_all_rows(self):
        keep, _ = qwkh.load_config()
        rows = [
            _row("蔡晓春", "台州商务商超"),
            _row("张三", "上海市场", store='店,含"引号"'),
            _row("森山健康管家1号", qwkh.NOT_FOUND, store="业务员", code=""),
        ]
        data = qwkh.build_detail_csv(rows, keep)
        assert data.startswith(b"\xef\xbb\xbf")   # UTF-8-SIG，Excel 直接打开中文不乱码
        text = data.decode("utf-8-sig")
        parsed = list(csv.reader(io.StringIO(text)))
        assert parsed[0] == keep
        assert len(parsed) == 1 + 3
        assert parsed[1][0] == "蔡晓春"
        assert parsed[2][3] == '店,含"引号"'
        assert parsed[3][4] == "2026/12/21 10:00"


class TestDeliveryGroupsAndFiles:
    def _rows(self):
        return [
            _row("蔡晓春", "台州商务商超"),
            _row("蔡晓春", "台州商务商超"),
            _row("张三", "台州商务商超"),
            _row("李四", "上海市场"),
            _row("李四", "上海市场"),
            _row("小森", qwkh.NOT_FOUND, store="业务员", code=""),
        ]

    def test_groups_conserve_rows_and_summary_has_total(self):
        keep, scfg = qwkh.load_config()
        groups = qwkh.build_delivery_groups(self._rows(), keep, scfg)
        assert [g[0] for g in groups] == ["台州商务商超", "上海市场", qwkh.NOT_FOUND]
        assert sum(len(g[1]) for g in groups) == 6
        for name, detail, summary in groups:
            assert summary, name
            assert list(summary[0].keys()) == ["添加人", "门店名称", "企微好友数"]
            total = summary[-1]
            assert total["添加人"] == "合计"
            assert int(total["企微好友数"]) == len(detail)

    def test_write_group_creates_two_sheet_workbook(self, tmp_path):
        import openpyxl

        keep, scfg = qwkh.load_config()
        groups = qwkh.build_delivery_groups(self._rows(), keep, scfg)
        market, detail, summary = groups[0]
        fname = qwkh.write_delivery_group(str(tmp_path), market, detail, summary, keep, "1222")
        assert fname == "台州商务商超-企微客户添加明细（1222）.xlsx"

        wb = openpyxl.load_workbook(str(tmp_path / fname))
        assert wb.sheetnames == ["明细", "汇总"]
        ws = wb["明细"]
        assert [c.value for c in ws[1]] == keep
        assert ws.max_row == 1 + len(detail)
        assert ws.cell(2, 1).value == "蔡晓春"

        ws2 = wb["汇总"]
        assert [c.value for c in ws2[1]] == ["添加人", "门店名称", "企微好友数"]
        last = ws2.max_row
        assert ws2.cell(last, 1).value == "合计"
        assert ws2.cell(last, 3).value == len(detail)
        assert isinstance(ws2.cell(last, 3).value, int)
        wb.close()

    def test_write_group_sanitizes_market_filename(self, tmp_path):
        keep, _ = qwkh.load_config()
        fname = qwkh.write_delivery_group(
            str(tmp_path), "市场A/跨店*B", [_row("x", "市场A/跨店*B")], [], keep, "1222")
        assert "/" not in fname and "*" not in fname
        assert fname.endswith("-企微客户添加明细（1222）.xlsx")

    def test_write_delivery_files_returns_manifest(self, tmp_path, monkeypatch):
        monkeypatch.setattr(qwkh, "fetch_batch_rows", lambda batch: self._rows())
        files, total = qwkh.write_delivery_files(str(tmp_path), "qwkh-test", suffix="1222")
        assert total == 6
        assert len(files) == 3
        assert {f["市场"]: f["行数"] for f in files} == {
            "台州商务商超": 3, "上海市场": 2, qwkh.NOT_FOUND: 1}
        for f in files:
            assert (tmp_path / f["文件名"]).is_file()

    def test_write_delivery_files_empty_batch(self, tmp_path, monkeypatch):
        monkeypatch.setattr(qwkh, "fetch_batch_rows", lambda batch: [])
        assert qwkh.write_delivery_files(str(tmp_path), "empty") == ([], 0)


class TestApiRoutes:
    def _client(self):
        from flask import Flask
        from api import qwkh as qwkh_api
        app = Flask(__name__)
        app.register_blueprint(qwkh_api.bp, url_prefix="/api")
        return app.test_client()

    def test_download_detail_csv(self, monkeypatch):
        monkeypatch.setattr(qwkh, "export_detail_csv", lambda batch: "添加人\n张三\n".encode("utf-8-sig"))
        r = self._client().get("/api/qwkh/download-detail?batch=qwkh-x")
        assert r.status_code == 200
        assert r.data.startswith(b"\xef\xbb\xbf")
        assert "attachment" in r.headers.get("Content-Disposition", "")

    def test_generate_delivery_validates_dir_and_returns_manifest(self, monkeypatch, tmp_path):
        c = self._client()
        r = c.post("/api/qwkh/generate-delivery", json={"batch": "qwkh-x", "output_dir": ""})
        assert r.status_code == 400

        monkeypatch.setattr(qwkh, "write_delivery_files", lambda out, batch, suffix=None: (
            [{"市场": "上海市场", "行数": 2, "文件名": "上海市场-企微客户添加明细（1222）.xlsx"}], 2))
        r = c.post("/api/qwkh/generate-delivery",
                   json={"batch": "qwkh-x", "output_dir": str(tmp_path)})
        assert r.status_code == 200
        j = r.get_json()
        assert j["ok"] is True
        assert j["data"]["总文件数"] == 1
        assert j["data"]["总记录数"] == 2
