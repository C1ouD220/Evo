"""生成代码地图 docs/代码地图.md：每个文件一行，写它是干什么的，按分工分组。找某个功能的代码在哪时先看那里。

python tools/code_map.py           重新生成（加、删、改名文件，或改了文件开头说明的第一句以后）
python tools/code_map.py --check   只检查地图是不是最新的、每个文件都分了组（tests/test_code_map.py 用）

每个文件的那一行取自它自己开头的说明，地图里不另写一份（免得两边对不上）：
- .py：开头的三引号说明；.spec、.toml：开头的 # 注释；.js：// 注释；.sql：-- 注释；.c：开头的 /* */ 注释
- config/ 里的 .json："_说明"
- panel/templates/ 里的 .html、.svg：第一个 {# … #} 注释
只取第一句（到第一个句号），去掉写着日期的括号（"（2026-10-28 用户决定）"这种，地图里用不上），太长的截短。
说明写得不好，就改文件开头的说明，再运行一次。

怎么分组写在下面的 SECTIONS 里。code/ 和 tools/ 的新文件要自己加进去（没加的检查不通过，地图里列在"还没分组"）；
tests/、config/、panel/templates/ 按文件夹自动列出。只列 git 记着的文件和还没提交的新文件
（.gitignore 里的不列：miniprogram/、截图、数据）。
"""

import ast
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAP_FILE = ROOT / "docs" / "代码地图.md"
MAX_LEN = 90  # 每行说明最多多少个字，再长就截短

# (二级标题, 三级标题或 None, 条目)。条目是一个列表，里面每一项是：
# - "code/x.py" 或通配 "tests/test_*.py"：每个文件一行，说明取自文件开头
# - ("文件夹/", "说明") 或 ("通配", "说明")：这些文件合成一行，说明写在这里（图片、素材、答案这类没有开头说明的）
# 条目也可以是一段文字（不列文件）
SECTIONS = [
    ("模型", "记录的主循环、截屏、画面比例和语言", [
        "code/live_collect.py", "code/game_detect.py", "code/game_window.py", "code/wgc_capture.py", "code/capture.py",
        "code/layout.py",
        "code/game_aspect.py", "code/game_lang.py"]),
    ("模型", "认出画面，读结算画面和大厅", [
        "code/screens.py", "code/summary_page.py", "code/teammates.py", "code/xp_page.py",
        "code/eliminated.py", "code/match_start.py", "code/lobby.py", "code/player_name.py"]),
    ("模型", "对局中", ["code/in_match.py", "code/hud.py", "code/legends.py", "code/weapons.py"]),
    ("模型", "素材池：对局中存的图（帮 Evo 变得更准开着时）", ["code/pool_capture.py"]),
    ("模型", "合并、校准、段位、赛季、留截图", [
        "code/post_match.py", "code/calibration.py", "code/ranks.py", "code/seasons.py", "code/screenshots.py"]),
    ("模型", "模式（排位、匹配、外卡……的名字和口径）", ["code/modes.py"]),
    ("模型", "游戏里的数据页（录入历史赛季数据）", [
        "code/season_stats.py", "code/season_rules.py", "code/season_import.py"]),
    ("模型", "规则（config/）", [
        "config/*.json", "config/lang/*.json",
        ("config/templates/", "参照图（外观检查用）：按画面放；legends/ 传奇头像、weapons/ 武器、hud/ 对局中，"
                              "en/、zh-TW/ 是英文、繁体游戏和简体不一样的那些")]),
    ("引擎", None, ["code/ocr.py"]),
    ("页面", "程序", [
        "code/panel_app.py", "code/panel_seasons.py", "code/app_window.py", "code/splash.py", "code/radar.py",
        "code/global_stats.py", "code/map_rotation.py", "code/predator_line.py", "code/finance_data.py"]),
    ("页面", "赛事、看直播", ["code/panel_esports.py", "code/esports_data.py", "code/scrims_data.py", "code/follows.py", "code/follow_alerts.py", "code/live_status.py", "code/abogus.py", "code/watch_proxy.py",
                              "code/watch_douyu.py", "code/flv_relay.py", "code/watch_douyin.py", "code/watch_bilibili.py", "code/watch_twitch.py", "code/hls_relay.py", "code/danmaku.py", "code/douyin_chat.py", "code/twitch_chat.py", "code/bili_login.py", "code/douyu_login.py", "code/login_window.py",
                              "code/secret_store.py", "code/qr.py"]),
    ("页面", "反馈版", ["code/panel_feedback.py", "code/feedback.py"]),
    ("页面", "工具（百宝箱）", ["code/panel_tools.py", "code/launch_options.py", "code/community.py", "code/steam_nicknames.py",
                               "code/apex_config_edit.py", "code/apex_config_files.py", "code/steam_apex_options.py", "tools/community_options.py"]),
    ("页面", "组队大厅和消息中心", [
        "code/panel_squad.py", "code/squad.py", "code/squad_card.py", "code/squad_watch.py", "code/messages.py", "code/panel_messages.py",
        ("server/squad/", "组队大厅的服务器 squad.evotracker.cn（Cloudflare Worker + D1，12-05 部署了）：squad.js 建车、上车 / 申请、发车、"
                          "自动取消、鸽子、评分、消息（托盘来取），worker.js 外壳、定时任务和只能经 service binding 调的 AccountHooks，"
                          "legends.js 认得的传奇编号，schema.sql 建表，test.mjs 测试（node server/squad/test.mjs，假的 D1 等在 fakes.mjs），"
                          "dev.mjs 本机试用的服务器（带几个假玩家和车，node server/squad/dev.mjs），wrangler.toml 部署配置")]),
    ("页面", "Evo 账户和云备份", ["code/panel_account.py", "code/account.py", "code/cloud_backup.py", "code/match_sync.py"]),
    ("页面", "素材池（帮 Evo 变得更准）", ["code/panel_pool.py", "code/pool_upload.py"]),
    ("页面", "赞助位", ["code/panel_promo.py", "code/promo_data.py", "tools/promo.py"]),
    ("页面", "模板（panel/templates/）", ["panel/templates/*.html", "panel/templates/share/*.svg"]),
    ("页面", "图片、字体", [
        ("panel/static/", "样式表 style.css、字体、finance_water.js（设置页收支公示卡片里的水池），图标（legends/ 传奇头像由 tools/legend_icons.py 生成、ranks/ 段位、"
                          "brands/ 关注我、partner/ 派圈助手、support/ 收款码），vendor/ 别人写的脚本（mpegts.js，看直播页的播放器，许可证在旁边）")]),
    ("底座", None, [
        "code/evo_app.py", "code/paths.py", "code/source_run.py", "code/storage.py", "code/app_settings.py",
        "code/data_move.py", "code/old_data.py", "code/autostart.py", "code/process_info.py", "code/evo_usage.py",
        "code/icons.py",
        "code/sounds.py",
        "code/webview2.py", "code/update_check.py", "code/update_patch.py", "code/updater.py", "code/mirrorchyan.py",
        "code/telemetry.py", "code/pc_info.py", "code/notice_check.py", "code/net_route.py", "code/send_logs.py",
        "code/installed.py", "code/phone_transfer.py",
        ("server/stats/", "匿名统计的服务器（Cloudflare Worker + D1）：worker.js 收数据、给汇总（按天增量算），schema.sql 建表，"
                          "test.mjs 汇总的测试（node server/stats/test.mjs），logs.js 收设置页「发送日志」发来的压缩包（存进不公开的 R2，"
                          "测试 node server/stats/test_logs.mjs），feedback.js 反馈版（发帖、顶、举报，列表有缓存；表在 feedback.sql，"
                          "测试 node server/stats/test_feedback.mjs），predator.js 猎杀线（定时去 Apex Legends Status 取、存每天的变化，"
                          "测试 node server/stats/test_predator.mjs），maps.js 地图轮换（定时去 Apex Legends Status 取现在 / 下一张，"
                          "记下换图、摸出规律排 48 小时的时间表，测试 node server/stats/test_maps.mjs），wrangler.toml 部署配置"),
        ("server/team/", "Evo 后台 team.evotracker.cn（原来叫赛事数据的协作网页；Cloudflare Worker + 不公开的 R2）：worker.js 路由，"
                         "auth.js 成员、邀请链接、登录，store.js 读写存储桶里的 JSON，data.js 选手库、赛程、改动记录（换队、并队、批量修改、主舞台记下的直播间），teams.js 战队的赛区（ALGS 四个大区）、整队删、一次删几位，"
                         "esports.js 检查和生成 esports.json（照 tools/esports.py），publish.js 发布、平台开关、有改动还没发布的提醒，"
                         "liquipedia.js 问 Liquipedia、整理数据，lpsync.js 定时抓（额度、失败重试）和待确认，"
                         "overrides.js 手动修正 Liquipedia 的资料，manualpros.js Liquipedia 上没有页面的选手手动建资料，lpimport.js 从 Liquipedia 一键加进选手库，logos.js 战队队徽（队标库、挑选、上传、一键配队徽），statsroll.js 从匿名统计的数据库增量算「数据」页的数，feedback.js「反馈」页的数据（回复、改状态、藏、删、下载附带的日志），presets.js「方案」页的数据（玩家分享的启动项方案：审名字、藏、删、拉黑，直接用 server/community/community.js），tips.js「网友启动项」页的数据（启动项页「非官方」栏的投稿：审核、转正、藏、删），"
                         "pages.js / pages_esports.js / pages_teams.js / pages_lp.js / pages_pros.js / pages_logos.js / pages_stats.js / pages_feedback.js / pages_presets.js / pages_tips.js 页面，test.mjs 测试（node server/team/test.mjs；"
                         "testkit、test_members、test_esports、test_lp、test_pros、test_logos、test_main、test_nostream、test_lpimport、test_tidy、test_manualpros、test_stats、test_observers、test_teams、test_feedback、test_presets、test_tips），wrangler.toml 部署配置"),
        ("server/account/", "Evo 账户的服务器 account.evotracker.cn（Cloudflare Worker + D1 + 不公开的 R2，2026-12-01）：worker.js 邮箱验证码登录、"
                            "昵称、换邮箱、注销、云备份（每台电脑每天一份、留 7 份），Cloudflare 发信额度用完时换腾讯云邮件推送发验证码，"
                            "schema.sql 建表，test.mjs 测试（node server/account/test.mjs），tencent_template.html 腾讯云的验证码模板，"
                            "tencent_check.mjs 检查腾讯云配好没有（用户拿自己的密钥跑），wrangler.toml 部署配置"),
        ("server/pool/", "素材池的服务器 pool.evotracker.cn（Cloudflare Worker + D1 + 不公开的 R2，2026-12-02 部署）：玩家贡献的截图、"
                         "录像片段，pool.js 上传、征集清单、贡献榜、我的、网站登录（转给账户服务器）、注销时全删、后台用的函数，"
                         "worker.js 外壳和只能经 service binding 调的 AccountHooks、Admin，schema.sql 建表（migrations/ 给已有的库加列），"
                         "test.mjs 测试（node server/pool/test.mjs），web/ 素材池网站（index.html、app.css、app.js，和官网同一套样子），"
                         "wrangler.toml 部署配置"),
        ("server/community/", "启动项方案分享的服务器 community.evotracker.cn（Cloudflare Worker + D1，2026-12-03 部署）：community.js 分享、"
                              "列表、赞踩、我的、「非官方」网友启动项（投稿、先审后发、赞踩、转正）、注销时全删、后台用的函数，worker.js 外壳和只能经 service binding 调的 AccountHooks，"
                              "options.js 白名单（tools/community_options.py 从 launch_options.py 生成），schema.sql 建表（migrate_tips.sql 给线上的库加网友启动项的表），"
                              "test.mjs 测试（node server/community/test.mjs），wrangler.toml 部署配置"),
        ("server/relay/", "香港备用线路（阿里云香港轻量服务器上的 Caddy，2026-12-04 上线）：Caddyfile 把 *.cnevo.cn 的几个子域名转给 "
                          "evotracker.cn 上对应的服务器（带上玩家的真实 IP 和口令，dl 只转几个小文件），relay.conf 让 systemd 读进口令，"
                          "README.md 服务器、部署、查看、换口令；client_ip.js 给各个 Worker 用的「玩家的 IP」（口令对上才认香港带来的真实 IP，"
                          "账户、素材池、方案分享、统计服务器 import 它），test.mjs 它的测试（node server/relay/test.mjs）")]),
    ("录像", None, ["code/recorder.py", "code/match_recording.py", "code/highlights.py",
                  "code/obs_control.py", "code/obs_engine.py", "code/panel_recordings.py"]),
    ("测试工具（给玩家的 Evo测试工具.exe）", None, [
        "code/evo_tester.py", "code/tester_window.py", "code/tester_capture.py", "code/tester_info.py",
        "code/tester_projects.py", "code/tester_answers.py"]),
    ("小程序", "Evo 里的云同步（页面 `_cloud.html` 在上面的模板里，测试在下面的测试里）", [
        "code/cloud_sync.py", "code/panel_cloud.py", "code/cloud_relay.py"]),
    # 只在本机、不进 git 的文件（.gitignore 里）扫不到，固定写一段
    ("小程序", "只在本机", "小程序本身在公开仓库 Evo-Apex/paiquan-miniprogram。这里只在本机、不进 git（见 docs/小程序.md）："
                       "`miniprogram/`（本机的副本、预览工具）、`docs/小程序.md`、`tools/cloud_ping.py`"),
    ("开发用的脚本（tools/）", "打包、安装、发布", [
        "tools/build.py", "tools/evo.spec", "tools/build_ffmpeg.py", "tools/obs_lite.py", "tools/obs_stub.c", "tools/obs_evo_control.c", "tools/install.py", "tools/release.py", "tools/publish.py", "tools/changelog.py",
        "tools/installer.py", "tools/evo.iss", "tools/contributors.py",
        "tools/cos.py", "tools/notice.py", "tools/esports.py", "tools/finance.py", "tools/team.py", "tools/team_logos.py", "tools/build_tester.py", "tools/tester.spec", "tools/code_path.py", "tools/mpegts_patch.py",
        (".github/workflows/", "GitHub Actions：ci.yml 查每个 PR（服务器测试、PR 标题、Issue 表单格式、code/ 不 import tests、代码地图分组、"
                               "红线 API 提示；PR #37）；claude_review.yml 调 Claude Agent SDK 自动审查 PR、"
                               "留中文评论（花组织每月赠送的 API 额度，要仓库 Secret ANTHROPIC_API_KEY，也支持手动填 PR 号触发）；mirrorchyan_*（Mirror酱 提的 PR #4）"
                               "发 GitHub Release 时把压缩包和更新日志传给 Mirror酱（国内渠道），读的是 tag 指向的那个提交里的这两个文件"),
        (".github/scripts/", "GitHub Actions 辅助脚本：claude_review.py 基于官方 Claude Agent SDK 只读审查 PR 并发布总结与行内评论"),
        (".github/dependabot.yml", "每月查一次 Actions 有没有新版、合成一个 PR；Python 包不自动升")]),
    ("开发用的脚本（tools/）", "做素材", [
        "tools/make_icon.py", "tools/make_sounds.py", "tools/splash_fonts.py", "tools/legend_icons.py", "tools/weapon_templates.py",
        "tools/feature_cards.py", "tools/release_card.py", "tools/window_shots.py", "tools/pool_examples.py"]),
    ("开发用的脚本（tools/）", "查问题、看数据", [
        "tools/ocr_probe.py", "tools/frame_capture.py", "tools/legend_capture.py", "tools/log_speed.py",
        "tools/diag_report.py", "tools/fetch_logs.py", "tools/tester_preview.py", "tools/stats_report.py", "tools/audience_report.py", "tools/d1_usage.py", "tools/summary_check.py", "tools/demo_data.py", "tools/demo_seasons.py",
        "tools/replay_recordings.py",
        "tools/code_map.py"]),
    ("开发用的脚本（tools/）", "训练小模型", [
        "tools/train_data.py", "tools/train_digits.py", "tools/train_web.py", "tools/pool_sync.py", "tools/pool_backfill.py"]),
    ("测试（tests/）", None, [
        "tests/run_all.py", "tests/fake_game.py", "tests/live_aspects.py", "tests/test_*.py",
        ("tests/*.csv", "正确答案（整晚重放、数据页、武器）；队友名字的答案只在本机")]),
    ("其他", None, [
        ("assets/", "素材原图：icon/ 图标、legends/ 传奇头像（各自的许可在 LICENSE.txt）、ranks/ 段位、sounds/ 提示音、"
                    "splash/ 窗口启动画面那行字的字体（只含用到的几个字，tools/splash_fonts.py 取）"),
        ("release/", "发版用：更新内容.txt、使用说明.txt（随安装包）、做图流程.md + 宣传图.json（新功能配图）"),
        ("docs/", "说明文档（什么时候读哪一份见 AGENTS.md），images/ 是 README 的截图"),
        ("claude/", "进度和待办：progress.md、todo.md、progress_archive.md"),
        ("README.md", "GitHub 上的介绍"), ("CHANGELOG.md", "各正式版本的玩家向更新记录（tools/changelog.py 同步）"),
        ("CONTRIBUTING.md", "外部贡献者指南（分支规范、PR 标题、红线原则与本地测试）"),
        ("SECURITY.md", "安全政策与私密漏洞上报渠道"), ("PRIVACY.md", "隐私说明"), ("LICENSE", "AGPL-3.0 许可证"),
        (".github/CODEOWNERS", "代码负责人：所有 PR 要 AugustHuangMX 批准才能合并进 main"),
        (".github/ISSUE_TEMPLATE/", "GitHub Issue 表单模板（Bug 反馈、OCR 适配、功能建议与分流配置）"),
        (".github/PULL_REQUEST_TEMPLATE.md", "GitHub PR 模板（标题规范、关联 Issue、原则红线与验证自检清单）"),
        (".github/labels.yml", "GitHub 标签清单：Issue 表单用到的 bug、enhancement 和等截图用的 waiting-screenshots"),
        ("AGENTS.md", "项目规矩（给 Claude、Codex、Antigravity 等 AI 编程助手的；维护者本人的工作方式在仓库上一层，只在他本机）"),
        ("CLAUDE.md", "Claude 的入口：引用 AGENTS.md"), (".gitignore", "不进 git 的文件（每一项为什么不进写在旁边）"),
        ("requirements.txt", "运行要的第三方包和版本（和发版打包用的 .venv 一致）"),
        ("requirements-dev.txt", "开发、打包用的：requirements.txt 的全部再加 PyInstaller"),
        (".editorconfig", "编辑器的统一格式：UTF-8、缩进（Python 4 格、网页和配置 2 格）、行尾空格"),
        (".gitattributes", "换行符规则：传到 Linux 服务器上的 server/relay/ 一直用 LF（这台电脑 core.autocrlf=true，检出时会换成 CRLF）")]),
]

HEADER = """# 代码地图

每个文件是干什么的，一行一个，按分工分组（模型、引擎、页面、底座……见 AGENTS.md"用词和分工"）。找某个功能的代码在哪时先看这里。

这个文件是 `python tools/code_map.py` 生成的，**不要手改**：每行取自那个文件开头的说明（第一句），说明写得不好就改文件开头。
加、删、改名文件，或者改了文件开头说明的第一句以后，重新运行一次；`python tests/run_all.py` 会检查它是不是最新的。
"""


def git_files():
    """git 记着的文件 + 还没提交的新文件（不含 .gitignore 里的），斜杠分隔的相对路径。"""
    out = subprocess.run(["git", "-c", "core.quotePath=false", "ls-files", "-z", "--cached", "--others",
                          "--exclude-standard"], cwd=ROOT, capture_output=True, check=True).stdout
    return sorted({p for p in out.decode("utf-8").split("\0") if p and (ROOT / p).is_file()})


def matches(pattern, path):
    if pattern.endswith("/"):
        return path.startswith(pattern)
    return fnmatch.fnmatchcase(path, pattern) and path.count("/") == pattern.count("/")


def raw_description(path):
    """文件开头的说明（整段），没有返回 None。"""
    text = (ROOT / path).read_text(encoding="utf-8-sig")
    suffix = Path(path).suffix
    if suffix == ".py":
        try:
            return ast.get_docstring(ast.parse(text))
        except SyntaxError:
            return None
    if suffix == ".json":
        try:
            return json.loads(text).get("_说明")
        except (ValueError, AttributeError):
            return None
    if suffix in (".html", ".svg"):
        found = re.search(r"\{#-?(.*?)-?#\}", text, re.S)
        return found.group(1) if found else None
    if suffix == ".c":
        found = re.match(r"\s*/\*(.*?)\*/", text, re.S)
        return found.group(1) if found else None
    mark = {".spec": "#", ".toml": "#", ".js": "//", ".sql": "--", ".iss": ";"}.get(suffix)
    if mark:
        lines = []
        for line in text.splitlines():
            if not line.startswith(mark):
                break
            lines.append(line[len(mark):].strip())
        return "\n".join(lines) or None
    return None


def drop_dated(text):
    """去掉写着日期的括号："（2026-10-28 用户决定）""(0.3.7 起，2026-10-22 …)"，括号套括号也行。"""
    pairs = {"（": "）", "(": ")"}
    out, i = [], 0
    while i < len(text):
        if text[i] in pairs:
            depth, j = 0, i
            while j < len(text):
                if text[j] in pairs:
                    depth += 1
                elif text[j] in pairs.values():
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            inside = text[i:j + 1]
            if depth == 0 and re.search(r"20\d\d-\d\d-\d\d", inside):
                i = j + 1
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def first_sentence(text):
    paragraph = re.split(r"\n\s*\n", text.strip(), maxsplit=1)[0]
    joined = ""
    for line in paragraph.splitlines():
        line = line.strip()
        if joined and re.match(r"[A-Za-z0-9]", line) and re.search(r"[A-Za-z0-9,.;:)]$", joined):
            joined += " "
        joined += line
    sentence = drop_dated(joined).split("。")[0]
    sentence = re.sub(r"\s{2,}", " ", sentence).strip(" ，、：；")
    if len(sentence) > MAX_LEN:
        cut = max(sentence.rfind(c, 0, MAX_LEN) for c in "，、；：")
        sentence = sentence[:cut if cut > MAX_LEN // 2 else MAX_LEN] + "……"
    return sentence


def link(path):
    """从 docs/ 链到这个文件（VS Code 里点得开）：文件只显示文件名，文件夹显示整个路径，通配写成代码。"""
    if any(c in path for c in "*?"):
        return f"`{path}`"
    target = "../" + path
    if " " in target:
        target = f"<{target}>"
    return f"[{path if path.endswith('/') else path.split('/')[-1]}]({target})"


def section_lines(items, files, covered, problems):
    """一组条目 → 地图里的行；用到的文件记进 covered，有问题记进 problems。"""
    lines = []
    for item in items:
        if isinstance(item, tuple):  # 几个文件合成一行，说明写在 SECTIONS 里
            pattern, text = item
            hit = [f for f in files if matches(pattern, f)]
            if not hit:
                problems.append(f"地图里写了 {pattern}，但没有这样的文件（改 tools/code_map.py 的 SECTIONS）")
            covered.update(hit)
            lines.append(f"- {link(pattern)}：{text}")
            continue
        hit = [f for f in files if matches(item, f) and f not in covered]
        if not hit and not any(c in item for c in "*?"):
            problems.append(f"地图里写了 {item}，但没有这个文件（删了或改名了：改 tools/code_map.py 的 SECTIONS）")
        for f in hit:
            covered.add(f)
            raw = raw_description(f)
            sentence = first_sentence(raw) if raw else ""
            if not sentence:
                problems.append(f"{f} 开头没有说明（写一段：这个文件是干什么的）")
            lines.append(f"- {link(f)}：{sentence or '（没有说明）'}")
    return lines


def build():
    """返回 (地图的文字, 问题列表)。问题：没分组的文件、写了但已经没有的文件、没有开头说明的文件。"""
    files = git_files()
    covered, problems, blocks = set(), [], [HEADER.rstrip("\n")]
    last_h2 = None
    for h2, h3, items in SECTIONS:
        if h2 != last_h2:
            blocks.append(f"## {h2}")
            last_h2 = h2
        if h3:
            blocks.append(f"### {h3}")
        if isinstance(items, str):  # 一段固定的文字
            blocks.append(items)
        else:
            blocks.append("\n".join(section_lines(items, files, covered, problems)))
    rest = [f for f in files if f not in covered]
    if rest:
        blocks += ["## 还没分组", "\n".join(f"- {link(f)}" for f in rest)]
        problems += [f"{f} 还没分组（加到 tools/code_map.py 的 SECTIONS 里）" for f in rest]
    return "\n\n".join(blocks) + "\n", problems


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    check = "--check" in sys.argv[1:]
    try:
        text, problems = build()
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"读不到 git 的文件列表：{e}")
        return 2
    for p in problems:
        print(f"  {p}")
    if check:
        current = MAP_FILE.read_text(encoding="utf-8") if MAP_FILE.exists() else ""
        if current != text:
            print("  docs/代码地图.md 不是最新的：运行 python tools/code_map.py")
            return 1
        return 1 if problems else 0
    MAP_FILE.write_text(text, encoding="utf-8", newline="\n")
    print(f"写好了 {MAP_FILE.relative_to(ROOT)}（{text.count(chr(10) + '- ')} 行）")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
