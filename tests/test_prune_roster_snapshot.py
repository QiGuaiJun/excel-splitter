# -*- coding: utf-8 -*-
"""roster_snapshot 清理策略测试（2026-12-28 认知审计阶段 0）。"""
import gzip
import importlib.util
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "prune_roster_snapshot", ROOT / "scripts" / "prune_roster_snapshot.py")
ps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ps)


def _row(sid, t, source="治理前"):
    return {"快照ID": sid, "快照时间": t, "触发来源": source, "行数": 1}


def test_keeps_at_most_keep_rows_within_window():
    now = datetime(2026, 12, 28, 14, 0, 0)
    rows = [_row(i, datetime(2026, 12, 20, 10, 0)) for i in range(1, 61)]
    keep, drop = ps.plan_retention(rows, keep=50, days=30, now=now)
    assert len(keep) == 50 and len(drop) == 10
    assert keep == sorted([i for i in range(11, 61)], reverse=True) or set(keep) == set(range(11, 61))
    assert set(drop) == set(range(1, 11))


def test_drops_rows_older_than_window_even_if_within_keep():
    now = datetime(2026, 12, 28, 14, 0, 0)
    rows = [_row(1, datetime(2026, 11, 1, 10, 0)), _row(2, datetime(2026, 12, 27, 10, 0))]
    keep, drop = ps.plan_retention(rows, keep=50, days=30, now=now)
    assert keep == [2] and drop == [1]


def test_keeps_all_when_fewer_than_keep():
    now = datetime(2026, 12, 28, 14, 0, 0)
    rows = [_row(1, datetime(2026, 12, 20, 10, 0)), _row(2, datetime(2026, 12, 21, 10, 0))]
    keep, drop = ps.plan_retention(rows, keep=50, days=30, now=now)
    assert sorted(keep) == [1, 2] and drop == []


class _FakeCursor:
    def __init__(self, data):
        self.data = data
        self._one = None

    def execute(self, sql, params=None):
        if sql.startswith("SELECT"):
            sid = params[0]
            row = self.data.get(sid)
            self._one = dict(row) if row else None

    def fetchone(self):
        return self._one


def test_archive_ids_writes_gzip_jsonl(tmp_path):
    data = {
        1: {"快照ID": 1, "快照时间": datetime(2026, 12, 20, 10, 0), "触发来源": "治理前",
            "行数": 2, "数据JSON": '[{"a":1}]'},
        2: {"快照ID": 2, "快照时间": datetime(2026, 12, 21, 10, 0), "触发来源": "源文件:人事表",
            "行数": 1, "数据JSON": "[]"},
    }
    out = tmp_path / "drop.jsonl.gz"
    n = ps.archive_ids(_FakeCursor(data), [1, 2, 999], str(out))
    assert n == 2
    with gzip.open(out, "rt", encoding="utf-8") as f:
        lines = [json.loads(x) for x in f]
    assert [x["快照ID"] for x in lines] == [1, 2]
    assert lines[0]["快照时间"] == "2026-12-20 10:00:00"
    assert lines[0]["数据JSON"] == '[{"a":1}]'
    assert ps.count_gzip_lines(str(out)) == 2
