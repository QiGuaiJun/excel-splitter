# AGENTS.md — 项目工作规范

> 本文件对 **excel-splitter（数据工坊 / DataForge）** 项目的所有改动生效。任何 AI 编码助手在修改本项目时，都必须遵守以下规则。

## 1. 每次改动必须创建对应的 Git 提交

- 每次完成一处改动（新增功能、修复缺陷、重构、配置或文档变更等）后，**必须立即创建一个对应的 git commit**。
- commit message 必须**清楚说明本次改了什么**（改动内容、解决的问题），不得使用空泛、无意义的信息。
- 一次改动对应一次提交，保持提交记录与实际变更一致，不要把多次不相关的改动混在同一个提交里。

## 2. 每次改动必须同步测试，并在交付前全部验证通过

- 每次改动后，必须**编写新的测试或更新受影响的已有测试**，使其覆盖本次变更。
- 在交付前，必须运行**全部相关测试与验证**，确认所有测试和检查**全部通过**；不允许在测试失败或未经验证的情况下宣称完成。
- 若确实无法完成某项测试或验证，必须**明确说明未覆盖项、原因和影响**，不得悄悄跳过或降级交付。

## 3. 临时文件只能放 tmp/，不许落在项目根

- 演示输出、调试中间件、一次性导出的 xlsx/json、日志、截图等**一律放进 `tmp/`**（已在 `.gitignore` 忽略）。
- **禁止**在项目根目录直接新建临时文件或临时目录；跑完一次验证后要顺手清掉，不要留在仓库里。
- 需要长期保留的测试样例放 `tests/fixtures/`，本地数据放 `data/`，两者都不与 `tmp/` 混用。

## 4. Design system

- Follow `DESIGN.md` at the repository root for all UI work: layout, color, type, spacing and components.
- Use its tokens through the exported theme (`static/design-tokens.css` CSS variables). Never hard-code hex, px or font values.
- Before finishing UI work, check the result against `DESIGN.md`.


