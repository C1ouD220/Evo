"""开发者公告（notice_check.py、托盘里读公告的线程、公告卡片 notice_center.py）。不联网：公告文件由本机的小服务器提供。

- 和"自动检查新版本"共用开关（2026-11-01 用户决定不另外问）：关着时不联网、不显示
- 读公告：先读 COS 上的，读不到（出错、格式不对）再读 dl.evotracker.cn 的；只带 User-Agent；都读不到时留着上次的；
  读到了没有公告就清空（撤下）
- 每一条的规矩：id、level、text 不对的去掉；链接只接受自己网站的 https；过了 until 不显示；versions 不给这个版本的不显示；
  最多 5 条
- 托盘：读到重要公告用托盘通知提醒一次，Apex 开着时不弹、关了游戏再弹；普通公告不弹；在卡片里看过的不弹；
  打开窗口时上次读过了 5 分钟就再读；新开窗口（不是调到前面）时让第一页弹公告卡片
- 后台 team.evotracker.cn 的「公告」页（server/team/notices.js，2026-12-07）检查公告的规矩和 Evo 一样：同一批例子两边各过一遍
  （要 Node.js，没有就跳过）；最多几条、几个字、哪些网站的链接两边一样
- 公告卡片（2026-12-07 取代顶部的提示条）：每一页都放着；公告（重要的写"重要公告"、只当纯文字显示、发布时间、没看过的标"新"）、
  更新日志（CHANGELOG.md 的所有版本）；什么时候弹、先开哪一栏、"保持关闭"到换版本、重要公告照样弹、新玩家第一次不弹；
  看过的记下来；没带口令被拒绝；开关关着时写"请打开自动检查更新以接收公告"；第一次打开的提问和设置页写着公告

运行：python tests/test_notice.py
"""

import http.server
import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import date
from pathlib import Path

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import evo_app
import notice_center
import notice_check
import panel_app
import storage
import update_check

ROOT = Path(__file__).resolve().parent.parent
os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连
VERSION = storage.APP_VERSION


class Handler(http.server.BaseHTTPRequestHandler):
    files = {}  # 路径 → (状态码, 内容)
    requests = []  # 收到的请求：(路径, 请求头)

    def do_GET(self):  # noqa: N802
        self.requests.append((self.path, dict(self.headers)))
        status, data = self.files.get(self.path, (404, b"not found"))
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def serve(path, notices=None, status=200, body=None):
    Handler.files[path] = (status, body if body is not None else json.dumps({"notices": notices or []}).encode("utf-8"))


def one(nid="n1", level="info", text="新赛季画面改了，识别暂时不准", **more):
    return {"id": nid, "level": level, "text": text, **more}


def card(page):
    """页面里的公告卡片（没有是空字符串）。"""
    m = re.search(r'<dialog class="dialog nc-dialog".*?</dialog>', page, re.S)
    return m.group(0) if m else ""


def auto_open(page):
    return "data-auto-open" in card(page)


def reset_center():
    for key in (notice_check.SEEN_KEY, notice_check.DISMISSED_KEY, notice_check.NOTIFIED_KEY,
                notice_center.CLOSED_KEY, notice_center.LOG_SEEN_KEY):
        app_settings.set_value(key, None)
    notice_center.take_open_request()


def format_checks(out):
    bad = [one(nid="有中文"), one(nid="x" * 41), one(nid="lv", level="urgent"), one(nid="empty", text="  "),
           one(nid="date", until="2026-13-01"), one(nid="ver", versions="大于 0.5"), "不是字典", one(nid="ok")]
    kept = notice_check.clean_list(bad)
    out["id、level、正文、日期、版本写错的那一条去掉，不影响别的"] = [n["id"] for n in kept] == ["ok"]
    link = notice_check.clean(one(link="https://evotracker.cn/notice"))
    evil = [notice_check.clean(one(link=url))["link"] for url in
            ("https://evil.example.com/", "http://evotracker.cn/", "javascript:alert(1)", "https://evotracker.cn.evil.com/")]
    out["链接只接受自己网站的 https，别的不显示链接（公告照样显示）"] = (
        link["link"] == "https://evotracker.cn/notice" and evil == [None, None, None, None])
    long = notice_check.clean(one(text="一行\n两行   三 " + "字" * 300))
    out["正文变成一行、最多 200 个字"] = long["text"].startswith("一行 两行 三 字") and len(long["text"]) == 200
    many = notice_check.clean_list([one(nid=f"n{i}") for i in range(8)] + [one(nid="n0")])
    out["最多 5 条，id 重复的只留第一条"] = [n["id"] for n in many] == ["n0", "n1", "n2", "n3", "n4"]
    ok = notice_check.versions_ok
    # 版本号只认半角数字（update_check.version_tuple，PR #69）：全角、数学字体的数字、太长的数字都算写错了；
    # 以前拿 None 比大小抛 TypeError，存着这样一条公告时每一页都 500（公告在每一页上）
    odd = [">=０.８.０", "<=𝟘.𝟡.𝟘", ">=" + "1" * 4301 + ".0.0"]
    app_settings.set_value("update_auto", True)
    app_settings.set_value(notice_check.STATE_KEY, {"ok": True, "checked": time.time(), "list": [one(nid="fw", versions=odd[0])]})
    try:
        client = panel_app.app.test_client()
        codes, shown = [client.get(url).status_code for url in ("/", "/settings")], notice_check.visible()
    finally:
        app_settings.set_value("update_auto", None)
        app_settings.set_value(notice_check.STATE_KEY, None)
    out[f"版本写成全角（>=０.８.０）、数学字体、太长的数字：算写错了，这条去掉；存着这样一条时页面照样打得开（{codes}）"] = (
        all(ok(rule, "0.8.4") is None for rule in odd) and notice_check.clean(one(versions=odd[0])) is None
        and shown == [] and codes == [200, 200])
    out["版本：<=、>=、<、>、=，逗号隔开的都要满足；写错了返回 None"] = (
        ok("<=0.5.0", "0.5.0") and not ok("<=0.5.0", "0.5.1") and ok(">=0.5.1,<0.6.0", "0.5.9")
        and not ok(">=0.5.1,<0.6.0", "0.6.0") and ok("0.5.1", "0.5.1") and not ok(">0.5.1", "0.5.1")
        and ok(None) is True and ok("0.5", "0.5.0") is None and ok("<=0.5.0,", "0.5.0") is None)


def team_checks(out):
    """后台「公告」页（server/team/notices.js）不让发 Evo 会去掉、改掉的公告：同一批公告让网页的 clean 和 notice_check.clean
    各过一遍，读到的要一样（test.mjs --check-notices）。只比 tools/notice.py 和后台会写出来的写法：Python 还认的几种怪写法
    （周数日期 2026-W50-1、全角数字的版本号、链接里的反斜杠）网页不认，那样的公告后台列表里会少一项，不影响玩家。"""
    js = (ROOT / "server" / "team" / "notices.js").read_text(encoding="utf-8")
    hosts = re.search(r"TRUSTED_HOSTS = \[([^\]]*)\]", js).group(1)
    out["后台公告页：最多几条、正文几个字、哪些网站的链接，和 Evo 一样"] = (
        set(re.findall(r'"([^"]+)"', hosts)) == update_check.TRUSTED_HOSTS
        and f"MAX_NOTICES = {notice_check.MAX_NOTICES};" in js and f"TEXT_MAX = {notice_check.TEXT_MAX};" in js)
    if not shutil.which("node"):
        print("  ⏭ 跳过：电脑上没有 Node.js，后台公告页和 Evo 检查公告的对照没跑")
        return
    cases = [
        {"id": "a", "text": "x"}, {"id": "20261207-1530-2", "level": "important", "text": "重要"},
        {"id": "b", "level": None, "text": "x"}, {"id": "c", "level": "urgent", "text": "x"}, {"id": 123, "text": "x"},
        {"id": "有中文", "text": "x"}, {"id": "x" * 40, "text": "x"}, {"id": "x" * 41, "text": "x"}, {"text": "没有 id"},
        {"id": "d", "text": "  "}, {"id": "e", "text": None}, {"id": "f"}, {"id": "g", "text": " 一行\n两行\t\t三\u3000四  "},
        {"id": "h", "text": "字" * 300}, {"id": "i", "text": "😀" * 250}, {"id": "j", "text": "<b>粗</b> & 测试"},
        {"id": "k1", "text": "x", "link": "https://evotracker.cn/news"}, {"id": "k2", "text": "x", "link": "http://evotracker.cn/"},
        {"id": "k3", "text": "x", "link": "https://evil.example.com/"}, {"id": "k4", "text": "x", "link": "https://evotracker.cn.evil.com/"},
        {"id": "k5", "text": "x", "link": "javascript:alert(1)"}, {"id": "k6", "text": "x", "link": "HTTPS://DL.EVOTRACKER.CN/x"},
        {"id": "k7", "text": "x", "link": "https://evotracker.cn:8443/a b"}, {"id": "k8", "text": "x", "link": ""},
        {"id": "k9", "text": "x", "link": 5}, {"id": "k10", "text": "x", "link": "https://www.evotracker.cn/?a=1#b"},
        {"id": "u1", "text": "x", "until": "2026-12-10"}, {"id": "u2", "text": "x", "until": "2026-02-30"},
        {"id": "u3", "text": "x", "until": "20261210"}, {"id": "u4", "text": "x", "until": 20261210},
        {"id": "u5", "text": "x", "until": "2026-1-5"}, {"id": "u6", "text": "x", "until": None}, {"id": "u7", "text": "x", "until": ""},
        {"id": "v1", "text": "x", "versions": "<=0.8.3"}, {"id": "v2", "text": "x", "versions": ">=0.8.0,<0.9.0"},
        {"id": "v3", "text": "x", "versions": "0.8.4b1"}, {"id": "v4", "text": "x", "versions": " <= 0.8.3 "},
        {"id": "v5", "text": "x", "versions": "0.8"}, {"id": "v6", "text": "x", "versions": "<=0.5.0,"},
        {"id": "v7", "text": "x", "versions": "==0.8.3"}, {"id": "v8", "text": "x", "versions": 1}, {"id": "v9", "text": "x", "versions": "~0.8.0"},
        {"id": "w", "level": "info", "text": "别的项不管", "extra": [1, 2]}, "不是字典", [], None,
    ]
    path = storage.DB_PATH.parent / "notice-cases.json"
    path.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
    try:
        result = subprocess.run(["node", str(ROOT / "server" / "team" / "test.mjs"), "--check-notices", str(path)],
                                capture_output=True, timeout=60)
        web = json.loads(result.stdout.decode("utf-8"))
    finally:
        path.unlink(missing_ok=True)
    evo = [notice_check.clean(c) for c in cases]
    for case, w, e in zip(cases, web, evo):
        if w != e:
            print(f"    不一样：{case!r}\n      网页：{w!r}\n      Evo ：{e!r}")
    out[f"后台公告页检查公告的规矩和 Evo 一样（{len(cases)} 个例子各过一遍，网页认的 Evo 都认、读到的一样）"] = web == evo


def fetch_checks(out, base):
    cos, r2 = "/cos/notice.json", "/r2/notice.json"
    notice_check.URLS = [base + cos, base + r2]
    Handler.files.clear()

    # ---- 开关关着：不联网 ----
    app_settings.set_value("update_auto", False)
    Handler.requests.clear()
    serve(cos, [one()])
    out["\"自动检查新版本\"关着：不联网，也不显示"] = (
        notice_check.check() is None and not Handler.requests and notice_check.visible() == [])

    # ---- 先读 COS ----
    app_settings.set_value("update_auto", True)
    result = notice_check.check()
    out["先读 COS 上的；只带 User-Agent（Evo/版本号），不带编号、战绩"] = (
        result["ok"] and [n["id"] for n in result["notices"]] == ["n1"]
        and [r[0] for r in Handler.requests] == [cos]
        and Handler.requests[0][1].get("User-Agent") == f"Evo/{VERSION}"
        and not {"Cookie", "Authorization"} & set(Handler.requests[0][1]))
    out["读到了就显示"] = [n["id"] for n in notice_check.visible()] == ["n1"]

    # ---- COS 读不到：改读 dl.evotracker.cn ----
    for status, body in ((451, b'{"error": "content illegal"}'), (200, b"<html>not json</html>"),
                         (200, b'{"notice": []}')):
        serve(cos, status=status, body=body)
        serve(r2, [one(nid="r2")])
        Handler.requests.clear()
        result = notice_check.check()
        out[f"COS 回 {status}{'（格式不对）' if status == 200 else ''}：改读 dl.evotracker.cn 的"] = (
            result["ok"] and [n["id"] for n in result["notices"]] == ["r2"]
            and [r[0] for r in Handler.requests] == [cos, r2])

    # ---- 都读不到：留着上次的 ----
    serve(cos, status=503, body=b"")
    serve(r2, status=503, body=b"")
    result = notice_check.check()
    state = app_settings.get(notice_check.STATE_KEY)
    out["都读不到：写明原因，留着上次读到的（照样显示）"] = (
        not result["ok"] and "连不上" in result["error"] and state["ok"] is False
        and [n["id"] for n in notice_check.visible()] == ["r2"])
    notice_check.URLS = ["http://127.0.0.1:9/notice.json"]  # 没有服务器的端口
    offline = notice_check.check()
    notice_check.URLS = [base + cos, base + r2]
    out["连不上：写明连不上"] = not offline["ok"] and "连不上" in offline["error"]

    # ---- 撤下 ----
    serve(cos, [])
    result = notice_check.check()
    out["读到了、没有公告：清空（撤下的公告不再显示）"] = result["ok"] and notice_check.visible() == []
    out["读过就记下时间（打开窗口时据此决定要不要再读）"] = (
        not notice_check.due(300) and notice_check.due(0))


def show_checks(out, base):
    cos = "/cos/notice.json"
    today = date(2026, 11, 2)
    serve(cos, [one(nid="old", until="2026-11-01"), one(nid="today", until="2026-11-02"),
                one(nid="mine", versions=f"<={VERSION}"), one(nid="newer", versions=f">{VERSION}"),
                one(nid="imp", level="important", text="重要的事")])
    notice_check.check()
    shown = [n["id"] for n in notice_check.visible(today)]
    out["过了 until 不显示（当天还显示）；不给这个版本的不显示"] = shown == ["today", "mine", "imp"]
    out["要用托盘提醒的只有重要公告"] = [n["id"] for n in notice_check.to_notify(today)] == ["imp"]
    notice_check.mark_notified("imp")
    out["提醒过的不再提醒（窗口里照样显示）"] = (
        notice_check.to_notify(today) == [] and "imp" in [n["id"] for n in notice_check.visible(today)])
    app_settings.set_value(notice_check.NOTIFIED_KEY, None)
    notice_check.mark_seen(["today", "../../坏的", "imp"])
    out["卡片里看过：照样显示，记进看过的（不认识的 id 不记），重要的也不再用托盘提醒"] = (
        [n["id"] for n in notice_check.visible(today)] == ["today", "mine", "imp"]
        and app_settings.get(notice_check.SEEN_KEY) == ["today", "imp"] and notice_check.to_notify(today) == [])
    app_settings.set_value(notice_check.SEEN_KEY, None)
    app_settings.set_value(notice_check.NOTIFIED_KEY, None)
    app_settings.set_value(notice_check.DISMISSED_KEY, ["imp"])
    out["以前在顶部提示条上点过\"知道了\"的：算看过，照样显示、不再提醒"] = (
        "imp" in notice_check.seen() and "imp" in [n["id"] for n in notice_check.visible(today)]
        and notice_check.to_notify(today) == [])
    app_settings.set_value(notice_check.DISMISSED_KEY, None)
    for i in range(60):
        notice_check.mark_notified(f"x{i}")
    out["提醒过的 id 只留最近 50 条"] = len(app_settings.get(notice_check.NOTIFIED_KEY)) == 50


def panel_checks(out):
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    reset_center()
    app_settings.set_value(notice_center.LOG_SEEN_KEY, VERSION)
    app_settings.set_value("update_auto", True)
    app_settings.set_value(notice_check.STATE_KEY, {"ok": True, "checked": time.time(), "list": [
        one(nid="20261205-0930", text="<b>周末</b>服务器维护 & 测试", link="https://evotracker.cn/news"),
        one(nid="imp", level="important", text="0.5.0 有个问题，请更新", link="https://evil.example.com/")]})
    page = client.get("/").get_data(as_text=True)
    box = card(page)
    items = re.findall(r'<li class="nc-notice[^"]*">.*?</li>', box, re.S)
    out["每一页都放着公告卡片，不是新开窗口时不自己弹；顶部不再有公告提示条"] = (
        bool(box) and not auto_open(page) and "notice-banner" not in page and "/notice/dismiss" not in page
        and bool(card(client.get("/settings").get_data(as_text=True))))
    out["公告：普通的写\"公告\"，重要的写\"重要公告\"、是黄色（is-important）"] = (
        len(items) == 2 and '"nc-notice-tag">公告<' in items[0] and "is-important" not in items[0]
        and '"nc-notice-tag">重要公告<' in items[1] and "is-important" in items[1])
    out["发布时间写成 12-05；没看过的标\"新\"，左边写几条新的"] = (
        '<span class="nc-date num">12-05</span>' in items[0] and "nc-date" not in items[1]
        and all('<span class="nc-new">新</span>' in i for i in items) and '2<span class="sr-only"> 条新的' in box)
    out["正文只当纯文字显示（HTML 原样显示出来，不生效）"] = (
        "&lt;b&gt;周末&lt;/b&gt;服务器维护 &amp; 测试" in items[0] and "<b>周末</b>" not in page)
    out["自己网站的链接显示\"详情 ↗\"、交给浏览器打开；别的网站的链接不显示"] = (
        'href="https://evotracker.cn/news" target="_blank" rel="noopener noreferrer">详情 ↗' in items[0]
        and "evil.example.com" not in page and "详情" not in items[1])
    reply = client.post("/notice-center/seen", data={"token": token, "what": "notices", "ids": "20261205-0930,imp,../坏的"})
    seen_box = card(client.get("/").get_data(as_text=True))
    out["卡片里看过公告：不再标\"新\"、左边没有条数；认不出的 id 不记"] = (
        reply.status_code == 204 and '<span class="nc-new">' not in seen_box and "nc-count" not in seen_box
        and app_settings.get(notice_check.SEEN_KEY) == ["20261205-0930", "imp"])
    out["没带口令：看过、保持关闭都被拒绝"] = (
        client.post("/notice-center/seen", data={"what": "log"}).status_code == 403
        and client.post("/notice-center/closed", data={"keep": "1"}).status_code == 403
        and app_settings.get(notice_center.CLOSED_KEY) is None)

    app_settings.set_value(notice_center.LOG_SEEN_KEY, "0.0.1")
    updated = card(client.get("/").get_data(as_text=True))
    client.post("/notice-center/seen", data={"token": token, "what": "log"})
    after = card(client.get("/").get_data(as_text=True))
    out["刚换了版本：更新日志标\"新\"、先开它；看过以后不再标、先开公告"] = (
        "nc-tag-new" in updated and 'data-tab="log"' in updated and "nc-tag-new" not in after
        and 'data-tab="notice"' in after and app_settings.get(notice_center.LOG_SEEN_KEY) == VERSION)
    log = notice_center.changelog()
    fragment = client.get("/notice-center/log")
    frag = fragment.get_data(as_text=True)
    heads = re.findall(r'<h3 class="nc-ver-num num" id="nc-v-\d+">([^<]+)</h3>', frag)
    out["更新日志：打开那一栏时才取（每一页不带整份更新日志）"] = (
        'data-src="/notice-center/log"' in after and "nc-ver" not in after and "正在读取" in after)
    out["更新日志：CHANGELOG.md 的所有版本、新的在上面；正在用的这一版标\"当前版本\""] = (
        fragment.status_code == 200 and len(log) >= 10 and heads == [v["version"] for v in log]
        and ("当前版本" in frag) == any(v["version"] == VERSION for v in log))
    gone = notice_center.CHANGELOG_PATH
    notice_center.CHANGELOG_PATH = storage.DB_PATH.parent / "没有这个文件.md"
    try:
        missing = client.get("/notice-center/log").get_data(as_text=True)
    finally:
        notice_center.CHANGELOG_PATH = gone
    out["更新日志文件没有：那一栏写\"没找到更新日志\""] = "没找到更新日志" in missing and "nc-ver" not in missing

    client.post("/notice-center/closed", data={"token": token, "keep": "1"})
    kept = card(client.get("/").get_data(as_text=True))
    closed_ok = app_settings.get(notice_center.CLOSED_KEY) == VERSION and 'data-closed="1"' in kept and 'id="nc-keep" checked' in kept
    client.post("/notice-center/closed", data={"token": token, "keep": "0"})
    out["\"在新版本更新之前保持关闭\"：勾上记下这一版（再打开还勾着），取消清掉"] = (
        closed_ok and app_settings.get(notice_center.CLOSED_KEY) is None)

    app_settings.set_value("update_auto", False)
    off = card(client.get("/").get_data(as_text=True))
    out["关掉\"自动检查新版本\"：公告那一栏写\"请打开自动检查更新以接收公告\"、去设置页打开"] = (
        "请打开自动检查更新以接收公告" in off and 'href="/settings#h-update">去设置打开' in off and "nc-notice" not in off)
    app_settings.set_value("update_auto", True)
    app_settings.set_value(notice_check.STATE_KEY, {"ok": True, "checked": time.time(), "list": []})
    out["开关开着、没有公告：写\"现在没有公告\""] = "现在没有公告" in card(client.get("/").get_data(as_text=True))
    app_settings.set_value("update_auto", None)
    first = client.get("/").get_data(as_text=True)
    out["第一次打开的提问写着公告（每 30 分钟）"] = (
        "要不要自动检查新版本和公告？" in first and "每 30 分钟看一次有没有开发者公告" in first)
    app_settings.set_value("update_auto", True)
    settings = client.get("/settings").get_data(as_text=True)
    # 2026-11-04 用户改：设置页的开关只叫"自动检查新版本"，不写说明（公告照旧跟着这个开关）
    out["设置页的开关叫\"自动检查新版本\"；\"更新\"里能打开公告卡片"] = (
        'id="update-auto-name">自动检查新版本</div>' in settings
        and re.search(r'data-notice-center-open[^>]*>查看</button>', settings) is not None)


def open_checks(out):
    """什么时候弹、先开哪一栏（用户 12-07 定的）。"""
    client = panel_app.app.test_client()
    reset_center()
    app_settings.set_value(notice_center.LOG_SEEN_KEY, VERSION)
    app_settings.set_value("update_auto", True)
    app_settings.set_value(notice_check.STATE_KEY, {"ok": True, "checked": time.time(), "list": [one(nid="info")]})

    def opened():
        notice_center.request_open()
        page = client.get("/").get_data(as_text=True)
        return auto_open(page), re.search(r'data-tab="(\w+)"', card(page)).group(1)

    first, again = opened(), auto_open(client.get("/").get_data(as_text=True))
    out["新开窗口以后的第一页弹（开在公告），换页面不再弹"] = first == (True, "notice") and not again
    notice_center.set_closed(True)
    out["点了\"保持关闭\"：这一版里新开窗口也不弹"] = opened()[0] is False
    app_settings.set_value(notice_check.STATE_KEY, {"ok": True, "checked": time.time(), "list": [
        one(nid="info"), one(nid="imp", level="important")]})
    out["\"保持关闭\"时来了没看过的重要公告：照样弹，开在公告"] = opened() == (True, "notice")
    notice_check.mark_seen(["imp"])
    out["那条重要公告看过以后：又不弹了"] = opened()[0] is False
    app_settings.set_value(notice_center.CLOSED_KEY, "0.0.1")
    out["Evo 换了版本：\"保持关闭\"失效，照常弹"] = opened()[0] is True
    reset_center()
    app_settings.set_value("update_auto", None)
    skipped = opened()[0] is False and app_settings.get(notice_center.LOG_SEEN_KEY) == VERSION
    out["新玩家第一次打开不弹；下一次打开照常弹，先开公告（新装的不算刚更新）"] = skipped and opened() == (True, "notice")
    reset_center()
    app_settings.set_value("update_auto", True)
    app_settings.set_value(notice_check.STATE_KEY, {"ok": True, "checked": time.time(), "list": [one(nid="info")]})
    out["老玩家更新到这一版：弹出来，先开更新日志"] = opened() == (True, "log")
    app_settings.set_value(notice_check.STATE_KEY, {"ok": True, "checked": time.time(), "list": [
        one(nid="imp2", level="important")]})
    app_settings.set_value(notice_center.LOG_SEEN_KEY, "0.0.1")
    out["刚更新、又有没看过的重要公告：先开公告"] = opened() == (True, "notice")

    real = panel_app.name_question
    panel_app.name_question = lambda: {"name": "新名字", "games": 3, "last": "12-07 20:00", "accounts": [], "more": 0}
    try:
        notice_center.request_open()
        asking = client.get("/").get_data(as_text=True)
        waited = 'id="name-dialog"' in asking and not auto_open(asking) and notice_center._open_request.is_set()
    finally:
        panel_app.name_question = real
    out["新开窗口时正在问\"是不是同一个人\"：先不弹，回答完换到下一页再弹"] = (
        waited and auto_open(client.get("/").get_data(as_text=True)))
    reset_center()


def changelog_checks(out):
    path = storage.DB_PATH.parent / "changelog-test.md"
    path.write_text("# 更新日志\n\n说明\n\n## [1.0.0] - 2026-12-10\n\n### 新增\n- 甲\n- 乙\n\n### 其他\n- 丙\n\n"
                    "## [0.9.0]\n### 修复\n- 丁\n\n## [0.8.0] - 2026-01-01\n\n", encoding="utf-8")
    log = notice_center.changelog(path)
    out["更新日志：一个版本一段（版本号、日期、分类和每一条），没有内容的版本不放"] = log == [
        {"version": "1.0.0", "date": "2026-12-10", "groups": [{"name": "新增", "kind": "add", "items": ["甲", "乙"]},
                                                               {"name": "其他", "kind": "imp", "items": ["丙"]}]},
        {"version": "0.9.0", "date": None, "groups": [{"name": "修复", "kind": "fix", "items": ["丁"]}]}]
    path.unlink()
    out["更新日志文件没有：空的（卡片写\"没找到更新日志\"），不报错"] = notice_center.changelog(path) == []
    text = notice_center.CHANGELOG_PATH.read_text(encoding="utf-8")
    real = notice_center.changelog()
    out["真的 CHANGELOG.md：每个版本都读到了，新的在前"] = (
        len(real) == text.count("\n## [") and real[0]["version"] == re.search(r"## \[([^\]]+)\]", text).group(1))
    out["公告的发布时间：20261102-1530 写成 11-02，别的写法不写"] = (
        notice_center.notice_date("20261102-1530") == "11-02" and notice_center.notice_date("n1") is None)


def window_checks(out):
    """托盘新开窗口时让第一页弹公告卡片；只待在托盘、窗口已经开着（调到前面）时不弹。不真的开窗口。"""
    server = evo_app.PanelServer(lambda *_: None)
    server._start_server = lambda: "http://127.0.0.1:1/"
    saved, opened = (evo_app.webview2.available, evo_app.webbrowser.open), []
    notice_center.take_open_request()
    try:
        server.open(window=False)
        tray_only = notice_center.take_open_request()
        server._window = type("Alive", (), {"is_alive": lambda self: True, "pid": os.getpid()})()
        server._focus = threading.Event()
        server.open()
        front = notice_center.take_open_request()
        server._window, server._no_webview2 = None, True
        evo_app.webview2.available, evo_app.webbrowser.open = (lambda: False), opened.append
        server.open()
        fresh = notice_center.take_open_request()
    finally:
        evo_app.webview2.available, evo_app.webbrowser.open = saved
    out["新开窗口时让第一页弹卡片；只待在托盘、窗口开着调到前面时不弹"] = (
        not tray_only and not front and server._focus.is_set() and fresh and opened == ["http://127.0.0.1:1/"])


def tray_checks(out, base):
    """托盘里读公告的线程：时间改短来试。"""
    cos = "/cos/notice.json"
    for key in (notice_check.SEEN_KEY, notice_check.DISMISSED_KEY, notice_check.NOTIFIED_KEY, notice_check.STATE_KEY):
        app_settings.set_value(key, None)
    app_settings.set_value("update_auto", True)
    notice_check.mark_seen(["t-seen"])
    serve(cos, [one(nid="t-info"), one(nid="t-imp", level="important", text="重要：今晚维护"),
                one(nid="t-seen", level="important", text="卡片里看过了")])
    saved = evo_app.NOTICE_EVERY, evo_app.NOTICE_AGAIN, evo_app.NOTICE_GAME_WAIT
    evo_app.NOTICE_EVERY, evo_app.NOTICE_AGAIN, evo_app.NOTICE_GAME_WAIT = 30, 2.5, 0.2
    notes, logs, playing, stop = [], [], [True], threading.Event()
    Handler.requests.clear()
    try:
        evo_app.start_notice_checker(logs.append, lambda text, title: notes.append((title, text)), stop,
                                     lambda: playing[0], first_delay=0)
        time.sleep(1)
        out["启动后读一次；Apex 开着时不弹托盘通知"] = len(Handler.requests) == 1 and notes == []
        playing[0] = False
        time.sleep(0.6)
        out["关了游戏：重要公告用托盘通知提醒一次，普通的、卡片里看过的不弹"] = notes == [("Evo 公告", "重要：今晚维护")]
        out["日志写读到了哪几条、提醒了哪条"] = (
            "公告：现在有 3 条（t-info、t-imp、t-seen）" in logs and "公告：用托盘通知提醒了 t-imp" in logs)
        before = len(Handler.requests)
        notice_check.wake.set()  # 刚读过（不到 NOTICE_AGAIN）：打开窗口不再读
        time.sleep(0.3)
        quick = len(Handler.requests) == before
        time.sleep(1.1)
        notice_check.wake.set()  # 上次读过了 NOTICE_AGAIN：打开窗口时再读一次
        time.sleep(0.5)
        out["打开窗口：刚读过不再读，上次读过了一会儿再读一次"] = quick and len(Handler.requests) == before + 1
        out["同一条只提醒一次；结果没变时日志不重复写"] = (
            len(notes) == 1 and logs.count("公告：现在有 3 条（t-info、t-imp、t-seen）") == 1)
        app_settings.set_value("update_auto", False)
        time.sleep(2.7)
        before = len(Handler.requests)
        notice_check.wake.set()
        time.sleep(0.5)
        out["中途关掉\"自动检查新版本\"：不再联网"] = len(Handler.requests) == before
    finally:
        stop.set()
        notice_check.wake.set()
        evo_app.NOTICE_EVERY, evo_app.NOTICE_AGAIN, evo_app.NOTICE_GAME_WAIT = saved


def tray_error_checks(out):
    """settings.json 写不进去（mark_notified 一直抛）时：同一条公告这次运行只弹一次，日志写出错类型、只写一次。"""
    for key in (notice_check.SEEN_KEY, notice_check.DISMISSED_KEY, notice_check.NOTIFIED_KEY, notice_check.STATE_KEY):
        app_settings.set_value(key, None)
    app_settings.set_value("update_auto", True)
    serve("/cos/notice.json", [one(nid="t-imp2", level="important", text="重要：写不进设置")])
    saved, real = evo_app.NOTICE_ERROR_WAIT, notice_check.mark_notified
    evo_app.NOTICE_ERROR_WAIT = 0.1
    notes, logs, stop = [], [], threading.Event()

    def refuse(nid):
        raise PermissionError(13, "拒绝访问。", "settings.json")

    notice_check.mark_notified = refuse
    try:
        evo_app.start_notice_checker(logs.append, lambda text, title: notes.append((title, text)), stop,
                                     lambda: False, first_delay=0)
        time.sleep(1.2)
        errors = [line for line in logs if line.startswith("公告：检查时出错")]
        out["记不上\"已提醒\"（settings.json 写不进去）：同一条这次运行只弹一次，不会每分钟弹"] = (
            notes == [("Evo 公告", "重要：写不进设置")])
        out["出错日志带上错误类型和文件名，同样的错只写一次"] = (
            len(errors) == 1 and "PermissionError" in errors[0] and "settings.json" in errors[0])
    finally:
        stop.set()
        notice_check.wake.set()
        notice_check.mark_notified = real
        evo_app.NOTICE_ERROR_WAIT = saved


def main():
    print("开发者公告（和检查新版本共用开关、读公告、显示规则、托盘提醒、公告卡片）")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    urls = notice_check.URLS
    notice_check.URLS = [f"{base}/cos/notice.json"]  # 绝不连到真正的服务器
    db = panel_app.app.config["DB"]
    path = storage.DB_PATH.parent / "notice-test.db"
    path.unlink(missing_ok=True)
    storage.connect(path).close()
    panel_app.app.config.update(DB=path, TESTING=True)
    out = {}
    try:
        format_checks(out)
        team_checks(out)
        fetch_checks(out, base)
        show_checks(out, base)
        panel_checks(out)
        open_checks(out)
        changelog_checks(out)
        window_checks(out)
        tray_checks(out, base)
        tray_error_checks(out)
    finally:
        notice_check.URLS, panel_app.app.config["DB"] = urls, db
        server.shutdown()
        for key in ("update_auto", notice_check.STATE_KEY, notice_check.SEEN_KEY, notice_check.DISMISSED_KEY,
                    notice_check.NOTIFIED_KEY, notice_center.CLOSED_KEY, notice_center.LOG_SEEN_KEY):
            app_settings.set_value(key, None)
    return report(out)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
