"""电竞页「推荐主播」的联网部分（2026-12-08，反馈版 #136，用户定的）：玩家推荐一个直播间，赛管在后台审。

- 入口：电竞页「正在进行」标题那行右边（"赛事管理员"左边）的"推荐主播"，主播的看直播页右边名单最下面一行"没找到你的爱播？点击这里推荐主播"，
  点了是同一个弹窗（_esports_recommend.html），填直播间地址、选手还是主播、平台、推荐理由（最多 REASON_MAX 个字）
- 服务器：统计服务器 https://stats.evotracker.cn 的 /v1/recommend（server/stats/recommend.js，格式、限制见那里）。
  赛管在 Evo 后台 team.evotracker.cn 的「主播推荐」页审：通过的加进选手库或主播名单，发布以后电竞页才有
- 不用登录：和反馈版一样用"反馈编号"（feedback.feedback_id，服务器只存它的 SHA-256）。玩家看不到审核结果（用户定的），
  本机不记推荐过什么
- 什么时候联网：只在玩家点了"提交"时（面板进程，panel_esports.py 的 POST /esports/recommend）。和反馈版一样走 net_route
  （stats.evotracker.cn 整个有香港备用线路），不走国内备用线路
- 地址：玩家可以直接粘贴 App 里"分享"复制的一段话，这里挑出里面的网址（find_link）；平台按网址认（HOSTS，和服务器一样），
  页面上先选好，玩家可以改，改得和网址对不上时服务器不收

自己试：python code/recommend.py 地址 → 打印认出来的网址和平台（不联网）
"""

import json
import logging
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

import feedback
import live_status
import net_route
import storage
import telemetry

log = logging.getLogger("evo")

PATH = "/v1/recommend"
TIMEOUT = 15  # 秒：同反馈版
MAX_REPLY = 64 * 1024
KINDS = {"player": "选手", "streamer": "主播"}
REASON_MAX = 100
URL_MAX = 300
# 每个平台认哪些网站（同 server/stats/recommend.js 的 HOSTS）：exact 只认这几个主机名，domain 连子域名一起认
HOSTS = {
    "douyu": {"domain": ["douyu.com"]},
    "huya": {"domain": ["huya.com"]},
    "bilibili": {"exact": ["live.bilibili.com", "www.bilibili.com", "bilibili.com", "b23.tv"]},
    "douyin": {"exact": ["live.douyin.com", "www.douyin.com", "v.douyin.com"]},
    "twitch": {"exact": ["www.twitch.tv", "twitch.tv", "m.twitch.tv", "player.twitch.tv"]},
}
LINK = re.compile(r"https?://[^\s\"'<>，。！？、；：（）【】《》「」]+", re.IGNORECASE)
BARE = re.compile(r"(?<![\w.])(?:[a-z0-9-]+\.)+(?:com|tv)(?:/[^\s\"'<>，。！？、；：（）【】《》「」]*)?", re.IGNORECASE)
TRAILING = ".,;:!?)]}…"

# 服务器回的代号 → 给玩家看的话；field 是写在哪一格下面（url / platform / reason），不写的放在按钮上面
ERRORS = {
    "bad_url": ("url", "认不出这个地址：要斗鱼、虎牙、B站、抖音或 Twitch 的直播间地址"),
    "reason_empty": ("reason", "写一句推荐理由"),
    "reason_long": ("reason", f"推荐理由最多 {REASON_MAX} 个字"),
    "too_many": (None, "提交得太快了，过一分钟再试"),
    "daily": (None, "一台电脑一天最多推荐 5 次，明天再来吧"),
    "busy": (None, "今天大家推荐得太多了，明天再试"),
    "bad_request": (None, "服务器没看懂（Evo 可能太旧了，更新一下再试）"),
}
BLOCKED = {"words": "推荐理由里有不允许的词，改一改再提交", "link": "推荐理由里不能带网址"}


class RecommendError(Exception):
    """没成功。field：写在哪一格下面（None 是整张表）；offline：连不上服务器。"""

    def __init__(self, text, field=None, offline=False):
        super().__init__(text)
        self.field = field
        self.offline = offline


def _error(code):
    field, text = ERRORS[code]
    return RecommendError(text, field)


def find_link(text):
    """玩家粘贴的一段字（网址，或 App 分享复制的"…快来看！https://v.douyin.com/xxxx/ 复制此链接…"）→ 里面的网址；没有返回 None。
    没写 http 的（www.douyu.com/123）补上 https://。"""
    text = (text or "").strip()
    found = LINK.search(text)
    if found:
        link = found.group(0)
    else:
        bare = BARE.search(text)
        if not bare:
            return None
        link = "https://" + bare.group(0)
    link = link.rstrip(TRAILING)
    return link if len(link) <= URL_MAX else None


def link_platform(link):
    """网址是哪个平台的（douyu / huya / bilibili / douyin / twitch），别的网站返回 None。"""
    try:
        host = (urllib.parse.urlsplit(link).hostname or "").lower()
    except ValueError:
        return None
    for platform, rule in HOSTS.items():
        if host in rule.get("exact", ()) or any(host == d or host.endswith("." + d) for d in rule.get("domain", ())):
            return platform
    return None


def platform_name(key):
    return live_status.NAMES.get(key, key)


def check(text, kind, platform, reason):
    """先在本机查一遍（少跑一趟服务器）：返回 (网址, kind, platform, reason)，不对抛 RecommendError。"""
    link = find_link(text)
    if not link:
        raise RecommendError("贴一个直播间地址", "url") if not (text or "").strip() else _error("bad_url")
    found = link_platform(link)
    if not found:
        raise _error("bad_url")
    if kind not in KINDS:
        raise RecommendError("选一下是选手还是主播", "kind")
    if platform not in HOSTS:
        raise RecommendError("选一下在哪个平台直播", "platform")
    if platform != found:
        raise RecommendError(f"这是{platform_name(found)}的地址，平台选的是{platform_name(platform)}", "platform")
    reason = re.sub(r"\s+", " ", reason or "").strip()
    if not reason:
        raise _error("reason_empty")
    if len(reason) > REASON_MAX:
        raise _error("reason_long")
    return link, kind, platform, reason


def _explain(reply, status):
    code = reply.get("error")
    if code == "blocked":
        return RecommendError(BLOCKED.get(reply.get("reason"), "推荐理由里有不允许的内容"), "reason")
    if code == "platform_mismatch":
        found = reply.get("platform")
        return RecommendError(f"这是{platform_name(found)}的地址，平台要选{platform_name(found)}" if found in HOSTS
                              else "平台和地址对不上", "platform")
    if code in ERRORS:
        return _error(code)
    if status == 429:
        return _error("too_many")
    return RecommendError(f"服务器出错了（HTTP {status}），过一会儿再试")


def _post(payload):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"User-Agent": f"Evo/{storage.APP_VERSION}", "Accept": "application/json", "Content-Type": "application/json"}
    request = urllib.request.Request(telemetry.STATS_URL + PATH, data=data, method="POST", headers=headers)
    try:
        with net_route.urlopen(request, timeout=TIMEOUT) as response:
            reply = json.loads(response.read(MAX_REPLY).decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            reply = json.loads(e.read(MAX_REPLY).decode("utf-8"))
        except (OSError, ValueError):
            reply = {}
        raise _explain(reply if isinstance(reply, dict) else {}, e.code) from e
    except OSError as e:
        raise RecommendError(f"连不上 evotracker.cn（{net_route.describe(e)}）", offline=True) from e
    except ValueError as e:
        raise RecommendError("服务器的回答格式不对") from e
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        raise RecommendError("服务器没有收下")
    return reply


def create(text, kind, platform, reason):
    """推荐一个直播间：{"ok": True}；没成功 {"ok": False, "error", "field", "offline"}。"""
    try:
        link, kind, platform, reason = check(text, kind, platform, reason)
        reply = _post({"id": feedback.feedback_id(), "url": link, "platform": platform, "kind": kind, "reason": reason,
                       "version": storage.APP_VERSION})
    except RecommendError as e:
        log.info("推荐主播：没提交上（%s）", e)
        return {"ok": False, "error": str(e), "field": e.field, "offline": e.offline}
    log.info("推荐主播：提交了（%s，%s%s）", platform_name(platform), KINDS[kind], "，一天内推荐过这个地址" if reply.get("again") else "")
    return {"ok": True}


def main():
    for text in sys.argv[1:]:
        link = find_link(text)
        print(f"{text!r} → {link} {link_platform(link) if link else ''}")


if __name__ == "__main__":
    main()
