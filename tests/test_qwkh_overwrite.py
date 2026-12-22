# -*- coding: utf-8 -*-
"""企微客户添加·入库语义必须是「覆盖」不是「追加」（用户 2026-12-22 明确）。

用 fake DB 捕获 run_batch 执行的 SQL，断言：
- 写新批次前先删掉 ods/dwd/ads 三表里其它批次的旧快照行；
- 同指纹重跑时按批次号删旧行，同时仍然清掉其它批次；
- 失败回滚时不提交。
"""
import pytest

from services import qwkh


class _FakeCursor:
    def __init__(self, log, lookups=None):
        self.log = log
        self.lookups = lookups or {}
        self._last_row = None
        self._last_sql = ""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.log.append((sql, params))
        self._last_sql = sql
        self._last_row = None
        if "log_qw_batch WHERE 指纹" in sql:
            self._last_row = self.lookups.get("row")

    def executemany(self, sql, seq):
        self.log.append((sql, list(seq)))

    def fetchone(self):
        if "SHOW INDEX" in self._last_sql:
            return {"Key_name": "idx_qw_ads_market"}
        return self._last_row

    def fetchall(self):
        return []


class _FakeConn:
    def __init__(self, log, lookups=None):
        self.log = log
        self.lookups = lookups or {}
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def cursor(self):
        return _FakeCursor(self.log, self.lookups)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


@pytest.fixture
def patch_env(tmp_path, monkeypatch):
    src = tmp_path / "企业微信客户添加记录2026-12-22.xlsx"
    src.write_bytes(b"x")

    monkeypatch.setattr(qwkh, "load_config", lambda: (["添加人", "归属市场", "门店编码", "门店名称", "添加时间", "来源"], {}))
    monkeypatch.setattr(qwkh, "read_source", lambda path: [{"客户名称": "A"}])
    monkeypatch.setattr(qwkh, "load_roster", lambda: {})
    monkeypatch.setattr(qwkh, "load_stores", lambda: ({}, set()))
    monkeypatch.setattr(qwkh, "enrich", lambda rows, roster, store_name, std: [
        dict(r, 匹配状态="匹配成功", 门店名称="店", 门店编码="M1", 归属市场="杭州") for r in rows
    ])
    monkeypatch.setattr(qwkh, "fingerprint", lambda name, mtime, nrows: "abcdef1234567890")

    logs = []
    conns = []

    def fake_get_conn():
        conn = _FakeConn(logs)
        conns.append(conn)
        return conn

    monkeypatch.setattr(qwkh, "get_mw_connection", fake_get_conn)
    return {"src": str(src), "logs": logs, "conns": conns}


def _find(logs, needle):
    return [(i, sql, params) for i, (sql, params) in enumerate(logs) if needle in sql]


def test_new_batch_overwrites_other_batches(patch_env):
    r = qwkh.run_batch(path=patch_env["src"])
    assert r["ok"] is True
    logs = patch_env["logs"]
    for table in ("ods_qw_contact", "dwd_qw_contact", "ads_qw_contact"):
        hits = _find(logs, "DELETE FROM %s WHERE 批次号<>" % table)
        assert len(hits) == 1, "缺少覆盖删除：%s" % table
        # 删除其它批次必须在对应 INSERT 之前
        insert_idx = [i for i, sql, _ in _find(logs, "INSERT INTO %s " % table)]
        assert insert_idx and hits[0][0] < insert_idx[0]
    assert patch_env["conns"][0].committed is True


def test_same_fingerprint_rerun_still_overwrites_others(patch_env, monkeypatch):
    """同指纹重跑：走「删本批次 + 重写」分支，也必须把其它批次清掉。"""
    # 第一次查询 log_qw_batch 返回已有批次
    import services.qwkh as mod

    orig_make = _FakeConn

    def make_conn_with_old(logs):
        conn = orig_make(logs, lookups={"row": {"批次号": "qwkh-old-batch"}})
        return conn

    monkeypatch.setattr(qwkh, "get_mw_connection", lambda: make_conn_with_old(patch_env["logs"]))
    r = qwkh.run_batch(path=patch_env["src"])
    assert r["ok"] is True
    assert r["batch_no"] == "qwkh-old-batch"
    logs = patch_env["logs"]
    # 先按本批次号删（原有行为）
    assert _find(logs, "DELETE FROM ads_qw_contact WHERE 批次号=%s")
    # 再清掉其它批次（新增的覆盖语义）
    for table in ("ods_qw_contact", "dwd_qw_contact", "ads_qw_contact"):
        assert _find(logs, "DELETE FROM %s WHERE 批次号<>" % table), table


def test_failure_rolls_back(patch_env, monkeypatch):
    def boom(cur, batch_no, rows, keep):
        raise RuntimeError("insert failed")

    monkeypatch.setattr(qwkh, "_write_ads", boom)
    r = qwkh.run_batch(path=patch_env["src"])
    assert r["ok"] is False
    assert "insert failed" in r["msg"]
    assert patch_env["conns"][0].rolled_back is True
