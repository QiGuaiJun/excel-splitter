# -*- coding: utf-8 -*-
"""人员判断记忆（cfg_person_decision）重放引擎的单元测试。

不依赖 MySQL：用一个最小的内存假游标模拟 cursor 行为，验证
- 合并时保留行的挑选规则（在职优先 → 号多优先 → id 小）
- 号码归属：号码从别人名下挪到目标人名下
- 定状态：只改状态，离职清空离职时间
- 确认分离：只计数、不动数据
- 全部改动写 log_person_fix
"""
import pytest

from services.person_decision import _pick_keep, _record, apply_decisions


class FakeCursor:
    """够用的假游标：按 SQL 关键字做最小模拟。"""

    def __init__(self, people, phones, conflicts=None):
        # people: {id: {"id":..,"在职状态":..,"员工姓名":..}}
        self.people = {p["id"]: dict(p) for p in people}
        # phones: [(人员ID, 手机号)]
        self.phones = [tuple(x) for x in phones]
        self.conflicts = list(conflicts or [])
        self.logs = []
        self._queue = []
        self._last = []

    # --- 查询 ---
    def execute(self, sql, params=None):
        p = params or ()
        s = " ".join(sql.split())
        self._last = []

        if s.startswith("SELECT id, 在职状态 FROM dim_person WHERE id IN"):
            ids = set(p)
            for pid, row in self.people.items():
                if pid in ids:
                    self._last.append({"id": pid, "在职状态": row.get("在职状态", "")})
            self._queue = list(self._last)
            return

        if s.startswith("SELECT COUNT(*) n FROM dim_person_phone WHERE 人员ID"):
            n = sum(1 for pid, _ in self.phones if pid == p[0])
            self._last = [{"n": n}]
            self._queue = list(self._last)
            return

        if s.startswith("SELECT id FROM dim_person WHERE 员工姓名"):
            for pid, row in self.people.items():
                if row.get("员工姓名") == p[0]:
                    self._last.append({"id": pid})
            self._queue = list(self._last)
            return

        if s.startswith("SELECT 人员ID FROM dim_person_phone WHERE 手机号"):
            for pid, ph in self.phones:
                if ph == p[0]:
                    self._last.append({"人员ID": pid})
            self._queue = list(self._last)
            return

        if s.startswith("SELECT 在职状态 FROM dim_person WHERE id"):
            row = self.people.get(p[0])
            self._last = [{"在职状态": row.get("在职状态", "") if row else ""}]
            self._queue = list(self._last)
            return

        if s.startswith("SELECT 员工姓名 FROM dim_person WHERE id"):
            row = self.people.get(p[0])
            self._last = [{"员工姓名": row.get("员工姓名", "") if row else ""}]
            self._queue = list(self._last)
            return

        # 其它 SELECT（load_decisions）返回空
        self._queue = []

    def fetchall(self):
        return self._queue

    def fetchone(self):
        return self._queue[0] if self._queue else None

    def executemany(self, sql, rows):
        for r in rows:
            self.execute(sql, r)

    # --- 写 ---
    def _do(self, sql, params):
        pass


class WriteCursor(FakeCursor):
    """在 FakeCursor 基础上真正执行写操作。"""

    def execute(self, sql, params=None):
        p = params or ()
        s = " ".join(sql.split())
        if s.startswith("UPDATE dim_person_phone SET 人员ID"):
            new, old = p
            self.phones = [(new if pid == old else pid, ph) for pid, ph in self.phones]
            self._last, self._queue = [], []
            return
        if s.startswith("UPDATE dim_person_conflict SET 涉及人员ID"):
            new, old = p
            for c in self.conflicts:
                if c.get("涉及人员ID") == old:
                    c["涉及人员ID"] = new
            self._last, self._queue = [], []
            return
        if s.startswith("DELETE FROM dim_person WHERE id"):
            self.people.pop(p[0], None)
            self._last, self._queue = [], []
            return
        if s.startswith("INSERT INTO log_person_fix"):
            self.logs.append(p)
            self._last, self._queue = [], []
            return
        if s.startswith("DELETE FROM dim_person_phone WHERE 手机号"):
            self.phones = [(pid, ph) for pid, ph in self.phones if ph != p[0]]
            self._last, self._queue = [], []
            return
        if s.startswith("INSERT INTO dim_person_phone"):
            self.phones.append((p[0], p[1]))
            self._last, self._queue = [], []
            return
        if s.startswith("UPDATE dim_person SET 在职状态"):
            new, pid = p
            if pid in self.people:
                self.people[pid]["在职状态"] = new
            self._last, self._queue = [], []
            return
        if s.startswith("UPDATE dim_person SET 离职时间"):
            self._last, self._queue = [], []
            return
        super().execute(sql, params)


def D(**kw):
    base = {
        "id": 1, "规则类型": "", "识别姓名": "", "识别手机号": "",
        "关联姓名": "", "关联手机号": "", "目标值": "", "冲突类型": "",
        "置信度": "确定", "原话": "", "来源": "test",
    }
    base.update(kw)
    return base


class TestPickKeep:
    def test_prefer_on_duty(self):
        cur = FakeCursor(
            [{"id": 1, "在职状态": "离职"}, {"id": 2, "在职状态": "在职"}],
            [(1, "11111111111"), (1, "22222222222"), (2, "33333333333")],
        )
        assert _pick_keep(cur, [1, 2]) == 2

    def test_more_phones_wins_when_status_same(self):
        cur = FakeCursor(
            [{"id": 1, "在职状态": "在职"}, {"id": 2, "在职状态": "在职"}],
            [(1, "11111111111"), (1, "22222222222"), (2, "33333333333")],
        )
        assert _pick_keep(cur, [1, 2]) == 1

    def test_smaller_id_when_tied(self):
        cur = FakeCursor(
            [{"id": 7, "在职状态": "在职"}, {"id": 3, "在职状态": "在职"}],
            [(7, "11111111111"), (3, "33333333333")],
        )
        assert _pick_keep(cur, [7, 3]) == 3


class TestApplyDecisions:
    def test_same_name_merge_keeps_on_duty(self):
        cur = WriteCursor(
            [
                {"id": 1, "员工姓名": "方建文", "在职状态": "离职"},
                {"id": 2, "员工姓名": "方建文", "在职状态": "在职"},
            ],
            [(1, "11111111111"), (2, "22222222222")],
        )
        stat = apply_decisions(cur, [D(规则类型="同名人合并", 识别姓名="方建文")])
        assert stat["同名人合并"] == 1
        assert 2 in cur.people and 1 not in cur.people
        assert len([1 for pid, _ in cur.phones if pid == 2]) == 2
        assert cur.logs, "合并必须留痕"

    def test_number_ownership_moves_phone(self):
        cur = WriteCursor(
            [
                {"id": 1, "员工姓名": "何雅平", "在职状态": "在职"},
                {"id": 2, "员工姓名": "森山铁皮-何雅平", "在职状态": "在职"},
            ],
            [(1, "13616713008")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="号码归属", 识别姓名="森山铁皮-何雅平",
              识别手机号="13616713008", 目标值="何雅平"),
        ])
        assert stat["号码归属"] == 1
        holders = [pid for pid, ph in cur.phones if ph == "13616713008"]
        assert holders == [1]

    def test_status_updates_and_leaves_trace(self):
        cur = WriteCursor([{"id": 5, "员工姓名": "余冬花", "在职状态": "在职"}],
                          [(5, "13456809866")])
        stat = apply_decisions(cur, [
            D(规则类型="定状态", 识别姓名="余冬花", 识别手机号="13456809866",
              目标值="离职"),
        ])
        assert stat["定状态"] == 1
        assert cur.people[5]["在职状态"] == "离职"
        assert any(x[3] == "在职状态" for x in cur.logs)

    def test_status_noop_when_already_same(self):
        cur = WriteCursor([{"id": 5, "员工姓名": "甲", "在职状态": "在职"}], [(5, "1")])
        stat = apply_decisions(cur, [
            D(规则类型="定状态", 识别姓名="甲", 识别手机号="1", 目标值="在职"),
        ])
        assert stat["定状态"] == 0
        assert not any(x[3] == "在职状态" for x in cur.logs)

    def test_confirm_split_touches_nothing(self):
        cur = WriteCursor([{"id": 1, "员工姓名": "张燕", "在职状态": "离职"},
                           {"id": 2, "员工姓名": "张燕", "在职状态": "离职"}],
                          [(1, "11111111111"), (2, "22222222222")])
        before = dict(cur.people)
        stat = apply_decisions(cur, [
            D(规则类型="确认分离", 识别姓名="张燕", 目标值="3"),
        ])
        assert stat["确认分离"] == 1
        assert cur.people == before
        assert not cur.logs

    def test_single_person_merge_is_skipped(self):
        cur = WriteCursor([{"id": 1, "员工姓名": "独苗", "在职状态": "在职"}],
                          [(1, "11111111111")])
        stat = apply_decisions(cur, [D(规则类型="同名人合并", 识别姓名="独苗")])
        assert stat["同名人合并"] == 0
        assert stat["跳过"] == 1
