# -*- coding: utf-8 -*-
"""preflight 静态检查 · 单测（2026-12-11 返工复盘沉淀）。

每个检查项都对应一次真实返工，测试用「造一个违规样本 → 必须被抓到」的方式
证明检查有效，而不是只断言函数能跑。
"""
import os
import sys
import textwrap

import pytest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from tools import preflight  # noqa: E402


def _write(root, rel, text):
    p = os.path.join(str(root), rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(textwrap.dedent(text))
    return p


# ---------------------------------------------------------------------------
# C1 生产代码不许依赖 tmp/ 下的脚本（tmp/ 在 .gitignore 里，新克隆跑不起来）
# ---------------------------------------------------------------------------
def test_c1_catches_prod_referencing_tmp_script(tmp_path):
    _write(tmp_path, "services/bad.py",
           '''
           GOVERN = r"D:\\Proj\\excel-splitter\\tmp\\_govern_person.py"
           ''')
    hits = preflight.check_prod_depends_on_tmp(str(tmp_path))
    assert len(hits) == 1
    assert "services/bad.py" in hits[0].replace("\\", "/")
    assert "_govern_person.py" in hits[0]


def test_c1_ignores_tmp_dir_itself(tmp_path):
    """tmp/ 里的脚本互相引用是正常的，不该报。"""
    _write(tmp_path, "tmp/_helper.py",
           'X = r"D:\\Proj\\excel-splitter\\tmp\\_govern_person.py"')
    assert preflight.check_prod_depends_on_tmp(str(tmp_path)) == []


def test_c1_ignores_tests_and_docs(tmp_path):
    _write(tmp_path, "tests/test_x.py", 'P = "tmp/_govern_person.py"')
    assert preflight.check_prod_depends_on_tmp(str(tmp_path)) == []


def test_c1_flags_os_path_join_variant(tmp_path):
    """不只匹配反斜杠字面量，os.path.join 拼出来的也要抓。"""
    _write(tmp_path, "api/x.py",
           '''
           import os
           BASE = r"D:\\Proj\\excel-splitter"
           GOVERN = os.path.join(BASE, "tmp", "_govern_person.py")
           ''')
    hits = preflight.check_prod_depends_on_tmp(str(tmp_path))
    assert len(hits) == 1


def test_c1_ignores_mention_in_comment(tmp_path):
    """注释里提到 tmp 脚本只是说明文档，不是依赖（data-converter 的真实情况）。"""
    _write(tmp_path, "services/x.py",
           '''
           # 治理由 excel-splitter 侧的 tmp/_govern_person.py 负责，本模块只落待治理日志。
           def f():
               return 1
           ''')
    assert preflight.check_prod_depends_on_tmp(str(tmp_path)) == []


def test_c1_ignores_mention_in_docstring(tmp_path):
    _write(tmp_path, "services/x.py",
           '''
           """本模块不跑治理，治理在 tmp/_govern_person.py。"""

           def f():
               return 1
           ''')
    assert preflight.check_prod_depends_on_tmp(str(tmp_path)) == []


def test_c1_still_flags_real_module_level_string(tmp_path):
    """真正的路径常量在字符串里，必须继续报。"""
    _write(tmp_path, "services/x.py",
           '''
           """模块说明。"""
           GOVERN = r"D:\\P\\excel-splitter\\tmp\\_govern_person.py"

           def f():
               return GOVERN
           ''')
    hits = preflight.check_prod_depends_on_tmp(str(tmp_path))
    assert len(hits) == 1


# ---------------------------------------------------------------------------
# C2 同语义函数只许有一份实现（复制粘贴式漂移）
# ---------------------------------------------------------------------------
def test_c2_catches_duplicated_resolver(tmp_path):
    """函数体相同的两份 = 真复制粘贴，必须报。"""
    body = "def _source_path():\n    return 1\n"
    _write(tmp_path, "api/a.py", body)
    _write(tmp_path, "services/b.py", body)
    hits = preflight.check_duplicate_function(str(tmp_path), "_source_path")
    assert len(hits) == 2


def test_c2_allows_intentional_same_name_different_behavior(tmp_path):
    """同名但行为不同（None→"0" vs None→""）不算重复，不能报。"""
    _write(tmp_path, "api/a.py",
           '''
           def trim_amount(v):
               if v is None:
                   return "0"
               return str(v)
           ''')
    _write(tmp_path, "services/b.py",
           '''
           def trim_amount(v):
               if v is None:
                   return ""
               return str(v)
           ''')
    assert preflight.check_duplicate_function(str(tmp_path), "trim_amount") == []
    assert len(preflight.check_duplicate_definition(str(tmp_path), "trim_amount")) == 2


def test_c2_catches_copy_paste_with_different_docstring(tmp_path):
    """只差 docstring 的两份实现也是重复（_source_path 的真实情况）。"""
    _write(tmp_path, "api/a.py",
           '''
           def _source_path():
               """读统一配置。"""
               return 1
           ''')
    _write(tmp_path, "services/b.py",
           '''
           def _source_path():
               return 1
           ''')
    hits = preflight.check_duplicate_function(str(tmp_path), "_source_path")
    assert len(hits) == 2


def test_c2_ok_when_single_definition(tmp_path):
    _write(tmp_path, "api/a.py", "def _source_path():\n    return 1\n")
    assert preflight.check_duplicate_function(str(tmp_path), "_source_path") == []


# ---------------------------------------------------------------------------
# C4 静默吞异常不许增长（表现为「失败但零日志」）
# ---------------------------------------------------------------------------
def test_c4_counts_bare_except_pass(tmp_path):
    _write(tmp_path, "services/x.py",
           '''
           def f():
               try:
                   g()
               except Exception:
                   pass
           ''')
    got = preflight.count_silent_except(str(tmp_path))
    assert got["total"] == 1


def test_c4_does_not_count_except_with_logging(tmp_path):
    _write(tmp_path, "services/x.py",
           '''
           def f():
               try:
                   g()
               except Exception as e:
                   print(e)
           ''')
    assert preflight.count_silent_except(str(tmp_path))["total"] == 0


# ---------------------------------------------------------------------------
# C5 文档里写死的测试数会过期，过旧就该提示更新
# ---------------------------------------------------------------------------
def test_c5_flags_stale_baseline(tmp_path):
    _write(tmp_path, "docs/note.md", "全量测试通过（当前 275 passed 基线）")
    hits = preflight.check_stale_test_baseline(str(tmp_path), actual=449)
    assert len(hits) == 1
    assert "275" in hits[0]


def test_c5_ok_when_matches(tmp_path):
    _write(tmp_path, "docs/note.md", "全量 449 passed")
    assert preflight.check_stale_test_baseline(str(tmp_path), actual=449) == []


def test_c5_ignores_backticked_quote(tmp_path):
    """反引号里的数字是引用，不是基线声明（复盘文档会引用旧值）。"""
    _write(tmp_path, "docs/note.md", "以前写 `275 passed`，现在已经不止了")
    assert preflight.check_stale_test_baseline(str(tmp_path), actual=471) == []


def test_c5_ignores_narrative_stale_mentions(tmp_path):
    """「曾写着 N passed」是叙述历史，不该被当成基线。"""
    _write(tmp_path, "docs/note.md", "文档曾写着 313 passed，实际早已过期")
    assert preflight.check_stale_test_baseline(str(tmp_path), actual=471) == []


def test_c5_still_flags_plain_baseline(tmp_path):
    """真正的基线声明仍要报。"""
    _write(tmp_path, "docs/note.md", "检查清单：全量测试通过（当前 275 passed 基线）")
    hits = preflight.check_stale_test_baseline(str(tmp_path), actual=471)
    assert len(hits) == 1


# ---------------------------------------------------------------------------
# C6 单实例：同一工作台不该同时跑两份（会产生并发写坏文件）
# ---------------------------------------------------------------------------
def test_c6_flags_multiple_instances():
    listeners = {18765: 111, 18766: 222}
    hits = preflight.check_single_instance(listeners, ports=(18765, 18766))
    assert len(hits) == 1
    assert "2" in hits[0]


def test_c6_ok_with_one_instance():
    assert preflight.check_single_instance({18765: 111}, ports=(18765, 18766)) == []


def test_c6_default_covers_full_port_scan_range():
    """默认检查必须覆盖 app.py:_find_free_port 的 18765..18794，第 3 份实例不能逃逸。"""
    # 18768 在 18765+3 —— 旧实现只查 (18765,18766,18767) 会漏
    hits = preflight.check_single_instance({18765: 111, 18768: 333})
    assert len(hits) == 1
    assert "18768" in hits[0]
    # 18794 是扫描范围的最后一个端口
    assert len(preflight.check_single_instance({18765: 1, 18794: 2})) == 1


def test_c6_ignores_non_workbench_listener_in_port_range():
    """端口落在 18765..18794 但不是本工作台（如 node 服务）→ 不能算第二份实例。"""
    listeners = {18765: 111, 18787: 222}
    cmdlines = {
        111: r'"C:\Python312\python.exe" app.py',
        222: r'D:\soft\NodeJS\node.exe billion-context\dist\index.js start --port 18787',
    }
    filtered = preflight.filter_workbench_listeners(listeners, cmdlines)
    assert filtered == {18765: 111}
    hits = preflight.check_single_instance(filtered)
    assert hits == []


def test_c6_still_flags_two_real_workbench_processes():
    listeners = {18765: 111, 18787: 222}
    cmdlines = {
        111: r'C:\Python312\python.exe app.py',
        222: r'C:\Python312\python.exe app.py',
    }
    filtered = preflight.filter_workbench_listeners(listeners, cmdlines)
    assert filtered == listeners
    assert len(preflight.check_single_instance(filtered)) == 1


# ---------------------------------------------------------------------------
# 汇总：run_all 要有结构化输出，且能按严重级别失败
# ---------------------------------------------------------------------------
def test_run_all_returns_structured_report(tmp_path):
    _write(tmp_path, "services/bad.py",
           'G = r"D:\\P\\excel-splitter\\tmp\\_govern_person.py"')
    report = preflight.run_all(str(tmp_path), instances=None, actual_tests=None)
    assert "items" in report
    assert any(i["code"] == "C1" for i in report["items"])
    assert report["failed"] is True


def test_run_all_passes_on_clean_tree(tmp_path):
    _write(tmp_path, "services/ok.py", "def f():\n    return 1\n")
    report = preflight.run_all(str(tmp_path), instances=None, actual_tests=None)
    assert report["failed"] is False


# ---------------------------------------------------------------------------
# C5 测试数自动统计（2026-12-28：取消手填 --tests）
# ---------------------------------------------------------------------------
def test_parse_collected_tests_reads_pytest_summary():
    assert preflight.parse_collected_tests("567 tests collected in 2.39s\n") == 567
    assert preflight.parse_collected_tests("1 test collected in 0.10s") == 1
    assert preflight.parse_collected_tests("no tests ran") is None
    assert preflight.parse_collected_tests("") is None


def test_collect_test_count_runs_collect_only(monkeypatch):
    seen = {}

    class _R:
        stdout = "567 tests collected in 2.39s\n"
        stderr = ""

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        seen["cwd"] = kw.get("cwd")
        return _R()

    monkeypatch.setattr(preflight.subprocess, "run", fake_run)
    assert preflight.collect_test_count("/some/root") == 567
    assert "--collect-only" in seen["cmd"]
    assert seen["cwd"] == "/some/root"


def test_collect_test_count_returns_none_on_failure(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("pytest missing")
    monkeypatch.setattr(preflight.subprocess, "run", boom)
    assert preflight.collect_test_count("/some/root") is None
