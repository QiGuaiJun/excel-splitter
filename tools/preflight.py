# -*- coding: utf-8 -*-
"""提交前体检（preflight）—— 把「返工复盘」里的共性问题变成可执行检查。

来历：2026-12-11 对最近一轮 Bug / 返工 / 回滚做复盘，发现成本几乎都由同一批
结构性问题反复支付。每条检查都对应一次真实事故，检查名里写了原因。

用法：
    python tools/preflight.py              # 体检当前仓库
    python tools/preflight.py --strict     # 有 P0 问题则退出码 1（CI/提交前用）

检查项（P0 = 会让功能静默失效，P1 = 会造成返工）：

C1 生产代码禁止依赖 tmp/ 下的脚本            [P0]
   tmp/* 在 .gitignore 里（.gitignore:15），新克隆/换机会直接缺文件。
   真实案例：api/quickentry.py:12、services/auto_ingest.py:27、
   services/roster_watch.py:22 都把治理脚本指到 tmp/_govern_person.py。

C2 同语义函数禁止多份实现                     [P1]
   复制粘贴出来的第二份不会跟着第一份改，于是「检测 A、治理 B」。
   真实案例：_source_path() 在 api/quickentry.py:16 与 services/roster_watch.py:50
   各有一份完整副本；data-converter 的 _latest_hr_table() 曾按 mtime 选最新，
   而治理脚本按文件名选，导致两边看的人事表不是一份（commit e76d122 修）。

C3 口径常量必须有唯一出处                     [P1]
   健康值 85/70/100 这类业务口径散落即漂移。本项只报「同一个常量名在多处赋值」。

C4 静默吞异常不许增长                         [P1]
   except: pass 表现为「失败但零日志」。真实案例：log_sync 一夜 7089 条同义失败
   记录无人感知（commit ecae14d）；dimension_sync_loop 整体 except pass。

C5 文档里写死的测试数必须与现实一致           [P2]
   真实案例：docs/项目规则-花名册治理.md 写「275 passed 基线」，实际已 449。

C6 同一工作台只许跑一份实例                   [P0]
   两份进程会并发写同一个 xlsx，直接写坏（BadZipFile）。
   真实案例：e5e319d 加锁前两个 app.py 同时写花名册；2026-12-11 重启时又出现
   18765/18766 两份并存。
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys

SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", "tmp",
             "acceptance", "archive", "runtime", ".pytest_cache", "build", "dist"}
SCAN_EXTS = {".py", ".js", ".html"}


# ---------------------------------------------------------------------------
# 基础遍历
# ---------------------------------------------------------------------------
def iter_sources(root):
    """遍历参与检查的源文件，跳过 tmp/tests/依赖目录。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
        if rel_dir.startswith("tests") or rel_dir == "tools":
            continue
        for fn in filenames:
            if os.path.splitext(fn)[1].lower() in SCAN_EXTS:
                yield os.path.join(dirpath, fn)


def _rel(root, path):
    return os.path.relpath(path, root).replace("\\", "/")


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# C1 生产代码依赖 tmp/ 脚本
# ---------------------------------------------------------------------------
_TMP_SCRIPT_RE = re.compile(r'tmp[\\/](_[A-Za-z0-9_]+\.py)')
# os.path.join(BASE, "tmp", "_x.py") 之类：两个相邻字符串参数里出现 tmp + _x.py
_TMP_JOIN_RE = re.compile(r'["\']tmp["\']\s*,\s*["\'](_[A-Za-z0-9_]+\.py)["\']')


def _strip_comments_and_docstrings(text):
    """只去掉注释与 docstring，保留所有普通字符串字面量。

    为什么必须区分：真实依赖恰恰写在字符串字面量里
    （`GOVERN = r"...\\tmp\\_govern_person.py"`），删掉字符串就漏报了。
    而 data-converter 的 server.py 在**注释**里提到 tmp/_govern_person.py
    （「治理由那一侧负责」），那是文档，不该报。
    解析失败就返回原文（宁可多报也不漏报）。
    """
    import io
    import tokenize

    # 先用 AST 找 docstring 所在的行，这些行整行抹掉
    doc_lines = set()
    try:
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                body = getattr(node, "body", None)
                if body and isinstance(body[0], ast.Expr) and isinstance(
                        getattr(body[0], "value", None), ast.Constant) and isinstance(
                        body[0].value.value, str):
                    node_start = body[0].lineno - 1
                    node_end = getattr(body[0], "end_lineno", body[0].lineno)
                    doc_lines.update(range(node_start, node_end))
    except SyntaxError:
        return text

    lines = text.splitlines(keepends=True)
    for i in doc_lines:
        if 0 <= i < len(lines):
            lines[i] = " " * len(lines[i].rstrip("\r\n")) + lines[i][len(lines[i].rstrip("\r\n")):]
    # 再把注释抹掉（保留换行，行号不变）
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO("".join(lines)).readline):
            if tok.type == tokenize.COMMENT:
                out.append(" " * len(tok.string))
            else:
                out.append(tok.string)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return "".join(lines)
    return "".join(out)


def check_prod_depends_on_tmp(root):
    """生产代码里出现 tmp/_xxx.py 即报（只认代码，不认注释/docstring）。

    匹配两种写法：反斜杠字面量路径、os.path.join(BASE, "tmp", "_x.py")。
    """
    hits = []
    for path in iter_sources(root):
        if not path.lower().endswith(".py"):
            continue
        text = _strip_comments_and_docstrings(_read(path))
        for regex in (_TMP_SCRIPT_RE, _TMP_JOIN_RE):
            for m in regex.finditer(text):
                line_no = text[:m.start()].count("\n") + 1
                hits.append("%s:%d 依赖 tmp/%s（tmp/* 不进版本库，换个机器就缺文件）"
                            % (_rel(root, path), line_no, m.group(1)))
    return hits


# ---------------------------------------------------------------------------
# C2 同语义函数多份实现
# ---------------------------------------------------------------------------
def _function_bodies(text, func_name):
    """提取同名函数的「逻辑指纹」：AST 结构 + 去掉 docstring 差异。

    只差注释/docstring 的两份实现，逻辑上是同一个函数，必须算重复——
    这正是 _source_path() 的真实情况（api/quickentry.py 与 services/roster_watch.py
    各一份，唯一差别是一个有 docstring）。
    解析失败就退回空列表（宁可漏报不误报）。
    """
    bodies = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return bodies
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
            # 去掉 docstring：它是函数体的第一条 Expr(Constant str)
            body = list(node.body)
            if body and isinstance(body[0], ast.Expr) and isinstance(
                    getattr(body[0], "value", None), ast.Constant) and isinstance(
                    body[0].value.value, str):
                body = body[1:]
            fingerprint = "\n".join(ast.dump(n) for n in body)
            bodies.append((node.lineno, fingerprint))
    return bodies


def check_duplicate_function(root, func_name):
    """只报「函数体完全相同」的多份实现 —— 那才是复制粘贴式漂移。

    注意：本函数不抓「同名不同义」（函数体不同即放过）。对必须全仓唯一的
    关键函数（如 trim_amount），另由 check_duplicate_definition 兜底。
    返回 [] 表示没有函数体完全相同的复制粘贴。
    """
    all_defs = {}   # 规范化函数体 -> [位置...]
    for path in iter_sources(root):
        if not path.lower().endswith(".py"):
            continue
        text = _read(path)
        for lineno, body in _function_bodies(text, func_name):
            all_defs.setdefault(body, []).append(
                "%s:%d 与其它处函数体完全相同（%s）"
                % (_rel(root, path), lineno, func_name))
    hits = []
    for body, locs in all_defs.items():
        if len(locs) > 1:
            hits.extend(locs)
    return hits


def check_duplicate_definition(root, func_name):
    """同名函数定义出现多次（哪怕函数体不同）就报 —— 用于「全仓只许一份」的硬要求。

    与 check_duplicate_function 的区别：后者只抓「函数体完全相同」的复制粘贴；
    本函数抓「同名多份实现」本身（含刻意写成不同行为的同名不同义）。
    2026-12-15 裁决第 5 项要求仓库里只有一个 trim_amount，用它兜底。
    """
    hits = []
    for path in iter_sources(root):
        if not path.lower().endswith(".py"):
            continue
        text = _read(path)
        for lineno, _body in _function_bodies(text, func_name):
            hits.append("%s:%d 定义了同名函数 %s（全仓只许一份）"
                        % (_rel(root, path), lineno, func_name))
    return hits if len(hits) > 1 else []


# 关键函数：一旦有第二份实现，几乎必然漂移
# 2026-12-21 认知审计 A4：新增 _to_num（汇总数值转换，曾与 api/distribute.py 逐字重复）。
# 注意 mask_phone 刻意不在此列：三处实现行为各异（None/非11位口径不同），
# 属有意为之的语义差异，强行统一会改变导出结果；各自测试已守护其口径。
CRITICAL_FUNCS = ("_source_path", "_latest_hr_table", "pick_latest", "trim_amount", "_to_num")


# ---------------------------------------------------------------------------
# C3 口径常量多处赋值
# ---------------------------------------------------------------------------
_ASSIGN_RE = r"^\s*%s\s*="


def check_constant_redefined(root, const_name):
    """同一个常量名在多处被赋值 = 口径可能漂移。"""
    hits = []
    pat = re.compile(_ASSIGN_RE % re.escape(const_name), re.M)
    for path in iter_sources(root):
        if not path.lower().endswith(".py"):
            continue
        text = _read(path)
        for m in pat.finditer(text):
            line_no = text[:m.start()].count("\n") + 1
            hits.append("%s:%d 赋值 %s" % (_rel(root, path), line_no, const_name))
    return hits


CRITICAL_CONSTS = ("HEALTH_CUSTOMER_UNIQUE", "HEALTH_SELF_UNIQUE",
                   "HEALTH_MULTI_RECENT", "HEALTH_RESIGNED")
# 说明：DIMENSION_SYNC_TICK_SECONDS 属于 data-converter-tool（server.py），
# 在 excel-splitter 里 0 处赋值，检查它永远是空转，已从清单移除（2026-12-15 清单三.1）。


# ---------------------------------------------------------------------------
# C4 静默吞异常
# ---------------------------------------------------------------------------
_SILENT_RE = re.compile(r"except[^\n]*:\s*\n\s*pass\b")


def count_silent_except(root):
    """统计 except ...: pass 的数量，返回 {total, by_file}。"""
    total = 0
    by_file = {}
    for path in iter_sources(root):
        if not path.lower().endswith(".py"):
            continue
        n = len(_SILENT_RE.findall(_read(path)))
        if n:
            total += n
            by_file[_rel(root, path)] = n
    return {"total": total, "by_file": by_file}


# 2026-12-11 实测基线：25 处。只许减少，不许新增。
SILENT_EXCEPT_BASELINE = 25


# ---------------------------------------------------------------------------
# C5 文档写死的测试数
# ---------------------------------------------------------------------------
_BASELINE_RE = re.compile(r"(\d{2,5})\s*passed")


def check_stale_test_baseline(root, actual=None):
    """文档里的「N passed」与真实测试数不符则提示。

    只查 docs/ 与根目录的 md；actual 为 None 时跳过（不做猜测）。

    判定以**整行**为单位，并排除「叙述历史」的行 —— 复盘文档会写
    「文档曾写着 313 passed，实际已 471」，那是引用不是基线声明。
    漏报比误报好：误报会让人不再信任这个检查。
    """
    if actual is None:
        return []
    hits = []
    candidates = []
    docs = os.path.join(root, "docs")
    for base in (root, docs):
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for fn in filenames:
                if fn.lower().endswith(".md"):
                    candidates.append(os.path.join(dirpath, fn))
        if base == root:
            break  # 根目录只看一层，不必递归（docs 已单独处理）

    # 这些词出现，说明该行在「讲述历史/引用旧值」，不是在声明当前基线
    NARRATIVE = ("写", "曾", "原", "旧", "过期", "实际", "引", "复盘", "修正")
    for path in candidates:
        text = _read(path)
        quoted_spans = [(q.start(), q.end()) for q in re.finditer(r"`[^`\n]*`", text)]
        for m in _BASELINE_RE.finditer(text):
            n = int(m.group(1))
            if n == actual:
                continue
            # 命中位置落在某段行内代码里 → 引用而非断言
            if any(a <= m.start() < b for a, b in quoted_spans):
                continue
            line_start = text.rfind("\n", 0, m.start()) + 1
            line_end = text.find("\n", m.start())
            line = text[line_start: line_end if line_end != -1 else len(text)]
            if any(w in line for w in NARRATIVE):
                continue
            line_no = text[:m.start()].count("\n") + 1
            hits.append("%s:%d 写着 %d passed，实际 %d"
                        % (_rel(root, path), line_no, n, actual))
    return hits


# ---------------------------------------------------------------------------
# C6 单实例
# ---------------------------------------------------------------------------
def check_single_instance(listeners, ports=None):
    """listeners: {port: pid}。同一工作台在多个端口监听 = 多份实例在跑。

    ports 默认覆盖 app.py:_find_free_port(18765) 的全部扫描范围 18765..18794，
    只查 18765/18766 会让第 3 份实例（如 18768）逃逸（2026-12-15 清单三.2）。
    """
    if ports is None:
        ports = range(18765, 18795)
    hit_ports = [p for p in ports if p in listeners]
    if len(hit_ports) < 2:
        return []
    pids = [listeners[p] for p in hit_ports]
    return ["工作台同时有 %d 份实例在跑（端口 %s，pid %s）：会并发写同一个 xlsx 写坏文件"
            % (len(hit_ports), hit_ports, pids)]


def is_workbench_command(cmdline):
    """进程命令行是否是本工作台（python ... app.py）。"""
    s = (cmdline or "").replace("\\", "/").lower()
    return "app.py" in s and "python" in s


def filter_workbench_listeners(listeners, cmdlines):
    """只保留真正的工作台监听：端口落在扫描区间不代表就是本工作台。

    cmdlines: {pid: 命令行}。真实案例（2026-12-22）：18787 上跑着无关的 node 服务，
    旧实现只看端口，把工作台误判成「2 份实例在跑」。
    """
    out = {}
    for port, pid in listeners.items():
        if is_workbench_command(cmdlines.get(pid, "")):
            out[port] = pid
    return out


def _pid_command_lines(pids):
    """批量取 pid → 命令行。失败返回 {}（宁可漏报实例，不阻塞体检）。"""
    if not pids:
        return {}
    try:
        import subprocess
        cond = " -or ".join("$_.ProcessId -eq %d" % int(p) for p in sorted(set(pids)))
        ps = ("Get-CimInstance Win32_Process | Where-Object { %s } | "
              "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress" % cond)
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=20)
        raw = (r.stdout or "").strip()
        if not raw:
            return {}
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        return {int(row.get("ProcessId") or 0): (row.get("CommandLine") or "") for row in data}
    except Exception:
        return {}


def get_listeners(ports=None):
    """读取本机监听端口 → {port: pid}（只算本工作台进程）。失败返回 {}（不阻塞体检）。

    ports 默认同 check_single_instance：18765..18794（app.py 的完整端口扫描范围）。
    """
    if ports is None:
        ports = range(18765, 18795)
    out = {}
    try:
        import subprocess
        ps = ("Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | "
              "Select-Object LocalPort,OwningProcess | ConvertTo-Json -Compress")
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=20)
        raw = (r.stdout or "").strip()
        if not raw:
            return out
        data = json.loads(raw)
        if isinstance(data, dict):
            data = [data]
        for row in data:
            port = int(row.get("LocalPort") or 0)
            if port in ports:
                out[port] = int(row.get("OwningProcess") or 0)
    except Exception:
        return {}
    return filter_workbench_listeners(out, _pid_command_lines(out.values()))


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------
def parse_collected_tests(output):
    """从 `pytest --collect-only -q` 输出里解析收集到的用例数；解析失败返回 None。"""
    m = re.search(r"(\d+)\s+tests?\s+collected", output or "")
    return int(m.group(1)) if m else None


def collect_test_count(root):
    """自动跑 `pytest --collect-only -q` 取真实用例数（2026-12-28：取消手工 --tests）。

    手工填数字会漂移（README 曾写 534、实际 567），还容易忘改导致 C5 噪声。
    失败返回 None（C5 自动跳过，不阻塞其他检查）。
    """
    try:
        r = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q",
             "-p", "no:cacheprovider"],
            cwd=root, capture_output=True, text=True, timeout=120)
    except Exception:
        return None
    return parse_collected_tests((r.stdout or "") + "\n" + (r.stderr or ""))


def run_all(root, instances=None, actual_tests=None):
    """跑全部检查，返回结构化报告。

    instances：{port: pid}，None 则跳过 C6（例如 CI 环境里没有本地服务）。
    actual_tests：真实测试数，None 则跳过 C5。
    """
    items = []

    def add(code, level, title, hits):
        items.append({
            "code": code, "level": level, "title": title,
            "ok": not hits, "hits": hits,
        })

    add("C1", "P0", "生产代码不依赖 tmp/ 脚本", check_prod_depends_on_tmp(root))

    dup = []
    for fn in CRITICAL_FUNCS:
        dup.extend(check_duplicate_function(root, fn))
    # 2026-12-15 裁决第 5 项：trim_amount 全仓只许一份（含同名不同义）
    dup.extend(check_duplicate_definition(root, "trim_amount"))
    add("C2", "P1", "关键函数只有一份实现", dup)

    const = []
    for c in CRITICAL_CONSTS:
        h = check_constant_redefined(root, c)
        if len(h) > 1:
            const.extend(h)
    add("C3", "P1", "口径常量只有唯一出处", const)

    silent = count_silent_except(root)
    sh = []
    if silent["total"] > SILENT_EXCEPT_BASELINE:
        sh.append("静默吞异常 %d 处，超过基线 %d（新增 %d 处）"
                  % (silent["total"], SILENT_EXCEPT_BASELINE,
                     silent["total"] - SILENT_EXCEPT_BASELINE))
    add("C4", "P1", "静默吞异常不增长（基线 %d）" % SILENT_EXCEPT_BASELINE, sh)

    add("C5", "P2", "文档测试数与实际一致",
        check_stale_test_baseline(root, actual=actual_tests))

    if instances is not None:
        add("C6", "P0", "工作台单实例", check_single_instance(instances))

    failed = any(not i["ok"] and i["level"] in ("P0", "P1") for i in items)
    return {"items": items, "failed": failed, "silent_except": silent["total"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description="提交前体检")
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--strict", action="store_true", help="有 P0/P1 问题时退出码 1")
    ap.add_argument("--no-instances", action="store_true", help="跳过单实例检查")
    ap.add_argument("--tests", type=int, default=None,
                    help="真实测试数（用于 C5）；省略时自动 pytest --collect-only")
    args = ap.parse_args(argv)

    instances = None if args.no_instances else get_listeners()
    actual_tests = args.tests
    if actual_tests is None:
        actual_tests = collect_test_count(args.root)
        if actual_tests is None:
            print("提示：自动统计测试数失败，C5 本轮跳过（可手动 --tests N）。")
    report = run_all(args.root, instances=instances, actual_tests=actual_tests)

    icon = {"P0": "🔴", "P1": "🟠", "P2": "🟡"}
    print("=" * 72)
    print("提交前体检  root=%s" % args.root)
    print("=" * 72)
    for item in report["items"]:
        mark = "✅" if item["ok"] else "❌"
        print("%s %s [%s] %s" % (mark, icon.get(item["level"], ""), item["code"], item["title"]))
        for h in item["hits"]:
            print("      - %s" % h)
    print("-" * 72)
    if report["failed"]:
        print("结论：存在 P0/P1 问题，先修再提交。")
        return 1 if args.strict else 0
    print("结论：通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
