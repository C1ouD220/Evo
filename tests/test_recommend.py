"""推荐主播（recommend.py、panel_esports.py 的 /esports/recommend、_esports_recommend.html；2026-12-08，反馈版 #136）。不联网：统计服务器由本机的小服务器冒充。

- 认地址：直接贴的网址、App 分享复制的一段话、没写 http 的、后面跟着标点的；只认斗鱼、虎牙、B站、抖音、Twitch（和服务器的 HOSTS 一样）
- 本机先查：没贴地址、认不出的地址、平台和地址对不上、没写理由、理由太长、选手还是主播没选对：不发请求
- 发出去的是反馈编号（不是匿名统计的编号）、挑出来的网址、平台、选手还是主播、理由、版本号；服务器挡回来的说成给玩家看的话，写在对应的格子下面
- 连不上：说"连不上 evotracker.cn"；不走国内备用线路
- 页面：电竞页「正在进行」标题那行（"赛事管理员"左边）有"推荐主播"，主播的看直播页名单最下面一行"没找到你的爱播？点击这里推荐主播"，都打开同一个弹窗；
  赛事的看直播页没有；打开页面不联网；提交要口令
- 统计服务器那边的测试是 node server/stats/test_recommend.mjs，后台审核的是 node server/team/test.mjs

运行：python tests/test_recommend.py
"""

import http.server
import json
import os
import re
import tempfile
import threading
from datetime import datetime
from pathlib import Path

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import esports_data
import feedback
import net_route
import panel_app
import panel_esports
import recommend
import storage
import telemetry
from paths import APP_DIR as ROOT

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # (路径, JSON)
    reply = None  # (状态码, 回答)；None 用默认的 {"ok": true, "n": 1}

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"null")
        self.requests.append((self.path, body))
        status, answer = self.reply or (200, {"ok": True, "n": 1})
        data = (answer if isinstance(answer, str) else json.dumps(answer, ensure_ascii=False)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def link_checks():
    out = {}
    share = "【抖音】某某正在直播，来和我一起支持TA吧。复制下方链接，打开【抖音】，直接观看直播！ https://v.douyin.com/iABCdEf/ 3@5.com :9pm"
    cases = {
        "https://www.douyu.com/9999": ("https://www.douyu.com/9999", "douyu"),
        share: ("https://v.douyin.com/iABCdEf/", "douyin"),
        "www.huya.com/lpl，": ("https://www.huya.com/lpl", "huya"),
        "看这个 https://b23.tv/xYz。快来": ("https://b23.tv/xYz", "bilibili"),
        "https://live.bilibili.com/h5/321?share=1": ("https://live.bilibili.com/h5/321?share=1", "bilibili"),
        "https://m.douyu.com/9999.": ("https://m.douyu.com/9999", "douyu"),
        "twitch.tv/imperialhal__": ("https://twitch.tv/imperialhal__", "twitch"),
        "https://www.twitch.tv/somebody)": ("https://www.twitch.tv/somebody", "twitch"),
    }
    got = {text: (recommend.find_link(text), recommend.link_platform(recommend.find_link(text) or "")) for text in cases}
    out["认地址：网址、App 分享的一段话、没写 http、后面跟着标点"] = got == cases
    out["别的网站、长得像的网站、不是网址：认不出平台"] = (
        recommend.link_platform("https://evil.com/douyu.com") is None and recommend.link_platform("https://notdouyu.com/1") is None
        and recommend.link_platform("https://bilibili.com.evil.cn/1") is None and recommend.find_link("随便写写") is None
        and recommend.link_platform("https://space.bilibili.com/1") is None)
    out["太长的网址不收"] = recommend.find_link("https://www.douyu.com/" + "1" * 400) is None
    # 和服务器认的网站一样（server/stats/recommend.js 的 HOSTS）
    js = (ROOT / "server" / "stats" / "recommend.js").read_text(encoding="utf-8")
    block = re.search(r"const HOSTS = \{(.*?)\n\};", js, re.S).group(1)
    server = {key: {kind: re.findall(r'"([^"]+)"', names) for kind, names in re.findall(r"(exact|domain): \[([^\]]*)\]", rule)}
              for key, rule in re.findall(r"(\w+): \{([^}]*)\}", block)}
    out["认哪些网站和统计服务器一样"] = server == recommend.HOSTS
    out["平台和看直播用的一样（五个）"] = set(recommend.HOSTS) == {"douyu", "huya", "bilibili", "douyin", "twitch"} \
        and all(recommend.platform_name(k) != k or k == "twitch" for k in recommend.HOSTS)
    return out


def check_checks():
    out = {}
    Handler.requests.clear()

    def error(*args):
        res = recommend.create(*args)
        return (res["field"], res["error"]) if not res["ok"] else None
    out["没贴地址"] = error("  ", "streamer", "douyu", "好看") == ("url", "贴一个直播间地址")
    out["认不出的地址"] = error("https://www.youtube.com/x", "streamer", "douyu", "好看")[0] == "url"
    out["平台和地址对不上：写在平台下面，说清是哪个平台的地址"] = error("https://www.douyu.com/1", "streamer", "huya", "好看") == (
        "platform", "这是斗鱼的地址，平台选的是虎牙")
    out["没写理由、只写了空格"] = error("https://www.douyu.com/1", "streamer", "douyu", " \n ") == ("reason", "写一句推荐理由")
    out["理由最多 100 个字"] = error("https://www.douyu.com/1", "streamer", "douyu", "好" * 101) == ("reason", "推荐理由最多 100 个字") \
        and recommend.check("https://www.douyu.com/1", "streamer", "douyu", "好" * 100)[3] == "好" * 100
    out["选手还是主播、平台不认识"] = error("https://www.douyu.com/1", "boss", "douyu", "好看")[0] == "kind" \
        and error("https://www.douyu.com/1", "streamer", "youtube", "好看")[0] == "platform"
    out["本机查出来不对的都不发请求"] = not Handler.requests
    return out


def post_checks():
    out = {}
    Handler.requests.clear()
    share = "复制下方链接，打开【抖音】，直接观看直播！ https://v.douyin.com/iABCdEf/ 3@5.com"
    res = recommend.create(share, "player", "douyin", "  打得好\n  解说也有意思  ")
    path, body = Handler.requests[-1] if Handler.requests else (None, {})
    out["提交了：回 ok"] = res == {"ok": True}
    out["发的是反馈编号、挑出来的网址、平台、选手还是主播、理由（空白合成一个）、版本号"] = (
        path == "/v1/recommend" and body == {"id": feedback.feedback_id(), "url": "https://v.douyin.com/iABCdEf/", "platform": "douyin",
                                             "kind": "player", "reason": "打得好 解说也有意思", "version": storage.APP_VERSION})
    out["不带匿名统计的编号"] = telemetry.install_id() not in json.dumps(body)

    def answer(status, reply):
        Handler.reply = (status, reply)
        try:
            res = recommend.create("https://www.huya.com/660000", "streamer", "huya", "好看")
        finally:
            Handler.reply = None
        return (res.get("field"), res["error"]) if not res["ok"] else "ok"
    out["服务器挡回来的：敏感词、带网址，写在理由下面"] = (
        answer(422, {"ok": False, "error": "blocked", "reason": "words"}) == ("reason", "推荐理由里有不允许的词，改一改再提交")
        and answer(422, {"ok": False, "error": "blocked", "reason": "link"}) == ("reason", "推荐理由里不能带网址"))
    out["服务器说平台对不上：说要选哪个"] = answer(400, {"ok": False, "error": "platform_mismatch", "platform": "douyu"}) == (
        "platform", "这是斗鱼的地址，平台要选斗鱼")
    out["一天太多、太快、大家太多：写在按钮上面"] = (
        answer(429, {"ok": False, "error": "daily"}) == (None, "一台电脑一天最多推荐 5 次，明天再来吧")
        and answer(429, {"ok": False, "error": "too_many"}) == (None, "提交得太快了，过一分钟再试")
        and answer(429, {"ok": False, "error": "busy"})[1] == "今天大家推荐得太多了，明天再试"
        and answer(429, "<html>")[1] == "提交得太快了，过一分钟再试")
    out["服务器出错、回答格式不对、没收下：说清楚"] = (
        answer(500, {"ok": False, "error": "server_error"})[1] == "服务器出错了（HTTP 500），过一会儿再试"
        and answer(200, "not json")[1] == "服务器的回答格式不对" and answer(200, {"ok": False})[1] == "服务器没有收下")
    out["一天内推荐过同一个地址也算提交了"] = answer(200, {"ok": True, "n": 3, "again": True}) == "ok"
    return out


def offline_checks(base):
    out = {}
    called = []
    real_get = net_route.get
    net_route.get = lambda *a, **k: called.append(a) or real_get(*a, **k)
    telemetry.STATS_URL = "http://127.0.0.1:9"  # 没人听的端口
    try:
        res = recommend.create("https://www.douyu.com/1", "streamer", "douyu", "好看")
        out["连不上：说连不上 evotracker.cn，标上 offline"] = res["ok"] is False and res["offline"] is True \
            and res["error"].startswith("连不上 evotracker.cn")
        out["不走国内备用线路（net_route.get 一次都没调）"] = not called
    finally:
        net_route.get = real_get
        telemetry.STATS_URL = base
    return out


def page_checks(folder):
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    path = Path(folder) / "esports.json"
    players = [{"id": "douyu-1", "name": "甲一", "team": "甲队", "platform": "douyu", "room": "1"}]
    now = datetime.now().astimezone()
    path.write_text(json.dumps({"version": 1, "updated": now.isoformat(), "players": players, "events": [
        {"id": "e1", "name": "联赛", "type": "联赛", "stage": "", "start": now.isoformat(), "end": now.isoformat(), "teams": ["甲队"]}],
        "streamers": [{"id": "huya-2", "name": "某主播", "platform": "huya", "room": "2"}]}), encoding="utf-8")
    esports_data.URL = str(path)
    esports_data.CACHE_PATH.unlink(missing_ok=True)
    Handler.requests.clear()
    page = client.get("/esports").get_data(as_text=True)
    live = re.search(r'<h2 id="h-es-live">.*?</div>', page, re.S)
    live = live.group(0) if live else ""
    head = re.search(r'<h2 id="h-es-streamers">.*?</div>', page, re.S)
    head = head.group(0) if head else ""
    out["电竞页「正在进行」标题那行：\"赛事管理员\"左边是推荐主播（打开弹窗），「主播」那行只有刷新"] = (
        "data-recommend" in live and 'aria-haspopup="dialog"' in live
        and -1 < live.find("推荐主播</button>") < live.find('class="es-admin"')
        and 'id="es-st-refresh"' in head and "data-recommend" not in head)
    data = re.search(r'<script type="application/json" id="rec-data">(.*?)</script>', page, re.S)
    cfg = json.loads(data.group(1)) if data else {}
    out["弹窗：地址、选手还是主播（默认主播）、五个平台、理由最多 100 个字"] = (
        'id="rec-dialog"' in page and 'id="rec-url"' in page and 'value="streamer" checked' in page and 'value="player"' in page
        and all(f'name="platform" value="{k}"' in page for k in recommend.HOSTS) and 'maxlength="100"' in page
        and cfg.get("url") == "/esports/recommend" and cfg.get("token") == token and cfg.get("hosts") == recommend.HOSTS
        and cfg.get("reason_max") == 100)
    solo = client.get("/esports/streamers").get_data(as_text=True)
    out["主播的看直播页：名单最下面一行\"没找到你的爱播？点击这里推荐主播\"，打开同一个弹窗"] = (
        re.search(r'<button type="button" class="watch-suggest" data-recommend[^>]*>没找到你的爱播？<span>点击这里推荐主播</span></button>', solo)
        is not None and 'id="rec-dialog"' in solo
        and solo.index('id="watch-none"') < solo.index('class="watch-suggest"') < solo.index('class="watch-side-brand"'))
    event = client.get("/esports/e1/watch").get_data(as_text=True)
    out["赛事的看直播页没有这一行和弹窗"] = "watch-suggest" not in event and 'id="rec-dialog"' not in event
    out["打开页面不联网（统计服务器没收到请求）"] = not Handler.requests
    out["提交要口令"] = client.post("/esports/recommend", data={"url": "https://www.huya.com/2", "kind": "streamer",
                                                              "platform": "huya", "reason": "好看"}).status_code == 403
    res = client.post("/esports/recommend", data={"token": token, "url": "https://www.huya.com/2", "kind": "streamer",
                                                  "platform": "huya", "reason": "好看"}).get_json()
    out["带口令提交：发给统计服务器，回 ok"] = res == {"ok": True} and Handler.requests[-1][1]["url"] == "https://www.huya.com/2"
    res = client.post("/esports/recommend", data={"token": token, "url": "https://www.huya.com/2", "kind": "streamer",
                                                  "platform": "douyu", "reason": "好看"}).get_json()
    out["不对的回原因和格子"] = res == {"ok": False, "error": "这是虎牙的地址，平台选的是斗鱼", "field": "platform", "offline": False}
    return out


def main():
    print("推荐主播（认地址、本机先查、发出去的、服务器挡回来的、连不上、页面和入口）")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    url, esports_url = telemetry.STATS_URL, esports_data.URL
    telemetry.STATS_URL = base  # 绝不连到真正的统计服务器
    folder = tempfile.mkdtemp(prefix="evo-recommend-")
    db = Path(folder) / "evo.db"
    storage.connect(db).close()
    panel_app.app.config["DB"] = str(db)
    app_settings.set_value("update_auto", False)  # 页面顶部别问"要不要自动检查新版本"
    try:
        checks = link_checks()
        checks.update(check_checks())
        checks.update(post_checks())
        checks.update(offline_checks(base))
        checks.update(page_checks(folder))
    finally:
        telemetry.STATS_URL, esports_data.URL = url, esports_url
        panel_esports._status.update(at=0.0, found={})
        server.shutdown()
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
