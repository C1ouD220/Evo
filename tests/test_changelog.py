"""更新日志工具（tools/changelog.py）：提交分类、草稿生成、幂等同步 CHANGELOG.md 与发版校验。不用截图。"""

from datetime import date
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import changelog  # noqa: E402
import publish  # noqa: E402
import release  # noqa: E402


def report(checks):
    """打印每一项检查的结果（✅ / ❌），全部通过返回 True。"""
    for text, ok in checks.items():
        print(f"  {'✅' if ok else '❌'} {text}")
    return all(checks.values())


def _git(repo, *args):
    env_cfg = [
        "git",
        "-c", "user.name=EvoTest",
        "-c", "user.email=test@example.com",
        "-c", "commit.gpgsign=false",
        "-c", "tag.gpgsign=false",
        "-c", "core.quotePath=false",
        *args,
    ]
    subprocess.run(env_cfg, cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8")


def check_classify():
    cases = {
        "中文新功能（新增：前缀）": changelog.classify_commit("侧边栏加「工具」页") == ("新增", "侧边栏加「工具」页", False),
        "中文显式改进与去句号": changelog.classify_commit("改进：段位、RP 识别逻辑改进。") == ("改进", "段位、RP 识别逻辑改进", False),
        "中文显式半角冒号前缀": changelog.classify_commit("修复: 托盘退出提示") == ("修复", "托盘退出提示", False),
        "中文修复关键词": changelog.classify_commit("修复：Apex 刚启动时探编码器超时，整场都不录") == (
            "修复", "Apex 刚启动时探编码器超时，整场都不录", False
        ),
        "PR 标题 feat(scope)": changelog.classify_commit("feat(ocr): 新增 21:9 结算页适配") == (
            "新增", "新增 21:9 结算页适配", False
        ),
        "PR 标题 fix(scope)": changelog.classify_commit("fix(panel): 修复设置页按钮错位") == (
            "修复", "修复设置页按钮错位", False
        ),
        "PR 标题 perf(scope)": changelog.classify_commit("perf(core): 降低截屏内存占用") == (
            "改进", "降低截屏内存占用", False
        ),
        "PR 标题 refactor": changelog.classify_commit("refactor(storage): 简化数据库查询") == (
            "改进", "简化数据库查询", False
        ),
        "PR 标题内部类型 docs/test/ci/chore/build 均忽略": all(
            changelog.classify_commit(s)[2] is True
            for s in (
                "docs(readme): 补充说明",
                "test(server): 补充账号云备份单测",
                "ci(github): 新增只读校验",
                "chore(github): 新增社区表单",
                "build(release): 调整打包参数",
            )
        ),
        "内部/未部署中文提交自动忽略": all(
            changelog.classify_commit(s)[2] is True
            for s in (
                "账户服务器：加测试邮箱开关（没部署）",
                "记录：测试邮箱开关部署了",
                "待办：整理截图路径",
                "记下：下周补测试",
                "隐私政策：补充云备份说明",
                "0.8.1：版本号、更新内容（用户改定原文）",
                "Merge branch 'main' into beta",
            )
        ),
        "外部 PR 合并自动提取感谢作者": changelog.classify_commit(
            "Merge pull request #16 from KellyCaesar/main：外卡单独记成一种模式"
        ) == ("改进", "外卡单独记成一种模式（感谢 KellyCaesar）", False),
        "外部 PR 合并带 type(scope) 前缀也能剥离并感谢": changelog.classify_commit(
            "Merge pull request #17 from Alice/feat：feat(panel): 新增深色主题开关"
        ) == ("新增", "新增深色主题开关（感谢 Alice）", False),
        "GitHub 合并提交从正文第一行提取 PR 标题与致谢": changelog.classify_commit(
            "Merge pull request #20 from C1ouD220/fix/edit-match-identities",
            "战绩详情支持修正本人和队友身份\n\n详细说明",
        ) == ("新增", "战绩详情支持修正本人和队友身份（感谢 C1ouD220）", False),
        "GitHub 合并提交正文为内部/文档改动时自动忽略": changelog.classify_commit(
            "Merge pull request #35 from Relogys/fix/privacy-docs",
            "文档：修正隐私与自述联网描述矛盾\n",
        )[2] is True,
        "默认 PR 合并标题（无标题说明也无正文）归入忽略并提示补写": (
            changelog.classify_commit(
                "Merge pull request #13 from EvilScho1ar/sidebar-auto-collapse-and-scroll-sync"
            ) == (None, f"{changelog.DEFAULT_PR_PREFIX}PR #13（感谢 EvilScho1ar）", True)
            and changelog.classify_commit(
                "Merge pull request #12 from Evo-Apex/codex/player-name-display"
            ) == (None, f"{changelog.DEFAULT_PR_PREFIX}PR #12", True)
        ),
    }
    return cases


def check_draft_git_repo(tmp):
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init")
    (repo / "a.txt").write_text("v1\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "初始提交")
    _git(repo, "tag", "v0.7.0")

    (repo / "a.txt").write_text("v1b\n", encoding="utf-8")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-m", "记录：0.7.1b 测试版改动")
    _git(repo, "tag", "v0.7.1b")

    commits = [
        ("feat(ocr): 新增 21:9 结算页适配", None),
        ("fix(panel): 修复设置页按钮错位", None),
        ("页面文字：优化总览页说明", None),
        ("Merge pull request #16 from KellyCaesar/main：外卡单独记成一种模式", None),
        ("战绩详情支持修正本人和队友身份", None),
        ("Merge pull request #20 from C1ouD220/fix/edit-match-identities", "战绩详情支持修正本人和队友身份"),
        ("Merge pull request #13 from EvilScho1ar/sidebar-auto-collapse-and-scroll-sync", None),
        ("记录：临时上线日志（没部署）", None),
        ("chore(github): 更新模板", None),
    ]
    for i, (msg, body) in enumerate(commits, 1):
        (repo / "a.txt").write_text(f"c{i}\n", encoding="utf-8")
        _git(repo, "add", "a.txt")
        if body is None:
            _git(repo, "commit", "-m", msg)
        else:
            _git(repo, "commit", "-m", msg, "-m", body)

    latest_tag = changelog.latest_stable_tag(repo=repo)
    draft, stats = changelog.draft_notes(repo=repo)
    return {
        "latest_stable_tag 跳过测试版标签 v0.7.1b": latest_tag == "v0.7.0",
        "draft_notes 统计玩家向 5 条（含合并去重）、忽略 4 条": (
            stats["total"] == 10 and stats["player"] == 5 and stats["ignored"] == 4
        ),
        "draft_notes 正确输出新增/改进/修复、正文 PR 标题去重并保留署名与忽略注释": (
            "新增：新增 21:9 结算页适配\n" in draft
            and "新增：战绩详情支持修正本人和队友身份（感谢 C1ouD220）\n" in draft
            and draft.count("战绩详情支持修正本人和队友身份") == 1
            and "改进：页面文字：优化总览页说明\n" in draft
            and "改进：外卡单独记成一种模式（感谢 KellyCaesar）\n" in draft
            and "修复：修复设置页按钮错位\n" in draft
            and "# 忽略（默认合并标题，请按需人工补写）：PR #13（感谢 EvilScho1ar）" in draft
            and "# 忽略（内部/未部署）：记录：临时上线日志（没部署）" in draft
            and "# 忽略（内部/未部署）：chore(github): 更新模板" in draft
        ),
    }


def check_sync_and_cli(tmp):
    notes = tmp / "notes.txt"
    log = tmp / "CHANGELOG.md"
    # 故意带 UTF-8 BOM，验证首行 # 注释不会被误判为更新条目
    notes.write_text("# 注释\n新增：支持 5:4 画面比例\n修复：A 卡无法录像问题\n", encoding="utf-8-sig")

    st1, _ = changelog.sync_changelog(version="0.8.0", day="2026-12-02", notes_path=notes, changelog_path=log)
    st2, _ = changelog.sync_changelog(version="0.8.0", day="2026-12-02", notes_path=notes, changelog_path=log)
    st_beta, _ = changelog.sync_changelog(version="0.8.2b", day="2026-12-04", notes_path=notes, changelog_path=log)

    notes.write_text("新增：Evo Pool 上线\n改进：段位识别逻辑改进\n", encoding="utf-8")
    st3, _ = changelog.sync_changelog(version="0.8.1", day="2026-12-01", notes_path=notes, changelog_path=log)
    # 不传 day 且内容未变：保留原日期 2026-12-01，返回 unchanged
    st_keep_date, _ = changelog.sync_changelog(version="0.8.1", day=None, notes_path=notes, changelog_path=log)
    kept_content = log.read_text(encoding="utf-8")
    # 显式传 day：更新日期到 2026-12-03
    st_set_date, _ = changelog.sync_changelog(version="0.8.1", day="2026-12-03", notes_path=notes, changelog_path=log)

    # 幂等替换已存在的 0.8.0，且不破坏顺序（0.8.1 仍在 0.8.0 上面）
    notes_080_edit = tmp / "notes_080.txt"
    notes_080_edit.write_text("新增：支持 5:4 画面比例（更新）\n", encoding="utf-8")
    st4, _ = changelog.sync_changelog(version="0.8.0", day="2026-12-02", notes_path=notes_080_edit, changelog_path=log)
    content = log.read_text(encoding="utf-8")

    # --draft --write 默认不覆盖已有文件，加 --force 才覆盖（在临时仓库 repo 上测，不依赖真实仓库标签）
    repo = tmp / "repo"
    draft_out = tmp / "draft_out.txt"
    draft_out.write_text("OLD_CONTENT\n", encoding="utf-8")
    with mock.patch.object(changelog, "ROOT", repo):
        rc_no_force = changelog.main(["--draft", "--since", "v0.7.0", "--write", "--notes", str(draft_out)])
        after_no_force = draft_out.read_text(encoding="utf-8")
        rc_force = changelog.main(["--draft", "--since", "v0.7.0", "--write", "--force", "--notes", str(draft_out)])
        draft_written = draft_out.read_text(encoding="utf-8") if draft_out.is_file() else ""

        # 防 git 参数注入：--since/--until 以 '-' 开头时必须拒绝且不写任何文件
        pwn_since = tmp / "pwn_since.txt"
        pwn_until = tmp / "pwn_until.txt"
        rc_inj_since = changelog.main(["--draft", f"--since=--output={pwn_since}", "--until", "HEAD"])
        rc_inj_until = changelog.main(["--draft", "--since", "v0.7.0", f"--until=--output={pwn_until}"])
        try:
            changelog.draft_notes(since=f"--output={pwn_since}", until="HEAD", repo=repo)
            inj_raises = False
        except changelog.ChangelogError:
            inj_raises = True

    return {
        "sync 首次生成 CHANGELOG.md（含 UTF-8 BOM 注释行过滤）": (
            st1 == "updated" and log.is_file() and "# 注释" not in content
        ),
        "sync 二次运行幂等 unchanged": st2 == "unchanged",
        "sync 跳过 *b 测试版": st_beta == "skipped_beta" and "0.8.2b" not in content,
        "sync 新版本插入顶部（0.8.1 在 0.8.0 前面）": (
            st3 == "updated" and content.index("## [0.8.1]") < content.index("## [0.8.0]")
        ),
        "sync 不传 day 且内容未变时保留原日期；显式传 --date 可更新日期": (
            st_keep_date == "unchanged"
            and "## [0.8.1] - 2026-12-01" in kept_content
            and st_set_date == "updated"
            and "## [0.8.1] - 2026-12-03" in content
            and "## [0.8.1] - 2026-12-01" not in content
            and content.count("## [0.8.1]") == 1
            and "- Evo Pool 上线" in content
        ),
        "sync 幂等替换旧版本内容且无重复标题": (
            st4 == "updated"
            and content.count("## [0.8.0]") == 1
            and "支持 5:4 画面比例（更新）" in content
            and content.index("## [0.8.1]") < content.index("## [0.8.0]")
        ),
        "draft --write 不覆盖已有文件；--force 确实覆盖": (
            rc_no_force == 1
            and after_no_force == "OLD_CONTENT\n"
            and rc_force == 0
            and "# 草稿来源：" in draft_written
            and "OLD_CONTENT" not in draft_written
        ),
        "draft 拦截 git 参数注入（--since/--until 以 '-' 开头）": (
            rc_inj_since == 1
            and rc_inj_until == 1
            and inj_raises
            and not pwn_since.exists()
            and not Path(f"{pwn_since}..HEAD").exists()
            and not pwn_until.exists()
        ),
        "release.sync_release_changelog 自动同步新版本、二次幂等且跳过测试版": _check_release_auto_sync(tmp),
    }


def _check_release_auto_sync(tmp):
    rel_notes = tmp / "rel_notes.txt"
    rel_log = tmp / "REL_CHANGELOG.md"
    rel_notes.write_text("新增：发版自动同步测试\n", encoding="utf-8")
    with mock.patch.object(release, "NOTES", rel_notes), \
            mock.patch.object(release, "CHANGELOG", rel_log), \
            mock.patch.object(release, "APP_VERSION", "0.9.0"):
        first = release.sync_release_changelog(allow_dirty=False, testing=False)
        second = release.sync_release_changelog(allow_dirty=False, testing=False)
        beta = release.sync_release_changelog(allow_dirty=False, testing=True)
    text = rel_log.read_text(encoding="utf-8") if rel_log.is_file() else ""
    return first == ["CHANGELOG.md"] and second == [] and beta == [] and "## [0.9.0]" in text


def check_validation_edges(tmp):
    good_notes = tmp / "good.txt"
    good_log = tmp / "GOOD_CHANGELOG.md"
    good_notes.write_text("新增：测试项\n", encoding="utf-8")
    changelog.sync_changelog(version="0.8.1", day="2026-12-03", notes_path=good_notes, changelog_path=good_log)

    # 1. 无标准前缀（归入「其他」）与结尾句号：只打警告，不阻断同步或 --check
    p_warn = tmp / "warn_only.txt"
    p_warn.write_text("一条没有标准前缀的改动。\n新增：正常前缀结尾带句号。\n", encoding="utf-8")
    warn_items = changelog.parse_notes_file(p_warn)
    warns = changelog.note_warnings(warn_items)
    warn_log = tmp / "WARN_CHANGELOG.md"
    st_warn, _ = changelog.sync_changelog(version="0.8.1", day="2026-12-03", notes_path=p_warn, changelog_path=warn_log)
    err_warn_strict = changelog.check_all(notes_path=p_warn, changelog_path=warn_log, version="0.8.1", strict_version=True)
    rc_warn_cli = changelog.main(["--check", "--strict-version", "--version", "0.8.1", "--notes", str(p_warn), "--output", str(warn_log)])
    warn_log_text = warn_log.read_text(encoding="utf-8")

    # 2. >10 条
    p_many = tmp / "many.txt"
    p_many.write_text("\n".join(f"新增：第 {i} 条" for i in range(11)) + "\n", encoding="utf-8")
    err_many = changelog.check_all(notes_path=p_many, changelog_path=good_log)

    # 3. >200 字
    p_long = tmp / "long.txt"
    p_long.write_text("新增：" + "字" * 200 + "\n", encoding="utf-8")
    err_long = changelog.check_all(notes_path=p_long, changelog_path=good_log)

    # 4. 重复版本 & 顺序颠倒
    dup_log = tmp / "DUP.md"
    dup_log.write_text(
        "# 更新日志\n\n## [0.8.0] - 2026-12-02\n\n### 新增\n- a\n\n## [0.8.0] - 2026-12-02\n\n### 新增\n- b\n",
        encoding="utf-8",
    )
    err_dup = changelog.check_all(notes_path=good_notes, changelog_path=dup_log)

    order_log = tmp / "ORDER.md"
    order_log.write_text(
        "# 更新日志\n\n## [0.8.0] - 2026-12-02\n\n### 新增\n- a\n\n## [0.8.1] - 2026-12-03\n\n### 新增\n- b\n",
        encoding="utf-8",
    )
    err_order = changelog.check_all(notes_path=good_notes, changelog_path=order_log)

    # 5. strict_version 不一致 vs 测试版跳过
    mismatch_notes = tmp / "mismatch.txt"
    mismatch_notes.write_text("新增：改了一句话\n", encoding="utf-8")
    err_mismatch = changelog.check_all(
        notes_path=mismatch_notes, changelog_path=good_log, version="0.8.1", strict_version=True
    )
    ok_beta_strict = changelog.check_all(
        notes_path=good_notes, changelog_path=good_log, version="0.8.2b", strict_version=True
    )

    return {
        "无标准前缀归入「其他」且与结尾句号只打警告不阻断校验": (
            any("其他" in w for w in warns)
            and any("句号" in w for w in warns)
            and changelog.validate_notes(warn_items) == []
            and st_warn == "updated"
            and "### 其他\n- 一条没有标准前缀的改动。" in warn_log_text
            and err_warn_strict == []
            and rc_warn_cli == 0
        ),
        "date_warnings 日期不是今天只提醒，是今天、测试版不提醒": (
            any("--sync --date 2026-12-05" in w for w in changelog.date_warnings(
                "0.8.1", good_log, today=date(2026, 12, 5)))
            and changelog.date_warnings("0.8.1", good_log, today=date(2026, 12, 3)) == []
            and changelog.date_warnings("0.8.2b", good_log, today=date(2026, 12, 5)) == []
        ),
        "check 拦截超过 10 条": any("10 条" in e for e in err_many),
        "check 拦截超过 200 字": any("200 字" in e for e in err_long),
        "check 拦截 CHANGELOG 重复版本": any("重复版本" in e for e in err_dup),
        "check 拦截 CHANGELOG 版本顺序颠倒": any("顺序" in e for e in err_order),
        "check --strict-version 拦截内容不一致": any("不一致" in e for e in err_mismatch),
        "check --strict-version 跳过 *b 测试版": ok_beta_strict == [],
    }


def check_repo_and_compat():
    # 真实仓库单测只校验格式健康（strict_version=False），避免 --allow-dirty 试打包时误拦截；
    # 正式发版时由 release.py 自动同步并由 strict_version=True 把关
    repo_problems = changelog.check_all(strict_version=False)
    log_text = changelog.CHANGELOG_FILE.read_text(encoding="utf-8-sig") if changelog.CHANGELOG_FILE.is_file() else ""
    sample = ["新增：A", "改进：B", "修复：C", "随便写的一条"]
    return {
        "真实仓库 CHANGELOG.md 与 release/更新内容.txt 格式合法、含完整历史且无 claude/progress.md 死链": (
            repo_problems == []
            and "## [0.1.0]" in log_text
            and "claude/progress.md" not in log_text
        ),
        "publish.py 仍导出 NOTE_GROUPS 与 changelog_groups": (
            publish.NOTE_GROUPS == changelog.NOTE_GROUPS
            and publish.changelog_groups(sample) == changelog.changelog_groups(sample)
        ),
    }


def check_pr1_contracts(tmp):
    # 1. 死链自动清除：旧 CHANGELOG.md 含 claude/progress.md 时，经 sync_changelog 自动清理
    stale_log = tmp / "STALE_CHANGELOG.md"
    stale_notes = tmp / "stale_notes.txt"
    stale_log.write_text(
        "# 更新日志\n\n"
        "旧头测试，完整记录见 [claude/progress.md](claude/progress.md)。\n\n"
        "## [0.8.0] - 2026-12-02\n\n"
        "### 新增\n"
        "- 旧功能\n",
        encoding="utf-8",
    )
    stale_notes.write_text("新增：清理旧头部\n", encoding="utf-8")
    st_clean, _ = changelog.sync_changelog(
        version="0.8.1", day="2026-12-05", notes_path=stale_notes, changelog_path=stale_log
    )
    cleaned_text = stale_log.read_text(encoding="utf-8")

    # 2. 按路径自动过滤内部提交：无中文内部关键词，仅靠路径判定
    path_repo = tmp / "path_repo"
    path_repo.mkdir()
    _git(path_repo, "init")
    (path_repo / "README.md").write_text("init\n", encoding="utf-8")
    _git(path_repo, "add", "README.md")
    _git(path_repo, "commit", "-m", "初始提交")
    _git(path_repo, "tag", "v0.8.0")

    (path_repo / "docs").mkdir()
    (path_repo / "docs" / "foo.md").write_text("doc\n", encoding="utf-8")
    _git(path_repo, "add", "docs/foo.md")
    _git(path_repo, "commit", "-m", "优化说明")

    (path_repo / "code").mkdir()
    (path_repo / "code" / "panel_app.py").write_text("print(1)\n", encoding="utf-8")
    _git(path_repo, "add", "code/panel_app.py")
    _git(path_repo, "commit", "-m", "优化总览排版")

    path_draft, path_stats = changelog.draft_notes(since="v0.8.0", repo=path_repo)

    # 3. --auto 一步自动生成（含 >10 条自动截断）
    auto_repo = tmp / "auto_repo"
    auto_repo.mkdir()
    _git(auto_repo, "init")
    (auto_repo / "code").mkdir()
    (auto_repo / "code" / "panel_app.py").write_text("v0\n", encoding="utf-8")
    _git(auto_repo, "add", "code/panel_app.py")
    _git(auto_repo, "commit", "-m", "初始提交")
    _git(auto_repo, "tag", "v0.9.0")

    for i in range(1, 13):
        (auto_repo / "code" / "panel_app.py").write_text(f"v{i}\n", encoding="utf-8")
        _git(auto_repo, "add", "code/panel_app.py")
        _git(auto_repo, "commit", "-m", f"feat(panel): 新增第 {i} 项功能")

    auto_notes = tmp / "auto_notes.txt"
    auto_log = tmp / "AUTO_CHANGELOG.md"
    with mock.patch.object(changelog, "ROOT", auto_repo):
        rc_auto = changelog.main([
            "--auto", "--force", "--version", "0.9.1", "--date", "2026-12-05",
            "--notes", str(auto_notes), "--output", str(auto_log),
        ])
    auto_notes_items = changelog.parse_notes_file(auto_notes) if auto_notes.is_file() else []
    auto_notes_text = auto_notes.read_text(encoding="utf-8") if auto_notes.is_file() else ""
    auto_log_text = auto_log.read_text(encoding="utf-8") if auto_log.is_file() else ""
    auto_check_errs = changelog.check_all(
        notes_path=auto_notes, changelog_path=auto_log, version="0.9.1", strict_version=True
    )

    # 4. --auto 校验前置 + 原子写入保护：非法版本号或写入中断都不破坏已有 notes 文件；且无已删文件硬编码
    guard_notes = tmp / "guard_notes.txt"
    guard_notes.write_text("KEEP_ME\n", encoding="utf-8")
    with mock.patch.object(changelog, "ROOT", auto_repo):
        rc_bad_ver = changelog.main([
            "--auto", "--force", "--version", "bad-ver",
            "--notes", str(guard_notes), "--output", str(auto_log),
        ])
    guard_intact = guard_notes.read_text(encoding="utf-8") == "KEEP_ME\n"
    atomic_err_caught = False
    with mock.patch.object(changelog.os, "replace", side_effect=OSError("disk full")):
        try:
            changelog.auto_changelog(
                version="0.9.2", day="2026-12-05", notes_path=guard_notes,
                changelog_path=auto_log, repo=auto_repo, force=True,
            )
        except OSError:
            atomic_err_caught = True
    atomic_intact = (
        atomic_err_caught
        and guard_notes.read_text(encoding="utf-8") == "KEEP_ME\n"
        and not list(tmp.glob(".guard_notes.txt.*.tmp"))
    )
    changelog_src = (ROOT / "tools" / "changelog.py").read_text(encoding="utf-8")
    no_hardcoded_deleted = all(
        tok not in changelog_src
        for tok in ("claude/progress.md", "更新内容写法.md", "code_map.py", "CLAUDE.md")
    )

    return {
        "sync_changelog 自动清除旧 CHANGELOG.md 中的 claude/progress.md 死链": (
            st_clean == "updated"
            and "claude/progress.md" not in cleaned_text
            and changelog.CHANGELOG_HEADER.strip() in cleaned_text
        ),
        "draft_notes 按路径自动过滤内部提交（docs/foo.md 忽略，code/panel_app.py 保留）": (
            path_stats["total"] == 2
            and path_stats["player"] == 1
            and path_stats["ignored"] == 1
            and "改进：优化总览排版\n" in path_draft
            and "# 忽略（内部/未部署）：优化说明" in path_draft
            and changelog.is_internal_paths(["AGENTS.md", "tools/release.py", ".github/workflows/ci.yml"])
            and not changelog.is_internal_paths(["docs/a.md", "code/panel_app.py"])
        ),
        "--auto 一步自动生成（12 条截断为 10 条、2 条移入注释区、CHANGELOG 严格校验通过）": (
            rc_auto == 0
            and len(auto_notes_items) == 10
            and "# 超出 10 条上限（已跳过）：" in auto_notes_text
            and auto_notes_text.count("# 跳过：") == 2
            and "## [0.9.1] - 2026-12-05" in auto_log_text
            and auto_check_errs == []
        ),
        "--auto 非法版本或写入异常均不破坏已有文件，且 changelog.py 无已删文件硬编码": (
            rc_bad_ver == 1 and guard_intact and atomic_intact and no_hardcoded_deleted
        ),
    }


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print("更新日志工具：提交分类、草稿生成、幂等同步 CHANGELOG.md 与发版校验")
    with tempfile.TemporaryDirectory(prefix="evo-changelog-") as tmp:
        tmp = Path(tmp)
        checks = {}
        checks.update(check_classify())
        checks.update(check_draft_git_repo(tmp))
        checks.update(check_sync_and_cli(tmp))
        checks.update(check_validation_edges(tmp))
        checks.update(check_pr1_contracts(tmp))
        checks.update(check_repo_and_compat())
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
