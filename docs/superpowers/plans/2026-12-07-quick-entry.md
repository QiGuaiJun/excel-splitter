# 快速录入工具 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 excel-splitter 增加「快速录入」导航页——上传 OA/钉钉截图或表格，用本地 Ollama qwen2.5-vl 识别人员字段，手机号优先匹配花名册，逐条确认后写回 `员工花名册.xlsx[新版本]` 并自动触发治理。

**Architecture:** 分层：services 层做纯逻辑（Ollama 客户端、字段提取、匹配、源文件写入），api 层做 Flask 路由，静态前端做上传/核对/确认 UI。所有写操作走"备份→写入→失败回滚"，写源文件后触发治理重放，不直接改数据库主档。

**Tech Stack:** Python 3.12 / Flask 3.1.3 / openpyxl / pandas / requests(Ollama HTTP) / pytest；本地 Ollama `http://127.0.0.1:11434`，视觉模型 `qwen2.5-vl:7b`；模型存 `D:\ProjectDevelopment\excel-splitter\models`。

**Spec:** `docs/superpowers/specs/2026-12-07-quick-entry-design.md`

## Global Constraints

- 源文件路径：`D:\工作\森宇\资源文件\人员花名册\员工花名册.xlsx`，sheet `新版本`。
- 只写源文件，不直接 UPDATE 数据库主档（避免绕开 `cfg_person_decision` 判断重放）。
- 写入后必须触发治理 `_govern_person.py --write`（重建主档 + 重放判断）。
- 写入前必须备份源文件到 `tmp/quickentry_backups/员工花名册_YYYYMMDD_HHMMSS.xlsx`，失败可回滚。
- 匹配优先级：手机号（11位，1开头）命中唯一人 → 更新；手机号查不到但姓名唯一 → NEED_CHECK；都没有 → NEW；缺姓名或手机号 → MISSING 暂停。
- 更新语义：值不同时以识别值为准覆盖，但界面高亮"旧值 vs 新值"、逐条确认后才写。
- 新增人无来源字段（岗位编码/人员编号等）留空，不猜（项目规则4）。
- 模型目录 `models/` 加入 `.gitignore`（二进制不入库）。
- Ollama 未启动/模型缺失时降级提示，不崩；识别 JSON 解析失败时标红让用户手填。
- 用户自有 `configs/企微客户添加.json`、`configs/积分加钱购.json` 禁止提交（历史约定，虽然当前已提交，仍不主动 add）。
- git 提交一律显式列文件名，禁止 `git add -A`。

---

## File Structure

- `services/ollama_client.py`（新建）：封装 Ollama HTTP，含 `health()`, `list_models()`, `recognize_image(path, prompt) -> list[dict]`。不依赖业务。
- `services/quick_extract.py`（新建）：`extract_from_image(path)`、`extract_from_table(path)`、`normalize_record(dict) -> dict`；手机号正则、字段规范化、缺失标记。
- `services/quick_match.py`（新建）：`match_record(rec, roster_index) -> dict`，输入 `{姓名,手机号,...}` + 花名册索引，输出 `{action, person_id, old, new, missing}`。
- `services/quick_write.py`（新建）：`backup_source()`, `apply_changes(changes, source_path) -> path`，写 xlsx + 留痕 + 回滚。
- `api/quickentry.py`（新建）：Flask 蓝图，路由 `/api/quickentry/status|recognize|preview|confirm|run_governance`。
- `static/quickentry.js`、`static/quickentry.css`（新建）：上传区 + 核对表 + 确认按钮。
- `app.py`（改 24-30、35-42）：注册蓝图。
- `templates/index.html`（改 201-205 link、214-236 nav、276-290 panel、1313-1316 script）：加导航页与面板。
- `.gitignore`（改）：加 `models/`。
- `tests/test_quick_extract.py`、`tests/test_quick_match.py`、`tests/test_quick_write.py`（新建）。

---

### Task 1: Ollama 客户端 + 模型落 D 盘

**Files:**
- Create: `services/ollama_client.py`
- Create: `tests/test_ollama_client.py`
- Modify: `.gitignore`（加 `models/`）

**Interfaces:**
- Produces: `health() -> (bool, str)`, `list_models() -> list[str]`, `recognize_image(path: str, prompt: str) -> list[dict]`（返回解析后的 JSON 数组，每项含中文字段）。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_ollama_client.py
import pytest
from services.ollama_client import build_prompt, parse_model_json

def test_build_prompt_asks_json_only():
    p = build_prompt()
    assert "JSON" in p and "手机号" in p and "姓名" in p

def test_parse_model_json_extracts_array():
    raw = '识别结果：\n[{"姓名":"张三","手机号":"13800138000"}]\n希望有帮助'
    assert parse_model_json(raw) == [{"姓名": "张三", "手机号": "13800138000"}]

def test_parse_model_json_empty_on_garbage():
    assert parse_model_json("无法识别") == []
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_ollama_client.py -v`
Expected: FAIL（`build_prompt`/`parse_model_json` 未定义）

- [ ] **Step 3: 实现 ollama_client.py**

```python
# services/ollama_client.py
# -*- coding: utf-8 -*-
"""本地 Ollama 客户端：health / list_models / recognize_image。
不含业务规则；不猜、不降级编造。
"""
import json
import re
import urllib.request

OLLAMA_HOST = "http://127.0.0.1:11434"
VISION_MODEL = "qwen2.5-vl:7b"
TIMEOUT = 120


def health():
    try:
        with urllib.request.urlopen(OLLAMA_HOST + "/api/tags", timeout=5) as r:
            return (r.status == 200, "")
    except Exception as e:
        return (False, str(e)[:200])


def list_models():
    ok, err = health()
    if not ok:
        return []
    with urllib.request.urlopen(OLLAMA_HOST + "/api/tags", timeout=5) as r:
        data = json.loads(r.read().decode("utf-8"))
    return [m.get("name", "") for m in data.get("models", [])]


def build_prompt():
    return (
        "你是人员信息录入助手。请从图片中提取所有人员信息，只输出 JSON 数组，"
        "不要任何解释文字。每个对象字段固定：姓名、手机号、部门、市场、岗位、"
        "在职状态、入职时间、离职时间。识别不到的字段为空字符串。严禁编造。"
        '示例：[{"姓名":"张三","手机号":"13800138000","部门":"","市场":"","岗位":"","在职状态":"","入职时间":"","离职时间":""}]'
    )


def parse_model_json(raw):
    if not raw:
        return []
    m = re.search(r"\[[\s\S]*\]", raw)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except Exception:
        return []
    return data if isinstance(data, list) else []


def recognize_image(path, prompt=None):
    ok, err = health()
    if not ok:
        raise RuntimeError("Ollama 未启动：" + err)
    models = list_models()
    if not any(VISION_MODEL in x for x in models):
        raise RuntimeError("缺少视觉模型 " + VISION_MODEL + "，请先拉取")
    import base64
    with open(path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    payload = {
        "model": VISION_MODEL,
        "prompt": prompt or build_prompt(),
        "images": [b64],
        "stream": False,
    }
    req = urllib.request.Request(
        OLLAMA_HOST + "/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        body = json.loads(r.read().decode("utf-8"))
    return parse_model_json(body.get("response", ""))
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_ollama_client.py -v`
Expected: 3 passed

- [ ] **Step 5: 配置模型落 D 盘 + 拉模型（手工，实施时执行）**

```powershell
[Environment]::SetEnvironmentVariable('OLLAMA_MODELS','D:\ProjectDevelopment\excel-splitter\models','User')
# 重启 Ollama 服务后：
ollama pull qwen2.5-vl:7b
# 验证：ollama list 应显示 qwen2.5-vl:7b
```

- [ ] **Step 6: 提交**

```bash
git add services/ollama_client.py tests/test_ollama_client.py .gitignore
git commit -m "feat(quickentry): Ollama 客户端 + 视觉模型识别入口（模型落 D 盘）"
```

---

### Task 2: 字段提取与规范化

**Files:**
- Create: `services/quick_extract.py`
- Create: `tests/test_quick_extract.py`

**Interfaces:**
- Consumes: `recognize_image(path) -> list[dict]`（Task 1）
- Produces: `PHONE_RE`, `normalize_record(raw: dict) -> dict`（返回 `{姓名,手机号,部门,市场,岗位,在职状态,入职时间,离职时间,missing:list[str]}`）, `extract_from_table(path: str) -> list[dict]`（pandas 读 xlsx/csv，列名映射后逐行 normalize）。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_quick_extract.py
import pytest
from services.quick_extract import normalize_record

FIELDS = ["姓名","手机号","部门","市场","岗位","在职状态","入职时间","离职时间"]

def test_normalize_valid():
    r = normalize_record({"姓名":"张三","手机号":"13800138000","部门":"上海市场"})
    assert r["姓名"] == "张三" and r["手机号"] == "13800138000"
    assert r["部门"] == "上海市场" and r["missing"] == []
    for k in FIELDS: assert k in r

def test_normalize_missing_required():
    r = normalize_record({"姓名":"张三","手机号":""})
    assert r["missing"] == ["手机号"]

def test_normalize_bad_phone():
    r = normalize_record({"姓名":"张三","手机号":"0579-85835665"})
    assert "手机号" in r["missing"]

def test_normalize_strips_tab_and_space():
    r = normalize_record({"姓名":"  张 三 ","手机号":" 13800138000\t"})
    assert r["姓名"] == "张三" and r["手机号"] == "13800138000"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_quick_extract.py -v`
Expected: FAIL

- [ ] **Step 3: 实现 quick_extract.py**

```python
# services/quick_extract.py
# -*- coding: utf-8 -*-
"""字段提取与规范化：图片走 Ollama，表格直接按列读。
必填=姓名+手机号；手机号必须 11 位且 1 开头，否则标 missing。
"""
import re
import pandas as pd

PHONE_RE = re.compile(r"^1\d{10}$")
FIELDS = ["姓名", "手机号", "部门", "市场", "岗位", "在职状态", "入职时间", "离职时间"]
COL_ALIASES = {
    "名字": "姓名", "员工姓名": "姓名", "name": "姓名",
    "电话": "手机号", "联系方式": "手机号", "手机号码": "手机号", "phone": "手机号",
    "所属部门": "部门", "所在部门": "部门", "dept": "部门",
    "归属市场": "市场", "market": "市场",
    "角色": "岗位", "岗位角色": "岗位",
    "状态": "在职状态", "status": "在职状态",
    "入职日期": "入职时间", "离职日期": "离职时间",
}


def _clean(v):
    if v is None:
        return ""
    s = str(v).strip().replace("\t", "").replace("\n", "")
    return "" if s.lower() in ("nan", "none", "nat") else s


def normalize_record(raw):
    out = {k: _clean(raw.get(k, "")) for k in FIELDS}
    out["姓名"] = out["姓名"].replace(" ", "")
    out["手机号"] = out["手机号"].replace(" ", "")
    missing = []
    if not out["姓名"]:
        missing.append("姓名")
    if not PHONE_RE.match(out["手机号"]):
        missing.append("手机号")
    out["missing"] = missing
    return out


def extract_from_table(path):
    if path.lower().endswith(".csv"):
        df = pd.read_csv(path, dtype=str)
    else:
        df = pd.read_excel(path, dtype=str)
    records = []
    for row in df.to_dict("records"):
        mapped = {}
        for k, v in row.items():
            key = COL_ALIASES.get(str(k).strip(), str(k).strip())
            if key in FIELDS:
                mapped[key] = v
        records.append(normalize_record(mapped))
    return records
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_quick_extract.py -v`
Expected: 4 passed

- [ ] **Step 5: 提交**

```bash
git add services/quick_extract.py tests/test_quick_extract.py
git commit -m "feat(quickentry): 字段提取与手机号校验（必填缺失标记）"
```

---

### Task 3: 匹配逻辑（手机号优先）

**Files:**
- Create: `services/quick_match.py`
- Create: `tests/test_quick_match.py`

**Interfaces:**
- Consumes: `normalize_record()`（Task 2）
- Produces: `build_roster_index(rows: list[dict]) -> dict`（`{"by_phone":{phone:pid},"by_name":{name:[pid]},"persons":{pid:row}}`）, `match_record(rec: dict, idx: dict) -> dict`（`{action: "UPDATE"|"NEED_CHECK"|"NEW"|"MISSING", person_id, old: dict, new: dict, missing: list}`）。

- [ ] **Step 1: 写失败测试**

```python
# tests/test_quick_match.py
import pytest
from services.quick_match import build_roster_index, match_record

ROWS = [
    {"id":1,"员工姓名":"张三","手机号":"13800138000","归属市场":"上海市场","岗位角色":"兼职"},
    {"id":2,"员工姓名":"李四","手机号":"13900139000","归属市场":"北京市场","岗位角色":""},
    {"id":3,"员工姓名":"王五","手机号":"","归属市场":"上海市场","岗位角色":""},
]
IDX = build_roster_index(ROWS)

def test_update_by_phone():
    r = match_record({"姓名":"张三","手机号":"13800138000","归属市场":"杭州市场","missing":[]}, IDX)
    assert r["action"] == "UPDATE" and r["person_id"] == 1
    assert r["old"]["归属市场"] == "上海市场" and r["new"]["归属市场"] == "杭州市场"

def test_need_check_by_unique_name():
    r = match_record({"姓名":"李四","手机号":"13700137000","missing":[]}, IDX)
    assert r["action"] == "NEED_CHECK" and r["person_id"] == 2

def test_new_when_no_match():
    r = match_record({"姓名":"赵六","手机号":"13600136000","missing":[]}, IDX)
    assert r["action"] == "NEW" and r["person_id"] is None

def test_missing_never_matches():
    r = match_record({"姓名":"","手机号":"","missing":["姓名","手机号"]}, IDX)
    assert r["action"] == "MISSING"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_quick_match.py -v`
Expected: FAIL

- [ ] **Step 3: 实现 quick_match.py**

```python
# services/quick_match.py
# -*- coding: utf-8 -*-
"""手机号优先匹配。只读内存索引，不连库。"""
from collections import defaultdict

FIELD_MAP = {
    "姓名": "员工姓名", "手机号": "手机号", "部门": "所在部门",
    "市场": "归属市场", "岗位": "岗位角色", "在职状态": "在职状态",
}


def build_roster_index(rows):
    by_phone, by_name, persons = {}, defaultdict(list), {}
    for r in rows:
        pid = r.get("id")
        persons[pid] = r
        ph = (r.get("手机号") or "").strip()
        nm = (r.get("员工姓名") or "").strip()
        if ph:
            by_phone[ph] = pid
        if nm:
            by_name[nm].append(pid)
    return {"by_phone": by_phone, "by_name": dict(by_name), "persons": persons}


def match_record(rec, idx):
    missing = rec.get("missing", [])
    if "姓名" in missing or "手机号" in missing:
        return {"action": "MISSING", "person_id": None, "old": {}, "new": {}, "missing": missing}
    phone = rec.get("手机号", "").strip()
    name = rec.get("姓名", "").strip()
    pid = idx["by_phone"].get(phone)
    action = "UPDATE"
    if pid is None:
        cands = idx["by_name"].get(name, [])
        if len(cands) == 1:
            pid = cands[0]
            action = "NEED_CHECK"
        else:
            return {"action": "NEW", "person_id": None, "old": {}, "new": dict(rec), "missing": []}
    old, new = {}, {}
    person = idx["persons"].get(pid, {})
    for src, dst in FIELD_MAP.items():
        v = rec.get(src, "")
        if v and dst in person:
            old[dst] = person.get(dst, "")
            new[dst] = v
    return {"action": action, "person_id": pid, "old": old, "new": new, "missing": []}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_quick_match.py -v`
Expected: 4 passed

- [ ] **Step 5: 提交**

```bash
git add services/quick_match.py tests/test_quick_match.py
git commit -m "feat(quickentry): 手机号优先匹配（更新/待核对/新增/缺失四态）"
```

---

### Task 4: 源文件写入 + 备份 + 回滚

**Files:**
- Create: `services/quick_write.py`
- Create: `tests/test_quick_write.py`

**Interfaces:**
- Consumes: `match_record()` 输出（Task 3）
- Produces: `backup_source(source_path: str) -> str`（返回备份路径）, `apply_changes(changes: list[dict], source_path: str) -> dict`（`{ok, backup_path, error}`）。changes 中每项 `{action, person_id, old, new, 姓名, 手机号,...}`。

- [ ] **Step 1: 写失败测试（用临时 xlsx）**

```python
# tests/test_quick_write.py
import pytest, openpyxl, os
from services.quick_write import backup_source, apply_changes

def _make_src(path):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "新版本"
    ws.append(["员工姓名","手机号码","所在部门","归属市场","岗位角色","在职状态"])
    ws.append(["张三","13800138000","上海市场","上海市场","兼职","在职"])
    wb.save(path)

def test_update_and_append(tmp_path):
    src = str(tmp_path/"员工花名册.xlsx"); _make_src(src)
    changes = [
        {"action":"UPDATE","person_id":1,"new":{"归属市场":"杭州市场"},"员工姓名":"张三","手机号":"13800138000"},
        {"action":"NEW","person_id":None,"new":{"员工姓名":"李四","手机号":"13900139000","归属市场":"北京市场"}},
    ]
    r = apply_changes(changes, src)
    assert r["ok"] and os.path.exists(r["backup_path"])
    wb = openpyxl.load_workbook(src); ws = wb["新版本"]
    assert ws.max_row == 3
    assert ws.cell(row=2, column=4).value == "杭州市场"
    assert ws.cell(row=3, column=1).value == "李四"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_quick_write.py -v`
Expected: FAIL

- [ ] **Step 3: 实现 quick_write.py**

```python
# services/quick_write.py
# -*- coding: utf-8 -*-
"""写回员工花名册.xlsx[新版本]：备份 → 更新/追加 → 失败回滚。"""
import datetime, os, shutil
import openpyxl

BACKUP_DIR = r"D:\ProjectDevelopment\excel-splitter\tmp\quickentry_backups"
HEADER = ["员工姓名","手机号码","所在部门","归属市场","岗位角色","在职状态","入职时间","离职时间","门店编码","岗位编码"]


def backup_source(source_path):
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    dst = os.path.join(BACKUP_DIR, "员工花名册_%s.xlsx" % stamp)
    shutil.copy2(source_path, dst)
    return dst


def apply_changes(changes, source_path):
    backup = backup_source(source_path)
    try:
        wb = openpyxl.load_workbook(source_path)
        ws = wb["新版本"]
        hdr = [c.value for c in ws[1]]
        # 按表头定位列（容错：缺列则跳过该字段）
        col = {h: i+1 for i, h in enumerate(hdr) if h}
        for ch in changes:
            if ch["action"] in ("UPDATE", "NEED_CHECK") and ch.get("person_id"):
                row = int(ch["person_id"])
                for field, val in ch.get("new", {}).items():
                    if field in col:
                        ws.cell(row=row, column=col[field], value=val)
            elif ch["action"] == "NEW":
                vals = ch.get("new", {})
                ws.append([vals.get(h, "") for h in hdr])
        wb.save(source_path)
        return {"ok": True, "backup_path": backup, "error": ""}
    except Exception as e:
        shutil.copy2(backup, source_path)   # 回滚
        return {"ok": False, "backup_path": backup, "error": str(e)[:300]}
```

- [ ] **Step 4: 运行测试确认通过**

Run: `pytest tests/test_quick_write.py -v`
Expected: 1 passed

- [ ] **Step 5: 提交**

```bash
git add services/quick_write.py tests/test_quick_write.py
git commit -m "feat(quickentry): 源文件写入（备份+更新/追加+失败回滚）"
```

---

### Task 5: API 路由

**Files:**
- Create: `api/quickentry.py`
- Modify: `app.py:24-30`（import）、`app.py:35-42`（register）

**Interfaces:**
- Consumes: Task 1-4 的全部 services。
- Produces: 蓝图 `bp`（name="quickentry"），路由：
  - `GET /api/quickentry/status` → `{ok, data:{ollama, model, model_ready}}`
  - `POST /api/quickentry/recognize`（multipart `file`）→ `{ok, data:[{...rec...}]}`（提取+匹配，不写库）
  - `POST /api/quickentry/confirm`（JSON `{changes:[...]}`）→ `{ok, data:{backup_path, governance}}`

- [ ] **Step 1: 写失败测试（路由层，mock services）**

```python
# tests/test_quickentry_api.py
import pytest
from api.quickentry import build_preview

def test_build_preview_statuses():
    recs = [
        {"姓名":"张三","手机号":"13800138000","missing":[]},
        {"姓名":"","手机号":"","missing":["姓名","手机号"]},
    ]
    idx = {"by_phone":{"13800138000":1},"by_name":{"张三":[1]},"persons":{1:{"id":1,"员工姓名":"张三","手机号":"13800138000","归属市场":"上海市场"}}}
    out = build_preview(recs, idx)
    assert out[0]["action"] == "UPDATE" and out[1]["action"] == "MISSING"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `pytest tests/test_quickentry_api.py -v`
Expected: FAIL

- [ ] **Step 3: 实现 api/quickentry.py**

```python
# api/quickentry.py
# -*- coding: utf-8 -*-
"""快速录入 API：识别预览 + 确认入库 + 触发治理。"""
import os, subprocess, sys, tempfile
from flask import Blueprint, jsonify, request

from services import ollama_client, quick_extract, quick_match, quick_write

bp = Blueprint("quickentry", __name__)
SOURCE = r"D:\工作\森宇\资源文件\人员花名册\员工花名册.xlsx"
GOVERN = r"D:\ProjectDevelopment\excel-splitter\tmp\_govern_person.py"
PY = sys.executable


def _roster_rows():
    import openpyxl
    wb = openpyxl.load_workbook(SOURCE, read_only=True, data_only=True)
    ws = wb["新版本"]
    hdr = [c.value for c in ws[1]]
    rows = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        d = {h: v for h, v in zip(hdr, r) if h}
        d["id"] = len(rows) + 2        # xlsx 行号 = 界面 person_id
        rows.append(d)
    wb.close()
    return rows


def build_preview(recs, idx):
    return [{"rec": r, **quick_match.match_record(r, idx)} for r in recs]


@bp.route("/quickentry/status", methods=["GET"])
def status():
    ok, err = ollama_client.health()
    models = ollama_client.list_models()
    return jsonify({"ok": True, "data": {
        "ollama": ok, "error": err, "models": models,
        "model_ready": any("qwen2.5-vl:7b" in m for m in models),
    }})


@bp.route("/quickentry/recognize", methods=["POST"])
def recognize():
    f = request.files.get("file")
    if not f:
        return jsonify({"ok": False, "msg": "缺少文件"}), 400
    idx = quick_match.build_roster_index(_roster_rows())
    ext = os.path.splitext(f.filename)[1].lower()
    try:
        if ext in (".xlsx", ".xls", ".csv"):
            fd, path = tempfile.mkstemp(suffix=ext); os.close(fd)
            f.save(path)
            recs = quick_extract.extract_from_table(path)
        else:
            fd, path = tempfile.mkstemp(suffix=ext); os.close(fd)
            f.save(path)
            raw = ollama_client.recognize_image(path)
            recs = [quick_extract.normalize_record(x) for x in raw]
        os.remove(path)
    except Exception as e:
        return jsonify({"ok": False, "msg": str(e)[:300]}), 500
    return jsonify({"ok": True, "data": build_preview(recs, idx)})


@bp.route("/quickentry/confirm", methods=["POST"])
def confirm():
    data = request.get_json(force=True, silent=True) or {}
    changes = data.get("changes", [])
    r = quick_write.apply_changes(changes, SOURCE)
    gov = ""
    if r["ok"]:
        try:
            p = subprocess.run([PY, GOVERN, "--write"], capture_output=True, text=True, timeout=300)
            gov = "ok" if p.returncode == 0 else "fail: " + p.stderr[-300:]
        except Exception as e:
            gov = "fail: " + str(e)[:200]
    return jsonify({"ok": r["ok"], "data": {"backup_path": r["backup_path"],
                                             "governance": gov, "error": r["error"]}})
```

- [ ] **Step 4: 注册蓝图（app.py）**

在 `app.py:24-30` 的 import 区加：
```python
from api.quickentry import bp as quickentry_bp
```
在 `app.py:35-42` 的注册区加：
```python
app.register_blueprint(quickentry_bp, url_prefix="/api")
```

- [ ] **Step 5: 运行测试确认通过**

Run: `pytest tests/test_quickentry_api.py -v`
Expected: 1 passed

- [ ] **Step 6: 提交**

```bash
git add api/quickentry.py app.py tests/test_quickentry_api.py
git commit -m "feat(quickentry): API 路由（识别预览/确认入库/触发治理）"
```

---

### Task 6: 前端导航页

**Files:**
- Create: `static/quickentry.js`, `static/quickentry.css`
- Modify: `templates/index.html:201-205`（link）、`214-236`（nav）、`276-290`（panel）、`1313-1316`（script）

**Interfaces:**
- Consumes: Task 5 的 3 个 API。
- Produces: 全局 `window.QE_init()`，沿用 `goModule("quickentry")` 切换逻辑。

- [ ] **Step 1: 加导航项与面板（index.html）**

在 `templates/index.html` 的「数据与分析」nav-section 内（227 行 navExceptions 之后、230 行 `</div>` 之前）加：
```html
<div class="nav-item" id="navQuickentry" onclick="goModule('quickentry')">
  <span class="nav-icon"><svg width="16" height="16" viewBox="0 0 24 24" fill="none"><path d="M12 5v14M5 12h14" stroke="#9fc0b9" stroke-width="1.8" stroke-linecap="round"/></svg></span><span class="nav-label">快速录入</span>
</div>
```
在 `<section class="panel" data-module="exceptions">`（460 行）之后加：
```html
<section class="panel" data-module="quickentry">
  <div class="qe-wrap">
    <div class="qe-head"><h2>快速录入</h2><p>上传 OA/钉钉截图或表格，自动识别人员信息并核对入库</p></div>
    <div id="qeStatus" class="qe-status"></div>
    <div class="qe-upload">
      <input type="file" id="qeFile" accept=".png,.jpg,.jpeg,.xlsx,.xls,.csv">
      <button id="qeRecognize" class="btn primary">识别</button>
    </div>
    <div id="qeTable"></div>
    <button id="qeConfirm" class="btn primary" style="display:none">确认入库</button>
    <div id="qeResult"></div>
  </div>
</section>
```
在 201-205 的 link 区加：
```html
<link rel="stylesheet" href="/static/quickentry.css">
```
在 1313-1316 的 script 区加：
```html
<script src="/static/quickentry.js"></script>
```

- [ ] **Step 2: 实现 quickentry.js**

```javascript
// static/quickentry.js
(function(){
  let preview = [];
  function el(id){ return document.getElementById(id); }
  function q(text){ return String(text==null?"":text).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c])); }
  function esc(s){ return q(s); }
  async function loadStatus(){
    const res = await fetch("/api/quickentry/status").then(r=>r.json());
    const d = res.data||{};
    el("qeStatus").innerHTML = "Ollama: " + (d.ollama?"✅":"❌") + " ｜ 视觉模型: " + (d.model_ready?"✅ ready":"❌ 请先拉取 qwen2.5-vl:7b");
  }
  async function doRecognize(){
    const f = el("qeFile").files[0];
    if(!f){ alert("请先选择文件"); return; }
    const fd = new FormData(); fd.append("file", f);
    const res = await fetch("/api/quickentry/recognize",{method:"POST",body:fd}).then(r=>r.json());
    if(!res.ok){ alert(res.msg||"识别失败"); return; }
    preview = res.data||[];
    renderTable();
  }
  function renderTable(){
    const labels = {UPDATE:"更新",NEED_CHECK:"待核对",NEW:"新增",MISSING:"缺信息"};
    let h = '<table class="qe-table"><thead><tr><th>状态</th><th>姓名</th><th>手机号</th><th>变更（旧→新）</th><th>修改</th></tr></thead><tbody>';
    preview.forEach((p,i)=>{
      const r = p.rec||{};
      const changes = Object.keys(p.new||{}).map(k=>k+": "+(p.old?.[k]??"空")+" → "+p.new[k]).join("；")||"—";
      h += '<tr><td class="qe-'+p.action.toLowerCase()+'">'+labels[p.action]+'</td>'
        + '<td><input value="'+esc(r.姓名||"")+'" data-i="'+i+'" data-f="姓名"></td>'
        + '<td><input value="'+esc(r.手机号||"")+'" data-i="'+i+'" data-f="手机号"></td>'
        + '<td>'+esc(changes)+'</td><td>—</td></tr>';
    });
    h += '</tbody></table>';
    el("qeTable").innerHTML = h;
    el("qeConfirm").style.display = preview.length?"inline-block":"none";
  }
  async function doConfirm(){
    const changes = preview.filter(p=>p.action!=="MISSING").map(p=>({
      action:p.action, person_id:p.person_id, new:p.new,
      "员工姓名":p.rec?.姓名||"", "手机号":p.rec?.手机号||""
    }));
    const res = await fetch("/api/quickentry/confirm",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({changes})}).then(r=>r.json());
    el("qeResult").innerHTML = res.ok ? ("✅ 已入库，备份:"+esc(res.data.backup_path)+"，治理:"+esc(res.data.governance))
                                       : ("❌ "+esc(res.data.error||res.msg||"失败"));
  }
  window.QE_init = function(){
    loadStatus();
    el("qeRecognize").addEventListener("click", doRecognize);
    el("qeConfirm").addEventListener("click", doConfirm);
  };
  window.addEventListener("DOMContentLoaded", window.QE_init);
})();
```

- [ ] **Step 3: 实现 quickentry.css（苹果风，沿用变量）**

```css
/* static/quickentry.css */
.qe-wrap{padding:28px 32px;max-width:1100px}
.qe-head h2{font-size:22px;margin:0 0 6px;color:var(--ink)}
.qe-head p{color:var(--sub);margin:0 0 20px;font-size:14px}
.qe-status{padding:10px 14px;background:var(--panel);border:1px solid var(--line);border-radius:12px;margin-bottom:18px;font-size:13px;color:var(--sub)}
.qe-upload{display:flex;gap:12px;align-items:center;margin-bottom:20px}
.qe-table{width:100%;border-collapse:collapse;background:var(--panel);border-radius:12px;overflow:hidden;font-size:13px}
.qe-table th{background:var(--bg);color:var(--sub);text-align:left;padding:10px 12px;font-weight:500}
.qe-table td{padding:9px 12px;border-top:1px solid var(--line);vertical-align:middle}
.qe-table input{border:1px solid var(--line);border-radius:6px;padding:5px 8px;width:100%;font:inherit}
.qe-update{color:var(--ok)}.qe-need_check{color:var(--gold)}.qe-new{color:var(--blue)}.qe-missing{color:var(--err)}
#qeConfirm{margin-top:18px}
#qeResult{margin-top:14px;font-size:13px;color:var(--sub)}
```

- [ ] **Step 4: 手动验证（浏览器）**

- 打开 `http://127.0.0.1:18765`，点「快速录入」导航。
- 状态栏应显示 Ollama/模型状态。
- 上传一份测试 xlsx（2行：张三13800138000/李四新号），点识别 → 核对表显示 UPDATE/NEW。
- 点确认入库 → 检查源文件已变更 + 备份文件存在 + 治理日志成功。
- 恢复测试改动（用备份回滚）。

- [ ] **Step 5: 提交**

```bash
git add static/quickentry.js static/quickentry.css templates/index.html
git commit -m "feat(quickentry): 前端导航页（上传/识别核对/逐条确认）"
```

---

### Task 7: 收尾——文档 + 全量验证

**Files:**
- Modify: `docs/工作逻辑-完整版.md`

- [ ] **Step 1: 更新工作逻辑文档**

在 §4 数据源后加一小节「快速录入」：描述入口、识别链路（Ollama qwen2.5-vl，模型 D 盘）、匹配四态、写源文件+治理链路、备份回滚。

- [ ] **Step 2: 全量测试**

Run: `pytest -q --basetemp=tmp\pt_qe -p no:cacheprovider`
Expected: 全 passed（当前基线 316 + 新增约 9 = 325 左右）

- [ ] **Step 3: 真实截图验证（用户参与）**

请用户发一张真实 OA/钉钉截图，走完整流程，确认识别字段与新旧对比正确。若识别率不佳 → 按 spec §7 回退 rapidocr + qwen2.5:7b。

- [ ] **Step 4: 提交**

```bash
git add docs/工作逻辑-完整版.md
git commit -m "docs: 快速录入工具纳入工作逻辑"
```

---

## Self-Review (完成时执行)

1. **Spec coverage**：§4.1 模型D盘(Task1 Step5) / §4.2 prompt(Task1) / §4.3 匹配(Task3) / §4.4 写入(Task4) / §4.5 治理(Task5 confirm) / §4.6 错误(Task1/4/5) / §5 测试(各Task) / §6 YAGNI(未实现批量>10等) — 全覆盖。
2. **Placeholder scan**：无 TBD/TODO。
3. **Type consistency**：`normalize_record` 返回含 `missing` 字段，Task3 `match_record` 读 `rec["missing"]` 一致；`build_roster_index` 的 `id`=xlsx行号，Task4 `apply_changes` 用 `person_id` 当行号写入一致。
