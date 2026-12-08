"""素材池（侧边栏「帮 Evo 变得更准」：pool_upload.py 托盘里传、panel_pool.py 开关和卡片）。不联网：素材池的服务器由本机的
小服务器冒充（照 server/pool/pool.js 的接口回答），绝不连真正的 pool.evotracker.cn。

- 没开、没登录 Evo 账户：一个请求都不发
- 开着：传每局的证据截图 + 这一局的答案（改过的就是改过的数、队友、改过哪几项），注明为什么挑它（改过的 corrected）、
  游戏画面比例（截图文件夹的 aspect.json）、截图的时刻、这一局的编号（同一局每次一样、看不出本机编号）
- 待确认的局：没过 7 天等玩家确认，过了照样传、注明没确认；证据截图没了的局不传
- 传过的不再传（记在 pool_sent.json，按账户分开）；服务器已经有的不再传文件
- 没勾"以前的也传"：只传开启以后结束的局
- Apex 一开马上停；服务器回 429、503（香港不转传图，2026-12-05）这一轮停下；回 415（不收这一份）跳过、接着传下一份
- 记录程序放进队列的：传完连信息文件一起删
- 服务器暂停 Evo 自动上传（2026-12-07，查重、上传都回 503 paused）：这一轮停下，队列里的截图留着，恢复以后照传
- 侧边栏卡片：没登录"登录后开启"、没开"开启 →"和说明框（以前存下的默认勾上）、开着"已贡献 N 份"；开启要先登录；
  浮层问到的名次、还有几份没传；榜上显示昵称不行时说为什么

运行：python tests/test_pool_upload.py
"""

import hashlib
import http.server
import json
import os
import re
import threading
import urllib.parse
from datetime import datetime, timedelta

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import account
import app_settings
import paths
import pool_upload
import storage
from PIL import Image

os.environ["no_proxy"] = "127.0.0.1,localhost"
TOKEN = "t" * 43
ME_ID = "a" * 32


class Server:
    """冒充的素材池（照 server/pool/pool.js）。"""

    @classmethod
    def reset(cls):
        cls.calls = []        # (方法, 路径)
        cls.items = {}        # sha256 → (编号, 头, 字节)
        cls.status = None     # 设了就对上传回这个状态码（测 429、415）
        cls.paused = False    # 照 server/pool 的 EVO_UPLOAD_PAUSED：查重、上传都回 503 paused
        cls.me = {"ok": True, "account": {"nickname": "测试", "show_name": False, "name_block": ""}, "items": 3,
                  "web_items": 2, "rank": 7}
        cls.show_name_error = None


Server.reset()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, method):
        url = urllib.parse.urlparse(self.path)
        Server.calls.append((method, url.path))
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size) if size else b""
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            return self._send(401, {"ok": False, "error": "signed_out"})
        if Server.paused and url.path in ("/v1/items/check", "/v1/items"):
            return self._send(503, {"ok": False, "error": "paused"})
        if method == "GET" and url.path == "/v1/items/check":
            sha = urllib.parse.parse_qs(url.query).get("sha256", [""])[0]
            hit = Server.items.get(sha)
            return self._send(200, {"ok": True, "exists": bool(hit), "id": hit and hit[0]})
        if method == "POST" and url.path == "/v1/items":
            if Server.status:
                return self._send(Server.status, {"ok": False, "error": {429: "too_many", 415: "bad_type"}.get(Server.status)})
            sha = hashlib.sha256(body).hexdigest()
            if sha != self.headers.get("X-Content-SHA256"):
                return self._send(400, {"ok": False, "error": "bad_sha256"})
            item_id = f"{len(Server.items):017d}"
            Server.items[sha] = (item_id, dict(self.headers), body)
            return self._send(200, {"ok": True, "id": item_id})
        if url.path == "/v1/me":
            if method == "POST":
                if Server.show_name_error:
                    return self._send(422, {"ok": False, "error": Server.show_name_error, "reason": "email_prefix"})
                if isinstance(Server.me.get("account"), dict):  # 测"回的 account 不是对象"时不改
                    Server.me["account"]["show_name"] = json.loads(body)["show_name"]
            return self._send(200, Server.me)
        return self._send(404, {"ok": False, "error": "not_found"})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


def shot(folder, name, color, aspect="16:10"):
    """在临时数据文件夹里存一张截图（和记录程序一样按次、按画面分文件夹，旁边有 aspect.json）。"""
    run = paths.DATA_DIR / "captures" / "live" / folder
    (run / "summary").mkdir(parents=True, exist_ok=True)
    (run / "aspect.json").write_text(json.dumps({"changes": [{"name": "16:9"}, {"name": aspect}]}), encoding="utf-8")
    path = run / "summary" / name
    Image.new("RGB", (320, 200), color).save(path, quality=85)
    return path


def uploads():
    """服务器收到的：[(信息, 头)]，按收到的先后。"""
    out = sorted(Server.items.values(), key=lambda x: x[0])
    return [(json.loads(urllib.parse.unquote(h["X-Pool-Meta"])), h) for _, h, _ in out]


def login():
    account._save({"token": TOKEN, "id": ME_ID, "email": "tester@example.com", "nickname": "测试"})


def setup_matches():
    conn = storage.connect()
    now = datetime.now()
    rows = {}
    old = (now - timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
    recent = (now - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
    rows["plain"] = storage.insert_match(conn, {"ended_at": old, "placement": 3, "kills": 2, "damage": 812, "map": "风暴点",
                                                "evidence_path": str(shot("20261101_200000", "01_200500.jpg", "red"))})
    storage.save_teammates(conn, rows["plain"], [{"slot": "left", "name": "队友甲", "player_id": "0123", "kills": 1}])
    rows["edited"] = storage.insert_match(conn, {"ended_at": old, "placement": 5, "kills": 4, "edited": "kills",
                                                 "evidence_path": paths.data_relative(shot("20261101_200000", "02_202000.jpg", "blue"))})
    rows["pending_new"] = storage.insert_match(conn, {"ended_at": recent, "needs_review": 1, "review_note": "名次没读到",
                                                      "evidence_path": str(shot("20261202_180000", "01_180500.jpg", "green"))})
    rows["pending_old"] = storage.insert_match(conn, {"ended_at": old, "needs_review": 1, "review_note": "名次没读到",
                                                      "evidence_path": str(shot("20261101_200000", "03_204000.jpg", "white"))})
    rows["no_file"] = storage.insert_match(conn, {"ended_at": old, "evidence_path": "captures/live/x/summary/09_000000.jpg"})
    rows["no_shot"] = storage.insert_match(conn, {"ended_at": old})
    conn.commit()
    conn.close()
    return rows


def upload_checks(rows):
    out = {}
    never = lambda: False  # noqa: E731  Apex 没开
    out["没开：一个请求都不发"] = pool_upload.run_once(game_running=never, gap=0)["sent"] == 0 and not Server.calls
    pool_upload.turn_on(backfill=True)
    account.forget()
    out["开着但没登录 Evo 账户：一个请求都不发"] = (pool_upload.run_once(game_running=never, gap=0)["sent"] == 0
                                                 and not Server.calls)
    login()
    result = pool_upload.run_once(game_running=never, gap=0)
    got = uploads()
    out[f"传了三局（普通、改过的、过了 7 天还没确认的）：{result}"] = result["sent"] == 3 and len(got) == 3 and not result["error"]
    by_reason = {m["reason"]: (m, h) for m, h in got}
    plain = next(m for m, _ in got if m["answers"].get("map") == "风暴点")
    out["带着这一局的答案和队友"] = (plain["answers"]["placement"] == 3 and plain["answers"]["damage"] == 812
                               and plain["answers"]["teammates"][0]["name"] == "队友甲"
                               and plain["answers"]["teammates"][0]["player_id"] == "0123" and plain["answers"]["confirmed"])
    out["画面、比例（aspect.json 最后一条）、大小、截图时刻"] = (plain["screen"] == "summary" and plain["aspect"] == "16:10"
                                               and (plain["width"], plain["height"]) == (320, 200)
                                               and abs(plain["captured_at"] / 1000 - datetime.now().timestamp()) < 600)
    edited = by_reason.get("corrected", ({}, {}))[0]
    out["改过的局：注明 corrected、带改过哪几项"] = edited.get("answers", {}).get("edited") == ["kills"]
    out["4:3 按有没有黑边分成拉伸、带黑边"] = (pool_upload.aspect_key("4:3", None) == "4:3-stretch"
                                       and pool_upload.aspect_key("4:3", [0, 0.06, 0, 0.06]) == "4:3-bars"
                                       and pool_upload.aspect_key("16:10", None) == "16:10")
    pending = by_reason.get("pending", ({}, {}))[0]
    out["过了 7 天还没确认的：照样传，注明没确认"] = pending.get("answers", {}).get("confirmed") is False
    keys = {m["match"] for m, _ in got}
    out["每局的编号：16 位十六进制、各不一样、同一局每次一样"] = (len(keys) == 3 and all(re.fullmatch(r"[0-9a-f]{16}", k) for k in keys)
                                                 and pool_upload.match_key(rows["plain"]) == plain["match"])
    headers = got[0][1]
    out["带着 Evo 版本、文件类型、SHA-256"] = (headers.get("X-Evo-Version") == storage.APP_VERSION
                                         and headers.get("Content-Type") == "image/jpeg")
    out["还没过 7 天的待确认、截图没了、没截图的：都不传"] = len(pool_upload.candidates(storage.connect())) == 0

    Server.calls.clear()
    again = pool_upload.run_once(game_running=never, gap=0)
    out["传过的不再传"] = again["sent"] == 0 and not any(m == "POST" for m, _ in Server.calls)
    out["侧边栏上的份数（本机传过的）"] = pool_upload.sent_count() == 3

    # 玩家确认了那局待确认的：这时才传，带着确认后的数
    conn = storage.connect()
    storage.update_match(conn, rows["pending_new"], {"needs_review": 0, "placement": 2, "edited": "placement"})
    conn.commit()
    conn.close()
    pool_upload.run_once(game_running=never, gap=0)
    latest = uploads()[-1][0]
    out["确认了的局才传，带着确认后的数"] = latest["answers"]["placement"] == 2 and latest["reason"] == "corrected"

    # 服务器已经有这张（比如在别的电脑上传过）：只问不传
    conn = storage.connect()
    dup = storage.insert_match(conn, {"ended_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                      "evidence_path": str(shot("20261202_190000", "01_190500.jpg", "red"))})
    conn.commit()
    conn.close()
    before = len(Server.items)
    Server.calls.clear()
    pool_upload.run_once(game_running=never, gap=0)
    out["服务器已经有的文件：问一下就记成传过，不再传文件"] = (len(Server.items) == before
                                              and ("GET", "/v1/items/check") in Server.calls
                                              and str(dup) in pool_upload.sent()["matches"])
    return out


def rule_checks():
    out = {}
    never = lambda: False  # noqa: E731
    # 没勾"以前的也传"：只传开启以后结束的
    conn = storage.connect()
    old = storage.insert_match(conn, {"ended_at": "2026-11-01 10:00:00",
                                      "evidence_path": str(shot("20261101_100000", "01_100500.jpg", (10, 20, 30)))})
    conn.commit()
    pool_upload.turn_on(backfill=False)
    out["没勾以前的也传：开启以前的局不传"] = all(r["match_id"] != old for r, _ in pool_upload.candidates(conn))
    pool_upload.turn_on(backfill=True)
    out["勾了：开启以前的局也传"] = any(r["match_id"] == old for r, _ in pool_upload.candidates(conn))
    conn.close()

    # Apex 一开马上停
    stopped = pool_upload.run_once(game_running=lambda: True, gap=0)
    out[f"Apex 开着：一份都不传，留着下次：{stopped}"] = stopped["sent"] == 0 and stopped["left"] == 1

    # 429：这一轮停下；415：跳过这一份
    Server.status = 429
    busy = pool_upload.run_once(game_running=never, gap=0)
    out["服务器说太频繁：这一轮停下，下次再传"] = busy["sent"] == 0 and busy["error"] and busy["left"] == 1
    # 503（2026-12-05 起香港不转传图，回 503）：这一轮停下，这一份不记成不收，下次照传
    Server.status = 503
    down = pool_upload.run_once(game_running=never, gap=0)
    out["服务器回 503（香港不转传图）：这一轮停下，这一份不丢、下次再传"] = (
        down["sent"] == 0 and down["error"] and down["left"] == 1 and str(old) not in pool_upload.sent()["matches"])
    Server.status = 415
    skipped = pool_upload.run_once(game_running=never, gap=0)
    out["服务器不收这一份：跳过、记下来不再传"] = (skipped["sent"] == 0 and not skipped["error"]
                                          and str(old) in pool_upload.sent()["matches"])
    Server.status = None

    # 记录程序放进队列的：对上是哪一局才传（带答案、换成那一局的编号），传完两个文件都删
    pool_upload.QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    frame = pool_upload.QUEUE_DIR / "20261202_201500_000.jpg"
    Image.new("RGB", (64, 36), "purple").save(frame)
    frame.with_suffix(".json").write_text(json.dumps({"screen": "in_match", "reason": "random", "match": "1" * 16}), encoding="utf-8")
    waiting = pool_upload.run_once(game_running=never, gap=0)
    out["队列里的：还对不上是哪一局、又是刚存的，先不传"] = waiting["sent"] == 0 and frame.exists()
    (pool_upload.QUEUE_DIR / pool_upload.MAP_FILE).write_text(json.dumps({"1" * 16: old}), encoding="utf-8")
    done = pool_upload.run_once(game_running=never, gap=0)
    last = uploads()[-1][0]
    out["队列里的：对上了，带着那一局的答案和编号传上去、两个文件都删"] = (
        done["sent"] == 1 and last["reason"] == "random" and last["match"] == pool_upload.match_key(old)
        and last["answers"]["ended_at"] == "2026-11-01 10:00:00" and not frame.exists() and not frame.with_suffix(".json").exists())
    stray = pool_upload.QUEUE_DIR / "20261202_201600_000.jpg"
    Image.new("RGB", (64, 36), "teal").save(stray)
    stray.with_suffix(".json").write_text(json.dumps({"screen": "in_match", "reason": "random", "match": "2" * 16}), encoding="utf-8")
    long_ago = (datetime.now() - timedelta(days=2)).timestamp()
    os.utime(stray, (long_ago, long_ago))
    pool_upload.run_once(game_running=never, gap=0)
    out["队列里的：等了一天还对不上（比如靶场），不带答案照传"] = not stray.exists() and "answers" not in uploads()[-1][0]

    # 队列 .json 里的 match 是坏的（dict / list，不是字符串）：当没对上，照样传，不中断这一轮（2026-12-06）
    weird = []
    for i, value in enumerate(({"bad": 1}, ["2" * 16])):
        path = pool_upload.QUEUE_DIR / f"20261202_20170{i}_000.jpg"
        Image.new("RGB", (64, 36), "pink").save(path)
        path.with_suffix(".json").write_text(json.dumps({"screen": "in_match", "reason": "random", "match": value}),
                                            encoding="utf-8")
        os.utime(path, (long_ago, long_ago))
        weird.append(path)
    try:
        done = pool_upload.run_once(game_running=never, gap=0)
        wrong_match = None
    except Exception as e:  # noqa: BLE001
        done, wrong_match = {"sent": 0, "error": None}, e
    out[f"队列 .json 的 match 是 dict / list 时：当没对上，照样传，不中断这一轮（{wrong_match or done['sent']}）"] = (
        wrong_match is None and done["sent"] == 2 and not any(p.exists() for p in weird))
    # 服务器暂停 Evo 自动上传（2026-12-07，server/pool 的 EVO_UPLOAD_PAUSED）：查重就回 503 paused，
    # 这一轮停下、截图留在本机（不能当成"这一份不收"删掉），改回来以后照传
    held = pool_upload.QUEUE_DIR / "20261202_201700_000.jpg"
    Image.new("RGB", (64, 36), "olive").save(held)
    held.with_suffix(".json").write_text(json.dumps({"screen": "in_match", "reason": "random", "match": "1" * 16}), encoding="utf-8")
    Server.paused = True
    before = len(uploads())
    paused = pool_upload.run_once(game_running=never, gap=0)
    out[f"服务器暂停自动上传（查重回 503 paused）：这一轮停下，队列里的截图和信息文件都留着：{paused}"] = (
        paused["sent"] == 0 and paused["error"] and paused["left"] >= 1 and held.exists() and held.with_suffix(".json").exists()
        and len(uploads()) == before)
    Server.paused = False
    resumed = pool_upload.run_once(game_running=never, gap=0)
    out["恢复以后：留着的那张照传、传完删掉"] = resumed["sent"] >= 1 and not held.exists() and not held.with_suffix(".json").exists()

    # 设置里是"自动识别"语言时，总结页截图的语言按记录程序记下的这一局认出的语言填
    conn = storage.connect()
    auto = storage.insert_match(conn, {"ended_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                       "evidence_path": str(shot("20261202_220000", "01_220500.jpg", "navy", aspect="16:10"))})
    conn.commit()
    conn.close()
    (pool_upload.QUEUE_DIR / pool_upload.MAP_FILE).write_text(json.dumps({"1" * 16: old, "3" * 16: {"id": auto, "lang": "en", "aspect": "16:10"}}),
                                                               encoding="utf-8")
    pool_upload.run_once(game_running=never, gap=0)
    latest = uploads()[-1][0]
    out["自动识别语言时：总结页按记录程序记下的这一局的语言填"] = latest["match"] == pool_upload.match_key(auto) and latest["lang"] == "en"

    # 换一个 Evo 账户登录：传过的按账户分开
    out["换了账户：传过的按账户分开记"] = pool_upload.sent("b" * 32)["matches"] == {} and pool_upload.sent_count() > 0

    # 关掉：不再传
    pool_upload.turn_off()
    conn = storage.connect()
    storage.insert_match(conn, {"ended_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                "evidence_path": str(shot("20261202_210000", "01_210500.jpg", "orange"))})
    conn.commit()
    conn.close()
    Server.calls.clear()
    out["关掉以后：一个请求都不发"] = pool_upload.run_once(game_running=never, gap=0)["sent"] == 0 and not Server.calls
    return out


def panel_checks():
    import panel_app

    out = {}
    panel_app.app.config.update(DB=storage.DB_PATH, TESTING=True)
    client = panel_app.app.test_client()
    token = panel_app.app.config["TOKEN"]
    account.forget()
    page = client.get("/").get_data(as_text=True)
    out["没登录：侧边栏卡片写登录后开启，带「常驻」"] = "pool-top" in page and "登录后" in page and "常驻" in page and 'data-state="out"' in page
    refused = client.post("/pool/on", data={"token": token, "backfill": "1"}, headers={"X-Evo-Fetch": "1"})
    out["没登录不能开启"] = refused.status_code == 400 and not pool_upload.is_on()
    login()
    page = client.get("/settings").get_data(as_text=True)
    out["登录了没开：卡片写开启、有说明框，以前的默认勾上"] = ('data-state="off"' in page and 'id="pool-dialog"' in page
                                                 and re.search(r'name="backfill" checked', page) is not None
                                                 and "不打码" in page)
    on = client.post("/pool/on", data={"token": token, "backfill": "0"}, headers={"X-Evo-Fetch": "1"}).get_json()
    out["开启：记下开着、没勾以前的"] = on["ok"] and pool_upload.is_on() and app_settings.get(pool_upload.BACKFILL_KEY) is False
    page = client.get("/").get_data(as_text=True)
    out["开着：卡片写已贡献几份，没有说明框"] = 'data-state="on"' in page and "已贡献" in page and 'id="pool-dialog"' not in page
    out["浮层的状态要带面板的口令（别的网页问不到份数、名次）"] = client.get("/pool/status").status_code == 403
    status = client.get(f"/pool/status?t={token}").get_json()
    out[f"浮层：问到名次（网站上传的）、还有几份没传：{status}"] = (status["rank"] == 7 and status["web_items"] == 2
                                                    and isinstance(status["pending"], int) and not status["error"])
    # 服务器回的 account 不是对象（改坏、接口变了）：当没有，不抛 AttributeError（调用方只接 PoolError，以前 /pool/status 500）
    saved_me = Server.me
    Server.me = {**Server.me, "account": ["不是对象"]}
    app_settings.set_value(pool_upload.ME_KEY, None)
    try:
        answer = client.get(f"/pool/status?t={token}")
        bad_account = answer.status_code
    except Exception:  # noqa: BLE001
        bad_account = None
    finally:
        Server.me = saved_me
    cached = app_settings.get(pool_upload.ME_KEY) or {}
    out[f"服务器回的 account 不是对象时：/pool/status 照样 200，名字那几项当空（{bad_account}）"] = (
        bad_account == 200 and cached.get("show_name") is False and cached.get("name_block") == "")
    Server.calls.clear()
    client.get(f"/pool/status?t={token}")
    out["10 分钟内再打开浮层：不再问服务器"] = ("GET", "/v1/me") not in Server.calls
    Server.show_name_error = "name_not_allowed"
    bad = client.post("/pool/show-name", data={"token": token, "show": "1"}, headers={"X-Evo-Fetch": "1"}).get_json()
    out["昵称不能上榜：说为什么"] = not bad["ok"] and "昵称" in bad["text"]
    Server.show_name_error = None
    good = client.post("/pool/show-name", data={"token": token, "show": "1"}, headers={"X-Evo-Fetch": "1"}).get_json()
    out["榜上显示昵称"] = good["ok"] and app_settings.get(pool_upload.ME_KEY)["show_name"] is True
    # 点"显示昵称"时服务器回的 account 不是对象：和 /pool/status 一样当没有，不抛 AttributeError（以前 /pool/show-name 500）
    saved_me = Server.me
    Server.me = {**Server.me, "account": "不是对象"}
    try:
        answer = client.post("/pool/show-name", data={"token": token, "show": "1"}, headers={"X-Evo-Fetch": "1"})
        odd_account = answer.status_code
    except Exception:  # noqa: BLE001
        odd_account = None
    finally:
        Server.me = saved_me
    out[f"点显示昵称时服务器回的 account 不是对象：照样 200，当成没显示（{odd_account}）"] = (
        odd_account == 200 and app_settings.get(pool_upload.ME_KEY)["show_name"] is False)
    client.post("/pool/off", data={"token": token}, headers={"X-Evo-Fetch": "1"})
    out["关掉"] = not pool_upload.is_on()
    return out


def main():
    print("素材池（没开不发请求、传证据截图和答案、待确认的等确认、不重复传、只传开启以后的、Apex 开了停、429 停 415 跳过、队列、侧边栏卡片）")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = pool_upload.POOL_URL
    pool_upload.POOL_URL = f"http://127.0.0.1:{server.server_address[1]}"  # 绝不连到真正的素材池
    try:
        rows = setup_matches()
        checks = {**upload_checks(rows), **rule_checks(), **panel_checks()}
    finally:
        pool_upload.POOL_URL = url
        server.shutdown()
        account.forget()
        for key in (pool_upload.ON_KEY, pool_upload.SINCE_KEY, pool_upload.BACKFILL_KEY, pool_upload.ME_KEY):
            app_settings.set_value(key, None)
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
