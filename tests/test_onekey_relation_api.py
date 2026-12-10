# -*- coding: utf-8 -*-
"""一键关系 API 测试：上传 CSV → 返回带三列的 xlsx/CSV。"""
import io

import pytest

from app import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _csv_bytes():
    return ("买家姓名,订单号,买家手机号\n"
            "张三,E1,13800138000\n"
            "李四,E2,13900139000\n").encode("utf-8")


def test_upload_csv_returns_file_with_stats(client, monkeypatch):
    from services import onekey_relation as okr
    monkeypatch.setattr(okr, "match_phones", lambda phones: {
        "13800138000": {"健康顾问": "王芳", "归属市场": "上海市场", "健康值": 100}
    })
    resp = client.post("/api/onekey-relation/upload",
                       data={"file": (io.BytesIO(_csv_bytes()), "test.csv")},
                       content_type="multipart/form-data")
    assert resp.status_code == 200
    assert "X-Onekey-Stats" in resp.headers
    import json
    stats = json.loads(resp.headers["X-Onekey-Stats"])
    assert stats["rows"] == 2
    assert stats["matched"] == 1
    assert stats["not_found"] == 1
    # CSV 输入 → CSV 输出（同格式），带 UTF-8 BOM
    assert resp.data.startswith(b"\xef\xbb\xbf")
    text = resp.data.decode("utf-8-sig")
    assert text.splitlines()[0].startswith("健康顾问,归属市场,健康值,买家姓名")
    assert "王芳,上海市场,100,张三" in text


def test_upload_rejects_bad_extension(client):
    resp = client.post("/api/onekey-relation/upload",
                       data={"file": (io.BytesIO(b"x"), "bad.exe")},
                       content_type="multipart/form-data")
    assert resp.status_code == 400
    assert not resp.get_json()["ok"]


def test_upload_no_file(client):
    resp = client.post("/api/onekey-relation/upload", data={},
                       content_type="multipart/form-data")
    assert resp.status_code == 400
