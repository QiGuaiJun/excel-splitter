# -*- coding: utf-8 -*-
"""变更记录 API 测试（Flask test_client）。"""
import pytest

# 认知审计 C2：DB 不可达时在收集阶段 skip，避免新人无 MySQL 时 setup 阶段 ERROR
from conftest import mysql_reachable_from_config
pytestmark = pytest.mark.db
pytest.importorskip("pymysql")
if not mysql_reachable_from_config():
    pytest.skip("MySQL 不可达，跳过变更记录 API 测试", allow_module_level=True)

from app import app
from db.memberworkbench import get_mw_connection
from services import roster_audit as ra


@pytest.fixture(scope="module", autouse=True)
def seed_audit_batch():
    """自建测试批次与明细，确保空库与正式库都能独立通过。"""
    bid = ra.start_batch(ra.SRC_MIGRATE, summary="API自测批次", voucher="test-api-v1")
    ra.add_change(
        bid, name="__API测试人", phone="13900011122", field="岗位角色",
        old="兼职", new="专职", operator="测试", source=ra.SRC_MIGRATE,
    )
    ra.end_batch(bid, status=ra.ST_OK, total=1, ok=1, fail=0)
    try:
        yield bid
    finally:
        c = get_mw_connection()
        with c.cursor() as cur:
            cur.execute("DELETE FROM log_roster_change WHERE 批次ID=%s", (bid,))
            cur.execute("DELETE FROM log_roster_batch WHERE 批次ID=%s", (bid,))
        c.commit()
        c.close()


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
    assert len(j["data"]) >= 1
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
    assert j["ok"] and j["data"]["batches"] >= 1 and j["data"]["changes"] >= 1


def test_export(client):
    r = client.get("/api/roster-audit/export")
    assert r.status_code == 200
    assert "spreadsheetml" in r.headers["Content-Type"]
    assert r.data[:2] == b"PK"  # xlsx = zip
