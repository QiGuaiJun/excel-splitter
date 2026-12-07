# -*- coding: utf-8 -*-
"""变更记录 API 测试（Flask test_client）。"""
import pytest
from app import app


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def test_batches(client):
    r = client.get("/api/roster-audit/batches")
    assert r.status_code == 200
    j = r.get_json()
    assert j["ok"] and isinstance(j["data"], list)
    assert len(j["data"]) > 0  # 迁移历史14批
    assert "批次ID" in j["data"][0] and "状态" in j["data"][0]


def test_batches_filter(client):
    r = client.get("/api/roster-audit/batches?source=历史迁移")
    j = r.get_json()
    assert j["ok"] and all(b["触发来源"] == "历史迁移" for b in j["data"])


def test_changes(client):
    r = client.get("/api/roster-audit/changes?result=成功&limit=5")
    j = r.get_json()
    assert j["ok"] and isinstance(j["data"], list)
    assert all(c["结果"] == "成功" for c in j["data"])


def test_changes_by_batch(client):
    r = client.get("/api/roster-audit/batches")
    bid = r.get_json()["data"][0]["批次ID"]
    r2 = client.get("/api/roster-audit/changes?batch=%s" % bid)
    j = r2.get_json()
    assert j["ok"] and all(c["批次ID"] == bid for c in j["data"])


def test_person_trace(client):
    r = client.get("/api/roster-audit/person?kw=刘慧飞")
    j = r.get_json()
    assert j["ok"] and isinstance(j["data"], list)


def test_person_trace_empty(client):
    r = client.get("/api/roster-audit/person")
    assert r.get_json()["data"] == []


def test_summary(client):
    r = client.get("/api/roster-audit/summary")
    j = r.get_json()
    assert j["ok"] and j["data"]["batches"] >= 14 and j["data"]["changes"] >= 4420


def test_export(client):
    r = client.get("/api/roster-audit/export")
    assert r.status_code == 200
    assert "spreadsheetml" in r.headers["Content-Type"]
    assert r.data[:2] == b"PK"  # xlsx = zip
