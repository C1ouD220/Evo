# 组队大厅的服务器（squad.evotracker.cn）

**2026-12-10 用户定的下线**：Evo 0.8.6 起不再连这里，服务器先留给旧版（0.8.3–0.8.5），过一阵关掉、删数据，步骤见 [docs/组队大厅.md](../../docs/组队大厅.md)「关服务器」。以前的规则、上线顺序、部署记录：`git show 2adab123:docs/组队大厅.md`。

| 文件 | 是什么 |
|---|---|
| `squad.js` | 全部的逻辑：建车、上车 / 申请、发车、自动取消、鸽子、评分、消息（托盘来取）、注销时删。开头写着每个接口 |
| `worker.js` | 外壳：路由、定时任务（每分钟）、`AccountHooks`（只能经 service binding 调） |
| `legends.js` | 卡片上认得的传奇编号（和 `config/legends.json` 一样，`tests/test_squad.py` 会查） |
| `schema.sql` | 建表 |
| `test.mjs` | 测试：`node server/squad/test.mjs`（不用 wrangler、不联网） |
| `fakes.mjs` | 测试、本机服务器用的假 D1（Node 自带的 SQLite）、假的账户服务器、假的发信 |
| `dev.mjs` | 本机试用的服务器（下面） |
| `wrangler.toml` | 部署配置 |

## 本机试（不碰线上、不碰真实战绩）

`dev.mjs` 跑真的 `squad.js`，数据在内存里（关了就没了）；一开始有几辆假车、几个假玩家（有的展示了数据、有评分和鸽子率），
你建的车过 20 秒会有假玩家来申请或上车（`--quiet` 关掉）。任何登录钥匙都当成登录了（昵称"测试玩家"）。

第一个 PowerShell 窗口（起服务器，开着别关）：

```powershell
cd E:\Evo-Apex\Evo
node server/squad/dev.mjs
```

第二个窗口（用源码运行面板，数据放在临时文件夹，不碰真实的数据文件夹；报"禁止运行脚本"先运行 `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`）：

```powershell
cd E:\Evo-Apex\Evo
.\.venv\Scripts\Activate.ps1
$env:EVO_DATA_DIR = "$env:TEMP\evo-squad-try"
$env:EVO_SQUAD_URL = "http://127.0.0.1:8787"
python tools/demo_data.py
python code/panel_app.py --db "$env:EVO_DATA_DIR\data\demo.db" --port 5077
```

浏览器自动打开面板，点侧边栏的「组队」。第一个窗口里会打印收到的请求、发出的"邮件"。

- 托盘提醒（Windows 通知、提示音）要用 `python code/evo_app.py` 才有；它会用安装版的数据文件夹（见 `code/source_run.py`），
  而且不能和安装版同时开，所以平时只用上面的面板试
- 想看登录以后的样子：面板里登录 Evo 账户要连真的账户服务器；只想看卡片、评分时，用测试 `python tests/test_squad.py`
