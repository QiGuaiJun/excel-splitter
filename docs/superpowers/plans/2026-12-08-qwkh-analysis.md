# 企微客户添加（qwkh）分析任务 · 实施计划

## Context / 目标

用户原本手工用 Excel 公式处理「企业微信客户添加记录」，现在要把这一步搬进 Excel-splitter 的「分析清单」，像积分加钱购那样一点按钮就完成：自动取最新源文件 → 按三条公式补 4 列 → 全链路入库 → 页面看结果 + 导出 Excel。所有规则/字段口径从 `configs/企微客户添加.json` 读，改口径不改代码。

## 关键决策（用户拍板，逐字/口径）

- m12180：新任务名「企微客户添加」；输入目录 `D:\工作\森宇\资源文件\会员数据导入\企业微信`；要匹配花名册和门店列表；产出参考桌面「已完成」文件。
- q1：按**添加人**姓名匹配花名册 + 门店列表（不是账号、不是所属部门长路径解析）。
- q5：做成**分析清单里的新任务+按钮**（像积分加钱购那样）。
- q6：自动取目录里最新 xlsx，不覆盖源文件。
- q7：**只入库，不再产出文件到「已完成」文件夹**；结果从界面/数据库取。
- q8：分析页加结果表：分页浏览 + 筛选 + 搜索 + 导出 Excel。
- q9：按文件指纹去重，同一文件重跑覆盖更新，不产生重复行。
- q10/q11/q12：最终字段按 `configs/企微客户添加.json` 的 6 列（添加人/归属市场/门店编码/门店名称/添加时间/来源）；明细 sheet + 汇总 sheet（按添加人+门店名称 count 添加时间=企微好友数，降序）；配置 json 作为任务配置源，字段/汇总口径都从它取。

## 规则（已用桌面答案逐格校验 99.9%~100%）

源文件 `企业微信客户添加记录*.xlsx` sheet「客户列表」，前 3 行说明，第 4 行表头，第 5 行起数据。

1. **模糊市场** = 花名册[新版本] 中「姓名=添加人」且「所在部门被『添加人所属部门』长路径包含」的那条所在部门（同名多条取最长匹配）。
2. **归属市场** = 门店列表 E 列 51 个标准名中，被模糊市场包含的最长者；查不到写 `未找到`。
3. **门店编码** = 花名册[新版本] 中「姓名=添加人 且 所在部门=归属市场」的 D 列门店编码；查不到写 `未找到`。
4. **门店名称** = 门店编码 → 门店列表 B 列；无编码写 `业务员`。
   - 数据源①花名册：`D:\工作\森宇\资源文件\人员花名册\花名册主表\员工花名册.xlsx` 的 `[新版本]`（A=所在部门/B=员工姓名/C=手机号码/D=门店编码）。
   - 数据源②门店列表：`D:\工作\森宇\资源文件\人员花名册\花名册主表\商品分类字典表.xlsx` 的 `[门店列表]`（A=编码/B=名称/E=归属市场标准名）。

## 数据库设计（memberworkbench 3306，表名英文+前缀，列名中文同名直拷）

- `ods_qw_contact`：输入原始全量。`批次号 VARCHAR(64)` + 源文件 49 列（中文表头直拷，超长列名安全截断）+ `created_at`。
- `dwd_qw_contact`：处理中间态。`批次号` + `客户名称/添加人/添加人所属部门/模糊市场/归属市场/门店编码/门店名称/添加时间/来源/匹配状态` 等基础字段。
- `ads_qw_contact`：输出结果。配置 `keep_columns` 对应的 6 列（添加人/归属市场/门店编码/门店名称/添加时间/来源）+ `批次号` + `created_at`。
- `log_qw_batch`：批次日志。`批次号/指纹/文件名/文件修改时间/原始行数/匹配成功数/未找到数/状态/错误信息/开始时间/结束时间/耗时秒/触发人`。
- `analysis` 表 seed 一行：`任务键=qwkh, 名称=企微客户添加, 是否启用=1`。
- **批次去重**：指纹 = sha1(文件名|修改时间|行数)[:16]。新批次先按指纹查 log_qw_batch，命中则删除该批次的 ods/dwd/ads 三表数据后重灌（覆盖更新），日志更新而不新增。

## 实现步骤

1. `services/qwkh.py`（纯逻辑 + 入库）：
   - `load_config()` 读 `configs/企微客户添加.json`，返回 keep_columns/summary 配置。
   - `pick_latest(dir)` 取最新 `企业微信客户添加记录*.xlsx`，跳过 `~$`。
   - `load_roster(path)` / `load_stores(path)` 只读解析两个公式源。
   - `enrich(rows, roster, stores)` 按三条公式补 4 列（纯函数，可单测）。
   - `init_tables(cur)` 建/迁移四张表。
   - `run_batch(operator)` 编排：挑文件→读→补列→算指纹→覆盖写四表→返回统计。
   - `export_excel(batch_no)` 按 keep_columns + summary 构建明细/汇总两个 sheet 返回 BytesIO（复用 `services.summary_builder.build_summary`）。
2. `api/qwkh.py`（蓝图 `qwkh`）：
   - `POST /api/qwkh/run`（无需 month，忽略前端时间区间）：调 run_batch，返回 {rows, matched, not_found, batch_no}。
   - `GET /api/qwkh/result?batch=&page=&size=&kw=&market=`：ads 明细分页查询。
   - `GET /api/qwkh/summary?batch=`：按配置 summary 分组统计（SQL 或 python）。
   - `GET /api/qwkh/download?batch=`：导出 Excel（明细+汇总）。
   - `GET /api/qwkh/config`：回显当前 json 配置（字段/汇总口径）。
   - `GET /api/qwkh/latest`：最近一次批次状态。
3. `app.py` 注册 qwkh_bp。
4. `api/analysis.py` 的 `list_tasks` 结果加 `任务类型` 字段（从任务键推断，qwkh 单独走前端分支），`run_analysis` 对 qwkh 不接管（前端直接调 /api/qwkh/run）。
5. 前端 `static/analysis.js`：
   - `loadTasks` 后按任务键区分：qwkh 卡片的按钮 onclick=`QW_run()`，其他仍 `AN_run`。
   - `QW_run`：调 `/api/qwkh/run`，成功后 `QW_loadResult()`。
   - `QW_loadResult`：调 `/api/qwkh/result` + `/summary`，渲染结果表（分页/搜索/市场筛选）+ 汇总表 + 导出按钮（调 `/api/qwkh/download`）。
   - 时间区间条对 qwkh 隐藏（它不需要 month）；用 CSS 类控制。
6. `static/analysis.css` 加 qw 结果表/汇总表样式。
7. 测试 `tests/test_qwkh.py`：
   - 纯函数：三条公式、查不到兜底、同名多条取最长、批次指纹生成。
   - 用桌面答案文件抽样 100 行断言 4 列命中率 100%（CI 上若答案文件不存在则 skip）。
   - 路由：mock run/result/download（或跳过 DB 依赖）。
8. 全量 pytest（`--basetemp=tmp\ptxxx -p no:cacheprovider`），重启服务，端到端实跑，git 提交（显式列文件名，禁用 `git add -A`）。

## 风险 / 注意

- 源文件 11317 行、49 列，openpyxl 读取约几秒；run 接口同步执行可接受（用户能等），但要防超时——必要时加后台线程+进度（本版先同步）。
- `configs/企微客户添加.json` 是用户自己维护的文件，**绝不覆盖、绝不提交**（若本就未跟踪）。
- 中文列名写 MySQL 用 utf8mb4；单列超 64 字符需截断并维护映射。
- 前端 `templates/index.html` 改静态资源要加新版本号防缓存。
