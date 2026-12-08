"""Evo 账户（account.py）和云备份（cloud_backup.py）。不联网：账户服务器由本机的小服务器冒充
（和 server/account/worker.js 一样回答），绝不连真正的 account.evotracker.cn。

- 没登录：一个请求都不发；备份什么都不做
- 登录：发验证码、输错时说还能试几次、对了存登录钥匙（用 Windows 加密，文件里看不到钥匙）、带上设备编号和电脑名字、建议的昵称
- 登录钥匙失效（服务器回 401）：本机退出登录
- 改昵称（本机先挡掉空的、太长的；30 天只能改一次，注册时的不算、改成一样的不算，没到时间说哪天能再改）、换邮箱、在别处改了昵称打开账户页时跟着变、退出、注销
- 云备份：压缩包里是数据库和展示名；没变就不传；离上次不到 3 小时、Apex 开着都不传；带上设备编号、局数、表结构版本
- 设备编号：登录时一起存进 account_login.bin，settings.json 里的丢了、重装以后也照样能备份；对不上时不退出登录
  （401 device_mismatch），只提示在账户页退出登录再用邮箱验证码登录一次（2026-12-06）
- 恢复：恢复前另存这台电脑的数据库、恢复后对局和展示名都回来；坏的备份不动这台电脑的数据库；Apex 开着不能恢复
- 账户页：没登录是填邮箱登录；登录（建议的昵称）、换头像（传奇头像 + 颜色、自己的图片）、"打开 Evo 时先看"、立即备份、改昵称（点保存、先确认；改过以后输入框锁住、写哪天能再改）、退出；
  侧边栏的账户块跟着变；设置页不再有"账号"一栏

运行：python tests/test_account.py
"""

import gzip
import http.server
import io
import json
import os
import re
import tarfile
import threading
import time
import urllib.parse
from datetime import datetime
from unittest import mock

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import account
import app_settings
import cloud_backup
import game_detect
import match_sync
import storage
from paths import DB_PATH

os.environ["no_proxy"] = "127.0.0.1,localhost"
# 账户页没登录时那段话（2026-12-08 用户写的原话，一字不改；account.html 的 .acct-intro）
INTRO = ("为了有多端同步需求的玩家，Evo提供云端同步的功能，由于Evo社区项目的性质，我无法承诺提供一个稳定的账户登录体验。"
         "不过好消息是，你并不需要一个账户便可以使用Evo的全部核心功能，因此，登录功能并不是强制的，"
         "我也承诺永远不会像部分软件一样要求玩家一定要登录才能使用这个软件。")


class Server:
    """冒充的账户服务器（照 server/account/worker.js 的接口）。"""

    @classmethod
    def reset(cls):
        cls.calls = []          # (方法, 路径)
        cls.codes = {}          # 邮箱 → 验证码
        cls.tries = {}
        cls.accounts = {}       # 账户编号 → {id, email, nickname}
        cls.tokens = {}         # 钥匙 → 账户编号
        cls.backups = {}        # (账户, 电脑, 日期) → (字节, 头)
        cls.logins = []         # 登录请求的内容
        cls.nick_at = {}        # 账户编号 → 上次改昵称的时刻（毫秒；注册时那个不算）
        cls.sync_uploads = []
        cls.fail_sync = False
        cls.now_ms = None       # 冒充的"现在"（毫秒）；None 是真的现在
        cls.device_mismatch = False  # True：传备份时当我们是"另一台电脑"（回 401 device_mismatch）


NICK_WAIT_MS = 30 * 86400 * 1000  # 昵称 30 天只能改一次（2026-12-05 用户定的，和 worker.js 一样）


def _now_ms():
    return Server.now_ms if Server.now_ms is not None else int(time.time() * 1000)


def _view(acc):
    """账户的回答带上 nick_next：下次能改昵称的时刻，现在就能改是 None（和 worker.js 一样）。"""
    last = Server.nick_at.get(acc["id"])
    after = last + NICK_WAIT_MS if last else None
    return {**acc, "nick_next": after if after and after > _now_ms() else None}


Server.reset()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, body, raw=None):
        data = raw if raw is not None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/gzip" if raw is not None else "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _me(self):
        auth = self.headers.get("Authorization", "")
        return Server.accounts.get(Server.tokens.get(auth.removeprefix("Bearer ")))

    def _body(self):
        size = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(size) if size else b""

    def _handle(self, method):
        url = urllib.parse.urlparse(self.path)
        Server.calls.append((method, url.path))
        raw = self._body()
        body = json.loads(raw) if raw and self.headers.get("Content-Type") == "application/json" else {}
        if method == "POST" and url.path == "/v1/code":
            if "@" not in body.get("email", ""):
                return self._send(400, {"ok": False, "error": "bad_email"})
            Server.codes[body["email"].lower()] = "123456"
            return self._send(200, {"ok": True, "wait": 60})
        if method == "POST" and url.path == "/v1/login":
            Server.logins.append(body)
            email = body["email"].lower()
            if Server.codes.get(email) != body.get("code"):
                Server.tries[email] = Server.tries.get(email, 0) + 1
                return self._send(400, {"ok": False, "error": "bad_code", "left": 5 - Server.tries[email]})
            del Server.codes[email]
            found = next((a for a in Server.accounts.values() if a["email"] == email), None)
            if found is None:
                found = {"id": f"{len(Server.accounts) + 1:032x}", "email": email, "nickname": body.get("nickname") or "玩家"}
                Server.accounts[found["id"]] = found
            token = f"t{len(Server.tokens):042d}"
            Server.tokens[token] = found["id"]
            return self._send(200, {"ok": True, "token": token, "account": _view(found)})
        me = self._me()
        if me is None:
            return self._send(401, {"ok": False, "error": "signed_out"})
        if url.path == "/v1/me":
            if method == "POST" and body["nickname"] != me["nickname"]:  # 改成和现在一样的不算一次
                last = Server.nick_at.get(me["id"])
                if last and _now_ms() - last < NICK_WAIT_MS:
                    return self._send(409, {"ok": False, "error": "nickname_wait", "until": last + NICK_WAIT_MS})
                me["nickname"] = body["nickname"]
                Server.nick_at[me["id"]] = _now_ms()
            return self._send(200, {"ok": True, "account": _view(me)})
        if url.path == "/v1/email/code":
            Server.codes["change:" + body["email"]] = "654321"
            return self._send(200, {"ok": True, "wait": 60})
        if url.path == "/v1/email":
            if Server.codes.get("change:" + body["email"]) != body.get("code"):
                return self._send(400, {"ok": False, "error": "bad_code", "left": 4})
            me["email"] = body["email"]
            return self._send(200, {"ok": True, "account": _view(me)})
        if url.path == "/v1/logout":
            Server.tokens = {k: v for k, v in Server.tokens.items() if v != me["id"] or k != self.headers["Authorization"][7:]}
            return self._send(200, {"ok": True})
        if url.path == "/v1/delete":
            n = sum(1 for k in Server.backups if k[0] == me["id"])
            Server.backups = {k: v for k, v in Server.backups.items() if k[0] != me["id"]}
            Server.accounts.pop(me["id"])
            Server.tokens = {k: v for k, v in Server.tokens.items() if v != me["id"]}
            return self._send(200, {"ok": True, "backups": n})
        if method == "PUT" and url.path == "/v1/matches":
            Server.sync_uploads.append((me["id"], body))
            if Server.fail_sync:
                return self._send(503, {"ok": False, "error": "busy"})
            return self._send(200, {"ok": True})
        if method == "PUT" and url.path == "/v1/backup":
            if Server.device_mismatch:  # 2026-12-06：设备编号对不上，和"钥匙失效"分开回
                return self._send(401, {"ok": False, "error": "device_mismatch"})
            head = {k: self.headers.get(k) for k in ("X-Evo-Device", "X-Evo-Label", "X-Evo-Matches", "X-Evo-Last",
                                                    "X-Evo-Version", "X-Evo-Schema", "Content-Type")}
            Server.backups[(me["id"], head["X-Evo-Device"], "2026-12-01")] = (raw, head)
            return self._send(200, {"ok": True, "day": "2026-12-01", "size": len(raw)})
        if url.path == "/v1/backups":
            items = [{"device": d, "day": day, "label": urllib.parse.unquote(h["X-Evo-Label"]),
                      "matches": int(h["X-Evo-Matches"]), "size": len(b), "at": 1, "last": h["X-Evo-Last"],
                      "version": h["X-Evo-Version"], "schema": int(h["X-Evo-Schema"]), "mine": d == account.device_id()}
                     for (a, d, day), (b, h) in Server.backups.items() if a == me["id"]]
            return self._send(200, {"ok": True, "backups": items})
        if url.path == "/v1/backup":
            q = urllib.parse.parse_qs(url.query)
            found = Server.backups.get((me["id"], q["device"][0], q["day"][0]))
            if found is None:
                return self._send(404, {"ok": False, "error": "not_found"})
            return self._send(200, None, raw=found[0])
        return self._send(404, {"ok": False, "error": "not_found"})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")


def add_match(conn, ended_at, name="测试玩家甲"):
    return storage.insert_match(conn, {"ended_at": ended_at, "player_name": name, "mode": "ranked", "map": "世界边缘",
                                       "legend": "恶灵", "placement": 3, "kills": 4, "damage": 1234, "rp_delta": 56,
                                       "needs_review": 0})


def count(db):
    conn = storage.connect(db)
    try:
        return conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    finally:
        conn.close()


def account_checks():
    out = {}
    out["没登录：state() 是 None，不联网"] = account.state() is None and not Server.calls
    out["没登录：备份什么都不做"] = cloud_backup.backup_now() is None and cloud_backup.due() is False and not Server.calls
    out["邮箱打码"] = account.mask("12345678@qq.com") == "1***@qq.com" and account.mask("a@b.com") == "a@b.com"

    wait = account.send_code(" Me@QQ.com ")
    out["发验证码：回再过几秒能重发"] = wait == 60 and Server.codes.get("me@qq.com") == "123456"
    try:
        account.send_code("不对")
        out["邮箱格式不对：报错"] = False
    except account.AccountError as e:
        out["邮箱格式不对：报错"] = str(e) == "邮箱格式不对" and e.code == "bad_email"
    try:
        account.login("me@qq.com", "000000", nickname="EvoPlayer")
        out["验证码不对：说还能试几次"] = False
    except account.AccountError as e:
        out["验证码不对：说还能试几次"] = str(e) == "验证码不对，还能再试 4 次" and account.state() is None

    me = account.login("me@qq.com", "123456", nickname="EvoPlayer")
    sent = Server.logins[-1]
    out["登录：带上设备编号、电脑名字、建议的昵称"] = (len(sent["device"]) == 32 and sent["device"] == account.device_id()
                                             and sent["label"] == account.device_label() and sent["nickname"] == "EvoPlayer")
    out["登录：记下账户"] = me == {"id": "1".rjust(32, "0"), "email": "me@qq.com", "nickname": "EvoPlayer"} and account.state() == me
    stored = account.STORE.read_bytes()
    out["登录钥匙用 Windows 加密存着（文件里看不到钥匙和邮箱）"] = (account.STORE.exists() and b"me@qq.com" not in stored
                                                     and account.token().encode() not in stored)
    # 2026-12-06：设备编号登录时一起存进 account_login.bin（settings.json 丢了、重装以后也还对得上，不用重新收验证码）
    out["登录：设备编号一起存进 account_login.bin（加密文件里看不到明文编号）"] = (
        (account._load() or {}).get("device") == sent["device"]
        and sent["device"].encode() not in account.STORE.read_bytes())
    # 2026-12-06 复核指出的分支：老版本存的钥匙里没有 device，以前走到 settings 那条就直接 return、从没回写，
    # 于是"settings.json 丢了也能备份"只对重新登录过的人生效。现在返回 settings 那份时也补写。
    account._save({k: v for k, v in (account._load() or {}).items() if k != "device"})  # 退回老钥匙
    got = account.device_id()                        # 这一次应该补进 bin
    app_settings.set_value("account_device", None)   # settings.json 丢了
    out["老钥匙（bin 里没有编号）：取一次就补写进去，settings.json 丢了也还是同一个编号"] = (
        got == sent["device"] and (account._load() or {}).get("device") == got
        and account.device_id() == got)

    out["改昵称：空的本机就挡掉"] = _raises(lambda: account.set_nickname("  "), "昵称不能是空的")
    out["改昵称：太长本机就挡掉"] = _raises(lambda: account.set_nickname("一" * 17), "昵称最多 16 个字")
    out["注册时的昵称不算一次：刚登录就能改"] = account.nick_next() is None
    out["改昵称"] = account.set_nickname(" 黄指导 ")["nickname"] == "黄指导" and Server.accounts[me["id"]]["nickname"] == "黄指导"
    until = Server.nick_at[me["id"]] + NICK_WAIT_MS
    out["改了以后记下 30 天后才能再改（nick_next，不联网就能问）"] = account.nick_next() == until
    calls = len(Server.calls)
    account.set_nickname("黄指导")
    out["改成和现在一样的：不算一次，照样能存"] = Server.calls[calls:] == [("POST", "/v1/me")] and account.nick_next() == until
    out["30 天里再改：服务器回 nickname_wait，说哪天以后才能再改，昵称不变"] = (
        _raises(lambda: account.set_nickname("又改了"), f"昵称 30 天只能改一次，{account.nick_time_text(until)} 以后才能再改")
        and Server.accounts[me["id"]]["nickname"] == "黄指导")
    out["能再改的时刻写成\"12月20日 21:00\""] = account.nick_time_text(
        datetime(2026, 12, 20, 21, 0).timestamp() * 1000) == "12月20日 21:00"
    out["过了时间（nick_next 早于现在）当成现在就能改"] = account.nick_next(now=until / 1000 + 1) is None

    Server.accounts[me["id"]]["nickname"] = "在别的电脑上改的"
    Server.nick_at[me["id"]] -= NICK_WAIT_MS  # 别的电脑上改的是 30 天以前
    out["打开账户页时向服务器核对：昵称跟着变，能不能改也跟着变"] = (
        account.refresh()["nickname"] == "在别的电脑上改的" and account.nick_next() is None)

    account.email_code("new@163.com")
    out["换邮箱：验证码不对报错"] = _raises(lambda: account.change_email("new@163.com", "000000"), "验证码不对，还能再试 4 次")
    out["换邮箱"] = account.change_email("new@163.com", "654321")["email"] == "new@163.com"

    Server.tokens.clear()  # 钥匙在别处作废了
    out["钥匙失效：refresh 返回 None、本机退出登录"] = account.refresh() is None and account.state() is None and not account.STORE.exists()

    Server.codes["new@163.com"] = "123456"
    account.login("new@163.com", "123456")
    calls = len(Server.calls)
    account.logout()
    out["退出：告诉服务器、本机删掉钥匙"] = Server.calls[calls:] == [("POST", "/v1/logout")] and account.state() is None
    return out


def _raises(action, text):
    try:
        action()
    except account.AccountError as e:
        return str(e) == text
    return False


def backup_checks():
    out = {}
    db = storage.DB_PATH
    conn = storage.connect(db)
    for i in range(3):
        add_match(conn, f"2026-11-30 2{i}:00:00")
    add_match(conn, "2026-11-30 23:30:00", name="小号的名字")
    conn.close()
    app_settings.set_value(cloud_backup.DISPLAY_NAMES_KEY, {db.name: {"2": "小号"}})
    app_settings.set_value(cloud_backup.DEFAULT_VIEW_KEY, {db.name: "recent"})

    data, info = cloud_backup.make_archive(db)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        names = sorted(tar.getnames())
        extras = json.loads(tar.extractfile("extras.json").read())
    out["压缩包：gzip，里面是 evo.db 和 extras.json"] = data[:2] == b"\x1f\x8b" and names == ["evo.db", "extras.json"]
    out["extras 里有展示名和\"打开 Evo 时先看\""] = extras == {"display_names": {"2": "小号"}, "default_view": "recent"}
    out["信息：局数、最后一局、表结构版本"] = (info["matches"] == 4 and info["last"] == "2026-11-30 23:30:00"
                                       and info["schema"] == storage.SCHEMA_VERSION)
    again, info2 = cloud_backup.make_archive(db)
    out["同一个数据库：指纹一样"] = info2["hash"] == info["hash"]

    Server.codes["me@qq.com"] = "123456"
    me = account.login("me@qq.com", "123456")
    with mock.patch.object(game_detect, "game_running", return_value=False):
        out["登录了、没传过：该传了"] = cloud_backup.due() is True
        result = cloud_backup.backup_now()
    key = (me["id"], account.device_id(), "2026-12-01")
    sent, head = Server.backups.get(key, (b"", {}))
    out["传了一份：带上设备编号、局数、表结构版本、电脑名字"] = (result == {"ok": True, "matches": 4, "size": len(data)}
                                                 and head["X-Evo-Matches"] == "4" and head["Content-Type"] == "application/gzip"
                                                 and head["X-Evo-Schema"] == str(storage.SCHEMA_VERSION)
                                                 and urllib.parse.unquote(head["X-Evo-Label"]) == account.device_label())
    out["传上去的和本机打的包一样"] = sent == data
    # 2026-12-06：设备编号对不上 != 登录失效。以前服务器把这一种也回 signed_out，客户端收到 401 就把本机的
    # 登录信息删了——玩家被登出、还得重新收验证码，真正的原因也被掩盖成"还没登录"
    Server.device_mismatch = True
    with mock.patch.object(game_detect, "game_running", return_value=False):
        try:
            cloud_backup.backup_now(force=True)
        except account.AccountError as e:
            said = str(e)
        else:
            said = ""
    Server.device_mismatch = False
    with mock.patch.object(game_detect, "game_running", return_value=False):
        try:
            retried = cloud_backup.backup_now(force=True)
        except account.AccountError:
            retried = None
    out["设备编号对不上：写明原因、不退出登录；编号恢复了照常能传（2026-12-06）"] = (
        "备份编号" in said and account.state() is not None and (retried or {}).get("ok") is True)
    out["设备编号对不上：提示在账户页点「退出登录」，再用邮箱验证码登录一次"] = (
        "在账户页点\"退出登录\"，再用邮箱验证码登录一次" in said)
    # 2026-12-06 维护者要的：settings.json 里的设备编号丢了（换过数据文件夹、重装过）也照样能备份——
    # 登录时一起存进 account_login.bin 的那份还在，不用重新收验证码
    device = account.device_id()
    app_settings.set_value(account.DEVICE_KEY, None)
    with mock.patch.object(game_detect, "game_running", return_value=False):
        loose = cloud_backup.backup_now(force=True)
    out["settings.json 里的设备编号丢了：用 account_login.bin 里的那份，备份照样成功（2026-12-06）"] = (
        (loose or {}).get("ok") is True and app_settings.get(account.DEVICE_KEY) is None
        and account.device_id() == device
        and Server.backups.get((me["id"], device, "2026-12-01")) is not None)
    app_settings.set_value(account.DEVICE_KEY, device)
    last = cloud_backup.last()
    out["记下上次传的"] = last["hash"] == info["hash"] and last["matches"] == 4 and last["day"] == "2026-12-01"
    calls = len(Server.calls)
    with mock.patch.object(game_detect, "game_running", return_value=False):
        out["刚传过：不到 3 小时不该传"] = cloud_backup.due() is False
        out["没变：不传"] = cloud_backup.backup_now()["skipped"] is True and len(Server.calls) == calls
    with mock.patch.object(game_detect, "game_running", return_value=True):
        app_settings.set_value(cloud_backup.LAST_KEY, {**last, "at": "2026-11-01T00:00:00"})
        out["Apex 开着：不该传"] = cloud_backup.due() is False
    with mock.patch.object(game_detect, "game_running", return_value=False):
        out["离上次超过 3 小时：该传了"] = cloud_backup.due() is True

    # 换了电脑：数据库只有 1 局，展示名没有 → 恢复
    listed = cloud_backup.list_backups()
    out["列出云端的备份"] = len(listed) == 1 and listed[0]["matches"] == 4 and listed[0]["mine"] is True
    conn = storage.connect(db)
    conn.execute("DELETE FROM matches")
    conn.commit()
    add_match(conn, "2026-12-01 10:00:00")
    conn.close()
    app_settings.set_value(cloud_backup.DISPLAY_NAMES_KEY, {})
    with mock.patch.object(game_detect, "game_running", return_value=True):
        out["Apex 开着：不能恢复"] = _raises(lambda: cloud_backup.restore(listed[0]["device"], "2026-12-01"),
                                       "Apex 开着的时候不能恢复，关掉游戏再试") and count(db) == 1
    with mock.patch.object(game_detect, "game_running", return_value=False):
        done = cloud_backup.restore(listed[0]["device"], "2026-12-01")
    out["恢复：对局回来了"] = done["matches"] == 4 and count(db) == 4
    out["恢复前另存了这台电脑的数据库（里面是原来那 1 局）"] = done["saved"].exists() and count(done["saved"]) == 1
    out["恢复：展示名、\"打开 Evo 时先看\"也回来了"] = (app_settings.get(cloud_backup.DISPLAY_NAMES_KEY) == {db.name: {"2": "小号"}}
                                            and app_settings.get(cloud_backup.DEFAULT_VIEW_KEY) == {db.name: "recent"})

    # 坏的备份：不动这台电脑的数据库
    Server.backups[(me["id"], "f" * 32, "2026-11-30")] = (gzip.compress(b"not a tar"), head)
    with mock.patch.object(game_detect, "game_running", return_value=False):
        out["坏的备份：报错，这台电脑的数据库不动"] = (_raises(lambda: cloud_backup.restore("f" * 32, "2026-11-30"),
                                                       "下载的备份打不开（坏了）") and count(db) == 4)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            junk = b"this is not sqlite" * 100
            info = tarfile.TarInfo("evo.db")
            info.size = len(junk)
            tar.addfile(info, io.BytesIO(junk))
        Server.backups[(me["id"], "e" * 32, "2026-11-30")] = (buffer.getvalue(), head)
        out["里面不是数据库：报错，不动"] = (_raises(lambda: cloud_backup.restore("e" * 32, "2026-11-30"),
                                                "下载的备份不是 Evo 的数据库") and count(db) == 4)
        out["云端没有这份：报错"] = _raises(lambda: cloud_backup.restore("d" * 32, "2026-11-30"), "云端没有这份备份")

    deleted = account.delete_account()
    out["注销：服务器删了备份，本机退出登录"] = deleted == 3 and account.state() is None and not Server.backups
    return out


def panel_checks():
    """账户页（panel_account.py、account.html）和侧边栏的账户块。"""
    import cv2
    import numpy as np

    import panel_account
    import panel_app

    out = {}
    panel_app.app.config.update(DB=storage.DB_PATH, TESTING=True)
    token = panel_app.app.config["TOKEN"]
    client = panel_app.app.test_client()
    fetch = {"X-Evo-Fetch": "1"}

    page = client.get("/account").get_data(as_text=True)
    out["没登录：账户页是填邮箱登录，没有云备份，游戏账号照样能管"] = (
        'id="login-email"' in page and 'id="h-backup"' not in page and 'id="h-games"' in page and "还没登录" in page)
    out["没登录：邮箱登录框上面是用户 12-08 写的那段话（一字不改），旧的那句和清单都没有"] = (
        page.count(f'<p class="acct-intro">{INTRO}</p>') == 1
        and page.find('class="acct-intro"') < page.find('id="login-email"')
        and "登录后战绩自动备份到云端" not in page and "acct-hero-why" not in page and "不登录完全不影响" not in page)
    out["没带口令不能提交"] = client.post("/account/code", data={"email": "me@qq.com"}).status_code == 403
    sent = client.post("/account/code", data={"token": token, "email": "me@qq.com"}, headers=fetch).get_json()
    out["账户页发验证码"] = sent["ok"] and sent["wait"] == 60
    wrong = client.post("/account/login", data={"token": token, "email": "me@qq.com", "code": "000000"}, headers=fetch)
    out["验证码不对：回 400 和原因"] = wrong.status_code == 400 and wrong.get_json()["text"].startswith("验证码不对")
    Server.codes["me@qq.com"] = "123456"
    done = client.post("/account/login", data={"token": token, "email": "me@qq.com", "code": "123456"}, headers=fetch)
    out["登录：建议的昵称是打得最多的游戏账号"] = done.get_json()["ok"] and Server.logins[-1]["nickname"] == "测试玩家甲"
    page = client.get("/account").get_data(as_text=True)
    out["登录了：头像、昵称、打码的邮箱、云备份、退出、注销；页面顶部说已登录"] = (
        "已登录：" in page and 'id="h-backup"' in page and 'id="av-open"' in page and "m***@qq.com" in page
        and 'id="logout-form"' in page and 'id="delete-open"' in page and 'value="测试玩家甲"' in page)
    unsigned = client.post("/account/match-sync", data={"enabled": "1"})
    enabled = client.post("/account/match-sync", data={"token": token, "enabled": "1"}, headers=fetch)
    matching = match_sync.enabled(account.state()["id"])
    paused = client.post("/account/match-sync", data={"token": token, "enabled": "0"}, headers=fetch)
    out["账户页的手机同步默认关闭，开启和暂停只针对登录账户"] = (
        'id="match-sync-toggle" aria-pressed="false"' in page and unsigned.status_code == 403
        and enabled.get_json()["ok"] and matching and paused.get_json()["ok"] and not match_sync.enabled(account.state()["id"]))
    dialog = re.search(r'id="delete-dialog".*?</dialog>', page, re.S)
    out["注销确认框：说清楚会删掉账户和备份、素材池里传的截图和数据、分享的启动项方案和赞踩（服务器注销时先删那两边）"] = (
        dialog is not None and all(text in dialog.group(0) for text in (
            "m***@qq.com）和所有电脑的备份", "你传到 Evo 素材池的截图和数据", "你分享的启动项方案，和你点过的赞、踩", "不能恢复")))
    out["登录了：账户页没有那段\"登录不是强制的\"的话"] = "acct-intro" not in page and INTRO[:12] not in page
    home = client.get("/").get_data(as_text=True)
    out["侧边栏账户块：头像（昵称第一个字）和昵称；菜单里是昵称和打码的邮箱"] = (
        re.search(r'class="avatar" data-avcolor="red" aria-hidden="true">测</span>', home) is not None
        and 'class="acct-chip-name">测试玩家甲<' in home
        and '<div class="acct-menu-name">测试玩家甲</div><div class="acct-menu-mail">m***@qq.com</div>' in home)

    bad = client.post("/account/avatar", data={"token": token, "kind": "legend", "value": "nobody"}, headers=fetch)
    legend = panel_account.LEGENDS[0][0]
    client.post("/account/avatar", data={"token": token, "kind": "legend", "value": legend}, headers=fetch)
    client.post("/account/avatar", data={"token": token, "color": "blue"}, headers=fetch)
    home = client.get("/").get_data(as_text=True)
    out["换头像：传奇头像 + 蓝色，侧边栏跟着变；不认识的不收"] = (
        bad.status_code == 400 and app_settings.get(panel_account.AVATAR_KEY) == {"kind": "legend", "value": legend, "color": "blue"}
        and f'legends/{legend}.svg' in home and 'class="avatar is-legend" data-avcolor="blue"' in home)
    image = np.zeros((300, 500, 3), np.uint8)
    image[:, :] = (40, 90, 200)
    png = cv2.imencode(".png", image)[1].tobytes()
    up = client.post("/account/avatar/photo", data={"token": token, "photo": (io.BytesIO(png), "me.png")},
                     headers=fetch, content_type="multipart/form-data")
    saved = cv2.imread(str(panel_account.PHOTO_PATH))
    junk = client.post("/account/avatar/photo", data={"token": token, "photo": (io.BytesIO(b"not an image"), "x.png")},
                       headers=fetch, content_type="multipart/form-data")
    home = client.get("/").get_data(as_text=True)
    out["自己的图片：裁成 256×256 存在本机，侧边栏用它；不是图片不收"] = (
        up.get_json()["ok"] and saved is not None and saved.shape == (256, 256, 3)
        and "/account/avatar.png?v=" in home and junk.status_code == 400
        and client.get("/account/avatar.png").status_code == 200)

    conn = storage.connect()
    ids = {a["name"]: a["id"] for a in storage.accounts(conn)}
    storage.answer_name(conn, "小号的名字")
    conn.close()
    other = ids["测试玩家甲"]
    saved_view = client.post("/account/default-view", data={"token": token, "view": str(other)}, headers=fetch)
    nobody = client.post("/account/default-view", data={"token": token, "view": "999"}, headers=fetch)
    fresh = panel_app.app.test_client().get("/").get_data(as_text=True)
    out["打开 Evo 时先看：存了，新开的窗口看的就是它；不存在的游戏账号不收"] = (
        saved_view.get_json()["ok"] and nobody.status_code == 400
        and re.search(r'class="acct-chip-sub num">测试玩家甲<', fresh) is not None)
    client.post("/account/default-view", data={"token": token, "view": "recent"}, headers=fetch)

    with mock.patch.object(game_detect, "game_running", return_value=False):
        backed = client.post("/account/backup", data={"token": token}, headers=fetch).get_json()
    listed = client.get("/account/backups", headers=fetch).get_json()
    out["立即备份、列出云端的备份"] = backed["ok"] and listed["ok"] and len(listed["backups"]) >= 1
    page = client.get("/account").get_data(as_text=True)
    out["备份完：页面顶部说已备份，\"上次备份\"写着时间"] = "已备份到云端" in page and "今天 " in page

    form = re.search(r'<form[^>]*id="nick-form"[^>]*>.*?</form>', page, re.S).group(0)
    out["改昵称：写 30 天只能改一次（别的说明不写）；不再改了就存，点'保存'（先弹确认框）"] = (
        "30 天只能改一次" in form and "组队大厅" not in form and "data-autosave" not in form
        and 'id="nick-save" disabled>保存</button>' in form and '<dialog class="dialog" id="nick-dialog"' in page)
    nick = client.post("/account/nickname", data={"token": token, "nickname": "黄指导"}, headers=fetch).get_json()
    out["改昵称：保存以后页面重新打开"] = nick == {"ok": True, "text": "已保存：黄指导", "reload": True}
    page = client.get("/account").get_data(as_text=True)
    form = re.search(r'<form[^>]*id="nick-form"[^>]*>.*?</form>', page, re.S).group(0)
    when = account.nick_time_text(account.nick_next())
    out["改过以后：输入框不能改、没有保存按钮，写着哪天以后才能再改"] = (
        re.search(r'<input type="text" id="acct-nick"[^>]*disabled>', form) is not None and 'id="nick-save"' not in form
        and f'<span class="num">{when}</span> 以后才能再改' in form)
    again = client.post("/account/nickname", data={"token": token, "nickname": "又改了"}, headers=fetch)
    out["30 天里再改（比如别的窗口）：回 400 和原因（写哪天能再改）"] = (
        again.status_code == 400 and again.get_json()["text"] == f"昵称 30 天只能改一次，{when} 以后才能再改")
    dialog = re.search(r'id="delete-dialog".*?</dialog>', page, re.S)
    out["注销确认框：也说会删掉组队大厅的车、申请、评分和鸽子"] = "你在组队大厅的车、申请、评分和鸽子" in dialog.group(0)

    client.post("/account/logout", data={"token": token}, headers=fetch)
    home = client.get("/").get_data(as_text=True)
    side = re.search(r'<header class="side" id="side">.*?</header>', home, re.S).group(0)
    out["退出：侧边栏写游戏账号、不写\"未登录\"，菜单里没有登录那一块（2026-12-08 左上角不放登录）"] = (
        account.state() is None and "未登录" not in side and "用邮箱登录" not in side
        and 'class="acct-menu-head"' not in side and 'class="acct-chip-name">测试玩家甲<' not in side)
    settings = client.get("/settings").get_data(as_text=True)
    out["设置页不再有\"账号\"一栏（挪到账户页了）"] = 'id="h-accounts"' not in settings and 'class="account-block"' not in settings
    panel_account.PHOTO_PATH.unlink(missing_ok=True)
    app_settings.set_value(panel_account.AVATAR_KEY, None)
    return out


def _game(conn, name, day, damage, started="20:00:00", ended="20:20:00"):
    return storage.insert_match(conn, {"started_at": f"{day} {started}", "ended_at": f"{day} {ended}", "player_name": name,
                                       "mode": "ranked", "map": "世界边缘", "legend": "恶灵", "placement": 2, "kills": 3,
                                       "damage": damage, "rp_delta": 40, "rank_tier": "钻石", "rank_division": "II",
                                       "rank_progress": 300, "needs_review": 0})


def _wipe(conn):
    for table in ("matches", "teammates", "readings", "weapon_holds", "lobby_readings", "season_stats", "player_names"):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()


def _season(conn, name, season, games):
    conn.execute("INSERT INTO season_stats (player_name, season, kind, games, read_at, status) VALUES (?, ?, 'all', ?, ?, 'saved')",
                 (name, season, games, "2026-11-20 10:00:00"))
    conn.commit()


def _upload(path, device, day, me):
    data, info = cloud_backup.make_archive(path)
    Server.backups[(me["id"], device, day)] = (data, {"X-Evo-Device": device, "X-Evo-Label": "other", "X-Evo-Matches": str(info["matches"]),
                                                      "X-Evo-Last": info["last"], "X-Evo-Version": "0.7.8", "X-Evo-Schema": "9",
                                                      "Content-Type": "application/gzip"})


def merge_checks():
    """合并（cloud_backup.merge、账户页"合并进来"）：另一台电脑的那一份里这台电脑没有的局加进来，已有的不动。"""
    import panel_app

    out = {}
    db = storage.DB_PATH
    other = db.with_name("other_pc.db")
    # 这台电脑：主号 3 局（第 2 局另一台也有、第 3 局另一台的伤害不一样），1 次大厅，1 条赛季
    conn = storage.connect(db)
    _wipe(conn)
    _game(conn, "Main", "2026-11-20", 1000)
    _game(conn, "Main", "2026-11-21", 2000)
    _game(conn, "Main", "2026-11-22", 3000)
    storage.save_lobby(conn, {"read_at": "2026-11-21 21:00:00", "player_name": "Main", "rank_tier": "钻石", "rank_division": "II",
                              "rank_progress": 300, "score": 10300})
    _season(conn, "Main", 31, 50)
    storage.sync_names(conn)
    conn.close()
    app_settings.set_value(cloud_backup.DISPLAY_NAMES_KEY, {db.name: {"1": "我的主号"}, other.name: {"1": "别的叫法", "2": "小号"}})
    # 另一台电脑：第 2 局一样、第 3 局伤害不一样、新的第 4 局（带队友、读数、武器）、小号的第 5 局；大厅一次重复一次新的；赛季一条重复一条新的
    o = storage.connect(other)
    _wipe(o)
    _game(o, "Main", "2026-11-21", 2000)
    _game(o, "Main", "2026-11-22", 9999)
    fourth = _game(o, "Main", "2026-11-25", 4000)
    storage.save_teammates(o, fourth, [{"slot": "left", "name": "队友甲", "player_id": "012", "legend": "命脉", "kills": 1},
                                       {"slot": "right", "name": "队友乙", "player_id": "345", "legend": "直布罗陀"}])
    storage.save_readings(o, fourth, "总结页", {"damage": 4000, "kills": 3}, "2026-11-25 20:20:00")
    storage.save_weapon_holds(o, fourth, [("r301", 0, 120.5)])
    _game(o, "Alt", "2026-11-26", 500, "21:00:00", "21:20:00")
    storage.save_lobby(o, {"read_at": "2026-11-21 21:00:00", "player_name": "Main", "rank_tier": "钻石", "rank_division": "II",
                           "rank_progress": 300, "score": 10300})
    storage.save_lobby(o, {"read_at": "2026-11-25 21:00:00", "player_name": "Main", "rank_tier": "钻石", "rank_division": "II",
                           "rank_progress": 340, "score": 10340})
    _season(o, "Main", 31, 70)
    _season(o, "Main", 30, 200)
    storage.sync_names(o)
    storage.answer_name(o, "Alt")  # 另一台电脑上小号是单独一个已确认的账号
    o.close()

    Server.codes["me@qq.com"] = "123456"
    me = account.login("me@qq.com", "123456")
    device = "c" * 32
    _upload(other, device, "2026-11-30", me)

    with mock.patch.object(game_detect, "game_running", return_value=True):
        out["Apex 开着：不能合并"] = _raises(lambda: cloud_backup.merge(device, "2026-11-30"), "Apex 开着的时候不能合并，关掉游戏再试")
    with mock.patch.object(game_detect, "game_running", return_value=False):
        done = cloud_backup.merge(device, "2026-11-30")
    conn = storage.connect(db)
    rows = {r["started_at"][:10]: r for r in conn.execute("SELECT * FROM matches")}
    out["合并：加进来 2 局（第 4、5 局），重复的第 2 局不加；大厅加 1 次、赛季加 1 条（重复的不加）"] = (
        (done["matches"], done["lobby"], done["seasons"]) == (2, 1, 1) and len(rows) == 5
        and conn.execute("SELECT COUNT(*) FROM lobby_readings").fetchone()[0] == 2
        and conn.execute("SELECT COUNT(*) FROM season_stats").fetchone()[0] == 2)
    out["同一局两边不一样：以这台电脑为准（第 3 局伤害还是 3000）"] = rows["2026-11-22"]["damage"] == 3000
    new_id = rows["2026-11-25"]["match_id"]
    out["第 4 局的队友、读数、武器跟着搬过来，挂在新的局号上"] = (
        conn.execute("SELECT COUNT(*) FROM teammates WHERE match_id = ?", (new_id,)).fetchone()[0] == 2
        and conn.execute("SELECT COUNT(*) FROM readings WHERE match_id = ?", (new_id,)).fetchone()[0] == 2
        and conn.execute("SELECT weapon FROM weapon_holds WHERE match_id = ?", (new_id,)).fetchone()[0] == "r301")
    names = {r["name_key"]: (r["account_id"], r["confirmed"]) for r in conn.execute("SELECT * FROM player_names")}
    out["游戏名归账号合在一起：小号是单独一个已确认的账号"] = (
        set(names) == {"Main", "Alt"} and names["Alt"][0] != names["Main"][0] and names["Alt"][1] == 1)
    shown = app_settings.get(cloud_backup.DISPLAY_NAMES_KEY)[db.name]
    out["展示名：这台电脑有的不改（我的主号），没有的补上（小号）"] = (
        shown.get(str(names["Main"][0])) == "我的主号" and shown.get(str(names["Alt"][0])) == "小号")
    out["合并前另存了这台电脑的数据库（里面是原来那 3 局）"] = done["saved"].exists() and count(done["saved"]) == 3
    conn.close()
    with mock.patch.object(game_detect, "game_running", return_value=False):
        again = cloud_backup.merge(device, "2026-11-30")
    out["同一份再合并一次：什么都不加"] = (again["matches"], again["lobby"], again["seasons"]) == (0, 0, 0) and count(db) == 5

    # 两台电脑的时钟差几分钟：另一台记的局和这台的时间挨着、交叉，合并照样不出错、不丢局
    o = storage.connect(other)
    _wipe(o)
    _game(o, "Main", "2026-11-22", 777, "20:15:00", "20:35:00")  # 和这台电脑第 3 局（20:00–20:20）时间交叉
    storage.save_lobby(o, {"read_at": "2026-11-22 20:18:00", "player_name": "Main", "rank_tier": "钻石", "rank_division": "II",
                           "rank_progress": 380, "score": 10380})
    storage.sync_names(o)
    o.close()
    _upload(other, device, "2026-12-01", me)
    with mock.patch.object(game_detect, "game_running", return_value=False):
        skew = cloud_backup.merge(device, "2026-12-01")
    out["时钟差几分钟、两边的局时间交叉：照样合并（加 1 局），不丢局，大厅校准照常跑完"] = (
        skew["matches"] == 1 and count(db) == 6)

    panel_app.app.config.update(DB=db, TESTING=True)
    client = panel_app.app.test_client()
    token = panel_app.app.config["TOKEN"]
    with mock.patch.object(game_detect, "game_running", return_value=False):
        reply = client.post("/account/merge", data={"token": token, "device": device, "day": "2026-11-30"},
                            headers={"X-Evo-Fetch": "1"}).get_json()
    page = client.get("/account").get_data(as_text=True)
    out["账户页\"合并进来\"：都有了时说没有要加的；恢复弹窗里两个按钮"] = (
        reply["ok"] and "没有要加的" in reply["text"] and 'id="merge-ok"' in page and 'id="restore-ok"' in page
        and "合并进来" in page and "整份换成这份" in page)
    account.logout()
    other.unlink(missing_ok=True)
    return out


def login_prompt_checks():
    """登录提示去掉了（左上角不放登录，2026-12-08 用户定的）：没登录时菜单里没有登录那一块，"登录提示"开关整个去掉；以前存过开关的也照常打开。"""
    import panel_app

    out = {}
    panel_app.app.config.update(DB=storage.DB_PATH, TESTING=True)
    token = panel_app.app.config["TOKEN"]
    client = panel_app.app.test_client()

    def side_of(path):
        page = client.get(path)
        found = re.search(r'<header class="side" id="side">.*?</header>', page.get_data(as_text=True), re.S)
        return page.status_code, found.group(0) if found else ""

    status, side = side_of("/matches")
    menu = re.search(r'<div class="acct-menu" id="acct-menu".*?</div>\s*<script>', side, re.S).group(0)
    out["没登录：账户块不写\"未登录\"；菜单里没有\"还没登录\"、\"用邮箱登录\"、\"关闭登录提示\"，只有\"账户设置\""] = (
        status == 200 and account.state() is None and "未登录" not in side and "还没登录" not in menu
        and "用邮箱登录" not in menu and "关闭登录提示" not in menu and "/account/login-prompt" not in side
        and 'class="acct-menu-head"' not in menu and 'href="/account" role="menuitem"' in menu)
    out["\"登录提示\"的开关去掉了：没有这个路由"] = (
        client.post("/account/login-prompt", data={"token": token, "on": "0", "next": "/"}).status_code == 404)
    settings = client.get("/settings").get_data(as_text=True)
    out["设置页\"常规\"里没有\"没登录时提示登录\""] = "没登录时提示登录" not in settings and "login-prompt" not in settings
    for old in (True, False):
        app_settings.set_value("account_login_prompt", old)  # 以前的版本存的键：留着不读
        pages = {path: side_of(path) for path in ("/", "/settings", "/account")}
        out[f"settings.json 里还留着以前的 account_login_prompt = {old}：页面照常打开，侧边栏一样没有登录那一块"] = all(
            code == 200 and "用邮箱登录" not in s and "未登录" not in s for code, s in pages.values())
    app_settings.set_value("account_login_prompt", None)
    return out


def match_sync_checks():
    out = {}
    db_path = DB_PATH.with_name("phone-sync-test.db")
    account.send_code("phone-sync@evo.example")
    identity = account.login("phone-sync@evo.example", "123456")["id"]
    conn = storage.connect(db_path)
    sender = match_sync.Sender(db_path)
    stop = threading.Event()
    device = account.device_id()
    try:
        match_id = add_match(conn, "2026-12-06 10:00:00")
        storage.update_match(conn, match_id, {"evidence_path": "private-path"})
        out["手机战绩默认关闭：不上传历史"] = sender.run(identity, device, stop) == 0 and not Server.sync_uploads
        app_settings.set_value(match_sync.SETTING, identity)
        add_match(conn, "2026-12-06 10:20:00")
        out["首次发送历史，新字段白名单排除截图路径"] = (
            sender.run(identity, device, stop) == 2
            and "evidence_path" not in Server.sync_uploads[-1][1]["changes"][0]["record"])
        out["数据库没变时不发请求"] = sender.run(identity, device, stop) == 0 and len(Server.sync_uploads) == 1
        storage.update_match(conn, match_id, {"kills": 8})
        Server.fail_sync = True
        try:
            sender.run(identity, device, stop)
        except account.AccountError:
            pass
        finally:
            Server.fail_sync = False
        storage.delete_match(conn, match_id)
        sender.close()
        sender.run(identity, device, stop)
        attempted, retried, deleted = [item[1] for item in Server.sync_uploads[-3:]]
        out["断线后重启重试同一批，随后发送删除"] = (
            attempted == retried and retried["changes"][0]["record"]["kills"] == 8
            and deleted["generation"] > retried["generation"] and deleted["changes"] == [{"id": match_id, "record": None}])
        try:
            account.call("PUT", "/v1/matches", {"changes": []}, account_id="wrong-account")
        except account.AccountError as error:
            out["切换账户后不把旧账户变更发给新账户"] = error.code == "signed_out" and len(Server.sync_uploads) == 4
    finally:
        sender.close()
        conn.close()
        account.logout()
        app_settings.set_value(match_sync.SETTING, None)
    return out


def main():
    print("Evo 账户和云备份（登录、钥匙失效、改昵称、换邮箱、退出、注销、备份、没变不传、恢复、坏的备份、合并、账户页、侧边栏的账户块、左上角不放登录）")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = account.ACCOUNT_URL
    account.ACCOUNT_URL = f"http://127.0.0.1:{server.server_address[1]}"  # 绝不连到真正的账户服务器
    try:
        checks = {**account_checks(), **backup_checks(), **panel_checks(), **merge_checks(), **login_prompt_checks(),
                  **match_sync_checks()}
    finally:
        account.ACCOUNT_URL = url
        server.shutdown()
        account.forget()
        for key in (account.DEVICE_KEY, cloud_backup.LAST_KEY, cloud_backup.DISPLAY_NAMES_KEY, cloud_backup.DEFAULT_VIEW_KEY):
            app_settings.set_value(key, None)
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
