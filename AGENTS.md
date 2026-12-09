# Evo（给 AI 编程助手的项目说明）

给在这个仓库里干活的 AI 编程助手（Claude Code、Codex、Antigravity 等）读：项目规矩、代码在哪、改完怎么验证。给人看的贡献指南是 [CONTRIBUTING.md](CONTRIBUTING.md)，两份说法要一致。

- **维护者本机**：上一层文件夹有 `../AGENTS.md`（维护者本人的工作方式，不进仓库）时先读它，说法不同以它为准；没有就照本文件和 CONTRIBUTING.md 做。
- Evo 是轻量、开源的 Apex Legends PC 战绩记录器：被动截屏 + OCR 记下每局的名次、击杀、伤害和排位分（RP），在本地面板（Flask + WebView2）里看；服务器在 Cloudflare Workers。
- 命名：项目名 Evo；应用里不出现 "Apex"、"Legends" 等 EA 商标，只在简介写 "for Apex Legends"。
- 语言：界面、文档、提交说明用简体中文，代码里的名字用英文；识别要认简体中文、繁体中文、英文的游戏界面。

## 项目原则（不可违背；代码注释里的"原则 N"指这里，编号不改）

1. **只看不动**：只被动截屏（桌面复制 `dxcam` / `mss`，或 `code/wgc_capture.py` 只抓游戏窗口）。绝不注入游戏、读写游戏内存、hook 渲染、在游戏画面上画浮层、模拟键鼠、注册全局键盘钩子。Apex 用 EA Javelin 反作弊，比 EAC 更敏感
   - 例外一：`code/game_aspect.py` 只读 Apex 的 `videoconfig.txt`（分辨率、是不是全屏）
   - 例外二：工具页「游戏设置方案」（`code/apex_config_edit.py`）在玩家看过预览、点了确认、Apex 没开着时，改 `videoconfig.txt`、`settings.cfg`、`profile.cfg`：先备份（留最近 20 份），写完读回来核对，不对就还原；不碰游戏进程。Steam 的文件只读。别的功能要写游戏或 Steam 的文件，先问维护者
   - 录像：画面同样只用桌面复制或窗口采集，声音只用 Windows 的录音接口。玩家自己的 OBS 只经本机控制接口开始、停止；OBS 怎么抓画面（包括会注入游戏的"游戏捕获"）是玩家自己设的，Evo 不替他设。Evo 带的内置 OBS 只用窗口采集和显示器采集，不联网、不监听网络（见 `docs/录像.md`）
2. **轻量**：识别开着时内存、CPU 占用低，不影响游戏帧数；对局中 0.3 秒一次的循环里不做 OCR、网络和阻塞 IO；托盘时只留必要的功能；界面用 Windows 自带的 WebView2。加依赖前说明对内存、安装包体积的影响，装好写进 `requirements.txt`（开发用的写进 `requirements-dev.txt`）
3. **开源**：AGPL-3.0。不提交 `captures/`、`data/`、数据库文件、`miniprogram/`、`site/`、密钥、别的玩家的名字和 ID。新加联网地址或收集的数据时，提醒维护者核对 `PRIVACY.md`；没有维护者批准不改 `PRIVACY.md`
4. **数据可信优先**：识别不确定时不悄悄写入错数据，保留截图、标"待确认"让玩家改；读不出来的留空（`None`），不填 0
5. **配置驱动**：识别规则（区域、模板、阈值、关键字）写在 `config/` 里，不写死在代码中
6. **界面风格统一**：改界面（官网、客户端、小程序）沿用现有的样式、颜色变量和深浅两套主题，改 Evo 窗口先读 `docs/面板.md`。优先用 ui-ux-pro-max 这个 skill；没有就先停下，提醒开发者
7. **识别是重中之重，不勉强适配**：识别要持续迭代、完善。新的分辨率、画面比例、语言、界面，要先有真实的、没裁剪的截图，每一项都读对了才算适配；没有素材不凭猜测改规则，也不为"能认出一部分"勉强凑合（比如把没见过的比例硬换成最接近的那种）。例外：只靠缩放换算就能全读对（截图验证过）。素材不够就写清还缺哪些截图，GitHub 上的 Issue 加 `waiting-screenshots` 标签，请玩家补

## 用词和分工

- **模型**：整套识别逻辑（画面判断、读数、校验、各来源合并、`config/`、测试集），最重要的部分。**引擎**：OCR 本身（RapidOCR + PP-OCRv6），模型用到的一个工具
- **页面**：Evo 窗口里的面板（`panel/`、`code/panel_app.py`）
- **底座**：托盘、进程、数据库、文件位置、检查更新、打包安装。影响每个玩家的安装和数据，动手前先说明改什么、为什么、对玩家有什么影响
- **网站**：官网 evotracker.cn 在私有仓库 `Evo-Apex/site`，本仓库里没有，文档里的 `site/…` 都指它。使用文档站在 `Evo-Apex/evo-doc`
- **小程序**：微信小程序「派圈助手」（仓库 `Evo-Apex/paiquan-miniprogram`，规矩看那里的 `AGENTS.md`）和它的云端；和 Evo 有关的云函数是 `evo_pc`、`evo_mp`、`evo_qrpool`

## 改什么先读什么

| 要做的事 | 先读 |
|---|---|
| 改模型（识别逻辑、`config/`） | [docs/对局全流程图.md](docs/对局全流程图.md)（模型怎么跑以它为准）、[docs/识别经验.md](docs/识别经验.md)（实测结论、游戏画面特征） |
| 改页面 | [docs/面板.md](docs/面板.md) |
| 底座：打包、安装、一键更新、托盘、窗口、服务器（`server/`） | [docs/底座.md](docs/底座.md) |
| Evo 账户、云备份 | [docs/底座.md](docs/底座.md)「Evo 账户和云备份」、[docs/面板.md](docs/面板.md)「账户页和侧边栏的账户块」 |
| 云同步（把战绩传给小程序） | 代码在 `code/cloud_sync.py`、`code/panel_cloud.py`、`code/cloud_relay.py`；小程序在它自己的仓库 |
| 录像 | [docs/录像.md](docs/录像.md) |
| 消息中心 | [docs/面板.md](docs/面板.md)「消息页和侧边栏的铃铛」 |
| 组队大厅（已下线，以后关服务器） | [docs/组队大厅.md](docs/组队大厅.md) |
| 决定跑哪些测试 | [docs/测试SOP.md](docs/测试SOP.md) |
| 审 PR | [docs/PR_review.md](docs/PR_review.md) |
| 发版配图、宣传图 | [release/做图流程.md](release/做图流程.md) |
| 以前怎么做的、为什么这样定 | `git log`：提交说明里写着改了什么、为什么、怎么验证的 |

- 找某个功能的代码：每个文件开头一句说明它管什么，按关键词搜
- 改了模型：代码和 `docs/对局全流程图.md` 一起改，以最新讨论为准
- 定下来、以后都适用的做法写进对应的 `docs/`，按主题放、不按时间放：改成现在的样子，不往后面追加流水账

## 技术栈和常用命令

- Python 3.13，依赖装在根目录的 `.venv`；下面的 `python` 都指 `.venv\Scripts\python.exe`（AI 助手运行命令时写这个路径）
- 程序代码在 `code/`（互相 import 直接写模块名，如 `import storage`）；开发脚本在 `tools/`（先 `import code_path`）；测试在 `tests/`；服务器在 `server/`（Cloudflare Workers + D1 / R2）；素材在 `assets/`
- 连 evotracker.cn 一律用 `net_route.urlopen`（有香港备用线路）：新功能的地址加进 `net_route.HK_HOSTS` / `HK_PATHS` 和 `server/relay/Caddyfile`；新 Worker 要按 IP 限速时用 `server/relay/client_ip.js`。细节见 `docs/底座.md`「香港备用线路」
- 改数据库表结构：`SCHEMA_VERSION` 加 1，在 `MIGRATIONS` 里写升级步骤，只加列、加表
- 更新日志：`python tools/changelog.py --draft / --auto / --sync / --check`（`--auto` 只起草 `release/更新内容.txt`）；发版 `python tools/release.py` → `python tools/publish.py`，见 `docs/底座.md`「发布」

## 测试

照 [docs/测试SOP.md](docs/测试SOP.md) 做。简单说：

- 只改文档、注释：不跑
- 改了代码：提交前跑 `python tests/run_all.py --quick`（按改动自动挑组）；只跑一组 `python tests/test_xxx.py`；大改识别、适配新界面跑 `python tests/run_all.py --model`；全部 `python tests/run_all.py` 留给发版（`release.py` 会跑）。改服务器跑 `node server/<名字>/test*.mjs`
- 新加的模型文件要加进 `tests/run_all.py` 的 `CORE_MODEL_MODULES`（录像的加进 `RECORDING_MODULES`），不然以后改它时 `--model` 不跑整局重放
- 截图（`captures/`）只在维护者本机：没有截图时，用到截图的测试显示"⏭ 跳过"。跳过不等于通过，汇报时写清哪些真的过了、哪些跳过了
- 项目代码不能 import 测试（不然 PyInstaller 会把测试打进安装包；CI 会查）

## 协作约定

- 改动前先说明计划，要拍板的先问清再动手；改完如实写测了什么、跳过了什么
- 每完成一个能运行的小功能就提交一次。提交说明第一行「模块：说明」（英文 `type(scope): 说明` 也收），下面写改了什么、为什么、怎么验证的。一个提交、一个 PR 只做一件事
- 分支：所有改动先进 `beta`。网友从自己的 fork 向 `beta` 提 PR，有写权限的协作者可以把 PR 合进 `beta` 试；`main` 只放稳定版、有保护，`beta` 测稳以后由维护者合进 `main`。PR 标题、标签、CI 查什么见 CONTRIBUTING.md
- 队友的测试答案只在维护者本机（`tests/replay_20261016_teammates.csv`、`tests/in_match_teammates.json`），不提交
