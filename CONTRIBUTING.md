# 贡献指南 / Contributing to Evo

感谢你关注并愿意参与 **Evo** 的开源协作！本指南面向外部开源贡献者，帮助你快速了解项目红线、目录结构、本地验证方式以及 PR 提交流程。

> 项目日常约定与更细的技术细节也记录在 [AGENTS.md](AGENTS.md) 与 [docs/PR_review.md](docs/PR_review.md) 中，提交前建议一并查阅。

## English Summary

- **Language & conventions**: Evo's UI, docs, and commit history are primarily in Simplified Chinese (`<模块>：<说明>`), while game OCR supports Simplified Chinese, Traditional Chinese, and English.
- **Hard red line ("Hands off the game")**: Never inject into Apex Legends, read/write game memory, draw in-game overlays, simulate keyboard/mouse input, or install global hooks.
- **Branch workflow**: Everyone, collaborators included, opens PRs targeting `main`; external contributors open them from a fork.
- **Testing without `captures/`**: Game screenshots are gitignored (`captures/`); screenshot-dependent Python tests return exit code `3` (skip) locally, while unit tests and all Cloudflare Worker tests (`node server/*/test*.mjs`) run locally without screenshots.

---

## 一、贡献优先级与提交前检查

我们最欢迎以下方向的贡献：

1. **Bug 修复与稳定性改进**：崩溃修复、弹窗异常、日志定位、数据误记或遗漏修正。
2. **识别准确度与新赛季适配**：提供**完整未裁剪的真实截图**并按 `config/` 规则适配新画面、新比例或新语言（不凭猜测硬改识别区域）。
3. **安全加固与性能优化**：降低后台 CPU/内存占用、完善鉴权/路径校验、避免对局中增加重计算。
4. **测试、文档与工具链**：补充可独立运行的单元测试、完善中文文档或清理开发工具。
5. **新功能**：符合 Evo 轻量化定位且不触碰反作弊红线的实用功能。

**动手前请先搜索**：先查阅现有的 [Issues](https://github.com/Evo-Apex/Evo/issues) 与 [Pull Requests](https://github.com/Evo-Apex/Evo/pulls)，确认没有重复工作；如果是较大功能建议先开 Issue 讨论方案，避免投入返工。

---

## 二、不可违背的项目原则（红线）

提交任何代码前，请务必确认符合 [AGENTS.md](AGENTS.md) 中的核心原则：

1. **只看不动（防反作弊红线）**：
   - Evo 只使用 Windows 被动截屏（`dxcam` / `mss` / Windows Graphics Capture）与只读 `videoconfig.txt`。
   - 唯一会写的游戏文件：工具页「游戏设置方案」在玩家预览并确认、且 Apex 没有运行时，改 Apex 自己的设置文件（`videoconfig.txt`、`settings.cfg`、`profile.cfg`），写之前先备份。Steam 的文件只读。新功能要写游戏或 Steam 的文件，请先开 Issue 讨论。
   - **严禁**注入游戏进程、读写游戏内存（如 `ReadProcessMemory`、`WriteProcessMemory`）、Hook 渲染、在游戏画面上绘制浮层、模拟键盘鼠标输入（如 `SendInput`、`keybd_event`、`mouse_event`、`pynput`、`keyboard`、`pyautogui`）或注册全局钩子（`SetWindowsHookEx`）。
2. **轻量运行**：
   - 尽量不引入重型第三方依赖；若必须新增依赖，请在 PR 中说明理由及其对打包体积和后台内存的影响，并把它和版本号写进 `requirements.txt`（只在开发时用的写进 `requirements-dev.txt`）。
   - **禁止**在 `0.3s` 间隔的对局中循环里加入 OCR 或重计算；识别模型按需加载并在闲置后释放。
3. **数据可信优先**：
   - 读不出或置信度低的数据留空并标为「待确认」，不用 `0` 冒充缺省值；不得静默吞掉错误或用空库覆盖已有数据。
4. **配置驱动与不勉强适配**：
   - 识别区域、阈值、关键字优先放在 `config/` 下，避免硬编码在业务代码里。
   - 没有真实未裁剪截图验证前，不凭猜测适配新分辨率、画面比例或语言。
5. **开源与隐私合规**：
   - 仓库代码（除各 `LICENSE.txt` 单独声明的素材及第三方脚本外）采用 **AGPL-3.0**；禁止搬运不兼容协议的闭源/专有代码，新增图片、字体或声音需附带来源与许可说明。
   - 禁止提交真实玩家游戏名、数字 ID、密钥、个人数据库或原始截图。

---

## 三、仓库结构速览

```text
Evo/
├── code/          # 客户端主程序（托盘、截屏、OCR 模型、Flask 面板、pywebview 窗口、云同步等）
├── config/        # 识别规则、多语言关键字与参照模板（config/templates/）
├── panel/         # 本地 Web 面板模板（panel/templates/）与静态资源（panel/static/）
├── server/        # Cloudflare Workers 服务端（account / community / pool / squad / stats / team；relay/ 是香港备用线路的 Caddy 转发配置）
├── tools/         # 构建打包（evo.spec, build.py, evo.iss）、发布与 code_map.py 等开发脚本
├── tests/         # Python 自动化测试（run_all.py 与 test_*.py）
├── docs/          # 架构、识别经验、测试 SOP、审 PR SOP 与代码地图（docs/代码地图.md）
└── release/       # 发版说明与更新内容模板
```

**为什么仓库里没有 `captures/`、`site/`、`miniprogram/`？**
- `captures/` 与 `tests/replay_20261016_teammates.csv` 等包含真实玩家姓名/ID 或体积过大，按 `.gitignore` 仅保存在维护者本地。
- `site/`（官网源码）与 `miniprogram/`（本地小程序副本；公开代码在 `Evo-Apex/paiquan-miniprogram`）同样不进入本仓库，外部贡献者无需依赖它们即可编译和测试客户端与服务端。

---

## 四、开发环境与本地测试

### 1. 运行环境

- **客户端（Windows）**：推荐 **Python 3.13** 虚拟环境（`.venv`）。依赖清单在 [requirements.txt](requirements.txt)（运行）和 [requirements-dev.txt](requirements-dev.txt)（开发、打包，包含前者），版本和发版打包用的一致：
  ```powershell
  python -m venv .venv
  .\.venv\Scripts\Activate.ps1
  python -m pip install -r requirements-dev.txt
  ```
  `code/` 内模块之间采用同目录直接 `import`（运行时以 `code/` 或通过 `tests/fake_game.py` 加入 `sys.path`）。
- **编辑器**：仓库根目录有 [.editorconfig](.editorconfig)（UTF-8、Python 4 格缩进、网页和配置 2 格），VS Code 装 EditorConfig 扩展即可自动套用。
- **服务端**：**Node.js >= 24**（使用内置 `node:sqlite`，零第三方 npm 依赖）。

### 2. 运行服务端测试（零依赖，所有平台可跑）

```powershell
# 每个 server/ 目录都有自己的测试，那个目录里的 test*.mjs 都要跑
node server/account/test.mjs
node server/community/test.mjs
node server/pool/test.mjs
node server/relay/test.mjs
node server/squad/test.mjs
node server/stats/test.mjs
node server/stats/test_feedback.mjs
node server/stats/test_logs.mjs
node server/stats/test_maps.mjs
node server/stats/test_predator.mjs
node server/stats/test_scrims.mjs
node server/team/test.mjs
# server/team/ 下面还有一批按主题分的 test_*.mjs（成员、主播、赛事、积分、观察者…），动了那边就都跑一遍
```

### 3. 运行 Python 测试（无 `captures/` 时的行为说明）

- 平时改完代码（提交之前）：只跑和这次改动有关的组，自动挑（看 git 里还没提交的改动），几秒到约 1 分钟：
  ```powershell
  python tests/run_all.py --quick
  ```
- 运行单项测试（以独立单元或页面逻辑测试为例）：
  ```powershell
  python tests/test_mode_stats.py
  python tests/test_code_map.py
  ```
- 运行模型相关或全量测试（全量约 4 分钟，维护者发版时会跑）：
  ```powershell
  python tests/run_all.py --model
  python tests/run_all.py
  ```
- 什么时候跑哪一档，见 [docs/测试SOP.md](docs/测试SOP.md)。
- **关于跳过（`SKIP_CODE = 3`）**：缺少本地 `captures/` 的测试会返回退出码 `3` 并显示 `⏭ 跳过`。请注意「跳过不等于通过」；在 PR 中汇报测试结果时，请写明哪些测试实际通过、哪些因缺少截图跳过。
- **模块隔离要求**：测试可以 `import` 项目代码，但 **`code/` 绝不能 `import tests`**（否则 PyInstaller 会将测试打包进安装包）。

### 4. 新增或重命名文件后的代码地图登记

- Evo 使用 `tools/code_map.py` 检查纳入 git 的每个文件都被 `SECTIONS` 里的某一条认领：`code/`、`tools/` 和根目录文档每个文件单独一行、带一句说明；其余多数按通配或整个文件夹认领（如 `tests/test_*.py`、`config/`、`docs/`、`server/squad/`），新加同类文件不用改，新建文件夹时要加一条。
- 如果你新增、删除或重命名了 `code/`、`tools/` 或根目录文档，请同步更新 `tools/code_map.py` 的 `SECTIONS`，并为 `.py` 文件顶部补充简短的一句话中文 docstring，再运行 `python tools/code_map.py` 更新 `docs/代码地图.md`（若仅在本地检查分组是否遗漏，可运行 `python tools/code_map.py --check`）。

---

## 五、分支规范、标题格式与 PR 流程

1. **分支命名**：建议使用清晰的分支名，例如 `fix/short-desc`、`feat/short-desc`、`docs/short-desc`。避免直接用 fork 的 `main` / `develop` 分支提交 PR。
2. **目标分支**：所有人（包括仓库协作者）都向 `Evo-Apex/Evo` 的 `main` 分支提交 PR；外部贡献者从自己的 fork 提。
3. **PR 标题格式（CI 只提示、不拦）**：
   - 推荐用项目一直用的中文 `<模块>：<说明>`，例如：
     - `战绩页：修复按赛季筛选时的空值处理`
     - `设置页：修复按钮错位`
     - `识别：适配 21:9 的结算页`
     - `看直播：修复 B站清晰度切换异常`
   - 也可以用英文的 `type(scope): <说明>`（如 `fix(panel): 修复设置页按钮错位`），`type` 取 `feat`、`fix`、`perf`、`refactor`、`test`、`docs`、`build`、`ci`、`chore` 之一。
4. **Git 提交信息风格**：
   - 仓库直接提交保持项目惯用的中文 `<模块>：<说明>` 格式（如 `战绩页：修复按赛季筛选时的空值处理`），**不强制要求**提交历史使用英文或 Conventional Commits。
   - 一个 PR 尽量聚焦一件逻辑改动，不要把无关格式化、重构或本地临时文件混入同一提交。
5. **AI 辅助贡献规范**：
   - 允许借助 AI 工具辅助编写代码或排查问题，但提交者本人应对 PR 负全责：请人工逐行核对全部 diff，确保没有虚构符号、未验证的假设或冗余改动，并在 PR 模板中如实记录真实执行过的命令与输出。
6. **自动审查**：PR 打开或有新提交后，会有 Claude 自动审查留一条「🤖 Claude 自动审查」评论和几条行内评论（草稿 PR 不审）。它只是参考，可以照着改，也可以在评论里说明为什么不改；合不合并由维护者决定。

---

## 六、标签（Labels）

现在只用几个标签（清单见 [.github/labels.yml](.github/labels.yml)），Issue 多起来以后再细分：

| 标签 | 什么时候用 |
|---|---|
| `bug` | 程序出错、崩溃、战绩记错或没记（「问题反馈」表单自动加） |
| `enhancement` | 新功能、改进建议（「功能建议」表单自动加） |
| `waiting-screenshots` | 识别适配在等玩家补完整、未裁剪的截图（维护者手动加；没有真实截图不改识别规则） |

仓库里原有的 `documentation`、`duplicate`、`good first issue`、`help wanted`、`wontfix` 等照常可用。

---

## 七、交流与反馈

- **问题反馈 / 功能建议**：请使用仓库内的对应 Issue 表单。
- **玩家群与日常交流**：QQ 群 **1128519951**（[点击加入](https://qm.qq.com/q/6L2kTbmCWc)）。
- **安全漏洞**：请勿公开讨论，参见 [SECURITY.md](SECURITY.md)。

提交 PR 即表示你同意将你的代码贡献按本仓库的 [AGPL-3.0 许可证](LICENSE) 开源发布。
