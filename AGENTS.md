# Evo（AI 协作入口）

Evo（for Apex Legends，AGPL-3.0）是面向 PC 玩家的轻量桌面战绩记录器：通过 Windows 被动截屏 + OCR 自动记录对局战绩与 RP，配合本地 Flask/WebView2 面板与 Cloudflare Workers 服务端。
- **本机优先**：上一级存在 `../AGENTS.md` 时优先读它，冲突处以它为准；否则照本文件与 [CONTRIBUTING.md](CONTRIBUTING.md) 执行。
- **命名与语言**：项目名 Evo、包名 `evo-tracker`，应用内不用 EA 商标（仅简介写 `for Apex Legends`）；界面文档提交用简体中文，OCR 支持简/繁/英。

## 五条不可违背的红线

1. **只看不动**：仅被动截屏（`dxcam`/`mss`/`code/wgc_capture.py`），严禁注入进程、读写内存、Hook 渲染、游戏浮层、模拟键鼠或全局钩子；录像声音仅用 Windows 录音接口，玩家自用 OBS 仅走本机控制接口，内置 OBS 仅用窗口/显示器采集且不联网、不监听网络。
   - 两处文件例外：`game_aspect.py` 只读 `videoconfig.txt`；工具页「游戏设置方案」（`apex_config_edit.py`）仅在玩家预览确认且 Apex 未运行时写 `videoconfig.txt`/`settings.cfg`/`profile.cfg`（先备份最近 20 份并回读核对）。Steam 文件只读；新增写游戏/Steam 文件须先问维护者。
2. **轻量运行**：对局 `0.3s` 循环严禁 OCR、网络或阻塞 IO；后台低占用、界面保持 WebView2；新增依赖前说明体积与内存影响，并同步 `requirements.txt` / `requirements-dev.txt`。
3. **数据可信与配置驱动**：识别不清留空（`None`）标「待确认」，严禁填 `0`；规则/阈值/关键字放 `config/`；无真实未裁剪截图不凭猜测适配新比例或语言（仅允许已用截图验证的纯缩放换算），缺素材标 `waiting-screenshots` 请玩家补充。
4. **联网、底座与界面**：连 `evotracker.cn` 一律走 `net_route.urlopen`（同步 `HK_HOSTS`/`HK_PATHS`、`server/relay/Caddyfile`，新限速 Worker 用 `server/relay/client_ip.js`）；改表结构须递增 `SCHEMA_VERSION` 并在 `MIGRATIONS` 只加列/加表；`code/` 禁 `import tests`；改底座（托盘/进程/数据库/更新/打包）前先说明改动、原因与玩家影响；改前端沿用现有样式变量与深浅主题，优先用 `ui-ux-pro-max` skill（缺失时先暂停提醒）。
5. **开源与隐私边界**：AGPL-3.0；禁提交 `captures/`、`data/`、`*.db`、`miniprogram/`、`site/`、密钥及真实玩家信息；**新增联网地址或采集项时提醒维护者核对根目录 `PRIVACY.md`，模型未经批准不得修改 `PRIVACY.md`**。

## 目录与按需阅读路由

- **关键目录**：`code/`（同目录直接 `import`）、`config/`、`panel/`、`server/`（`account`/`community`/`pool`/`squad`/`stats`/`team` Worker + `relay/`）、`tools/`（先 `import code_path`）、`tests/`、`docs/`、`release/`、`assets/`。

| 场景 | 先读文档 |
|---|---|
| 改识别逻辑 / `config/` | `docs/对局全流程图.md`（**模型流程唯一权威**）、`docs/识别经验.md` |
| 改页面 / 面板交互 | `docs/面板.md` |
| 改底座 / 托盘 / 更新 / 打包 / 后台 | `docs/底座.md` |
| 改录像功能 | `docs/录像.md` |
| 改组队大厅 / 消息中心 | `docs/组队大厅.md` |
| 跑测试 / 选测试范围 | `docs/测试SOP.md` |
| 审 PR | `docs/PR_review.md` |
| 发版配图 / 宣传图 | `release/做图流程.md` |

## 常用命令

- **Python 环境**：优先 `.venv\Scripts\python.exe`（Python 3.13，见 `requirements-dev.txt`）；PowerShell 禁跑脚本时提示 `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`。
- **测试**：提交前 `python tests/run_all.py --quick`；单项 `python tests/test_xxx.py`；模型重放 `python tests/run_all.py --model`；发版全量 `python tests/run_all.py`；服务端 `node server/<模块>/test*.mjs`。
- **更新日志与发版**：`python tools/changelog.py --draft / --sync / --auto / --check`；打包 `python tools/build.py`；发版 `python tools/release.py` → `python tools/publish.py`。

## 文档与交互纪律

- 回答用简体中文、说人话。
- 改前先说明计划，需拍板处先问清再动手，改完如实列实测项与跳过项。
- 改文档**直接覆盖现状，禁按日期追加流水账**（历史交给 `git log` 与 `CHANGELOG.md`）；勿删改 `captures/`。

## 分支与协作

- 外部贡献者与日常改动**优先向 `beta` 分支提 PR，不要直接向 `main` 提交**（外部从 fork 提；有 write 权限的协作者可合并进 `beta` 试错验证，`main` 为受保护稳定分支，测稳后仅由 Owner 把关合入）；普通修改不强制 worktree，隔离审阅或并行任务可用 worktree。
- 推前先 `git fetch` 对齐目标分支并列待推提交；提交推荐 `<模块>：<说明>`（或 `type(scope): <说明>`），单 PR 只做一件事。
