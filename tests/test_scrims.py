"""电竞页的子页「训练赛积分」（scrims_data.py、panel_esports.scrims、esports_scrims.html，2026-12-01，和 APEX DATA TOOLBOX · 薄荷佬合作）。
不联网：统计服务器由本机的小服务器冒充（服务器那边的测试是 node server/stats/test_scrims.mjs）。

- 下载的只有 GET /v1/scrims（只带 Evo 的版本号，不带编号、战绩）；60 秒内再打开不重下
- 电竞页左边一栏子页（赛事和直播 / 训练赛积分），侧边栏的"电竞"在子页上也是选中的
- 一排卡片选一场（名字去掉末尾的编号；最新的一场最后一局开始后 75 分钟内算进行中，带红点）；积分榜：名次、队伍（对得上的
  用电竞页赛程里的队徽）、积分、击杀、每一局的名次（冠军红、第 2–3 紫，鼠标停上去写击杀和得分）；地图名换成简体
- 页面最底下 "Powered by APEX DATA TOOLBOX 薄荷佬"，点了用浏览器打开他的网站
- 服务器太久没从他那里问成功：顶上提示、最新的一场写"更新异常"；这次没连上：用存着的并说明（超过 7 天的不用）；
  服务器还没有：写没读到；服务器回 off：删掉存着的、写"暂时不展示"、没有署名
- 电竞页"我关注的"一块没关注人时整块藏起来（.es-section 的 display 以前盖过了 hidden）
- 队名只当纯文字显示

运行：python tests/test_scrims.py
"""

import http.server
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import esports_data
import panel_app
import scrims_data
import storage
import telemetry

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def feed(now):
    """统计服务器给的 feed（他文件整理过的样子，见 server/stats/scrims.js 的 clean）：两场，新的那场半小时前打完第 2 局。"""
    def results(order):
        return [{"team_id": tid, "team_name": name, "placement": place, "points": pts, "kills": kills}
                for (tid, name), (place, pts, kills) in zip(TEAMS, order)]
    return {
        "schema_version": "apex.weekly_pulse.eternal_live.v1", "generated_at_utc": iso(now - 600),
        "source_listing_url": "https://eternalesports.club/pro", "team_id_namespace": "eternalesports",
        "events": [
            {"event_id": "ETERNAL_303_old111", "event_name": "INTL LAN L3 db90cf", "region": "PLAYOFFS", "game_count": 1,
             "last_game_started_at_utc": iso(now - 2 * 86400),
             "standings": [{"team_id": tid, "team_name": name, "rank": i + 1, "total_points": 20 - i, "total_kills": 9 - i, "games": 1}
                           for i, (tid, name) in enumerate(TEAMS)],
             "games": [{"game_number": 1, "started_at_utc": iso(now - 2 * 86400), "map": "Storm Point", "team_count": 3,
                        "results": results([(1, 20, 9), (2, 19, 8), (3, 18, 7)])}]},
            {"event_id": "ETERNAL_301_cb8203", "event_name": "INTL LAN cb8203", "region": "PLAYOFFS", "game_count": 2,
             "last_game_started_at_utc": iso(now - 1800),
             "standings": [{"team_id": "1", "team_name": "White Grim Reaper", "rank": 1, "total_points": 30, "total_kills": 15, "games": 2},
                           {"team_id": "2", "team_name": "Team Liquid", "rank": 2, "total_points": 22, "total_kills": 11, "games": 2},
                           {"team_id": "3", "team_name": "<b>坏名字</b>", "rank": 3, "total_points": 5, "total_kills": 1, "games": 1}],
             "games": [{"game_number": 2, "started_at_utc": iso(now - 1800), "map": "E-District", "team_count": 3,
                        "results": results([(9, 5, 2), (1, 13, 7), (2, 5, 1)])},
                       {"game_number": 1, "started_at_utc": iso(now - 3600), "map": "World's Edge", "team_count": 3,
                        "results": results([(1, 25, 13), (6, 9, 4)])}]},
        ]}


TEAMS = [("1", "White Grim Reaper"), ("2", "Team Liquid"), ("3", "<b>坏名字</b>")]


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # 收到的请求：(路径, 请求头)
    status = 200
    body = b"{}"

    def do_GET(self):  # noqa: N802
        self.requests.append((self.path, dict(self.headers)))
        data = self.body if self.status == 200 else b'{"ok": false, "error": "not ready"}'
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def answer(now, lag=60, **extra):
    return json.dumps({"v": 1, "feed": feed(now), "ok_at": now - lag, "checked": now - 30, "now": now, **extra}).encode("utf-8")


def text(html):
    return " ".join(re.sub(r"<[^>]+>", " ", re.sub(r"<script.*?</script>", " ", html, flags=re.S)).split())


def between(html, start, end):
    found = re.search(re.escape(start) + r".*?" + re.escape(end), html, re.S)
    return found.group(0) if found else ""


def checks():
    out = {}
    client = panel_app.app.test_client()

    def page(query=""):
        return client.get("/esports/scrims" + query).get_data(as_text=True)

    def age_cache(seconds):
        saved = json.loads(scrims_data.CACHE_PATH.read_text(encoding="utf-8"))
        saved["fetched"] -= seconds
        scrims_data.CACHE_PATH.write_text(json.dumps(saved), encoding="utf-8")

    # 电竞页的赛程里有 Team Liquid 的队徽：训练赛积分里对得上的用它
    esports_data.CACHE_PATH.write_text(json.dumps({"fetched_at": time.time(), "via": "direct", "data": {
        "version": 1, "updated": iso(time.time()), "events": [],
        "players": [{"id": "douyu-1", "name": "甲", "team": "TEAM LIQUID", "platform": "douyu", "room": "1"}],
        "teams": {"TEAM LIQUID": {"logo": "liquid0123.webp"}}}}), encoding="utf-8")

    now = int(time.time())
    Handler.status, Handler.body = 200, answer(now)
    Handler.requests.clear()
    scrims_data.CACHE_PATH.unlink(missing_ok=True)
    first = page()
    words = text(first)
    path, headers = Handler.requests[0] if Handler.requests else ("", {})
    out["打开时下载一次 GET /v1/scrims，只带 Evo 的版本号（不带编号、战绩）"] = (
        len(Handler.requests) == 1 and path == "/v1/scrims" and headers.get("User-Agent") == f"Evo/{storage.APP_VERSION}")
    page()
    out["60 秒内再打开：不重下"] = len(Handler.requests) == 1

    nav = between(first, '<nav class="settings-nav es-nav"', "</nav>")
    side = between(first, '<nav class="nav"', "</nav>")
    out["左边一栏两个子页，训练赛积分是选中的；侧边栏的\"电竞\"也是选中的（读屏念\"当前一组\"）"] = (
        "赛事和直播" in nav and re.search(r'href="/esports/scrims" aria-current="page">训练赛积分', nav) is not None
        and re.search(r'class="active"[^>]*aria-current="true">.*?电竞', side, re.S) is not None)

    chips = between(first, '<ul class="sc-events"', "</ul>")
    names = re.findall(r'<span class="sc-event-top">(?:<span class="es-live-dot"[^>]*></span>)?([^<]*)</span>', chips)
    out["一排卡片：最新的在前、名字去掉末尾的编号、写几局；最新的一场半小时前打完一局：带红点、写\"进行中\""] = (
        names == ["INTL LAN", "INTL LAN L3"] and chips.count("es-live-dot") == 1 and "2</span> 局" in chips
        and "进行中" in words and "已结束" not in words)

    board = between(first, '<table class="sc-table"', "</table>")
    rows = re.findall(r"<tr class=\"[^\"]*\">.*?</tr>", between(board, "<tbody>", "</tbody>"), re.S)
    head = between(board, "<thead>", "</thead>")
    out["积分榜：名次、队伍、积分、击杀，每一局一列（按第几局排，地图名换成简体）"] = (
        len(rows) == 3 and "White Grim Reaper" in rows[0] and ">30<" in rows[0] and ">15<" in rows[0]
        and head.index("第 1 局") < head.index("第 2 局") and "世界尽头" in head and "电力区域" in head
        and "已统计 2 局" in words)
    out["每一局的名次：冠军红、第 2–3 紫、其余照常；鼠标停上去写地图、名次、击杀、得分"] = (
        'sc-place p1 num" title="第 1 局 · 世界尽头：第 1 名，13 杀，25 分"' in rows[0]
        and 'sc-place mid num' in rows[0] and 'sc-place p2 num' in rows[2] and 'sc-place p1' in rows[1])
    out["这局没有成绩的队写\"—\""] = "这局没有成绩" in rows[2]
    out["队徽：对得上电竞页赛程里的队（不分大小写、空格）用它，对不上写队名的第一个字"] = (
        "liquid0123.webp" in rows[1] and "<img" not in rows[0] and "watch-team-logo\" aria-hidden=\"true\">W<" in rows[0])
    out["队名只当纯文字显示"] = "<b>坏名字</b>" not in first and "&lt;b&gt;坏名字&lt;/b&gt;" in first
    badge = between(first, '<footer class="pw">', "</footer>")
    out["页面最底下：Powered by APEX DATA TOOLBOX 薄荷佬，点了用浏览器打开他的网站，不是普通的超链接样式"] = (
        'href="https://www.bohedata.site/"' in badge and 'target="_blank"' in badge and "Powered by" in badge
        and "APEX DATA TOOLBOX" in badge and "薄荷佬" in badge and "text-link" not in badge
        and first.index('<footer class="pw">') > first.index("</table>"))
    out["写上游来源：Eternal 职业训练赛"] = "Eternal 职业训练赛" in words

    older = page("?e=ETERNAL_303_old111")
    out["网址里选另一场：积分榜换成那一场，写\"已结束\"；找不到的场看最新的一场"] = (
        "已结束" in text(older) and "风暴点" in older and "INTL LAN L3</h3>" in older
        and "INTL LAN</h3>" in page("?e=nope"))

    # ---- 服务器太久没从他那里问成功 ----
    scrims_data.CACHE_PATH.unlink()
    Handler.body = answer(now, lag=3 * 3600)
    stale = page()
    out["服务器 3 小时没从他那里问成功：顶上\"已经 3 小时没有更新了\"，最新的一场写\"更新异常\"、不带红点"] = (
        "已经 3 小时没有更新了" in text(stale) and "更新异常" in stale and "es-live-dot" not in between(stale, '<ul class="sc-events"', "</ul>"))

    # ---- 这次没连上 ----
    Handler.body = answer(now)
    scrims_data.CACHE_PATH.unlink()
    page()
    Handler.status = 500
    age_cache(3600)
    offline = text(page())
    out["存着的超过 60 秒、这次没连上：用存着的，顶上说明可能不是最新的"] = (
        "这次没连上" in offline and "White Grim Reaper" in offline)
    age_cache(8 * 86400)
    out["存着的超过 7 天：不用，写没读到"] = "训练赛积分没有读到" in text(page())

    Handler.status = 503
    scrims_data.CACHE_PATH.unlink(missing_ok=True)
    missing = text(page())
    out["服务器还没有：写\"训练赛积分没有读到\"和原因、\"再试一次\"，没有署名"] = (
        "训练赛积分没有读到" in missing and "服务器还没有训练赛积分" in missing and "再试一次" in missing and "Powered by" not in missing)

    # ---- 服务器说不展示了（合作暂停、终止、他要求下线）----
    Handler.status, Handler.body = 200, answer(now)
    page()
    Handler.body = json.dumps({"v": 1, "off": True}).encode("utf-8")
    age_cache(120)
    off = page()
    out["服务器回 off：删掉存着的，写\"暂时不展示\"，没有积分、没有署名"] = (
        not scrims_data.CACHE_PATH.exists() and "训练赛积分暂时不展示" in text(off) and "White Grim Reaper" not in off
        and "Powered by" not in off)

    # ---- 电竞页（赛事和直播）----
    esports_page = client.get("/esports").get_data(as_text=True)
    out["赛事和直播那一页也有左边一栏，赛事和直播是选中的"] = (
        re.search(r'href="/esports" aria-current="page">赛事和直播', esports_page) is not None
        and 'href="/esports/scrims">训练赛积分' in esports_page)
    css = (Path(panel_app.__file__).resolve().parent.parent / "panel" / "static" / "style.css").read_text(encoding="utf-8")
    out["电竞页\"我关注的\"：没关注人（hidden）时整块藏起来"] = re.search(r"\.es-fav\[hidden\][^{]*\{\s*display:\s*none", css) is not None
    return out


def main():
    print("训练赛积分（下载、左边一栏、积分榜、署名、没读到、服务器关掉）")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    old_url = telemetry.STATS_URL
    telemetry.STATS_URL = f"http://127.0.0.1:{server.server_address[1]}"
    db = storage.DB_PATH.parent / "scrims-test.db"
    storage.connect(db).close()
    panel_app.app.config["DB"] = str(db)
    try:
        return report(checks())
    finally:
        telemetry.STATS_URL = old_url
        server.shutdown()


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
