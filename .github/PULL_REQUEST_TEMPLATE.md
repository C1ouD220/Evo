<!--
PR 标题推荐用项目一直用的「<模块>：<说明>」，如：战绩页：修复按赛季筛选时的空值处理
也可以用 type(scope): <说明>，如 fix(panel): 修复设置页按钮错位（type 取 feat | fix | perf | refactor | test | docs | build | ci | chore）
-->

## 改动说明 / Summary

<!-- 简述本次 PR 改了什么、为什么这样改，以及对应的问题背景。 -->

## 关联 Issue 或反馈 / Related Issue

<!-- 对应 GitHub Issue 或反馈版编号（如 Fixes #17 / 反馈版 #77）；无则留空或删去。 -->

- 关联：

## 改了哪部分 / Scope

<!-- 比如：修 bug，战绩页；安全漏洞请先按 SECURITY.md 私密上报，不要公开提 PR。 -->

- **改了哪部分**：
- **主要改动文件**：

## 本地验证 / How to Test

<!-- 写出实际运行的命令、平台与结果；缺少本机 `captures/` 导致跳过的测试请如实注明。 -->

1. 
2. 

## 提交前检查 / Checklist

- [ ] **只看不动红线**：未引入键鼠模拟（`SendInput` / `keybd_event` / `mouse_event` / `pynput` / `keyboard` / `pyautogui`）、全局钩子（`SetWindowsHookEx`）、读写游戏内存（`ReadProcessMemory` / `WriteProcessMemory`）或游戏内浮层
- [ ] **轻量与性能**：未在 `0.3s` 间隔的对局中循环里增加 OCR 或重任务；新增依赖已说明体积与内存影响，并写进 `requirements.txt`（开发用的写进 `requirements-dev.txt`）
- [ ] **数据可信与配置驱动**：识别不清留空并标记「待确认」，不以 `0` 填充；识别区域、阈值与关键字放在 `config/` 中
- [ ] **开源与隐私合规**：无不兼容 AGPL-3.0 的代码；新增素材附带来源许可（`LICENSE.txt`）；未提交 `captures/`、`data/`、`*.db`、`miniprogram/`、`site/`、密钥或真实玩家信息
- [ ] **目标分支与数据库**：外部贡献与日常改动 PR 优先指向 `beta`（勿直接提往 `main`；仅测稳后的主干合入/发布指向 `main`）；若改表结构，`SCHEMA_VERSION` 加 1 并在 `MIGRATIONS` 写好升级步骤，只加列、加表（向下兼容）
- [ ] **模块隔离**：`code/` 未 `import tests`
- [ ] **标题与范围聚焦**：PR 标题符合 `<模块>：<说明>`（或 `type(scope): <说明>`）格式，且本次提交仅包含与主题相关的改动
- [ ] **如实测试验证**：已亲自运行上述测试/检查命令，未把因缺少 `captures/` 跳过的测试（`SKIP_CODE=3`）报作全部通过
- [ ] **AI 辅助人工复核**：如使用 AI 辅助编写，已逐行审阅全部 diff 并独立核实所有符号、边界条件与测试输出

## 截图或日志（可选）/ Screenshots & Logs

<!-- 界面改动建议附带深色/浅色主题截图（注意遮盖个人隐私）。 -->
