"""生成和同步更新日志（CHANGELOG.md、release/更新内容.txt）：从 git 提交起草、同步并核对版本一致性。

纯 Python 标准库实现（不依赖 Node.js 或第三方包），支持解析 Evo 中文“模块：说明”提交与 type(scope) PR 标题：
- python tools/changelog.py --draft [--since v0.8.0] [--write] [--force]
- python tools/changelog.py --sync [--version 0.8.1] [--date 2026-12-03]
- python tools/changelog.py --auto [--since v0.8.0] [--version 0.8.1] [--date 2026-12-03] [--force]
- python tools/changelog.py --check [--strict-version]
"""

import argparse
import os
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import code_path  # noqa: F401  先把 code/ 加进搜索路径，下面才能 import 程序代码
import update_check
from storage import APP_VERSION

ROOT = code_path.ROOT
NOTES_FILE = ROOT / "release" / "更新内容.txt"
CHANGELOG_FILE = ROOT / "CHANGELOG.md"

# 更新日志按每条开头的"新增：""改进：""修复："分组（按这个顺序），别的开头归到"其他"；后面是官网更新日志页的样式类名
NOTE_GROUPS = (("新增", "chg-new"), ("改进", "chg-better"), ("修复", "chg-fix"), ("其他", ""))
GROUP_NAMES = tuple(name for name, _ in NOTE_GROUPS)
MAX_NOTES = 10
MAX_NOTE_LEN = 200

NOTES_HEADER = (
    "# 这个版本的更新内容：release.py 把它写进 latest.json，Evo 设置页里\"新版本\"下面会列出来。\n"
    "# 每行一条，最多 10 条，每条不超过 200 字；# 开头的行不算。发新版本前改成这一版的内容。\n"
    "# 官网更新日志页（publish.py）也用这些内容：每条开头写\"新增：\"\"改进：\"\"修复：\"，按这个分组；发布前原文要先给开发者确认。\n"
    "# 写法要求：1) 一句话说清玩家可见变化；2) 约 10–25 字，不写内部技术细节；3) 结尾不加句号；4) 外部贡献保留「（感谢 某某）」署名，最多 10 条。\n"
)

CHANGELOG_HEADER = (
    "# 更新日志\n\n"
    "Evo（for Apex Legends）各正式版本的玩家向更新记录，与 `release/更新内容.txt` 保持同步。\n"
)

# 仅开发者/仓库内部可见、或尚未部署上线的提交关键词（归入草稿注释，不直接放进玩家向更新日志）
INTERNAL_KEYWORDS = (
    "没部署",
    "还没部署",
    "待办",
    "记录：",
    "记下",
    "文档",
    "隐私政策",
    "版本号、更新内容",
    "merge branch",
    "merge remote-tracking",
)

INTERNAL_PATH_PREFIXES = ("docs/", "tests/", ".github/", "tools/")
INTERNAL_EXTENSIONS = (".md",)
INTERNAL_EXACT_PATHS = frozenset({"LICENSE", "LICENSE.txt"})

FIX_KEYWORDS = ("修复", "修好", "解决", "无法", "报错", "崩溃", "不录", "卡顿", "404", "漏记", "漏读", "误判")
NEW_KEYWORDS = ("新增", "新加", "支持", "上线", "加「", "加了", "接入")

STABLE_TAG_RE = re.compile(r"^v(\d+\.\d+\.\d+)$")
PR_MERGE_RE = re.compile(
    r"^Merge pull request #(\d+) from ([^/\s：:]+)(?:/[^\s：:]*)?\s*(?:[：:]\s*(.*))?$"
)
PR_TITLE_RE = re.compile(
    r"^(feat|fix|perf|refactor|test|docs|build|ci|chore)(?:\(([a-z0-9/_-]+)\))?:\s*(.+)$",
    re.IGNORECASE,
)
PR_INTERNAL_TYPES = {"test", "docs", "build", "ci", "chore"}
PR_TYPE_MAP = {"feat": "新增", "fix": "修复", "perf": "改进", "refactor": "改进"}
SECTION_HEADING_RE = re.compile(r"^## \[(\d+\.\d+\.\d+(?:b\d*)?)\] - (\d{4}-\d{2}-\d{2})\s*$")
SUBHEADING_RE = re.compile(r"^### (.+?)\s*$")


class ChangelogError(Exception):
    """更新日志读取、格式或同步校验出错。"""


def changelog_groups(notes):
    """更新内容按开头的"新增：""改进：""修复：""其他："分组、去掉开头（别的开头原样归到"其他"）。"""
    groups = {name: [] for name, _ in NOTE_GROUPS}
    for note in notes:
        name, sep, rest = note.partition("：")
        if sep and name in groups and rest.strip():
            groups[name].append(rest.strip())
        else:
            groups["其他"].append(note)
    return [(name, css, groups[name]) for name, css in NOTE_GROUPS if groups[name]]


def parse_notes(text):
    """解析更新内容文本：去掉空行和 # 开头的注释行，返回条目标题列表。"""
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def parse_notes_file(path=NOTES_FILE):
    """读取并解析更新内容文件。"""
    path = Path(path)
    if not path.is_file():
        raise ChangelogError(f"找不到更新内容文件：{path}")
    return parse_notes(path.read_text(encoding="utf-8-sig"))


def validate_notes(notes):
    """核对更新内容的硬性限制（非空、<=10 条、每条 <=200 字），返回硬性错误列表。"""
    problems = []
    if not notes:
        return ["更新内容不能为空（至少 1 条）"]
    if len(notes) > MAX_NOTES:
        problems.append(f"更新内容有 {len(notes)} 条，超过上限 {MAX_NOTES} 条（Evo 只显示这么多）")
    for i, item in enumerate(notes, 1):
        if len(item) > MAX_NOTE_LEN:
            problems.append(f"第 {i} 条超过 {MAX_NOTE_LEN} 字（当前 {len(item)} 字）：{item[:30]}…")
    return problems


def note_warnings(notes):
    """检查更新内容的写法建议（不阻断校验或发版）：无标准前缀将归入「其他」，以及结尾句号提示。"""
    warnings = []
    std_prefixes = ("新增：", "改进：", "修复：")
    for i, item in enumerate(notes, 1):
        if not item.startswith(std_prefixes):
            warnings.append(f"第 {i} 条未以 新增：/改进：/修复： 开头，将归入「其他」：{item}")
        if item.endswith("。"):
            warnings.append(f"第 {i} 条结尾建议去掉句号「。」：{item}")
    return warnings


def _atomic_write_text(path, content):
    """写到同目录临时文件后原子替换目标文件，避免中途中断或写满磁盘破坏原文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            f.write(content)
            f.flush()
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def _run_git(args, repo=ROOT):
    proc = subprocess.run(
        ["git", "-c", "core.quotePath=false", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip()
        raise ChangelogError(f"执行 git {' '.join(args)} 失败：{msg}")
    return proc.stdout


def latest_stable_tag(repo=ROOT):
    """返回仓库里最新的正式版标签（vX.Y.Z，跳过带 b 的测试版标签）；没有则返回 None。"""
    out = _run_git(["tag", "--sort=-v:refname"], repo=repo)
    candidates = []
    for line in out.splitlines():
        tag = line.strip()
        m = STABLE_TAG_RE.fullmatch(tag)
        if m:
            key = update_check.version_tuple(m.group(1))
            if key is not None:
                candidates.append((key, tag))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _is_internal_commit(subject):
    low = subject.lower()
    return any(kw in low for kw in INTERNAL_KEYWORDS)


DEFAULT_PR_PREFIX = "__DEFAULT_PR__:"


def _first_body_line(body):
    """提取提交正文第一行非空说明（跳过 Co-Authored-By / Signed-off-by 等尾注）。"""
    for line in (body or "").splitlines():
        text = line.strip()
        if not text:
            continue
        low = text.lower()
        if low.startswith(("co-authored-by:", "signed-off-by:")):
            continue
        return text
    return ""


def _strip_credit(text):
    """去掉末尾的「（感谢 ...）」署名，供去重比较。"""
    return re.sub(r"（感谢 [^）]+）$", "", text).strip()


def _normalize_repo_path(path):
    p = str(path).strip().replace("\\", "/")
    if p.startswith("./"):
        p = p[2:]
    return p


def _is_internal_path(path):
    p = _normalize_repo_path(path)
    if not p:
        return True
    return (
        p.startswith(INTERNAL_PATH_PREFIXES)
        or p.startswith(".")
        or p.lower().endswith(INTERNAL_EXTENSIONS)
        or p in INTERNAL_EXACT_PATHS
    )


def is_internal_paths(paths):
    """若 paths 非空且每个规范化路径都命中非运行时内部路径，返回 True。"""
    if not paths:
        return False
    normalized = [_normalize_repo_path(p) for p in paths if str(p).strip()]
    if not normalized:
        return False
    return all(_is_internal_path(p) for p in normalized)


def _has_explicit_player_marker(text):
    """判断提交标题是否带有显式玩家向标记（新增/改进/修复 或 feat/fix/perf）。"""
    if text.startswith(("新增：", "新增:", "改进：", "改进:", "修复：", "修复:")):
        return True
    m = PR_TITLE_RE.fullmatch(text)
    if m and m.group(1).lower() in ("feat", "fix", "perf"):
        return True
    return False


def classify_commit(subject, body="", files=None):
    """将单条提交说明分类为 (类别或 None, 清理后文本, 是否内部提交)。

    支持解析两种提交标题格式：
    1. Evo 原有中文提交："<模块>：<说明>"
    2. PR 标题 / Squash 合并："type(scope): <描述>"（feat/fix/perf/refactor 为玩家向，docs/test/ci/chore/build 归入内部忽略）
    GitHub 常规合并提交（Merge pull request #N from <author>/...）会优先读标题冒号后的说明，
    没有时自动读取正文第一行（即 GitHub 写入的 PR 标题）并提取作者署名（"（感谢 <author>）"）；
    两处都没有说明时才归入忽略注释提醒人工补写。
    若传入改动文件列表 files 且全部为内部路径、同时标题无显式玩家向标记，也自动归入内部提交。
    """
    raw = subject.strip()
    if not raw:
        return None, "", True
    if _is_internal_commit(raw):
        return None, raw, True

    credit = ""
    text = raw
    pr = PR_MERGE_RE.fullmatch(raw)
    if pr:
        pr_num, author, detail = pr.groups()
        if author and author != "Evo-Apex":
            credit = f"（感谢 {author}）"
        detail_text = (detail or "").strip() or _first_body_line(body)
        if not detail_text:
            return None, f"{DEFAULT_PR_PREFIX}PR #{pr_num}{credit}", True
        if _is_internal_commit(detail_text):
            return None, f"{detail_text}{credit}", True
        text = detail_text

    if files is not None and is_internal_paths(files) and not _has_explicit_player_marker(text):
        tagged = f"{text}{credit}" if credit and credit not in text else text
        return None, tagged, True

    explicit = None
    pr_title = PR_TITLE_RE.fullmatch(text)
    if pr_title:
        pr_type, _scope, pr_desc = pr_title.groups()
        pr_type_low = pr_type.lower()
        if pr_type_low in PR_INTERNAL_TYPES:
            return None, raw, True
        explicit = PR_TYPE_MAP[pr_type_low]
        text = pr_desc.strip()

    for prefix in ("新增", "改进", "修复"):
        if text.startswith(f"{prefix}：") or text.startswith(f"{prefix}:"):
            explicit = explicit or prefix
            text = text[len(prefix) + 1:].strip()
            break

    text = text.rstrip("。").strip()
    if credit and credit not in text:
        text = f"{text}{credit}"

    if explicit:
        category = explicit
    elif any(kw in text for kw in FIX_KEYWORDS):
        category = "修复"
    elif any(kw in text for kw in NEW_KEYWORDS):
        category = "新增"
    else:
        category = "改进"
    return category, text, False


def _validate_git_ref(ref, label):
    val = str(ref).strip()
    if not val or val.startswith("-") or any(ch.isspace() for ch in val):
        raise ChangelogError(f"非法的 git 引用（{label}）：{ref!r}")
    return val


def draft_notes(since=None, until="HEAD", repo=ROOT):
    """读取 git 提交并生成 release/更新内容.txt 格式草稿，返回 (草稿文本, 统计字典)。"""
    safe_until = _validate_git_ref(until, "--until")
    resolved_since = _validate_git_ref(since, "--since") if since is not None else latest_stable_tag(repo=repo)
    rev_range = f"{resolved_since}..{safe_until}" if resolved_since else safe_until
    out = _run_git(["log", "--name-only", "--format=%x1e%H%x1f%s%x1f%b%x1f", "--end-of-options", rev_range], repo=repo)

    buckets = {"新增": [], "改进": [], "修复": []}
    seen_player = {}  # 核心文案 -> (类别, 在 buckets[类别] 里的下标, 是否已带感谢署名)
    ignored = []
    total = 0
    for record in out.split("\x1e"):
        if not record.strip():
            continue
        head, sep, files_raw = record.rpartition("\x1f")
        if not sep:
            continue
        parts = head.split("\x1f", 2)
        if len(parts) < 2:
            continue
        subject = parts[1]
        body = parts[2] if len(parts) > 2 else ""
        changed_files = [line.strip() for line in files_raw.splitlines() if line.strip()]
        total += 1
        cat, text, is_internal = classify_commit(subject, body, files=changed_files)
        if is_internal:
            ignored.append(text)
        elif text:
            base = _strip_credit(text)
            has_credit = base != text
            if base in seen_player:
                prev_cat, prev_idx, prev_has_credit = seen_player[base]
                if has_credit and not prev_has_credit:
                    buckets[prev_cat][prev_idx] = f"{prev_cat}：{text}"
                    seen_player[base] = (prev_cat, prev_idx, True)
                continue
            seen_player[base] = (cat, len(buckets[cat]), has_credit)
            buckets[cat].append(f"{cat}：{text}")

    lines = [
        f"# 草稿来源：git log {rev_range}（共 {total} 条提交；请精简至 <=10 条，一句话写清玩家可见变化，结尾不加句号）"
    ]
    if total == 0 and resolved_since and not since:
        lines.append(f"# 提示：{until} 与最新正式标签 {resolved_since} 之间没有新提交（如需回看上一版可加 --since <旧标签>）")

    player_lines = buckets["新增"] + buckets["改进"] + buckets["修复"]
    if player_lines:
        lines.extend(player_lines)
    else:
        lines.append("# （没有识别出玩家向提交）")

    if ignored:
        lines.append("")
        lines.append("# 以下提交判定为内部/未部署或默认合并标题（已自动跳过，供核对）：")
        for item in ignored:
            if item.startswith(DEFAULT_PR_PREFIX):
                lines.append(f"# 忽略（默认合并标题，请按需人工补写）：{item[len(DEFAULT_PR_PREFIX):]}")
            else:
                lines.append(f"# 忽略（内部/未部署）：{item}")

    stats = {
        "since": resolved_since,
        "until": until,
        "total": total,
        "player": len(player_lines),
        "ignored": len(ignored),
    }
    return "\n".join(lines) + "\n", stats


def render_version_section(version, day_str, notes):
    """将版本、日期与条目列表渲染为 CHANGELOG.md 的一个版本段落。"""
    groups = changelog_groups(notes)
    if not groups:
        raise ChangelogError("没有可渲染的更新内容")
    lines = [f"## [{version}] - {day_str}", ""]
    for name, _, items in groups:
        lines.append(f"### {name}")
        for item in items:
            lines.append(f"- {item}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def parse_changelog(text):
    """解析 CHANGELOG.md，返回 (头部文本, [(version, day_str, body_text), ...], 结构问题列表)。"""
    lines = text.splitlines()
    preamble_lines = []
    sections = []
    problems = []

    current_ver = None
    current_day = None
    current_body = []

    for lineno, line in enumerate(lines, 1):
        if line.startswith("## "):
            m = SECTION_HEADING_RE.fullmatch(line)
            if not m:
                problems.append(f"第 {lineno} 行版本标题格式不对（应为 ## [X.Y.Z] - YYYY-MM-DD）：{line}")
                if current_ver is not None:
                    current_body.append(line)
                continue
            if current_ver is not None:
                sections.append((current_ver, current_day, "\n".join(current_body).strip()))
            current_ver, current_day = m.group(1), m.group(2)
            current_body = []
        elif current_ver is None:
            preamble_lines.append(line)
        else:
            current_body.append(line)

    if current_ver is not None:
        sections.append((current_ver, current_day, "\n".join(current_body).strip()))

    preamble = "\n".join(preamble_lines).strip()
    return preamble, sections, problems


def _extract_section_groups(body_text):
    """从单个 CHANGELOG 版本段落正文提取 [(组名, [条目...]), ...] 与结构问题。"""
    groups = []
    problems = []
    cur_name = None
    cur_items = []

    for line in body_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        sub = SUBHEADING_RE.fullmatch(stripped)
        if sub:
            if cur_name is not None:
                if not cur_items:
                    problems.append(f"小节 ### {cur_name} 下面没有条目")
                groups.append((cur_name, cur_items))
            cur_name = sub.group(1)
            if cur_name not in GROUP_NAMES:
                problems.append(f"未知分组标题 ### {cur_name}（只允许 {' / '.join(GROUP_NAMES)}）")
            cur_items = []
        elif stripped.startswith("- "):
            if cur_name is None:
                problems.append(f"条目缺少分组标题（### 新增/改进/修复/其他）：{stripped}")
            else:
                cur_items.append(stripped[2:].strip())
        else:
            problems.append(f"无法识别的行：{stripped}")

    if cur_name is not None:
        if not cur_items:
            problems.append(f"小节 ### {cur_name} 下面没有条目")
        groups.append((cur_name, cur_items))
    if not groups:
        problems.append("版本段落里没有任何分组条目")
    return groups, problems


def sync_changelog(
    version=None,
    day=None,
    notes_path=NOTES_FILE,
    changelog_path=CHANGELOG_FILE,
):
    """将 release/更新内容.txt 幂等同步进 CHANGELOG.md。返回 (状态码字符串, 写入路径或 None)。

    状态码：'skipped_beta' / 'unchanged' / 'updated'
    不传 day 且该版本条目未变化时保留原有日期，避免跨天重跑无故改脏已提交文件。
    """
    ver = str(APP_VERSION if version is None else version).strip()
    if update_check.is_test_version(ver):
        return "skipped_beta", None
    if not STABLE_TAG_RE.fullmatch(f"v{ver}"):
        raise ChangelogError(f"版本号格式不对（应为 X.Y.Z）：{ver}")

    notes = parse_notes_file(notes_path)
    problems = validate_notes(notes)
    if problems:
        raise ChangelogError("更新内容校验失败：\n- " + "\n- ".join(problems))

    changelog_path = Path(changelog_path)
    if changelog_path.is_file():
        old_text = changelog_path.read_text(encoding="utf-8-sig")
        _, sections, parse_problems = parse_changelog(old_text)
        if parse_problems:
            raise ChangelogError("现有 CHANGELOG.md 结构有误：\n- " + "\n- ".join(parse_problems))
    else:
        old_text = ""
        sections = []

    preamble = CHANGELOG_HEADER.strip()

    existing = next(((d, b) for v, d, b in sections if v == ver), None)
    default_day = date.today().isoformat() if day is None else date.fromisoformat(str(day).strip()).isoformat()
    rendered = render_version_section(ver, default_day, notes).strip()
    _, _, new_body = rendered.partition("\n\n")
    new_body = new_body.strip()

    if day is None and existing is not None and existing[1].strip() == new_body:
        day_str = existing[0]
    else:
        day_str = default_day

    # 幂等替换或插入，并按版本号从新到旧排序
    kept = [(v, d, b) for v, d, b in sections if v != ver]
    kept.append((ver, day_str, new_body))
    kept.sort(key=lambda item: update_check.version_tuple(item[0]) or (0, 0, 0, 0, 0), reverse=True)

    parts = [preamble, ""]
    for v, d, b in kept:
        parts.append(f"## [{v}] - {d}")
        parts.append("")
        parts.append(b)
        parts.append("")
    new_text = "\n".join(parts).rstrip() + "\n"

    if new_text == old_text:
        return "unchanged", changelog_path
    _atomic_write_text(changelog_path, new_text)
    return "updated", changelog_path


def _truncate_note(text, max_len=MAX_NOTE_LEN):
    """将单条更新内容安全截短至 max_len 字以内。"""
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def auto_changelog(
    version=None,
    day=None,
    since=None,
    until="HEAD",
    notes_path=NOTES_FILE,
    changelog_path=CHANGELOG_FILE,
    repo=ROOT,
    force=False,
):
    """一步从 git 提交起草更新内容（自动截断至 <=10 条、单条 <=200 字）并同步进 CHANGELOG.md。

    返回 (status, stats, written_count, overflow_count)。
    """
    notes_path = Path(notes_path)
    changelog_path = Path(changelog_path)
    ver = str(APP_VERSION if version is None else version).strip()
    is_beta = update_check.is_test_version(ver)
    if not is_beta and not STABLE_TAG_RE.fullmatch(f"v{ver}"):
        raise ChangelogError(f"版本号格式不对（应为 X.Y.Z）：{ver}")
    if day is not None:
        date.fromisoformat(str(day).strip())
    if not is_beta and changelog_path.is_file():
        _, _, parse_problems = parse_changelog(changelog_path.read_text(encoding="utf-8-sig"))
        if parse_problems:
            raise ChangelogError("现有 CHANGELOG.md 结构有误：\n- " + "\n- ".join(parse_problems))

    draft_text, stats = draft_notes(since=since, until=until, repo=repo)
    candidates = [_truncate_note(line) for line in parse_notes(draft_text)]
    if not candidates:
        raise ChangelogError("没有可写入的玩家向提交")

    if notes_path.exists() and not force:
        raise ChangelogError(f"{notes_path} 已存在；请先人工审核或加 --force 覆盖")

    kept = candidates[:MAX_NOTES]
    overflow = candidates[MAX_NOTES:]

    draft_lines = draft_text.splitlines()
    header_comments = [line for line in draft_lines if line.startswith("# 草稿来源：")]
    ignored_comments = [
        line for line in draft_lines
        if line.startswith(("# 以下提交判定为", "# 忽略（"))
    ]

    out_lines = [NOTES_HEADER.rstrip("\n")]
    out_lines.extend(header_comments)
    out_lines.extend(kept)
    if overflow:
        out_lines.append("")
        out_lines.append("# 超出 10 条上限（已跳过）：")
        out_lines.extend(f"# 跳过：{item}" for item in overflow)
    if ignored_comments:
        out_lines.append("")
        out_lines.extend(ignored_comments)

    _atomic_write_text(notes_path, "\n".join(out_lines) + "\n")

    status, _ = sync_changelog(
        version=version,
        day=day,
        notes_path=notes_path,
        changelog_path=changelog_path,
    )
    return status, stats, len(kept), len(overflow)


def date_warnings(version=None, changelog_path=CHANGELOG_FILE, today=None):
    """发版前提醒（不阻断）：CHANGELOG.md 里当前正式版的日期不是今天时，提示先用 --sync --date 改好再提交。"""
    ver = str(APP_VERSION if version is None else version).strip()
    changelog_path = Path(changelog_path)
    if update_check.is_test_version(ver) or not changelog_path.is_file():
        return []
    day = (today or date.today()).isoformat()
    m = re.search(rf"^## \[{re.escape(ver)}\] - (\d{{4}}-\d{{2}}-\d{{2}})\s*$",
                  changelog_path.read_text(encoding="utf-8-sig"), re.MULTILINE)
    if m and m.group(1) != day:
        return [f"CHANGELOG.md 里 {ver} 的日期是 {m.group(1)}，不是今天 {day}："
                f"要今天发布就先运行 python tools/changelog.py --sync --date {day}，提交以后再打包"]
    return []


def check_all(
    notes_path=NOTES_FILE,
    changelog_path=CHANGELOG_FILE,
    version=None,
    strict_version=False,
):
    """检查 release/更新内容.txt 与 CHANGELOG.md 的格式与一致性，返回问题列表（空列表表示通过）。"""
    problems = []
    notes = None
    try:
        notes = parse_notes_file(notes_path)
        problems.extend(validate_notes(notes))
    except ChangelogError as e:
        problems.append(str(e))

    changelog_path = Path(changelog_path)
    ver = str(APP_VERSION if version is None else version).strip()
    is_beta = update_check.is_test_version(ver)

    sections_by_ver = {}
    if not changelog_path.is_file():
        if strict_version and not is_beta:
            problems.append(f"缺少 {changelog_path.name}：请运行 python tools/changelog.py --sync")
        return problems

    text = changelog_path.read_text(encoding="utf-8-sig")
    _, sections, parse_problems = parse_changelog(text)
    problems.extend(parse_problems)

    prev_key = None
    for sec_ver, sec_day, sec_body in sections:
        if update_check.is_test_version(sec_ver):
            problems.append(f"CHANGELOG.md 不应包含测试版 {sec_ver}")
        try:
            date.fromisoformat(sec_day)
        except ValueError:
            problems.append(f"CHANGELOG.md 中 {sec_ver} 的日期无效：{sec_day}")
        key = update_check.version_tuple(sec_ver)
        if key is None:
            problems.append(f"CHANGELOG.md 中版本号无效：{sec_ver}")
        else:
            if prev_key is not None and key >= prev_key:
                problems.append(f"CHANGELOG.md 版本顺序应从新到旧且不重复（在 {sec_ver} 处异常）")
            prev_key = key
        if sec_ver in sections_by_ver:
            problems.append(f"CHANGELOG.md 存在重复版本：{sec_ver}")
        groups, sec_problems = _extract_section_groups(sec_body)
        for p in sec_problems:
            problems.append(f"[{sec_ver}] {p}")
        sections_by_ver[sec_ver] = groups

    if strict_version and not is_beta:
        if ver not in sections_by_ver:
            problems.append(
                f"CHANGELOG.md 缺少当前版本 {ver}：请运行 python tools/changelog.py --sync"
            )
        elif notes is not None and not validate_notes(notes):
            expected = [(name, items) for name, _, items in changelog_groups(notes)]
            actual = sections_by_ver[ver]
            if actual != expected:
                problems.append(
                    f"CHANGELOG.md 中的 {ver} 与 {Path(notes_path).name} 不一致：请运行 python tools/changelog.py --sync"
                )
    return problems


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Evo 更新日志（CHANGELOG.md / release/更新内容.txt）生成、同步与校验")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--draft", action="store_true", help="从 git 提交记录起草 release/更新内容.txt")
    mode.add_argument("--sync", action="store_true", help="将 release/更新内容.txt 幂等同步到 CHANGELOG.md")
    mode.add_argument("--auto", action="store_true", help="一步自动从 git 提交起草更新内容并同步到 CHANGELOG.md")
    mode.add_argument("--check", action="store_true", help="校验 release/更新内容.txt 与 CHANGELOG.md 格式和一致性")

    parser.add_argument("--since", help="--draft/--auto 用：起始 git 引用（默认最新正式版标签 vX.Y.Z）")
    parser.add_argument("--until", default="HEAD", help="--draft/--auto 用：结束 git 引用（默认 HEAD）")
    parser.add_argument("--write", action="store_true", help="--draft 用：写入 release/更新内容.txt")
    parser.add_argument("--force", action="store_true", help="--draft --write/--auto 用：允许覆盖已有内容")

    parser.add_argument("--version", help="--sync/--auto/--check 用：版本号（默认 code/storage.py 的 APP_VERSION）")
    parser.add_argument("--date", help="--sync/--auto 用：发布日期 YYYY-MM-DD（默认今天）")
    parser.add_argument("--notes", type=Path, default=NOTES_FILE, help="更新内容文件路径（默认 release/更新内容.txt）")
    parser.add_argument("--output", "--changelog", dest="changelog", type=Path, default=CHANGELOG_FILE,
                        help="CHANGELOG.md 路径（默认根目录 CHANGELOG.md）")
    parser.add_argument("--strict-version", action="store_true",
                        help="--check 用：强制要求 CHANGELOG.md 已包含当前正式版本并与更新内容一致")

    args = parser.parse_args(argv)

    try:
        if args.draft:
            text, stats = draft_notes(since=args.since, until=args.until, repo=ROOT)
            if args.write:
                if args.notes.exists() and not args.force:
                    raise ChangelogError(
                        f"{args.notes} 已存在；请先人工审核或加 --force 覆盖（默认只打印到屏幕）"
                    )
                _atomic_write_text(args.notes, NOTES_HEADER + text)
                print(
                    f"已写入 {args.notes}（扫描 {stats['total']} 条提交："
                    f"玩家向 {stats['player']} 条，忽略 {stats['ignored']} 条）"
                )
            else:
                print(text, end="")
            return 0

        if args.sync:
            ver = args.version or APP_VERSION
            if Path(args.notes).is_file():
                for w in note_warnings(parse_notes_file(args.notes)):
                    print(f"⚠ {w}")
            status, out_path = sync_changelog(
                version=ver,
                day=args.date,
                notes_path=args.notes,
                changelog_path=args.changelog,
            )
            if status == "skipped_beta":
                print(f"⏭ 跳过：{ver} 是测试版，不写入 CHANGELOG.md")
            elif status == "unchanged":
                print(f"✅ {out_path} 已经是 {ver} 的最新内容，无需改动")
            else:
                print(f"✅ 已同步 {ver} 到 {out_path}")
            return 0

        if args.auto:
            ver = args.version or APP_VERSION
            status, stats, written_count, overflow_count = auto_changelog(
                version=ver,
                day=args.date,
                since=args.since,
                until=args.until,
                notes_path=args.notes,
                changelog_path=args.changelog,
                repo=ROOT,
                force=args.force,
            )
            overflow_msg = f"，超出上限跳过 {overflow_count} 条" if overflow_count else ""
            if status == "skipped_beta":
                sync_msg = f"；{ver} 是测试版，跳过写入 {args.changelog}"
            elif status == "unchanged":
                sync_msg = f"；{args.changelog} 已是 {ver} 最新内容"
            else:
                sync_msg = f"，并同步 {ver} 到 {args.changelog}"
            print(
                f"✅ 已自动生成 {args.notes}（写入 {written_count} 条{overflow_msg}，"
                f"扫描 {stats['total']} 条提交）{sync_msg}"
            )
            return 0

        if args.check:
            if Path(args.notes).is_file():
                for w in note_warnings(parse_notes_file(args.notes)):
                    print(f"⚠ {w}")
            for w in date_warnings(args.version, args.changelog):
                print(f"⚠ {w}")
            problems = check_all(
                notes_path=args.notes,
                changelog_path=args.changelog,
                version=args.version,
                strict_version=args.strict_version,
            )
            if problems:
                for p in problems:
                    print(f"❌ {p}")
                return 1
            mode_text = "（含当前版本严格一致）" if args.strict_version else ""
            print(f"✅ 更新日志校验通过{mode_text}")
            return 0
    except (ChangelogError, ValueError) as e:
        print(f"❌ {e}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
