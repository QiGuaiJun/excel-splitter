# -*- coding: utf-8 -*-
"""治理脚本备份表保留策略（2026-12-28 认知审计阶段 0）：
治理成功后只保留最近 N 个时间戳的 *_bak_，更早的 DROP，避免每次治理无限堆积。"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("govern_person_bak", ROOT / "scripts" / "govern_person.py")
gp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gp)


class _FakeCursor:
    def __init__(self, tables):
        self.tables = tables
        self.executed = []
        self._rows = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if sql.strip().upper().startswith("SELECT"):
            self._rows = [{"TABLE_NAME": t} for t in self.tables]
        else:
            self._rows = []

    def fetchall(self):
        return self._rows


def _tables(stamps):
    out = []
    for st in stamps:
        for base in ("dim_person", "dim_person_phone", "dim_person_conflict"):
            out.append("%s_bak_%s" % (base, st))
    return out


def test_keeps_latest_two_stamps_and_drops_older():
    cur = _FakeCursor(_tables(["20261221_115109", "20261228_130948", "20261226_142544"]))
    dropped = gp.prune_old_bak_tables(cur, "memberworkbench", keep=2)
    assert sorted(dropped) == sorted("%s_bak_20261221_115109" % b for b in
                                     ("dim_person", "dim_person_phone", "dim_person_conflict"))
    drops = [s for s, _ in cur.executed if s.strip().upper().startswith("DROP TABLE")]
    assert len(drops) == 3
    assert all("20261221_115109" in s for s in drops)


def test_keeps_all_when_fewer_than_keep():
    cur = _FakeCursor(_tables(["20261228_130948"]))
    assert gp.prune_old_bak_tables(cur, "memberworkbench", keep=2) == []
    assert not [s for s, _ in cur.executed if s.strip().upper().startswith("DROP TABLE")]


def test_keep_minimum_one_never_drops_latest():
    cur = _FakeCursor(_tables(["20261221_115109", "20261228_130948"]))
    dropped = gp.prune_old_bak_tables(cur, "memberworkbench", keep=0)
    assert len(dropped) == 3
    assert all("20261221_115109" in d for d in dropped)
