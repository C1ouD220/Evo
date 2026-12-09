"""Evo 账户（2026-12-01 用户决定做账户系统）：用邮箱验证码登录 account.evotracker.cn
（服务器在 server/account/worker.js）。账户页、侧边栏的账户块用它（panel_account.py），云备份（cloud_backup.py）用它的登录钥匙。
不登录和以前完全一样，一个请求都不发。

- 登录只用邮箱验证码，不用密码；第一次登录就是注册（用户定的，不做 Steam）
- 登录钥匙用 Windows 自带的数据保护加密，存在数据库旁边的 account_login.bin（secret_store，和 B站登录一样）：
  {"token", "id", "email", "nickname", "device"}。别的电脑、别的 Windows 用户解不开，数据文件夹被拷走也用不了
- 设备编号（第一次登录时随机生成）：登录时一起存进 account_login.bin（里面的 device），同时也记在 settings.json 的
  account_device。服务器按它分开每台电脑的云备份；备份时用 account_login.bin 里的那份，settings.json 丢了、重装以后
  也还对得上，不用重新收验证码（2026-12-06 维护者提的）
- 电脑的名字：Windows 里的计算机名，登录、备份时带上，只用来在"从云端恢复"时分清是哪台电脑
- 服务器说钥匙不对（在别的地方注销了、在这台电脑重新登录过）：当作退出登录，删掉本机的钥匙
- 设备编号对不上（服务器回 401 device_mismatch）不是钥匙失效：钥匙留着、不退出登录，提示玩家在账户页点"退出登录"、
  再用邮箱验证码登录一次（2026-12-06）
- 头像、头像颜色只存在本机（settings.json，用户定的：不上传云端），见 panel_account.py；昵称存在服务器上，换电脑也跟着走

测试时把 ACCOUNT_URL 换成本机的测试地址（环境变量 EVO_ACCOUNT_URL）：tests/test_account.py。
用法：python code/account.py   → 打印现在登录了没有（不联网）
"""

import json
import os
import platform
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

import app_settings
import net_route
import secret_store
import storage
from paths import DB_PATH

ACCOUNT_URL = os.environ.get("EVO_ACCOUNT_URL", "https://account.evotracker.cn").rstrip("/")
STORE = DB_PATH.parent / "account_login.bin"
DEVICE_KEY = "account_device"
TIMEOUT = 15
MAX_REPLY = 64 * 1024
NICK_MAX = 16

# 服务器回的出错代号 → 给玩家看的话（server/account/worker.js）
ERRORS = {
    "bad_email": "邮箱格式不对",
    "too_often": "太频繁了，过一会儿再试",
    "send_failed": "验证码没发出去，过一会儿再试",
    "busy": "今天的验证码名额用完了，明天再来登录",  # 12-03 改的：原来"晚点再试"让玩家一直白点；额度不一定在固定时间恢复，不写几点
    "no_code": "先点\"发送验证码\"",
    "expired": "验证码过期了，重新发一个",
    "bad_code": "验证码不对",
    "too_many_tries": "输错太多次，这个验证码作废了，重新发一个",
    "bad_request": "请求的格式不对",
    "signed_out": "登录已失效，请重新登录",
    # 2026-12-06：和"钥匙失效"分开。这台电脑的备份编号和登录时那台不一样（换过数据文件夹、清过 settings.json、
    # 重装过），钥匙本身还是好的，只是这份备份不能记在这把钥匙名下；这时提示玩家自己重新登录一次
    "device_mismatch": "这台电脑的备份编号和登录时的不一样（换过数据文件夹或重装过）。在账户页点\"退出登录\"，再用邮箱验证码登录一次",
    "bad_nickname": "昵称不能是空的",
    "nickname_too_long": f"昵称最多 {NICK_MAX} 个字",
    "nickname_wait": "昵称 30 天只能改一次",  # 2026-12-05 用户定的（昵称会公开：方案分享、素材池署名）；服务器带上 until 时写哪天能再改
    "same_email": "这就是现在的邮箱",
    "email_taken": "这个邮箱已经是别的 Evo 账户了",
    "too_big": "备份太大，传不上去",
    "not_found": "云端没有这份备份",
    "cleanup_failed": "没注销成功（服务器那边出错了），账户还在，过一会儿再试",
    "pool_failed": "没注销成功（服务器那边出错了），账户还在，过一会儿再试",  # 12-03 以前的服务器（cd38c9c1）回的名字
}


class AccountError(Exception):
    """登录、改账户、备份时出的错。str() 是给玩家看的一句话；code 是服务器的代号（连不上时是 None）。"""

    def __init__(self, text, code=None, **extra):
        super().__init__(text)
        self.code = code
        self.extra = extra


_cache = {"mtime": None, "data": None}
_lock = threading.Lock()


def _load():
    """本机存的登录信息（解密一次后按文件修改时间记在内存里：每打开一页都要看，不用每次都解密）。没登录返回 None。"""
    try:
        mtime = STORE.stat().st_mtime_ns
    except OSError:
        _cache.update(mtime=None, data=None)
        return None
    if _cache["mtime"] != mtime:
        found = secret_store.load(STORE)
        ok = isinstance(found, dict) and isinstance(found.get("token"), str) and isinstance(found.get("id"), str)
        _cache.update(mtime=mtime, data=found if ok else None)
    return _cache["data"]


def _save(data):
    with _lock:
        secret_store.save(STORE, data)
    _cache.update(mtime=None, data=None)


def forget():
    """删掉本机的登录信息（退出登录、钥匙失效、注销以后）。"""
    with _lock:
        secret_store.forget(STORE)
    _cache.update(mtime=None, data=None)


def state():
    """现在登录的账户：{"id", "email", "nickname"}；没登录是 None。不联网。"""
    data = _load()
    if data is None:
        return None
    return {"id": data["id"], "email": data.get("email", ""), "nickname": data.get("nickname", "")}


def token():
    data = _load()
    return data["token"] if data else None


def mask(email):
    """邮箱中间打码：12345678@qq.com → 1***@qq.com（页面上显示用；只有一个字的不打码）。"""
    local, at, domain = (email or "").partition("@")
    if not at:
        return email or ""
    return (local[0] + "***" if len(local) > 1 else local) + "@" + domain


def _is_device(value):
    """像不像设备编号：32 位小写十六进制（和服务器 worker.js 的 DEVICE 一样）。"""
    return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def device_id():
    """这台电脑的设备编号（32 位十六进制）。登录时一起存进 account_login.bin（"device"），云备份用它；
    settings.json 丢了、重装以后也还对得上，不用重新收验证码（2026-12-06 维护者提的）。
    没登录时用 settings.json 的 account_device，第一次用到时随机生成。"""
    data = _load()
    saved = (data or {}).get("device")
    if _is_device(saved):
        return saved
    value = app_settings.get(DEVICE_KEY)
    if not _is_device(value):
        value = secrets.token_hex(16)
        app_settings.set_value(DEVICE_KEY, value)
    # 登录着、但 account_login.bin 里没有编号（老版本存的钥匙），或者和 settings 那份不一样：顺手补进去，
    # 这样 settings.json 丢了也还对得上。复核指出以前在 settings 那条分支直接 return，只有"重新登录过"的人
    # 才迁移，现役老玩家一个都没动（2026-12-06）。写不进去也照样能用这一份。
    if data is not None and saved != value:
        try:
            _save({**data, "device": value})
        except OSError:
            pass
    return value


def device_label():
    """电脑的名字（Windows 里的计算机名），最多 40 个字。"""
    return (platform.node() or "电脑")[:40]


def _error(reply, status=None):
    code = reply.get("error") if isinstance(reply, dict) else None
    text = ERRORS.get(code) or (f"服务器拒绝了（{status}）" if status else "服务器的回答格式不对")
    # 服务器回答里的这些数字用 isinstance 挡一下再 int()：格式一变（字符串、null）以前会抛 ValueError，
    # 而调用方只捕 AccountError，玩家看到的是 500 错误页而不是"太频繁了，60 秒后再试"（2026-12-06）
    if code == "too_often" and isinstance(reply.get("wait"), (int, float)):
        text = f"太频繁了，{int(reply['wait'])} 秒后再试"
    if code == "bad_code" and isinstance(reply.get("left"), (int, float)):
        text = f"验证码不对，还能再试 {int(reply['left'])} 次"
    if code == "nickname_wait" and isinstance(reply.get("until"), (int, float)):
        text = f"昵称 30 天只能改一次，{nick_time_text(reply['until'])} 以后才能再改"
    return AccountError(text, code=code, **{k: v for k, v in reply.items() if k not in ("ok", "error")})


def call(method, path, body=None, data=None, headers=None, raw=False, timeout=TIMEOUT, signed=True, account_id=None):
    """调账户服务器。body 是 JSON（字典），data 是原样的字节（上传备份）；raw=True 时返回回答的字节（下载备份）。
    signed：带上登录钥匙。服务器说钥匙不对（401）时删掉本机的登录信息。出错抛 AccountError。"""
    head = {"Accept": "application/json", "User-Agent": f"Evo/{storage.APP_VERSION}", **(headers or {})}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        head["Content-Type"] = "application/json"
    if signed:
        identity = _load()
        if identity is None or (account_id is not None and identity["id"] != account_id):
            raise AccountError("还没登录", code="signed_out")
        key = identity["token"]
        head["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(ACCOUNT_URL + path, data=data, method=method, headers=head)
    try:
        with net_route.urlopen(request, timeout=timeout) as response:
            content = response.read() if raw else response.read(MAX_REPLY)
    except urllib.error.HTTPError as e:
        try:
            reply = json.loads(e.read(MAX_REPLY).decode("utf-8"))
        except (OSError, ValueError):
            reply = {}
        if e.code == 401 and signed and not (isinstance(reply, dict) and reply.get("error") == "device_mismatch"):
            # 只有"钥匙真的失效了"才删本机的登录信息。设备编号对不上时钥匙是好的，删了就得重新收验证码，
            # 还会把真正的原因掩盖成"还没登录"（2026-12-06；服务器为此把这一种从 signed_out 改成 device_mismatch）
            with _lock:
                if token() == key:
                    secret_store.forget(STORE)
                    _cache.update(mtime=None, data=None)
        raise _error(reply, e.code) from e
    except OSError as e:
        raise AccountError(f"连不上账户服务器（{net_route.describe(e)}）") from e
    if raw:
        return content
    try:
        reply = json.loads(content.decode("utf-8"))
    except ValueError as e:
        raise AccountError("服务器的回答格式不对") from e
    if not isinstance(reply, dict) or not reply.get("ok"):
        raise _error(reply if isinstance(reply, dict) else {})
    return reply


def _remember(account, key=None, device=None):
    """记下账户。登录时把设备编号一起存进来（device）：以后备份用它，settings.json 丢了也对得上。"""
    data = _load() or {}
    nick_next = account.get("nick_next")
    _save({**data, "token": key or data.get("token"), "id": account["id"], "email": account.get("email", ""),
           "nickname": account.get("nickname", ""), "device": device or data.get("device"),
           "nick_next": nick_next if isinstance(nick_next, (int, float)) else None})


def nick_next(now=None):
    """下次能改昵称的时刻（毫秒；2026-12-05 起 30 天只能改一次）。现在就能改、没登录是 None。不联网（上次问服务器时记下的）。"""
    value = (_load() or {}).get("nick_next")
    now_ms = (time.time() if now is None else now) * 1000
    return value if isinstance(value, (int, float)) and value > now_ms else None


def nick_time_text(ms):
    """能再改昵称的时刻 → "12月20日 21:00"（电脑上的时间）。"""
    when = datetime.fromtimestamp(ms / 1000)
    return f"{when.month}月{when.day}日 {when:%H:%M}"


# ---------- 登录、退出 ----------

def send_code(email):
    """给邮箱发登录验证码。返回再过几秒能重新发。"""
    reply = call("POST", "/v1/code", {"email": (email or "").strip()}, signed=False)
    return int(reply.get("wait") or 60)


def login(email, code, nickname=None):
    """核对验证码，登录（第一次就是注册：nickname 是建议的昵称）。返回账户 {"id", "email", "nickname"}。
    登录用的设备编号一起存进 account_login.bin：以后云备份用它，settings.json 丢了也对得上（2026-12-06）。"""
    device = device_id()
    reply = call("POST", "/v1/login", {"email": (email or "").strip(), "code": (code or "").strip(),
                                       "device": device, "label": device_label(), "nickname": nickname or ""},
                 signed=False)
    _remember(reply["account"], reply["token"], device=device)
    return state()


def refresh():
    """向服务器核对一次（账户页打开时在后台调）：昵称、邮箱在别的电脑上改过的，这里跟着变。
    钥匙失效时本机退出登录、返回 None；连不上时照旧用本机记着的。"""
    if token() is None:
        return None
    try:
        reply = call("GET", "/v1/me")
    except AccountError as e:
        if e.code == "signed_out":
            return None
        return state()
    _remember(reply["account"])
    return state()


def logout():
    """这台电脑退出登录：服务器上这把钥匙作废（连不上也照样退出，钥匙留在服务器上也没人拿得到）。"""
    try:
        call("POST", "/v1/logout")
    except AccountError:
        pass
    forget()


def delete_account():
    """注销：服务器上删掉账户、所有登录钥匙、所有云备份，然后本机退出登录。返回删了几份备份。出错抛 AccountError（不退出）。"""
    reply = call("POST", "/v1/delete")
    forget()
    return int(reply.get("backups") or 0)


# ---------- 改账户 ----------

def set_nickname(nickname):
    nickname = " ".join((nickname or "").split())
    if not nickname:
        raise AccountError(ERRORS["bad_nickname"], code="bad_nickname")
    if len(nickname) > NICK_MAX:
        raise AccountError(ERRORS["nickname_too_long"], code="nickname_too_long")
    _remember(call("POST", "/v1/me", {"nickname": nickname})["account"])
    return state()


def email_code(email):
    """换邮箱第一步：给新邮箱发验证码。返回再过几秒能重新发。"""
    return int(call("POST", "/v1/email/code", {"email": (email or "").strip()}).get("wait") or 60)


def change_email(email, code):
    _remember(call("POST", "/v1/email", {"email": (email or "").strip(), "code": (code or "").strip()})["account"])
    return state()


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(encoding="utf-8")
    now = state()
    print(f"账户服务器：{ACCOUNT_URL}")
    print(f"登录了：{now['nickname']}（{mask(now['email'])}）" if now else "还没登录")
