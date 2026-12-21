# tmp/ — 临时工作区

演示、调试、一次性验证产物都放这里，不要直接丢在项目根目录。

- 本目录内容已在 `.gitignore` 里忽略，只有这个 `.gitkeep` 会进版本库
- 例：手工验证拆分的输出文件、临时导出的 xlsx、调试用的 json、截图
- 需要长期保留的样例，放到 `tests/fixtures/`（测试用）或 `data/`（本地数据），不要长期堆在 tmp/
- `tmp/archive/`：历史一次性脚本（630 个）+ 一次性快照 SQL（`sql_snapshots/`），**禁止运行**
- `tmp/quickentry_backups/`：花名册写回前自动备份（留最近 4 天）
- `tmp/backup_dump/`：手工 mysqldump 转储（如 3307 测试实例）
