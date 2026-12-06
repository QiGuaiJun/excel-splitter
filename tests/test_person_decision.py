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

        if s.startswith("SELECT id, 归属市场, 所在部门 FROM dim_person WHERE 员工姓名"):
            for pid, row in self.people.items():
                if row.get("员工姓名") == p[0]:
                    self._last.append({
                        "id": pid,
                        "归属市场": row.get("归属市场", ""),
                        "所在部门": row.get("所在部门", ""),
                    })
            self._queue = list(self._last)
            return

        if s.startswith("SELECT id FROM dim_person WHERE 员工姓名"):
            for pid, row in self.people.items():
                if row.get("员工姓名") == p[0]:
                    self._last.append({"id": pid})
            self._queue = list(self._last)
            return

        if s.startswith("SELECT 人员ID FROM dim_person_phone WHERE 手机号"):
            # 两种调用：(手机号,) 以及 (手机号, id1, id2, ...)
            phone = p[0]
            allow = set(p[1:]) if len(p) > 1 else None
            for pid, ph in self.phones:
                if ph == phone and (allow is None or pid in allow):
                    self._last.append({"人员ID": pid})
            self._queue = list(self._last)
            return

        if s.startswith("SELECT COUNT(*) c FROM dim_person WHERE 员工姓名"):
            n = sum(1 for row in self.people.values() if row.get("员工姓名") == p[0])
            self._last = [{"c": n}]
            self._queue = list(self._last)
            return

        if s.startswith("SELECT 归属市场 FROM dim_person WHERE id"):
            row = self.people.get(p[0])
            self._last = [{"归属市场": row.get("归属市场", "") if row else ""}]
            self._queue = list(self._last)
            return

        if s.startswith("SELECT 在职状态 FROM dim_person WHERE id"):
            row = self.people.get(p[0])
            self._last = [{"在职状态": row.get("在职状态", "") if row else ""}]
            self._queue = list(self._last)
            return

        if s.startswith("SELECT 岗位角色, 是否健康顾问 FROM dim_person WHERE id"):
            row = self.people.get(p[0])
            self._last = [{"岗位角色": row.get("岗位角色", "") if row else "",
                           "是否健康顾问": row.get("是否健康顾问", 0) if row else 0}]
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
        if s.startswith("INSERT INTO dim_person "):
            new_id = max(self.people.keys(), default=0) + 1
            # 新版 INSERT 列序：(业务键,姓名,部门,市场,岗位角色,在职状态,入职,离职,来源,健康顾问)
            # 兼容旧版（无业务键）：(姓名,部门,市场,岗位角色,在职状态,...)
            if len(p) >= 10 and p[0] and len(p[0]) == 16:
                nm, role, status = p[1], p[4], p[5]
            else:
                nm, role, status = p[0], (p[3] if len(p) > 3 else ""), (p[4] if len(p) > 4 else "")
            self.people[new_id] = {
                "id": new_id, "员工姓名": nm, "在职状态": status, "岗位角色": role,
            }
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
        if s.startswith("UPDATE dim_person SET 员工姓名"):
            new, pid = p
            if pid in self.people:
                self.people[pid]["员工姓名"] = new
            self._last, self._queue = [], []
            self.rowcount = 1
            return
        if s.startswith("UPDATE dim_person_conflict SET 待裁决=1"):
            n = 0
            for c in self.conflicts:
                if c.get("涉及人员ID") == p[0] and c.get("待裁决") == 0:
                    c["待裁决"] = 1
                    c["裁决结果"] = ""
                    n += 1
            self._last, self._queue = [], []
            self.rowcount = n
            return
        if s.startswith("UPDATE dim_person_conflict SET 待裁决=0"):
            note, ctype = p[0], p[1]
            where = p[2]
            by_phone = "涉及手机号" in s
            n = 0
            for c in self.conflicts:
                if c.get("待裁决") != 1 or c.get("冲突类型") != ctype:
                    continue
                key = "涉及手机号" if by_phone else "涉及人员ID"
                if c.get(key) == where:
                    c["待裁决"] = 0
                    c["裁决结果"] = note
                    n += 1
            self._last, self._queue = [], []
            self.rowcount = n
            return
        if s.startswith("UPDATE dim_person SET 归属市场"):
            # 两种形式：(新市场, pid) 或 (新市场, 新部门, pid)
            if "所在部门" in s:
                new_mkt, new_dept, pid = p
            else:
                new_mkt, pid = p
                new_dept = None
            if pid in self.people:
                self.people[pid]["归属市场"] = new_mkt
                if new_dept is not None:
                    self.people[pid]["所在部门"] = new_dept
            self._last, self._queue = [], []
            self.rowcount = 1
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
        if s.startswith("UPDATE dim_person SET 岗位角色, 是否健康顾问") or \
           s.startswith("UPDATE dim_person SET 岗位角色=%s, 是否健康顾问"):
            new_role, flag, pid = p
            if pid in self.people:
                self.people[pid]["岗位角色"] = new_role
                self.people[pid]["是否健康顾问"] = flag
            self._last, self._queue = [], []
            self.rowcount = 1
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
        # 号码当前挂在「森山铁皮-何雅平」名下，用户判给「何雅平」→ 应搬过去
        cur = WriteCursor(
            [
                {"id": 1, "员工姓名": "何雅平", "在职状态": "在职"},
                {"id": 2, "员工姓名": "森山铁皮-何雅平", "在职状态": "在职"},
            ],
            [(2, "13616713008")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="号码归属", 识别姓名="森山铁皮-何雅平",
              识别手机号="13616713008", 目标值="何雅平"),
        ])
        assert stat["号码归属"] == 1
        holders = [pid for pid, ph in cur.phones if ph == "13616713008"]
        assert holders == [1]

    def test_number_ownership_noop_when_already_correct(self):
        # 号码已经在目标人名下：不能重复搬，也不能算成一次「修改」，否则每轮重放都会写一条日志
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "何雅平", "在职状态": "在职"}],
            [(1, "13616713008")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="号码归属", 识别姓名="何雅平",
              识别手机号="13616713008", 目标值="何雅平"),
        ])
        assert stat["号码归属"] == 0
        assert stat.get("已正确") == 1
        assert not cur.logs, "号码已经正确时不应再写改动日志"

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


class TestSamePhoneMerge:
    """「同号不同名 + 为同一人」= 必须是合并成人，而不是只把号码挪过去。

    只挪号会留下一具没有号码的空壳（实测：方建文1 存活、方建文 消失）。
    """

    def test_merges_two_names_into_one(self):
        cur = WriteCursor(
            [
                {"id": 1, "员工姓名": "方建文", "在职状态": "离职"},
                {"id": 2, "员工姓名": "方建文1", "在职状态": "在职"},
            ],
            [(2, "13857592833")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="同号合并", 识别姓名="方建文", 关联姓名="方建文1",
              识别手机号="13857592833", 目标值="方建文"),
        ])
        assert stat["同号合并"] == 1
        assert 2 in cur.people and 1 not in cur.people
        # 保留行必须按用户点名的名字改名，不能留下「方建文1」
        assert cur.people[2]["员工姓名"] == "方建文"
        assert len([1 for pid, _ in cur.phones if pid == 2]) == 1

    def test_single_side_renames_without_merging(self):
        """另一方只在辅助表、没进主档 —— 只改名，不合并，也不留空壳。"""
        cur = WriteCursor(
            [{"id": 4904, "员工姓名": "森山铁皮枫斗国草馆", "在职状态": "在职"}],
            [(4904, "18373030898")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="同号合并", 识别姓名="森山铁皮枫斗国草馆",
              关联姓名="江红艳", 识别手机号="18373030898", 目标值="江红艳"),
        ])
        assert stat["改名"] == 1
        assert cur.people[4904]["员工姓名"] == "江红艳"

    def test_same_name_is_skipped(self):
        cur = WriteCursor([{"id": 1, "员工姓名": "甲", "在职状态": "在职"}],
                          [(1, "1")])
        stat = apply_decisions(cur, [
            D(规则类型="同号合并", 识别姓名="甲", 关联姓名="甲"),
        ])
        assert stat["同号合并"] == 0

    def test_alias_only_in_aux_is_noop_when_main_already_correct(self):
        """别名只在辅助表、主名已在库且已持号 → 规则是保护性空操作，不留空壳、不改号。
        例：王雨薇（主名，持号17857097255）/ 森山健康管家6号（辅助表别名，未进主档）。
        """
        cur = WriteCursor(
            [{"id": 5229, "员工姓名": "王雨薇", "在职状态": "在职"}],
            [(5229, "17857097255")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="同号合并", 识别姓名="王雨薇", 关联姓名="森山健康管家6号",
              识别手机号="17857097255", 目标值="王雨薇", 原话="别名叫森山健康管家6号"),
        ])
        # 只有主名一条、且已是目标名 → 不合并、不改名，别名不会单独立人
        assert stat["同号合并"] == 0
        assert stat.get("改名", 0) == 0
        assert cur.people[5229]["员工姓名"] == "王雨薇"
        assert (5229, "17857097255") in cur.phones


class TestTicketRole:
    """按小票岗位补全岗位角色：专职→健康顾问标记，业务员→业务代表（不标记）。"""

    def test_consultant_role_sets_flag(self):
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "陈央平", "在职状态": "", "岗位角色": "", "是否健康顾问": 0}],
            [(1, "18267682986")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="按票补岗", 识别姓名="陈央平", 识别手机号="18267682986",
              目标值="专职", 原话="小票岗位专职"),
        ])
        assert stat["按票补岗"] == 1
        assert cur.people[1]["岗位角色"] == "专职"
        assert cur.people[1]["是否健康顾问"] == 1

    def test_sales_role_does_not_set_flag(self):
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "吴晓红", "在职状态": "", "岗位角色": "", "是否健康顾问": 0}],
            [(1, "17705826180")],
        )
        apply_decisions(cur, [
            D(规则类型="按票补岗", 识别姓名="吴晓红", 识别手机号="17705826180",
              目标值="业务代表", 原话="小票岗位业务员"),
        ])
        assert cur.people[1]["岗位角色"] == "业务代表"
        assert cur.people[1]["是否健康顾问"] == 0

    def test_idempotent_when_already_set(self):
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "甲", "在职状态": "", "岗位角色": "专职", "是否健康顾问": 1}],
            [(1, "1")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="按票补岗", 识别姓名="甲", 识别手机号="1", 目标值="专职"),
        ])
        assert stat["按票补岗"] == 0
        assert not cur.logs


class TestAddPersonAndOwn:
    """补人并归属：用户要保留的人不在主档时，先补进主档再把号码判给他。"""

    def test_adds_person_then_moves_phone(self):
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "胡金英", "在职状态": "离职"}],
            [(1, "13626672992")],
        )
        import json
        rule = D(规则类型="补人并归属", 识别姓名="郑雪芬", 识别手机号="13626672992",
                 目标值=json.dumps({"姓名": "郑雪芬", "部门": "台州销售部", "市场": "台州商务商超",
                                     "岗位角色": "兼职", "在职状态": "离职",
                                     "入职": "2021-06-11", "离职": "2021-08-04"}, ensure_ascii=False),
                 原话="补进主档，号给保留人", 来源="用户2026-12-03")
        stat = apply_decisions(cur, [rule])
        assert stat["补人并归属"] == 1
        names = [p["员工姓名"] for p in cur.people.values()]
        assert "郑雪芬" in names
        # 号码从胡金英挪到郑雪芬
        zid = [pid for pid, p in cur.people.items() if p["员工姓名"] == "郑雪芬"][0]
        assert (zid, "13626672992") in cur.phones
        assert (1, "13626672992") not in cur.phones

    def test_missing_target_is_reported(self):
        """目标人不存在时不再静默跳过，计入『目标人缺失』并留痕。"""
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "刘言言", "在职状态": "在职"}],
            [(1, "13916525080")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="号码归属", 识别姓名="刘言言", 识别手机号="13916525080",
              目标值="不存在的人", 原话="以不存在的人为主", 来源="测试"),
        ])
        assert stat.get("目标人缺失") == 1
        assert any(log[3] == "号码归属失败" for log in cur.logs), "应留痕"
        assert (1, "13916525080") in cur.phones, "号码不应被挪走"

    def test_idempotent(self):
        import json
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "郑雪芬", "在职状态": "离职"}],
            [(1, "13626672992")],
        )
        rule = D(规则类型="补人并归属", 识别姓名="郑雪芬", 识别手机号="13626672992",
                 目标值=json.dumps({"姓名": "郑雪芬"}, ensure_ascii=False))
        stat = apply_decisions(cur, [rule])
        assert stat["补人并归属"] == 0
        assert len(cur.people) == 1

    def test_add_person_without_phone(self):
        """无手机号的人：只补进主档不归属号码，且二次重放幂等。"""
        import json
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "张三", "在职状态": "在职"}],
            [],
        )
        rule = D(规则类型="补人并归属", 识别姓名="章燕", 识别手机号="",
                 目标值=json.dumps({"姓名": "章燕", "部门": "绍兴商务商超", "市场": "绍兴商务商超",
                                     "岗位角色": "兼职", "在职状态": "在职"}, ensure_ascii=False),
                 原话="别名自检补人", 来源="别名自检A类")
        stat = apply_decisions(cur, [rule])
        assert stat["补人并归属"] == 1
        assert any(p["员工姓名"] == "章燕" for p in cur.people.values())
        # 无号码：phones 不变
        assert cur.phones == []
        # 二次重放不重复补
        stat2 = apply_decisions(cur, [rule])
        assert stat2["补人并归属"] == 0
        assert sum(1 for p in cur.people.values() if p["员工姓名"] == "章燕") == 1


class TestPhoneVoid:
    """用户判为脏号（不同人共用）时，号码谁都不持有，且重放幂等。"""

    def test_void_removes_phone_from_holder(self):
        cur = WriteCursor(
            [{"id": 255, "员工姓名": "胡靖", "在职状态": "离职"},
             {"id": 256, "员工姓名": "胡美芳", "在职状态": "离职"}],
            [(255, "15869136526")],
            conflicts=[{"涉及人员ID": 256, "涉及手机号": "15869136526",
                        "冲突类型": "同号不同名", "待裁决": 1}],
        )
        stat = apply_decisions(cur, [
            D(规则类型="号码作废", 识别姓名="胡靖", 识别手机号="15869136526",
              原话="不同人为脏数据"),
        ])
        assert stat["号码作废"] == 1
        assert not [1 for pid, ph in cur.phones if ph == "15869136526"]
        assert any(x[3] == "号码作废" for x in cur.logs), "作废必须留痕"

    def test_void_is_idempotent(self):
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "甲", "在职状态": "在职"}],
            [],
        )
        stat = apply_decisions(cur, [
            D(规则类型="号码作废", 识别姓名="甲", 识别手机号="13858293015"),
        ])
        assert stat["号码作废"] == 0
        assert stat.get("已正确") == 1
        assert not cur.logs


class TestCloseConflict:
    """号码已并好、人已合好之后，冲突清单不能还挂着「待裁决」。"""

    def test_closes_same_phone_conflict(self):
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "丁月艳", "在职状态": "在职"}],
            [(1, "13587267950")],
            conflicts=[{"涉及人员ID": 1, "涉及手机号": "13587267950",
                        "冲突类型": "同号不同名", "待裁决": 1}],
        )
        stat = apply_decisions(cur, [
            D(规则类型="号码归属", 识别姓名="丁月艳", 识别手机号="13587267950",
              目标值="丁月艳"),
        ])
        assert stat["结案"] == 1          # 按手机号精确结案 = 真解决
        assert stat.get("顺带结案", 0) == 0
        assert cur.conflicts[0]["待裁决"] == 0

    def test_dirty_phone_close_is_bystander(self):
        """手机号是脏值0时按人员ID宽匹配结案，计入『顺带结案』而非『真解决』。"""
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "陈向伟", "在职状态": ""}],
            [],
            conflicts=[{"涉及人员ID": 1, "涉及手机号": "0",
                        "冲突类型": "同号不同名", "待裁决": 1}],
        )
        stat = apply_decisions(cur, [
            D(规则类型="同号分离", 识别姓名="陈向伟", 识别手机号="0", 原话="为两人"),
        ])
        assert stat.get("顺带结案", 0) == 1
        assert cur.conflicts[0]["待裁决"] == 0


class TestSetMarket:
    """用户在冲突清单里点名的市场（如「刘娟 → 杭州郊区商务商超」）必须能重放。

    这类校正以前只写在一次性脚本里，治理一重跑就丢 —— 必须进 cfg_person_decision。
    """

    def test_market_is_corrected(self):
        cur = WriteCursor(
            [{"id": 314, "员工姓名": "刘娟", "在职状态": "在职",
              "所在部门": "杭州市区商务商超", "归属市场": "杭州市区商务商超"}],
            [(314, "17780989269")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="定市场", 识别姓名="刘娟", 识别手机号="17780989269",
              目标值="杭州郊区商务商超", 原话="部门杭州郊区商务市场"),
        ])
        assert stat["定市场"] == 1
        assert cur.people[314]["归属市场"] == "杭州郊区商务商超"
        # 用户 2026-12-03 口径：市场岗所在部门同步成标准市场名，两列一致
        assert cur.people[314]["所在部门"] == "杭州郊区商务商超"
        assert any(x[3] == "归属市场" for x in cur.logs)

    def test_market_noop_when_already_correct(self):
        cur = WriteCursor(
            [{"id": 1, "员工姓名": "甲", "在职状态": "在职", "归属市场": "江苏省区"}],
            [(1, "1")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="定市场", 识别姓名="甲", 识别手机号="1", 目标值="江苏省区"),
        ])
        assert stat["定市场"] == 0
        assert not cur.logs


class TestGuardAgainstOverMerge:
    """防误伤：名字本身有多个同名者时，「同号合并」只能并持号的那条。

    实例：李敏在库里有 3 条（669 市区 / 670 上海 / 671 上海），用户只判
    「李敏 / 李敏-杭州 为同一人」，不能把 670、671 也并掉（会丢两条真实记录）。
    """

    def test_only_phone_holder_is_merged(self):
        cur = WriteCursor(
            [
                {"id": 669, "员工姓名": "李敏", "在职状态": "离职"},
                {"id": 670, "员工姓名": "李敏", "在职状态": "离职"},
                {"id": 671, "员工姓名": "李敏", "在职状态": "离职"},
            ],
            [(669, "15355401395"), (670, "18697677501"), (671, "13262835291")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="同号合并", 识别姓名="李敏", 关联姓名="李敏-杭州",
              识别手机号="15355401395", 目标值="李敏"),
        ])
        # 只剩持号那条，另两条原样保留
        assert stat["同号合并"] == 0
        assert {669, 670, 671} <= set(cur.people)
        assert len(cur.people) == 3

    def test_unique_name_still_merges(self):
        """姓名唯一时该并照并（否则方建文1 这类简单情形会被误跳过）。"""
        cur = WriteCursor(
            [
                {"id": 1, "员工姓名": "方建文", "在职状态": "离职"},
                {"id": 2, "员工姓名": "方建文1", "在职状态": "在职"},
            ],
            [(2, "13857592833")],
        )
        stat = apply_decisions(cur, [
            D(规则类型="同号合并", 识别姓名="方建文", 关联姓名="方建文1",
              识别手机号="13857592833", 目标值="方建文"),
        ])
        assert stat["同号合并"] == 1
        assert len(cur.people) == 1


class TestConfirmSplitKeepsBlocking:
    """记录数 > 用户给的人数 = 用户还没指明合并关系，必须继续挂着待裁决。"""

    def test_reopens_when_more_records_than_user_count(self):
        cur = WriteCursor(
            [
                {"id": 205, "员工姓名": "陈静", "在职状态": "离职"},
                {"id": 206, "员工姓名": "陈静", "在职状态": "离职"},
                {"id": 207, "员工姓名": "陈静", "在职状态": "离职"},
            ],
            [(205, "1"), (206, "2"), (207, "3")],
            conflicts=[
                {"涉及人员ID": 205, "涉及手机号": "", "冲突类型": "同名多人待裁决", "待裁决": 0},
            ],
        )
        apply_decisions(cur, [D(规则类型="确认分离", 识别姓名="陈静", 目标值="2")])
        assert cur.conflicts[0]["待裁决"] == 1, "3 条记录只说 2 人，必须重新挂起"

    def test_closes_when_count_matches(self):
        cur = WriteCursor(
            [
                {"id": 1, "员工姓名": "张燕", "在职状态": "离职"},
                {"id": 2, "员工姓名": "张燕", "在职状态": "离职"},
            ],
            [(1, "1"), (2, "2")],
            conflicts=[
                {"涉及人员ID": 1, "涉及手机号": "", "冲突类型": "同名多人待裁决", "待裁决": 1},
            ],
        )
        stat = apply_decisions(cur, [D(规则类型="确认分离", 识别姓名="张燕", 目标值="2")])
        assert stat["结案"] == 1
        assert cur.conflicts[0]["待裁决"] == 0


class TestDateCleanupGuard:
    """q4：重放时自动清理三类非法日期，且幂等。"""

    def test_cleanup_emits_date_fixes(self):
        # 用一个记录 SQL 的游标：关心两条日期清洗 UPDATE 是否发出且 rowcount 被统计。
        class RecCursor:
            def __init__(self):
                self.executed = []
                self.rowcount = 0

            def execute(self, sql, params=None):
                s = " ".join(sql.split())
                self.executed.append(s)
                if "SET d.生效止=NULL" in s or "SET 离职时间=NULL" in s:
                    self.rowcount = 3
                else:
                    self.rowcount = 0

            def fetchall(self):
                return []

            def fetchone(self):
                return None

        cur = RecCursor()
        apply_decisions(cur, [])
        joined = " || ".join(cur.executed)
        assert "生效止=NULL" in joined, "应清理手机生效止"
        assert "离职时间=NULL" in joined, "应清理非法离职时间"

