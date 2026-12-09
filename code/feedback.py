"""Evo 窗口「反馈」页的联网部分（2026-11-30 用户决定）：反馈版，玩家发反馈、顶、举报，所有 Evo 玩家都看得到。

- 服务器：统计服务器 https://stats.evotracker.cn 的 /v1/feedback（server/stats/feedback.js，格式、限制见那里）。
  开发者在 Evo 后台 team.evotracker.cn 的「反馈」页回复、改状态、删帖（server/team/feedback.js）
- 什么时候联网：只在玩家打开「反馈」页、在那一页上点了发帖 / 顶 / 举报 / 删的时候（面板进程，panel_feedback.py），
  托盘、记录程序不联网。连不上时页面上写清楚。**不走国内备用线路**（net_route：要用派圈助手的云环境和额度，没和合作者商量过）
- 和匿名统计无关：没开匿名统计也能用。用自己的"反馈编号"（FID_KEY，第一次打开这一页时随机生成，存在 settings.json），
  不用匿名统计的编号：那样公开的帖子能和统计数据对上。服务器只存它的 SHA-256
- 本机记着：顶过哪几条（VOTED_KEY）、哪几条是自己发的（MINE_KEY）、举报过哪几条（REPORTED_KEY），最多各 MAX_LOCAL 条。
  服务器的列表大家都一样（所以能缓存），"我顶过""我发的"靠这几个在本机标出来
- 列表在内存里存 CACHE_SECONDS 秒（反复切页面不重下）；发帖、顶、举报、删以后马上作废
- 发 bug 附日志：页面先用设置页「发送日志」那条路（send_logs.send，/settings/send-logs）把日志发了拿到短码，再带着短码发帖。
  短码只有开发者在后台看得到，不公开。设置页另有一个「导出日志文件」只存到桌面、不上传（send_logs.save，/settings/save-logs），和发帖无关
- 选填的 QQ 号（2026-11-30 用户要的）：开发者要问细节时加玩家。和日志短码一样不公开，只有后台的管理员和编辑看得到；本机不记

自己试：python code/feedback.py            → 打印线上的列表（EVO_STATS_URL 可以换成本机的测试服务器，如 wrangler dev 的 http://127.0.0.1:8787）
"""

import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.request

import app_settings
import net_route
import storage
import telemetry

log = logging.getLogger("evo")

PATH = "/v1/feedback"
FID_KEY = "feedback_id"
VOTED_KEY = "feedback_voted"
MINE_KEY = "feedback_mine"
REPORTED_KEY = "feedback_reported"
MAX_LOCAL = 1000
TIMEOUT = 15  # 秒：国内有的网络到 Cloudflare 绕得远（和匿名统计一样）
CACHE_SECONDS = 30
MAX_REPLY = 2 * 1024 * 1024
# 和服务器一样（server/stats/feedback.js）：页面上先查一遍，少跑一趟
KINDS = {"bug": "问题", "idea": "想要的功能", "other": "其他"}
STATUSES = {"open": "待处理", "doing": "处理中", "done": "已解决", "wontfix": "不做了", "duplicate": "重复"}
TITLE_MIN, TITLE_MAX, BODY_MAX = 4, 40, 1000
# 服务器回的代号 → 给玩家看的话
ERRORS = {
    "title_short": f"标题至少 {TITLE_MIN} 个字",
    "title_long": f"标题最多 {TITLE_MAX} 个字",
    "body_long": f"内容最多 {BODY_MAX} 个字",
    "too_many": "发得太快了，过一分钟再试",
    "daily": "一台电脑一天最多发 5 条，明天再来吧",
    "busy": "今天大家发得太多了，明天再试",
    "gone": "这条反馈已经没有了（可能刚被删了）",
    "not_yours": "只能删自己发的",
    "bad_request": "服务器没看懂（Evo 可能太旧了，更新一下再试）",
    "contact_bad": "QQ 号要写 5–12 位数字",
}
BLOCKED = {
    "words": "里面有不允许发的词，改一改再发",
    "link": "不能带网址（evotracker.cn 和 GitHub 的可以）",
    "contact": "不要写 QQ 号、手机号这类联系方式：发出去所有人都看得到。很长的一串数字也会被当成联系方式",
}
FID = re.compile(r"[0-9a-f]{32}")
QQ = re.compile(r"[1-9][0-9]{4,11}")  # 选填的 QQ 号（同服务器的 QQ）
CODE = re.compile(r"[A-HJ-KM-NP-Z2-9]{6}")  # 日志短码（同 server/stats/logs.js 的 CODE_CHARS）
_lock = threading.Lock()  # 页面的几个请求可能同时来：本机记的几张单子一次只让一个改
_cache = {"at": 0.0, "posts": None}


class FeedbackError(Exception):
    """没成功（说的是给玩家看的原因）。offline：连不上服务器（页面上给"再试一次"和 QQ 群）。"""

    def __init__(self, text, offline=False):
        super().__init__(text)
        self.offline = offline


# ---------- 本机记的 ----------

def feedback_id():
    """反馈编号：第一次用到时随机生成，之后一直用这个（不是匿名统计的编号）。"""
    value = app_settings.get(FID_KEY)
    if not (isinstance(value, str) and FID.fullmatch(value)):
        value = secrets.token_hex(16)
        app_settings.set_value(FID_KEY, value)
    return value


def _numbers(key):
    value = app_settings.get(key)
    return [n for n in value if isinstance(n, int) and n > 0] if isinstance(value, list) else []


def _remember(key, n, on=True):
    """在本机的单子里加上 / 去掉一个编号（新的在后面，超过 MAX_LOCAL 去掉最早的）。"""
    with _lock:
        items = [x for x in _numbers(key) if x != n]
        if on:
            items.append(n)
        app_settings.set_value(key, items[-MAX_LOCAL:])


def local_state():
    return {"voted": _numbers(VOTED_KEY), "mine": _numbers(MINE_KEY), "reported": _numbers(REPORTED_KEY)}


# ---------- 联网 ----------

def _call(method, path, body=None, timeout=TIMEOUT):
    """发一个请求，返回服务器回的 JSON；没成功抛 FeedbackError。"""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"User-Agent": f"Evo/{storage.APP_VERSION}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(telemetry.STATS_URL + path, data=data, method=method, headers=headers)
    try:
        with net_route.urlopen(request, timeout=timeout) as response:
            reply = json.loads(response.read(MAX_REPLY).decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            reply = json.loads(e.read(MAX_REPLY).decode("utf-8"))
        except (OSError, ValueError):
            reply = {}
        raise FeedbackError(_explain(reply if isinstance(reply, dict) else {}, e.code)) from e
    except OSError as e:
        raise FeedbackError(f"连不上 evotracker.cn（{net_route.describe(e)}）", offline=True) from e
    except ValueError as e:
        raise FeedbackError("服务器的回答格式不对") from e
    if not isinstance(reply, dict):
        raise FeedbackError("服务器的回答格式不对")
    return reply


def _explain(reply, status):
    code = reply.get("error")
    if code == "blocked":
        return BLOCKED.get(reply.get("reason"), "这条不能发：里面有不允许的内容")
    if code in ERRORS:
        return ERRORS[code]
    if status == 429:
        return ERRORS["too_many"]
    return f"服务器出错了（HTTP {status}），过一会儿再试"


def _clean_post(p):
    """服务器给的一条 → 页面用的（格式不对的项去掉，免得页面出错）。"""
    if not isinstance(p, dict) or not isinstance(p.get("n"), int) or not isinstance(p.get("title"), str):
        return None
    text = lambda v, n=2000: v[:n] if isinstance(v, str) else None  # noqa: E731
    return {"n": p["n"], "kind": p.get("kind") if p.get("kind") in KINDS else "other", "title": p["title"][:TITLE_MAX],
            "body": text(p.get("body")) or "", "version": text(p.get("version"), 20), "at": text(p.get("at"), 40),
            "status": p.get("status") if p.get("status") in STATUSES else "open",
            "dup": p.get("dup") if isinstance(p.get("dup"), int) else None,
            "votes": p.get("votes") if isinstance(p.get("votes"), int) else 0,
            "reply": text(p.get("reply")), "reply_by": text(p.get("reply_by"), 40), "replied_at": text(p.get("replied_at"), 40)}


def posts(force=False):
    """反馈列表（[每条]，从新到旧）；CACHE_SECONDS 秒内不重下（force 照样重下）。没成功抛 FeedbackError。"""
    if not force and _cache["posts"] is not None and time.monotonic() - _cache["at"] < CACHE_SECONDS:
        return _cache["posts"]
    reply = _call("GET", PATH)
    items = reply.get("posts")
    if not isinstance(items, list):
        raise FeedbackError("服务器的回答格式不对")
    cleaned = [p for p in map(_clean_post, items) if p is not None]
    _cache.update(at=time.monotonic(), posts=cleaned)
    return cleaned


def forget_cache():
    _cache.update(at=0.0, posts=None)


def view(force=False):
    """页面要的：{"ok": True, "posts", "voted", "mine", "reported"}；没成功 {"ok": False, "error", "offline"}。"""
    try:
        items = posts(force)
    except FeedbackError as e:
        log.info("反馈版：列表没取到（%s）", e)
        return {"ok": False, "error": str(e), "offline": e.offline}
    return {"ok": True, "posts": items, **local_state()}


def check_post(kind, title, body, contact=""):
    """发帖前在本机查一遍：返回 (kind, title, body, contact)；不行抛 FeedbackError。标题里的换行、连着的空格并成一个空格。"""
    if kind not in KINDS:
        raise FeedbackError("先选一个类型")
    title = re.sub(r"\s+", " ", title or "").strip()
    body = (body or "").replace("\r\n", "\n").strip()
    if len(title) < TITLE_MIN:
        raise FeedbackError(ERRORS["title_short"])
    if len(title) > TITLE_MAX:
        raise FeedbackError(ERRORS["title_long"])
    if len(body) > BODY_MAX:
        raise FeedbackError(ERRORS["body_long"])
    contact = re.sub(r"\s+", "", contact or "")
    if contact and not QQ.fullmatch(contact):
        raise FeedbackError(ERRORS["contact_bad"])
    return kind, title, body, contact


def create(kind, title, body, log_code=None, contact=""):
    """发一条：返回 {"ok": True, "post": 编号, "log": 带上了日志没有}；没成功 {"ok": False, "error", "offline"}。
    contact：选填的 QQ 号（不公开）。"""
    try:
        kind, title, body, contact = check_post(kind, title, body, contact)
        payload = {"id": feedback_id(), "kind": kind, "title": title, "body": body, "version": storage.APP_VERSION}
        if contact:
            payload["contact"] = contact
        if log_code and CODE.fullmatch(log_code):
            payload["log"] = log_code
        reply = _call("POST", PATH, payload)
        n = reply.get("post")
        if reply.get("ok") is not True or not isinstance(n, int):
            raise FeedbackError("服务器没有收下")
    except FeedbackError as e:
        log.info("反馈版：没发出去（%s）", e)
        return {"ok": False, "error": str(e), "offline": e.offline}
    _remember(MINE_KEY, n)
    _remember(VOTED_KEY, n)  # 发帖人自己算一票（服务器那边也是）
    forget_cache()
    log.info("反馈版：发了第 %d 条（%s%s%s）", n, KINDS[kind], "，带了日志" if reply.get("log") else "", "，留了 QQ 号" if contact else "")
    return {"ok": True, "post": n, "log": bool(reply.get("log"))}


def _action(path, body, done):
    try:
        reply = _call("POST", PATH + path, {"id": feedback_id(), **body})
        if reply.get("ok") is not True:
            raise FeedbackError("服务器没有收下")
    except FeedbackError as e:
        if str(e) == ERRORS["gone"]:
            forget_cache()
        return {"ok": False, "error": str(e), "offline": e.offline}
    done(reply)
    forget_cache()
    return {"ok": True, **{k: v for k, v in reply.items() if k in ("votes", "on")}}


def vote(n, on=True):
    """顶 / 取消：返回 {"ok": True, "votes": 现在几票, "on"}；没成功 {"ok": False, "error"}。"""
    return _action("/vote", {"post": n, "on": bool(on)}, lambda reply: _remember(VOTED_KEY, n, bool(on)))


def report(n):
    """举报：返回 {"ok": True}；没成功 {"ok": False, "error"}。"""
    def done(_reply):
        _remember(REPORTED_KEY, n)
        log.info("反馈版：举报了第 %d 条", n)
    return _action("/report", {"post": n}, done)


def delete(n):
    """删掉自己发的：返回 {"ok": True}；没成功 {"ok": False, "error"}。"""
    def done(_reply):
        _remember(MINE_KEY, n, False)
        _remember(VOTED_KEY, n, False)
        log.info("反馈版：删了自己发的第 %d 条", n)
    return _action("/delete", {"post": n}, done)


def main():
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    print(f"服务器：{telemetry.STATS_URL}{PATH}")
    try:
        items = posts(force=True)
    except FeedbackError as e:
        print(f"没取到：{e}")
        return
    print(f"共 {len(items)} 条")
    for p in items[:30]:
        print(f"  #{p['n']} [{KINDS[p['kind']]} · {STATUSES[p['status']]}] ▲{p['votes']} {p['title']}")


if __name__ == "__main__":
    main()
