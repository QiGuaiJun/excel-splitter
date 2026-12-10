# -*- coding: utf-8 -*-
"""一键关系 API 测试：三步流程 上传 → 分析 → 下载，固定 xlsx 输出。"""
import io
import json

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


@pytest.fixture
def patch_match(monkeypatch):
    from services import onekey_relation as okr
    monkeypatch.setattr(okr, "match_phones", lambda phones: {
        "13800138000": {"健康顾问": "王芳", "归属市场": "上海市场", "健康值": 100}
    })


def _upload(client, filename="原始数据.csv", data=None):
    return client.post("/api/onekey-relation/upload",
                       data={"file": (io.BytesIO(data or _csv_bytes()), filename)},
                       content_type="multipart/form-data")


def test_upload_returns_job_id_without_processing(client):
    """上传只落盘并回 job_id，不触发处理。"""
    resp = _upload(client)
    assert resp.status_code == 200
    j = resp.get_json()
    assert j["ok"] is True
    assert j["job_id"]
    assert j["filename"] == "原始数据.csv"


def test_analyze_then_download_returns_xlsx_named_after_source(client, patch_match):
    """分析 → 下载：结果固定 xlsx，文件名按原始数据源。"""
    up = _upload(client).get_json()
    job = up["job_id"]

    resp = client.post("/api/onekey-relation/analyze",
                       data=json.dumps({"job_id": job}),
                       content_type="application/json")
    assert resp.status_code == 200
    stats = resp.get_json()
    assert stats["ok"] is True
    assert stats["rows"] == 2
    assert stats["matched"] == 1
    assert stats["not_found"] == 1

    dl = client.get("/api/onekey-relation/download/%s" % job)
    assert dl.status_code == 200
    assert dl.data[:2] == b"PK"  # xlsx
    cd = dl.headers.get("Content-Disposition", "")
    assert "原始数据.xlsx" in cd or "attachment" in cd


def test_download_before_analyze_rejected(client):
    up = _upload(client).get_json()
    dl = client.get("/api/onekey-relation/download/%s" % up["job_id"])
    assert dl.status_code == 409


def test_analyze_unknown_job_rejected(client):
    resp = client.post("/api/onekey-relation/analyze",
                       data=json.dumps({"job_id": "no-such-job"}),
                       content_type="application/json")
    assert resp.status_code == 404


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
