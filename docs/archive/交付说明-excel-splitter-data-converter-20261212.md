# 交付说明：excel-splitter / data-converter 未修复问题 + 合并冲突处理

> **📦 历史归档（2026-12-28 阶段 0 清理）：以下内容为当时快照，数字与结论可能已过期，仅作溯源；当前入口见 [README.md](../../README.md) 与 [工作逻辑-完整版](../工作逻辑-完整版.md)。**


> 生成时间：2026-12-12 10:05（Asia/Shanghai）
> 范围：**只含 `excel-splitter` 与 `data-converter-tool`**（其他仓库已按要求剔除）
> 本文所有「现状」结论都来自**本次实测**（跑命令 / 读代码 / 查库），不引用旧文档结论。
> 凡是我没能验证的，明确写「未验证」，不写成结论。

---

## 第一部分：上次检查里没修完的问题

来源是 `excel-splitter/docs/复盘-返工根因与预防-20261211.md` 第四节「还欠着的（明确未做，不是遗漏）」。
那一节列了 3 条。本次逐条复核，**有 1 条结论要推翻文档**：它其实已经修好了。

### 1.1 汇总表

| # | 欠账项 | 文档说 | 本次实测 | 判定 |
|---|---|---|---|---|
| 1 | C3 口径常量唯一化 | 空检查，尚未重构 | 11 个 `HEALTH_*` 已全部只在 `services/analysis_engine.py:105-115` 赋值；`onekey_relation.py` 是 import 复用、重定义 0 处 | ✅ **实际已修，文档过期** |
| 1b | C3 检查项本身 | — | `DIMENSION_SYNC_TICK_SECONDS` 在 excel-splitter 赋值 **0 处**（它属于 data-converter），该检查项永不生效 | ⚠️ **检查空转** |
| 2 | quickentry OCR 格式矩阵 | 未做 | `test_quick_ocr.py` 12 → 15 例，但仍缺除「值单元格漏检」以外的格式维度 | ⚠️ **部分收窄** |
| 3 | data-converter 没有 preflight | 未做 | 确认 `data-converter-tool` **无 `tools/` 目录、无任何 preflight** | ❌ **完全没动** |

### 1.2 C3：文档说的「尚未重构」已经做掉了

实测命令与结果：

```powershell
Select-String -Path "*.py","api\*.py","services\*.py" -Pattern "^\s*HEALTH_[A-Z_]+\s*="
```

```
HEALTH_MANUAL=100 / HEALTH_SELF_UNIQUE=100 / HEALTH_CUSTOMER_UNIQUE=85
HEALTH_RECEIVER_FALLBACK=90 / HEALTH_MULTI_RECENT=70 / HEALTH_CODE_AMBIGUOUS=80
HEALTH_ROSTER_CONFLICT=70 / HEALTH_PHONE_DIRTY=65 / HEALTH_RESIGNED=60
HEALTH_UNMATCHED=0 / HEALTH_THRESHOLD=70
→ 全部只在 services/analysis_engine.py:105-115，各 1 处
```

`services/onekey_relation.py:31-36` 是 `from ... import`（`HEALTH_CODE_AMBIGUOUS, HEALTH_CUSTOMER_UNIQUE, HEALTH_MULTI_RECENT, HEALTH_RESIGNED, HEALTH_ROSTER_CONFLICT, HEALTH_SELF_UNIQUE`），
**不是重新定义**。口径漂移风险已消除。是 `0402a2b`（抽离 analysis_engine 纯函数）做掉的，复盘文档没回填。

**但检查项 C3 本身仍在空转**：`tools/preflight.py:228-230` 的 `CRITICAL_CONSTS` 还挂着 `DIMENSION_SYNC_TICK_SECONDS`，
这个常量在 excel-splitter 里赋值 0 处 —— 检查项会永远返回「通过」，属于「看起来在检查、其实没检查」。

### 1.3 OCR 格式矩阵：还没做完

`tests/test_quick_ocr.py` 现有 15 例，覆盖：

- OA 表单（标签一行 / 值一行）
- 同行格式（`姓名：张三`）
- 员工档案（长部门路径 + `+86` 手机号 + 职位→岗位）
- 入职确认流程（促销员姓名/手机号、无标签市场兜底、申请人排除）
- 姓名栏为空（不得把下一标签当姓名）
- 今天新增：值单元格漏检定点补读（3 例，见 1.6）

**仍缺**：同一表单上「多个标签连续无值」、值跨两行、同一截图出现两个姓名。
这三种我没有实测样本。按项目规则（文档里不写没验证的东西），**不凭想象编测试**，需要真实截图才能补。

### 1.4 data-converter 至今没有 preflight

```
D:\ProjectDevelopment\data-converter-tool\  → 无 tools 目录
git log → 无任何 preflight 相关提交
```

C1~C6 只覆盖 excel-splitter。跨仓的「检测 A、治理 B」问题目前**没有自动检查兜底**。
这条曾经真实发生过：`e76d122` 修的就是「data-converter 按 mtime 选人事表、治理脚本按文件名选」，
两套口径选出不同文件。现在两边口径已统一（见 1.7 第 3 条），但**一致性靠人维护，没有检查守着**。

---

## 第二部分：本次新发现、文档里没列的未闭环项

### 2.1 【最需要关注】data-converter 监测线程仍会静默吞掉整轮监测

这是本次实测发现的最实质问题。

**代码事实**（`D:\ProjectDevelopment\data-converter-tool\server.py:13761-13766`）：

```python
def dimension_sync_loop(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            dimension_sync_tick()
        except Exception:
            pass                       # ← 无日志、无计数、无 log_sync 记录
        stop_event.wait(DIMENSION_SYNC_TICK_SECONDS)
```

**为什么这不是「理论风险」而是结构性问题**：

`dimension_sync_tick()`（`server.py:13740-13756`）一轮要串行处理 **5 个维度**：

```
花名册 → 人事表 → 商品字典 → 小票 → 有赞订单
```

其中每个维度内部的 `_sync_if_changed()`（`server.py:13685`）**有自己的 try 并会记日志**：

```python
try:
    sync_fn(path)
except Exception as exc:
    _log_sync_failure_throttled(key, dim_type, path.name, exc)   # ← 有落库
    return
```

**但 tick 里有 2 处裸 `stat()` 在 `_sync_if_changed` 的保护之外**：

```python
# server.py:13722  _sync_latest_ticket()
latest = max(candidates, key=lambda p: p.stat().st_mtime)

# server.py:13735  _sync_latest_youzan()
for p in sorted(candidates, key=lambda x: x.stat().st_mtime):
```

`glob()` 拿到文件列表后、`stat()` 之前，如果文件被删除/移动（用户整理目录、Excel 另存、手工清理），
`Path.stat()` 抛 `FileNotFoundError` → 冒出 tick → 被 loop 的 `except Exception: pass` 吃掉。

后果：**这一轮里排在出问题位置之后的维度全部 skipped，而且零日志**。
如果挂在「小票」这一步，那么「有赞订单」的变更在这一轮（以及后续每一轮，只要坏文件还在）都不会被同步，
用户在数据采集页看不到任何失败提示。

> 诚实边界：`FileNotFoundError` 的触发窗口是 glob→stat 之间的窄竞态，我**没有实测到真实触发**（结果目录当前没有这个场景）。
> 但「loop 吞掉任何 tick 异常且不记录」是代码事实，100% 可复现；「一个维度的异常会让后面维度整轮跳过」也是代码顺序决定的。
> 这条的风险是**故障可见性缺失**，不是「一定会天天报错」。

**建议**：`except Exception:` 分支加一行 `_log_sync_failure_throttled("__tick__", "监测总轮", "dimension_sync_tick", exc)`，
让整轮崩掉这件事至少能在 `log_sync` 里看见。改动 1 行，无副作用。

### 2.2 data-converter 生产代码静默吞异常 12 处（无基线、无检查）

```
生产代码 total = 12
  server.py                           8
  source_audit.py                     3
  scripts\watchdog_server.py          1
```

`server.py` 8 处的分布（已排除 `acceptance/rebuild-20260919/` 与 `tests/` 副本）：

| 行 | 所在函数 | 说明 |
|---|---|---|
| 614 | `_load_or_create_secret_key` | `except OSError:` —— 读/建密钥失败静默 |
| 10411 | `_secret_master_key` | 同上 |
| 11250 | `write_env_values` | 写 .env 失败静默 |
| 13428 | `_audit_source_change` | **审计落库失败静默** —— 源文件变更追踪可能断链而不报错 |
| 13681 | `_log_sync_failure` | 日志本身失败静默（可接受，但要有限度） |
| 13762 | `dimension_sync_loop` | 见 2.1 |

对比 excel-splitter：它有 `SILENT_EXCEPT_BASELINE = 25`（实测已降到 19）并纳入 preflight C4「只许降不许升」。
**data-converter 完全没有这条线**，新增静默吞错不会被任何人发现。

### 2.3 C6 单实例检查有覆盖缺口（excel-splitter）

`app.py:139-153` 的端口自增范围是 `18765..18794`（30 个）：

```python
def _find_free_port(preferred=18765):
    for p in [preferred] + list(range(preferred + 1, preferred + 30)):
```

但 `tools/preflight.py:314` 的检查只看 2 个端口：

```python
def check_single_instance(listeners, ports=(18765, 18766)):
```

`get_listeners()`（`:324`）也只扫 `(18765, 18766, 18767)`。

实测漏报：

```python
check_single_instance({18765: 111, 18768: 333})  →  []     # 有 2 份实例，检查说没问题
```

而 `BadZipFile` 那次事故就是两个 `app.py` 并发写同一个 xlsx。**检查在最危险的场景（第 3 份实例起）反而不报警。**
实测 `_find_free_port(19000)` 在占用时返回 19001，连续占 6 个返回 19006 —— 自增确实会走远。

### 2.4 `trim_amount` 仍是两份实现、且语义故意不同（excel-splitter）

| 位置 | `None` 输入 | 小数处理 |
|---|---|---|
| `services/analysis_engine.py:47` | 返回 `"0"` | `f"{f:.1f}"`（固定 1 位） |
| `services/delivery.py:30` | 返回 `""` | `("%.6f" % f).rstrip("0").rstrip(".")`（最多 6 位去尾零） |

这不是复制粘贴漂移，是**有意区分**（一个给分析结果、一个给导出文件）。
但 C2 的判定标准是「数 `def` 出现次数，同名即重复」，它抓不到「同名不同义」——
反过来说，只要不改名，C2 永远不知道这里有两套金额格式约定。属检查项设计盲区。

### 2.5 文档里写死的测试数已过期

下表「文档原写」一列是**历史文档当时记录的测试通过数**，不是本文基线（本文两个仓库的真实数字见第四部分 4.4）。

| 文件 | 文档原写 | 当前实际 |
|---|---|---|
| `data-converter-tool/docs/验收报告-20261015.md:30` | 308 例通过 / 1 跳过 / 1 失败 | 432 例通过 / 1 跳过 |
| `data-converter-tool/docs/迁移记录-20260917.md:141,146` | 95 例 | 同上 |
| `data-converter-tool/docs/事故复盘-20260930-云端假死.md:74` | 257 例 | 同上 |
| `data-converter-tool/docs/同步模块-前期调研与实施方案-20261008.md:647,713` | 288 / 296 例 | 同上 |

`data-converter` 没有 C5 这类检查，所以这些数字会一直烂下去。这正是复盘文档根因 5「文档写死动态数据」在另一侧的体现。

### 2.6 data-converter 仍硬编码 4 个绝对路径

```python
# server.py:13143
ROSTER_MONITOR_DIR = Path(r"D:\工作\森宇\资源文件\人员花名册")
# server.py:13148
_SRC_CFG = _json.load(open(r"D:\ProjectDevelopment\源目录配置.json", encoding="utf-8"))
# server.py:13166
TICKET_MONITOR_DIR = Path(r"D:\工作\森宇\资源文件\会员数据导入\会员小票")
# server.py:13167
YOUZAN_MONITOR_DIR = Path(r"D:\工作\森宇\资源文件\会员数据导入\云购商城")
```

其中 13143 被 13148 的配置覆盖（`_resolve_src` / `_latest_hr_table` 走配置），
但 **13166 / 13167 是写死的**，`源目录配置.json` 里的 `会员数据导入根目录` 对它们不生效。
excel-splitter 侧已经通过 `services/srcpaths.py` 全部收敛，data-converter 侧没有。

### 2.7 好消息：关键函数重复实现已清零

对 data-converter 做 AST 级扫描（排除 `.git/.venv/runtime/tmp/archive/acceptance`）：

```
_latest_hr_table      1  ['server.py:13286']
_detect_csv_dialect   1  ['server.py:8685']
read_csv_rows         1  ['server.py:1309']
_conv_youzan_cell     1  ['server.py:13612']
_map_rows             1  ['server.py:13253']
_clean_datetime       1  ['server.py:13266']
trim_amount           0
_source_path          0
```

**0 处重复**。之前 `trim_amount` / `_source_path` 两份的问题在 data-converter 侧已不存在。

---

## 第三部分：今天已修的问题（入职截图卡死一整天）

**用户报的现象**：12-11 13:25 上传的 `PixPin_2026-12-11.png`（健康顾问入职确认流程）一直没入账。
12-11 13:29:15 日志：`去重失败 PixPin_2026-12-11.png: 必填字段缺失：姓名`，之后一整天不再重试。

### 3.1 排查（先取证，不先改代码）

1. **图本身有姓名**：`促销员姓名 刘伟`、`促销员手机号 18845998582`、`市场部 嘉兴商超部`、`促销员类型 专职`、`上岗日期 2026-12-01`。
2. **实跑 rapidocr**：整图读出 **44 行**，第 15 行是标签 `促销员姓名`，**第 16 行直接跳到 `促销员手机号`——「刘伟」那一整行值被漏检**。
3. **排除缩放**：整图放大 2x / 3x 重跑，仍读不到「刘伟」。
4. **排除阈值**：`box_thresh` 0.2/0.3/0.5、`unclip_ratio` 1.8/2.0、`text_score` 0.3、`det_limit_side_len` 960/1200/1500 全试过，都读不到。
5. **定位**：把该单元格单独裁出、放大 4 倍识别 → `['刘伟']` 正确。

→ 结论：**不是识别精度问题，是检测阶段对「单独一个短名字」的文本框不敏感**，整图推理时被漏。

### 3.2 修法（`services/quick_ocr.py` 新增 3 个函数，不动既有解析路径）

```python
_VALUE_GAP = 16        # 标签框右边到值框左边的空隙
_VALUE_PAD_Y = 4
_VALUE_UPSCALE = 4

def _read_right_value(img, engine, box):       # 裁标签右侧单元格 → 放大 4x → 单独 OCR
def _value_ok(field, text):                    # 补读值准入校验
def _recover_missing_values(path, engine, lines, boxes, recs):  # 只补「标签有、值空」的字段
```

三条安全边界（避免把表格线或下一个标签当值写进主档）：

- 只补 `_RECOVER_FIELDS = {姓名, 手机号, 部门, 市场, 岗位, 在职状态}` 里**当前为空**的字段；
- `_value_ok()` 拒绝：表单标签本身、含 `：`/`:` 的行、姓名超 10 字、姓名是纯数字串、非 `1\d{10}` 的手机号；
- 任何异常都不冒泡 —— 补读是加分项，失败就退回原来的「人工补全」行为。

### 3.3 验证

| 项 | 结果 |
|---|---|
| 真实截图重跑 | `{'姓名':'刘伟','手机号':'18845998582','市场':'嘉兴商超部','岗位':'专职','在职状态':'在职','入职时间':'2026-12-01','missing':[]}` |
| 单测 | `tests/test_quick_ocr.py` 新增 3 例（补读成功 / 空格子不编造 / 准入拒绝标签与身份证号），15 例全过 |
| 全量回归 | 当时 **446 passed / 1 skipped**（当时实际；当前实际见 4.4） |
| **历史 15 张截图回归** | 14 张与文件名完全一致；1 张「差异」是**文件名本身写错**（`2026-12-08-身份证号-上海营销部-成功.png` 实际识别为 `邵瑞`），属历史命名残留，**不是本次改动引入** |
| 端到端 | 重启服务（PID 34956 / 18765）→ 清掉 state 失败指纹 → 自动录入重跑 → `写库成功 1 条` → `治理成功` → `完成 PixPin_2026-12-11.png → 2026-12-12-刘伟-嘉兴商超部-成功.png` |
| 数据落库 | 花名册行 5478：`刘伟 / 18845998582 / 嘉兴商务商超 / 专职 / 在职`；`dim_person` id=5459；`dim_person_phone` id=5483；同名人数 1 |

> `入职时间` 落的是 **2026-11-29（人事表）**，不是截图上的 `上岗日期 2026-12-01`。
> 这符合既有规则「日期权威来源只有人事表」（`services/auto_ingest.py:48-49`），不是 bug。

### 3.4 顺带纠正一条旧结论：12-08「身份证号被当姓名」**已修复，不是遗留坏数据**

我一开始怀疑这条坏数据还在库里，查留痕后推翻。`log_roster_change` 完整记录了闭环：

```
11:01:14  新增 姓名=身份证号   （触发：人工改源文件）
11:01:36  新增 姓名=身份证号   （触发：快速录入，凭证 PixPin_2026-12-08.png）
11:07:34  新增 姓名=邵瑞       （用户手工改源文件）
11:07:34  删除 姓名=身份证号   ← 自动对账删掉错的那条
11:08:08  删除 姓名=身份证号   （治理重跑确认清除）
```

当前 `dim_person` 中 `员工姓名 IN ('身份证号','身份证住址','学历','手机号码')` = **0 条**，花名册同名查询也为 0。
**这条不需要再处理。**

### 3.5 顺带体检：花名册有 2 条可疑姓名，需业务确认

全库 5477 行，按「表单标签 / 像身份证号 / 像编码 / 纯数字 / 超 12 字」规则扫出 2 条：

| 行 | 姓名 | 手机 | 部门 |
|---|---|---|---|
| 141 | `森山-小森（工作时间8:00-17:00 周日休息）` | 18657909575 | 传统电商部 |
| 4901 | `森山健康小镇19816982783` | 19816982783 | 小镇文旅 |

两条都有手机号和部门，看起来是**门店/实体被录成了人**。属业务口径问题，不是 OCR 错误。

> **2026-12-16 用户确认：两条均为自然人（真人）；影响不大，暂不改动。** 实测复核：两条手机号在 `dim_ticket` 引用 0、在 `ods_youzan_order` 引用 0、在 `ads_analysis_result.健康顾问` 引用 0、在 `ads_onekey_relation_result` 引用 0；仅 `log_roster_change` 有 6 条自动对比的「是否信息完整」留痕。结论：保留原样，不做改名/打标/剔除。

---

## 第四部分：今早 GitHub 合并的冲突处理

### 4.1 两个仓库的结果

| 仓库 | 远端 | 同步前 | 现在 | 结果 |
|---|---|---|---|---|
| excel-splitter | QiGuaiJun/excel-splitter | 落后 23 / 领先 5 | 落后 0 / 领先 6 | ✅ 合并提交 `e87e9fc` |
| data-converter-tool | QiGuaiJun/data-converter-tool | 落后 1 / 领先 12 | 落后 0 / 领先 13 | ✅ 合并提交 `f3a81b2` |

两个仓库都打了安全 tag `backup-before-sync-20261212-091002`（未删，确认无误后可删）。

环境事实：GitHub 直连不通，本机代理 `http://127.0.0.1:7897` 可用；
所有 `git fetch/push` 必须加 `-c http.proxy=http://127.0.0.1:7897`。

### 4.2 excel-splitter：5 个冲突的取舍（`e87e9fc`）

44/55 文件自动合并，5 个冲突逐一人工解决。
**核心判断：远端那版把治理能力降级了，不能原样采纳。**

远端 `b859f10`「阶段1止血重构」新增 `services/roster_govern.py`（194 行），其 `run_govern()` **只读员工花名册[新版本]**：
不读人事表、不写门店编码/岗位编码/是否多部门/是否信息完整/离职时间，也没有本地 `scripts/govern_person.py`（801 行）的 11 份源表合并逻辑。
若原样采纳，治理会**静默降级**——不报错，但数据变薄。

用户拍板：「以本地版本为准，只吸收远端的无关改动」。据此：

| # | 冲突文件 | 处理 |
|---|---|---|
| 1 | `api/quickentry.py` | 删远端复活的 `_source_path()` 副本；改 `GOVERN = get_govern_script()` / `SOURCE = srcpaths.roster_source()` |
| 2 | `services/roster_watch.py` | 同样删 `_source_path()`；`STATE_FILE = ROSTER_WATCH_STATE_FILE` |
| 3 | `services/auto_ingest.py` | 取远端配置中心写法（`get_local_config()` / `get_roster_root()`） |
| 4 | `services/qwkh.py` | 保留本地 `srcpaths.member_source()`，丢弃远端 `get_qwkh_dir()` |
| 5 | `static/analysis.js` | 保留本地「直接读订单库」UI，丢弃远端上传流程 |

配套的结构性去重（非冲突但必须做）：

- 远端 `api/paths_config.py` 与本地 `services/srcpaths.py` 职责重叠 → 合并为「paths_config 管 MySQL 配置 + 项目内目录，外部源目录全权委托 srcpaths」
- `services/roster_govern.py` 整段重写为**纯分发器**，只留 `trigger_governance()`；**故意把 `services/roster_govern.py` 从 `get_govern_script()` 候选里移除**
- `scripts/govern_person.py` 补 `--source` 参数（此前 `trigger_governance(source_path=...)` 传了但脚本不认，属静默失效）

### 4.3 data-converter：1 个冲突（`f3a81b2`）

冲突只在 `server.py` 的 `read_csv_rows()`：

- 远端 `f18e123` 把 CSV 方言检测抽成 `_detect_csv_dialect(sample_text, delimiter)`（`server.py:8685`）
- 本地改动是 GBK `errors="replace"` 两段式兜底（先严格解码 → `UnicodeDecodeError` 时对 gbk/gb18030 用 `errors="replace"` 重读 → `csv.Error` 进下一编码）

**两者不矛盾，都保留**：保留两段式结构，方言检测改用 `_detect_csv_dialect()`，
删掉合并后残留的内联 `csv.excel` / `Sniffer` 第三份副本。

### 4.4 合并的验证证据

| 项目 | 结果 |
|---|---|
| excel-splitter 测试 | 当时 **446 passed / 1 skipped**（合并前 443；含当天新增 3 个 OCR 用例，当前实际见 4.4） |
| excel-splitter preflight | `--strict` 六项全绿，exit 0 |
| `import app` | OK |
| 治理 dry-run | 底表 5458 + 辅助表补录 585 = 6043 人；冲突 569 条；exit 0 |
| 路径一致性 | `paths_config.get_roster_file() == srcpaths.roster_source()` 等三对全部相等 |
| data-converter 测试 | **432 passed / 1 skipped**（原 422 + 远端新增 10） |

> data-converter 跑测试必须加 `--basetemp=runtime\pytesttmp -p no:cacheprovider`，
> 否则 pytest 清理 `%TEMP%\pytest-of-Administrator` 会抛 `PermissionError: [WinError 5]`，把 exit 变成 1。

### 4.5 顺带核实：人事表「检测 A、治理 B」已真正统一

`e76d122` 修过这个问题，本次确认两侧口径确实一致：

```python
# data-converter server.py:13286 _latest_hr_table()
return max(candidates, key=lambda p: str(p))
# 注释明写：口径与治理脚本 _glob_hr()->sorted(set(out))[-1] 完全一致，都按文件名排序取末位。
# 用户 2026-12-09 拍板：以文件名为准（文件名里的日期是权威业务日期，修改时间可能因复制/编辑被打乱）

# excel-splitter scripts/govern_person.py:206 read_hr()
files = _glob_hr()                                  # sorted(set(out))，按绝对路径排序
files = [f for f in files if not os.path.basename(f).startswith("~$")]
path = files[-1]                                    # 取末位
```

当前人事表实际分布（`D:\工作\森宇\资源文件\人员花名册\人事表\`）：
`健康顾问人事26.11.25.xlsx` / `26.12.6.xlsx` / `26.12.7.xlsx` → 两侧都选 `26.12.7.xlsx`。**一致。**
（但如 1.4 所说，这个一致性没有自动检查守着。）

---

## 第五部分：两个项目当前的未提交状态

```
D:\ProjectDevelopment\excel-splitter         (0 落后 / 6 领先)
  M  services/quick_ocr.py      ← OCR 值单元格定点补读（3 个新函数）
  M  tests/test_quick_ocr.py    ← 新增 3 个用例
  ?? docs/交付说明-excel-splitter-data-converter-20261212.md  ← 本文
  ?? docs/交付说明-未修复问题与合并冲突-20261212.md           ← 早前那版（含其他仓库，可删）

D:\ProjectDevelopment\data-converter-tool    (0 落后 / 13 领先)
  工作区干净，已全部提交（f3a81b2）
```

---

## 第六部分：建议处置（按优先级，均未执行）

| 优先级 | 项目 | 事项 | 影响面 | 需你确认 |
|---|---|---|---|---|
| **P0** | data-converter | 给 `dimension_sync_loop` 的 `except Exception: pass` 加一行节流日志（`server.py:13762`） | 1 行，让「整轮监测崩掉」可见 | 否 |
| **P0** | excel-splitter | `check_single_instance` 的 ports 改为 `range(18765, 18795)`（`tools/preflight.py:314`） | 1 行，堵住第 3 份实例逃逸 | 否 |
| **P1** | data-converter | 建 `tools/preflight.py`（至少 C1 硬编码路径 / C2 重复函数 / C4 静默吞错 3 项） | 新增，补齐跨仓检查缺口 | 否 |
| **P1** | data-converter | `TICKET_MONITOR_DIR` / `YOUZAN_MONITOR_DIR` 改走统一配置（`server.py:13166-13167`） | 影响源目录解析 | 否 |
| **P2** | excel-splitter | 把 `DIMENSION_SYNC_TICK_SECONDS` 从 `CRITICAL_CONSTS` 移除（`tools/preflight.py:228-230`） | 1 行，消除空转检查 | 否 |
| **P2** | data-converter | 清理文档里过期的 `N passed`（4 个文件，见 2.5） | 纯文档 | 否 |
| — | excel-splitter | `trim_amount` 两份语义：改名为两个不同函数，还是合并？ | **合并会改变导出金额精度** | **需要** |
| — | excel-splitter | 花名册行 141 / 4901 两条长姓名是否真人？怎么处理？ | 2026-12-16 用户答：**自然人，影响不大暂不改动** | 已定 |
| — | excel-splitter | OCR 格式矩阵还需哪几类真实截图？ | 缺样本 | **需要** |

---

## 附：本次核实用到的命令（可复现）

```powershell
# 1) excel-splitter: C3 常量唯一性
Select-String -Path "*.py","api\*.py","services\*.py" -Pattern "^\s*HEALTH_[A-Z_]+\s*="

# 2) excel-splitter: C6 覆盖缺口（应报 2 份实例，实际返回空）
python -c "from tools.preflight import check_single_instance; print(check_single_instance({18765:111,18768:333}))"

# 3) excel-splitter: 静默吞异常现状（基线 25，实测 19）
python -c "from tools.preflight import count_silent_except; print(count_silent_except(r'.'))"

# 4) data-converter: 生产代码静默吞异常（无基线，实测 12）
#    server.py 8 / source_audit.py 3 / scripts/watchdog_server.py 1

# 5) data-converter: AST 查重复函数（实测 0 处重复）
#    扫 _latest_hr_table / _detect_csv_dialect / read_csv_rows / _conv_youzan_cell /
#       _map_rows / _clean_datetime / trim_amount / _source_path

# 6) 两侧测试数
python -m pytest tests -q --basetemp=runtime\pytesttmp -p no:cacheprovider
```
