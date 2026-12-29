# excel-splitter · 数据工坊（本地网页版）

Excel 智能分表 / 脱敏 / 人员治理 / 积分加钱购分析工作台。**数据全程只在本机处理，不上传外网。**

> 本 README 是新人唯一入口。更完整的业务口径见 [`docs/工作逻辑-完整版.md`](docs/工作逻辑-完整版.md)。
> 最新认知审计与简化方案见 [`docs/认知成本审计与简化方案-20261226.md`](docs/认知成本审计与简化方案-20261226.md)；旧审计已归档到 `docs/archive/`。

---

## 1. 五分钟跑起来

### 前置条件（三件套）

| 依赖 | 说明 | 检查方式 |
|---|---|---|
| Python 3.12 | 项目在 Python 3.12 上开发 | `py -3 --version` |
| MySQL @ `127.0.0.1:3306` | 库名 `memberworkbench`，正式数仓 | 见 `api/paths_config.py` 的 `MW_*` 配置 |
| data-converter @ `127.0.0.1:51978` | 外部数据转换服务，仅影响 `/api/health` 的 `data_converter` 探活 | 不启动也能跑主流程，但健康页会显示 false |

### 启动

```bat
启动工作台.bat
```

脚本会安装 `requirements.txt` 并启动 Flask 服务，从 `18765` 起自动寻找第一个空闲端口（`app.py:161` 的 `_find_free_port(18765)`）。实际地址看控制台输出的"工作台已启动：http://127.0.0.1:<端口>"。同时会挂载后台自动录入监测。

> ⚠️ **依赖缺口**：`requirements.txt` 未包含 RapidOCR 与图片处理依赖。若使用"快速录入/图片识别"功能，需额外安装：
> ```bat
> py -3 -m pip install rapidocr-onnxruntime Pillow
> ```
> 图片识别主方案为本地 RapidOCR，仅当 OCR 缺必填字段时才调用 Ollama 视觉模型（Qwen3-VL:2b）兜底。

### 验证

```bat
curl http://127.0.0.1:18765/api/health
```
（端口换成控制台实际输出的地址；最近一次实测为 18765。）

返回 `{"ok": true, "data": {"app": true, "db": true, ...}}` 即正常。`data_converter` 为 false 只表示外部转换服务未启动，不影响主流程。

### 提交前守门

按 `AGENTS.md`，每次改动提交前必须跑（在**停止服务后**跑，否则单实例检查会报端口占用）：

```bat
py -3 tools/preflight.py --strict         # 测试数自动从 pytest --collect-only 读取
py -3 tools/preflight.py --no-instances   # 跳过单实例（端口）检查时
py -3 -m pytest tests/ -q
```

---

## 2. 目录地图

| 目录 | 职责 | 是否真相源 |
|---|---|---|
| `api/` | Flask 蓝图与路由入口（9 个模块），每个文件对应一个前端模块 | — |
| `services/` | 业务逻辑层（识别、治理、分析、交付等） | — |
| `db/` | MySQL `memberworkbench` 连接、schema、初始化（**权威表结构**） | ✅ 分析/服务真相源 |
| `configs/` | 用户维护的业务口径 JSON（市场映射、企微客户添加、积分加钱购等） | ✅ 业务口径真相源 |
| `config/` | 本地连接示例（`local.example.json`） | — |
| `data/sources/` | 采集数据镜像与上传暂存 | ❌ 一次性产物 |
| `uploads/` | 上传文件 | ❌ |
| `runtime/` | 运行时缓存、日志、onekey 批量产物 | ❌ |
| `tmp/` | 临时文件（运行时备份/调试件）；历史归档已于 2026-12-28 迁到仓库外 `D:\backup\local_archive_20261228\excel-splitter\tmp-archive`，**禁止运行** | ❌ |
| `models/` | Ollama 模型二进制（`OLLAMA_MODELS` 指向此目录；RapidOCR 缺字段时才调 Qwen3-VL 兜底，本机 Ollama 未运行时可清理以省 ~7.3GB） | ❌ |
| `tests/` | 回归测试（51 文件 / 606 用例） | — |
| `tools/preflight.py` | 提交守门脚本（C1~C6） | — |
| `scripts/govern_person.py` | 唯一生产治理脚本（11 源表合并、人员主档重建） | — |
| `static/`、`templates/` | 前端资源与页面 | — |
| `docs/` | 文档（见下方导航） | — |

> 2026-12-21 资产清理：`sql/` 两份一次性 SQL 已移入 `tmp/archive/sql_snapshots/`；`tmp/archive/` 含 4 个 runtime 归档脚本；`prototypes/` 已删；MySQL 旧备份表已清理到仅留最新 1 组（3 张），备份转储在 `tmp/backup_dump/`。
>
> 2026-12-28 阶段 0 清理：全库 mysqldump 留档在 `D:\backup\memberworkbench_20261228_140057\`；旧 `_bak_` 表已归档后删除（现只剩最新 1 组 3 张，治理脚本以后自动保留最近 2 次）；`roster_snapshot` 由 234 条 / 465MB 压到 50 条 / 108MB（旧 JSON 归档 `D:\backup\roster_snapshot_archive//`，清理脚本 `scripts/prune_roster_snapshot.py`）；`tmp/archive/`、data-converter `tmp/`、`acceptance` 生成物、`imports.db.bak-*` 已迁至 `D:\backup\local_archive_20261228\`。

**数据真相源速记**：花名册字段以外部 `员工花名册.xlsx` 为准；人员判断以 `cfg_person_decision` 为准（永不重建）；分析结论以 MySQL `dim_person` / `ads_*` 为准。SQLite `*.xlsx.roster.db` 只是快速录入的事务缓冲，最终投影回 xlsx。

---

## 3. 文档导航（读 / 跳）

### 必读（按顺序）
1. 本 README
2. [`docs/工作逻辑-完整版.md`](docs/工作逻辑-完整版.md) — 业务全景、术语与判据（§0/2/3/6/7/9）
3. [`docs/数据流.md`](docs/数据流.md) — 3 个进程、源文件→表、状态机一页图（2026-12-28 新增）
4. `app.py` — 入口与蓝图注册（:24-46）
5. `config/paths.json` + `services/srcpaths.py` + `services/source_reader.py` — 路径与源文件解析唯一出处
6. `db/memberworkbench_schema.sql` — 真实表结构
7. `docs/superpowers/plans/2026-12-08-qwkh-analysis.md` — 理解 qwkh 业务的最好一份

### 按需读
- [`docs/术语与隐式约定速查.md`](docs/术语与隐式约定速查.md) — 缩写黑话（qwkh/jfqjg/ods…）与 Excel 隐式约定的唯一词典，读到不懂的词先查这里
- `AGENTS.md` — 协作规范（注意 §6 与代码现实有出入）
- [`docs/archive/交付说明-excel-splitter-data-converter-20261212.md`](docs/archive/交付说明-excel-splitter-data-converter-20261212.md) — 历史文档（12-12 快照，仅溯源）
- `docs/项目规则-花名册治理.md` — 做治理时读
- `docs/需求基线-积分加钱购.md` — 做分析时读（数字以完整版为准）
- `DESIGN.md` — 仅做 UI 时读 §Colors/tokens（其余是 Apple 官网摄影分析，与本项目无关）

### 跳过（已过期 / 跑题）
- `DEVELOPMENT.md`、`PRODUCT.md`、`docs/数仓表清单.md`
- `docs/archive/交付说明-未修复问题与合并冲突-20261212.md`、`docs/archive/认知成本审计报告-20261221.md`（历史归档）
- `docs/superpowers/specs/2026-12-07-quick-entry-design.md`（模型方案已变：现为 RapidOCR 主方案 + Qwen3-VL 兜底）

---

## 4. 业务概念速查表

| 概念 | 含义 | 权威出处 |
|---|---|---|
| `jfqjg` | 积分加钱购 | `docs/需求基线-积分加钱购.md`、`configs/积分加钱购.json` |
| `qwkh` | **企微客户添加**（≠ 健康分享官） | `docs/superpowers/plans/2026-12-08-qwkh-analysis.md`、`configs/企微客户添加.json` |
| `健康分享官` | 另一业务（发券明细达成报表），与 qwkh 无关 | `configs/健康分享官.json` |
| `okrel` / `onekey_relation` | 一键关系（订单 ↔ 人员自动匹配） | `services/onekey_relation.py` |
| `person_decision` | 用户对冲突的持久裁决（永不重建） | `docs/工作逻辑-完整版.md` §6 |
| `memberworkbench` | 正式数仓（MySQL @3306） | `db/memberworkbench_schema.sql` |
| `ods` / `dwd` / `dws` / `ads` / `dim` / `log` / `cfg` | 数仓分层：原始 / 明细 / 汇总 / 应用 / 维度 / 日志 / 配置 | `docs/工作逻辑-完整版.md` §3 |

---

## 5. 常见问题

- **图片识别慢**：正常情况走 RapidOCR（秒级）；只有 OCR 缺姓名/手机号时才调 Qwen3-VL（约 2 分钟）。
- **照片信息没写全**：后台自动录入只写部门、市场、岗位、在职状态、岗位编码、门店编码；入职/离职日期只认人事表，永远不写。
- **手机号命中同人但姓名/编码不一致**：整条暂缓，变更记录卡片红框显示，人工改对主档后自动重试。
- **健康页 data_converter=false**：外部转换服务（51978）未启动，不影响主流程。
