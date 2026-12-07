"""公告卡片（2026-12-07 用户定的，取代窗口顶部的公告提示条）：打开 Evo 窗口时弹出一张大卡片，左边两栏「公告」「更新日志」。
页面在 panel/templates/_notice_center.html，样子见 docs/面板.md「公告卡片」。这里只管"弹不弹、先开哪一栏、记住什么"，不联网。

什么时候弹（用户定的）：
- 托盘新开一个窗口时（托盘菜单"打开 Evo"、单击托盘图标、再次双击 Evo、启动 Evo）：evo_app.PanelServer 调 request_open，
  窗口打开后画的第一页把它取走（take_open_request）。点任务栏、窗口已经开着时调到前面，不弹。开机自启只待在托盘，也不弹
- 玩家点过"在新版本更新之前保持关闭"：这一版里不再弹，Evo 换了版本恢复；但来了还没看过的重要公告照样弹（打开在"公告"）
- 新玩家第一次打开 Evo 不弹：先回答页面顶部那几个提问，下一次打开再弹
先开哪一栏：有没看过的重要公告 → 公告；刚换了版本（这一版的更新日志还没在卡片里看过）→ 更新日志；别的时候 → 公告。
在卡片里看过的公告不再标"新"（notice_check.mark_seen），看过这一版的更新日志以后"更新日志"不再标"新"。

更新日志读 CHANGELOG.md（打包时放进安装包，tools/evo.spec），所有版本、新的在上面，不联网也能看。

用到的设置（app_settings，存在数据文件夹的 settings.json）：
- notice_center_closed：点"在新版本更新之前保持关闭"时的版本号；不是现在这一版就当没点过
- notice_center_log_seen：在卡片里看过哪一版的更新日志
"""

import re
import threading
from functools import lru_cache

import app_settings
import notice_check
from paths import APP_DIR
from storage import APP_VERSION

CHANGELOG_PATH = APP_DIR / "CHANGELOG.md"
CLOSED_KEY, LOG_SEEN_KEY = "notice_center_closed", "notice_center_log_seen"
GROUP_KINDS = {"新增": "add", "改进": "imp", "修复": "fix"}  # 更新日志里的分类 → 卡片上的颜色；别的分类（"其他"）同"改进"

_open_request = threading.Event()


def request_open():
    """托盘新开了一个 Evo 窗口：窗口画的第一页弹出公告卡片（弹不弹再看 should_open）。"""
    _open_request.set()


def take_open_request():
    """这一页是不是新开窗口以后画的第一页（取走以后就没了，换页面不再弹）。"""
    if _open_request.is_set():
        _open_request.clear()
        return True
    return False


def notice_date(nid):
    """公告 id 是发布时间（"20261102-1530"）时，卡片上写"11-02"；别的写法不写日期。"""
    m = re.match(r"\d{4}(\d\d)(\d\d)-\d{4}", nid)
    return f"{m.group(1)}-{m.group(2)}" if m else None


def changelog(path=None):
    """CHANGELOG.md 里的各个版本，新的在前：[{"version", "date", "groups": [{"name", "kind", "items"}]}]。读不到是空列表。"""
    path = path or CHANGELOG_PATH
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return []
    return _parse(str(path), stamp)


@lru_cache(maxsize=4)
def _parse(path, _stamp):
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    versions, group = [], None
    for line in lines:
        head = re.match(r"##\s+\[([^\]]+)\]\s*(?:-\s*(\S+))?", line)
        if head:
            versions.append({"version": head.group(1).strip(), "date": head.group(2), "groups": []})
            group = None
        elif versions and line.startswith("### "):
            name = line[4:].strip()
            group = {"name": name, "kind": GROUP_KINDS.get(name, "imp"), "items": []}
            versions[-1]["groups"].append(group)
        elif group is not None and line.startswith("- "):
            group["items"].append(line[2:].strip())
    return [v for v in versions if any(g["items"] for g in v["groups"])]


def _first_time():
    """新玩家第一次打开 Evo：还没回答过"要不要自动检查新版本"，也没看过公告卡片。记下这一版的更新日志算看过
    （新装的不算"刚更新"），下次打开就照常弹。"""
    if app_settings.get(LOG_SEEN_KEY) is None and app_settings.get("update_auto") is None:
        app_settings.set_value(LOG_SEEN_KEY, APP_VERSION)
        return True
    return False


def view(new_window=False):
    """公告卡片要的东西（base.html 每一页都放着卡片，new_window 为真且该弹时一打开就弹）。"""
    first = new_window and _first_time()
    seen = notice_check.seen()
    notices = [dict(n, new=n["id"] not in seen, date=notice_date(n["id"])) for n in notice_check.visible()]
    important = any(n["new"] and n["level"] == "important" for n in notices)
    log_new = app_settings.get(LOG_SEEN_KEY) != APP_VERSION
    closed = app_settings.get(CLOSED_KEY) == APP_VERSION
    return {
        "open": new_window and not first and (important or not closed),
        "tab": "log" if log_new and not important else "notice",
        "enabled": notice_check.enabled(),
        "notices": notices,
        "new_count": sum(n["new"] for n in notices),
        "log_new": log_new,
        "closed": closed,
        "version": APP_VERSION,
    }


def mark_log_seen():
    app_settings.set_value(LOG_SEEN_KEY, APP_VERSION)


def set_closed(keep):
    """底下的"在新版本更新之前保持关闭"：勾上记下这一版，取消就清掉。"""
    app_settings.set_value(CLOSED_KEY, APP_VERSION if keep else None)
