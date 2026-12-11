# -*- coding: utf-8 -*-
"""一键关系 API 测试（2026-12-11 改版：读库直出，不再上传）。

新契约：
- POST /api/onekey-relation/upload  → 410（上传步骤已废弃）
- POST /api/onekey-relation/analyze → 读 ods 全量 → 写结果表 → 回统计
- GET  /api/onekey-relation/download/<批次> → 从结果表导出 xlsx

匹配与写库都用假连接替换，测试只验证路由契约与导出，不碰真实库。
"""
import io
import json

import pytest

from app import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


class _FakeCursor:
    """最小游标替身：支持 context manager、execute、fetchone/fetchall。"""

    def __init__(self, store):
        self.store = store
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        s = " ".join(sql.split())
        low = s.lower()
        if low.startswith("delete"):
            self.store["rows"] = []
            self._rows = []
        elif "count(distinct 订单号)" in low or "count(*) as n_rows" in low:
            rows = self.store["rows"]
            self._rows = [{
                "n_rows": len(rows),
                "n_orders": len({r["订单号"] for r in rows}),
                "n_matched": sum(1 for r in rows if (r.get("健康值") or 0) > 0),
            }]
        elif low.startswith("select count(*)"):
            self._rows = [{"n": len(self.store["rows"])}]
        elif low.startswith("select") and "ads_onekey_relation_result" in low:
            self._rows = list(self.store["rows"])
        else:
            self._rows = []
        return self

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def executemany(self, sql, rows):
        self.store["rows"].extend(rows)


class _FakeConn:
    def __init__(self):
        self.store = {"rows": []}

    def cursor(self):
        return _FakeCursor(self.store)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


@pytest.fixture
def fake_env(monkeypatch):
    """把 get_mw_connection 与 run_from_ods 换成内存实现。"""
    from api import onekey_relation as api_mod
    from services import onekey_relation as okr

    conn = _FakeConn()
    monkeypatch.setattr(api_mod, "get_mw_connection", lambda: conn)

    def fake_run(c, batch_no, task_key="okrel"):
        rows = okr.build_result_rows(
            [
                {"订单号": "E1", "商品名称": "A", "订单状态": "已完成",
                 "订单创建时间": None, "买家姓名": "张三",
                 "买家手机号": "13800138000", "收货人手机号": "",
                 "订单抵用积分数": 0, "商品实际成交金额": 0,
                 "商品数量": "1", "订单商品总件数": "1"},
                {"订单号": "E2", "商品名称": "B", "订单状态": "已关闭",
                 "订单创建时间": None, "买家姓名": "李四",
                 "买家手机号": "13900139000", "收货人手机号": "",
                 "订单抵用积分数": 0, "商品实际成交金额": 0,
                 "商品数量": "1", "订单商品总件数": "1"},
            ],
            {"13800138000": {"健康顾问": "王芳", "归属市场": "上海市场",
                             "健康值": 100, "健康值原因": "自购唯一命中",
                             "匹配层": "花名册"}},
            batch_no, task_key)
        okr.write_result_rows(c.cursor(), rows)
        c.commit()
        return {"rows": len(rows), "matched": 1, "not_found": 1,
                "orders": 2, "phones": 2, "phones_matched": 1, "batch": batch_no}

    monkeypatch.setattr(okr, "run_from_ods", fake_run)
    monkeypatch.setattr(api_mod.okr, "run_from_ods", fake_run)
    return conn


def test_upload_is_gone(client):
    """上传步骤已废弃：明确回 410 并说明改读库，而不是静默失败。"""
    resp = client.post("/api/onekey-relation/upload",
                       data={"file": (io.BytesIO(b"x"), "a.csv")},
                       content_type="multipart/form-data")
    assert resp.status_code == 410
    j = resp.get_json()
    assert j["ok"] is False
    assert "直接读取订单库" in j["msg"]


def test_analyze_returns_stats_and_download_returns_xlsx(client, fake_env):
    """分析回统计；下载拿到的是 xlsx 文件。"""
    resp = client.post("/api/onekey-relation/analyze",
                       data=json.dumps({}),
                       content_type="application/json")
    assert resp.status_code == 200
    stats = resp.get_json()
    assert stats["ok"] is True
    assert stats["batch"]
    assert stats["rows"] == 2
    assert stats["orders"] == 2
    assert stats["matched"] == 1
    assert stats["not_found"] == 1
    assert "elapsed_sec" in stats

    dl = client.get("/api/onekey-relation/download/%s" % stats["batch"])
    assert dl.status_code == 200
    assert dl.data[:2] == b"PK"  # xlsx（zip）魔数
    assert "attachment" in dl.headers.get("Content-Disposition", "")


def test_download_unknown_batch_rejected(client, fake_env):
    """没跑过分析的批次 → 404，不能给出空文件。"""
    dl = client.get("/api/onekey-relation/download/no-such-batch")
    assert dl.status_code == 404
    assert dl.get_json()["ok"] is False


def test_analyze_accepts_explicit_batch(client, fake_env):
    """显式传批次号时按传入值落库（便于重跑同一批次）。"""
    resp = client.post("/api/onekey-relation/analyze",
                       data=json.dumps({"batch": "20261211-okrel"}),
                       content_type="application/json")
    assert resp.status_code == 200
    assert resp.get_json()["batch"] == "20261211-okrel"


def test_analyze_failure_returns_500(client, monkeypatch):
    """读库出错时回 500 且带错误信息，不吞异常。"""
    from api import onekey_relation as api_mod
    monkeypatch.setattr(api_mod, "get_mw_connection", _FakeConn)

    def boom(*a, **k):
        raise RuntimeError("数据库挂了")

    monkeypatch.setattr(api_mod.okr, "run_from_ods", boom)
    resp = client.post("/api/onekey-relation/analyze",
                       data=json.dumps({}), content_type="application/json")
    assert resp.status_code == 500
    j = resp.get_json()
    assert j["ok"] is False
    assert "数据库挂了" in j["msg"]
