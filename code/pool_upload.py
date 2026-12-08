"""素材池（侧边栏「帮 Evo 变得更准」，2026-12-02 用户定的）：玩家打开以后，
托盘程序把 Evo 读过的截图连同读出来的结果传到 pool.evotracker.cn（服务器在 server/pool/），给识别做适配、回归测试、训练。

- 默认关；登录了 Evo 账户、玩家在侧边栏点了"开启"、看过说明框点了确认才开（settings.json 的 pool_on）。没开时一个请求都不发
- 只在托盘程序里传、Apex 没开着时传，一份一份慢慢传，Apex 一开马上停；记录程序只往数据文件夹里存（对局中的截图，见 QUEUE_DIR）
- 传什么（第 ③a 步）：
  - 每局的证据截图（一般是总结页，战绩页能看的那张）+ 这一局的答案（matches 里的数、队友、玩家改过哪几项）。
    答案在传的时候才从数据库读：玩家在战绩页改过的，传上去的就是改过的。待确认的局等玩家确认了再传（确认时改过的最有用），
    PENDING_DAYS 天还没确认的照样传、注明没确认
  - 说明框里勾了"以前存下的也传上去"（pool_backfill，用户定的默认勾上）：开启以前的局也传；没勾只传开启以后结束的
  - 记录程序放进 QUEUE_DIR 的（对局中的截图等，下一步做）：一个文件配一个同名的 .json（服务器要的信息），传完两个都删
- 每局的编号（服务器的 match，同一局的截图串得起来）：按这台电脑的设备编号和这一局在本机的编号算出来的 16 位十六进制，
  同一局每次算都一样，从它看不出本机的编号
- 传过的记在数据库旁边的 pool_sent.json（按 Evo 账户分开：换了账户登录，照样要传）；传前先问服务器有没有（同一个文件不传两次）
- 服务器回"太频繁"（429）、连不上、5xx：这一轮停下，过一会儿再试；回"文件不收"（格式、太大）：记下来不再传这一份
- 贡献榜只算网站上传的（服务器那边定的）；侧边栏卡片上的"已贡献 N 份"按本机传过的数，不联网

测试：tests/test_pool_upload.py（POOL_URL 换成本机的假服务器，环境变量 EVO_POOL_URL）。
用法：python code/pool_upload.py   → 打印开着没有、现在会传哪些（不联网）
"""

import hashlib
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import account
import app_settings
import game_detect
import game_lang
import net_route
import screenshots
import storage
from paths import DB_PATH, data_absolute, in_captures

POOL_URL = os.environ.get("EVO_POOL_URL", "https://pool.evotracker.cn").rstrip("/")
ON_KEY = "pool_on"                 # True = 开着；False = 关了；没有 = 还没开过
SINCE_KEY = "pool_since"           # 开启的时刻（ISO）：没勾"以前的也传"时只传这以后结束的局
BACKFILL_KEY = "pool_backfill"     # 开启时勾了"以前存下的也传上去"
ME_KEY = "pool_me"                 # 上次问到的我的份数、名次（服务器 /v1/me 的回答 + 问的时刻），侧边栏卡片用，不为它联网
SENT_FILE = DB_PATH.parent / "pool_sent.json"
QUEUE_DIR = DB_PATH.parent / "pool_queue"
PENDING_DAYS = 7
FIRST_DELAY, FIRST_DELAY_BACKGROUND = 180, 300
CHECK_EVERY = 10 * 60
PER_ROUND = 300                    # 一轮最多传几份（剩下的下一轮接着传）
GAP = 0.5                          # 两份之间歇一会儿，不一口气占满上传
TIMEOUT = 60
MAX_REPLY = 64 * 1024
TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".mp4": "video/mp4"}
# 证据截图所在的文件夹（screenshots.path_for 分的）→ 服务器的 screen
SCREENS = {"summary": "summary", "xp": "xp", "eliminated": "eliminated", "champion": "champion", "squad_out": "squad_out",
           "lobby": "lobby", "match_start": "match_start", "hud": "in_match"}
ANSWER_FIELDS = ("started_at", "ended_at", "mode", "map", "legend", "placement", "squad_kills", "kills", "assists",
                 "knockdowns", "participation", "damage", "survival_time", "revives", "respawns", "rp_delta",
                 "rank_tier", "rank_division", "rank_progress", "player_name", "app_version")


class PoolError(Exception):
    """传的时候出的错。stop=True：这一轮别再传了（连不上、太频繁、没登录）；False：只是这一份不收。"""

    def __init__(self, text, code=None, stop=True):
        super().__init__(text)
        self.code = code
        self.stop = stop


# ---------- 开关 ----------

def is_on():
    return app_settings.get(ON_KEY) is True


def turn_on(backfill=True, now=None):
    """玩家看过说明框、点了开启。"""
    app_settings.set_value(BACKFILL_KEY, bool(backfill))
    app_settings.set_value(SINCE_KEY, (now or datetime.now()).isoformat(timespec="seconds"))
    app_settings.set_value(ON_KEY, True)


def turn_off():
    app_settings.set_value(ON_KEY, False)


def active():
    """该不该传：开着、登录了 Evo 账户。"""
    return is_on() and account.state() is not None


# ---------- 传过的 ----------

def _sent_all():
    try:
        data = json.loads(SENT_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def sent(account_id=None):
    """这个账户传过的：{"matches": {本机编号: 传上去的编号}, "files": {文件 SHA-256: 传上去的编号}, "rejected": {文件 SHA-256: 原因}}。

    每一项不是字典时当空的（2026-12-06）：这个文件坏了、或者被同步工具写成了字符串，
    以前 `dict("oops")` 会抛 ValueError，面板**每一页**都 500，只能去数据文件夹手删文件。"""
    account_id = account_id or (account.state() or {}).get("id")
    mine = _sent_all().get(account_id or "", {})
    if not isinstance(mine, dict):
        mine = {}
    return {k: mine.get(k) if isinstance(mine.get(k), dict) else {} for k in ("matches", "files", "rejected")}


def _remember(account_id, kind, key, value):
    data = _sent_all()
    mine = data.setdefault(account_id, {})
    mine.setdefault(kind, {})[str(key)] = value
    tmp = SENT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, SENT_FILE)


def sent_count(account_id=None):
    """本机传过几份（侧边栏卡片上的"已贡献 N 份"）。"""
    done = sent(account_id)
    return len(done["files"])


# ---------- 挑哪些 ----------

def match_key(match_id):
    """服务器上这一局的编号：设备编号 + 本机编号算出来，同一局每次一样，看不出本机编号。"""
    return hashlib.sha256(f"evo-pool:{account.device_id()}:{match_id}".encode()).hexdigest()[:16]


def aspect_key(name, bars):
    """画面比例换成素材池网站的写法（用户 12-02 定的：4:3 分拉伸和带黑边）：4:3 有黑边是 4:3-bars，没有是 4:3-stretch，别的照原样。"""
    if name == "4:3":
        return "4:3-bars" if bars else "4:3-stretch"
    return name or ""


def _aspect_of(shot):
    """截图所在的那次记录用的游戏画面比例（文件夹里的 aspect.json，最后一条；4:3 按黑边分开）；没有是空。"""
    for folder in (shot.parent, shot.parent.parent):
        record = folder / screenshots.ASPECT_RECORD
        try:
            changes = json.loads(record.read_text(encoding="utf-8")).get("changes") or []
        except (OSError, ValueError, AttributeError):
            continue
        if changes and isinstance(changes[-1], dict):
            return aspect_key(str(changes[-1].get("name") or ""), changes[-1].get("bars"))
    return ""


def _size_of(shot):
    try:
        return screenshots.image_size(shot)
    except Exception:  # noqa: BLE001  读不出大小也照传（服务器那两列可以是空）
        return None


def candidates(conn, now=None):
    """该传的局（还没传过、证据截图还在）：[(局的那一行, 截图路径)]，旧的在前。"""
    now = now or datetime.now()
    done = sent()["matches"]
    since = None if app_settings.get(BACKFILL_KEY, True) else app_settings.get(SINCE_KEY)
    rows = conn.execute("SELECT * FROM matches WHERE evidence_path IS NOT NULL AND evidence_path != '' "
                        "ORDER BY ended_at, match_id").fetchall()
    out = []
    for row in rows:
        if str(row["match_id"]) in done:
            continue
        if since and (row["ended_at"] or "") < since.replace("T", " "):
            continue
        if row["needs_review"]:
            try:
                ended = datetime.strptime(row["ended_at"], "%Y-%m-%d %H:%M:%S")
            except (TypeError, ValueError):
                continue
            if now - ended < timedelta(days=PENDING_DAYS):
                continue  # 等玩家确认
        shot = data_absolute(row["evidence_path"])
        if in_captures(shot) and shot.is_file() and shot.suffix.lower() in TYPES:  # 只传截图文件夹里的
            out.append((row, shot))
    return out


def answers(conn, row):
    """这一局的答案（传的时候读，改过的就是改过的）。"""
    out = {k: row[k] for k in ANSWER_FIELDS if k in row.keys() and row[k] is not None}
    out["edited"] = [x for x in (row["edited"] or "").split(",") if x]
    out["confirmed"] = not row["needs_review"]
    if row["review_note"]:
        out["review_note"] = row["review_note"]
    mates = []
    for m in storage.teammates_of(conn, row["match_id"]):
        mates.append({k: m[k] for k in m.keys() if k != "match_id" and m[k] is not None})
    out["teammates"] = mates
    return out


def match_meta(conn, row, shot):
    """传一局的证据截图时带的信息（服务器的 X-Pool-Meta）。"""
    folder = shot.parent.name
    screen = "summary" if screenshots.is_summary(shot) else SCREENS.get(folder, "")
    edited = bool(row["edited"])
    lang = game_lang.choice()
    info = _match_info(row["match_id"])  # 开着开关时记录程序记下的这一局认出的语言、比例
    size = _size_of(shot)
    meta = {
        "screen": screen,
        "aspect": _aspect_of(shot) or info.get("aspect") or "",
        "lang": info.get("lang") or ("" if lang == game_lang.AUTO else lang),
        "reason": "corrected" if edited else ("pending" if row["needs_review"] or row["review_note"] else "match"),
        "captured_at": int(shot.stat().st_mtime * 1000),
        "match": match_key(row["match_id"]),
        "answers": answers(conn, row),
    }
    if size:
        meta["width"], meta["height"] = size
    return meta


MAP_FILE = "matches.json"  # 同 pool_capture.MAP_FILE：记录程序记下的"这一局的随机编号 → 本机编号"
WAIT_FOR_MATCH = timedelta(days=1)  # 队列里的图等这么久还对不上是哪一局（没写进数据库，比如靶场）：不带答案照传


def _mapping():
    """记录程序记下的 {这一局的随机编号: {"id": 本机编号, "lang": 游戏语言, "aspect": 画面比例}}（12-02 第一版只记了本机编号）。"""
    try:
        data = json.loads((QUEUE_DIR / MAP_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v if isinstance(v, dict) else {"id": v} for k, v in data.items()}


def _match_info(match_id):
    """记录程序对这一局（本机编号）记下的游戏语言、画面比例；没记过是 {}。"""
    for info in _mapping().values():
        if info.get("id") == match_id:
            return info
    return {}


def queue_meta(conn, meta, path, now=None):
    """队列里一张图传的时候带的信息：对得上是哪一局时，换成和证据截图一样的局编号（同一局串得起来），带上这一局的答案。
    还对不上、又没等够 WAIT_FOR_MATCH 时返回 None（先不传）。"""
    # 队列 .json 里的 match 可能是 dict / list（外面的、改坏的）：当不了字典的键，以前抛 unhashable type，整轮上传中断
    key = meta.get("match")
    match_id = (_mapping().get(key) or {}).get("id") if isinstance(key, str) else None
    row = conn.execute("SELECT * FROM matches WHERE match_id = ?", (match_id,)).fetchone() if match_id else None
    if row is None:
        age = (now or datetime.now()) - datetime.fromtimestamp(path.stat().st_mtime)
        return meta if age >= WAIT_FOR_MATCH else None
    return {**meta, "match": match_key(row["match_id"]), "answers": answers(conn, row)}


def queued():
    """记录程序放进 QUEUE_DIR 的：[(文件, 信息)]，旧的在前。信息文件坏了的跳过（文件留着，下次再看）。"""
    if not QUEUE_DIR.is_dir():
        return []
    out = []
    for info in sorted(QUEUE_DIR.glob("*.json")):
        files = [p for p in QUEUE_DIR.glob(info.stem + ".*") if p.suffix.lower() in TYPES]
        try:
            meta = json.loads(info.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if files and isinstance(meta, dict):
            out.append((files[0], meta))
    return out


def pending_count(conn=None):
    """还有几份没传（侧边栏卡片的"还有 N 份，关了游戏以后接着传"）。"""
    close = conn is None
    conn = conn or storage.connect()
    try:
        return len(candidates(conn)) + len(queued())
    finally:
        if close:
            conn.close()


def backfill_count(conn):
    """开启以前存下的、能传的局有几局（说明框里"以前存下的 N 张总结页截图也传上去"）。不看文件在不在（快）。"""
    return conn.execute("SELECT COUNT(*) FROM matches WHERE evidence_path IS NOT NULL AND evidence_path != ''").fetchone()[0]


# ---------- 传 ----------

def _request(method, path, data=None, headers=None, timeout=TIMEOUT):
    key = account.token()
    if key is None:
        raise PoolError("还没登录 Evo 账户", code="signed_out")
    head = {"Accept": "application/json", "User-Agent": f"Evo/{storage.APP_VERSION}", "Authorization": f"Bearer {key}",
            **(headers or {})}
    request = urllib.request.Request(POOL_URL + path, data=data, method=method, headers=head)
    try:
        with net_route.urlopen(request, timeout=timeout) as response:
            reply = json.loads(response.read(MAX_REPLY).decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            reply = json.loads(e.read(MAX_REPLY).decode("utf-8"))
        except (OSError, ValueError):
            reply = {}
        code = reply.get("error") if isinstance(reply, dict) else None
        if e.code in (400, 413, 415):  # 这一份不收（文件不对、太大、格式不收）：下一份照传
            raise PoolError(f"服务器不收这一份（{code or e.code}）", code=code, stop=False) from e
        raise PoolError(f"服务器拒绝了（{code or e.code}）", code=code) from e
    except (OSError, ValueError) as e:
        raise PoolError(f"连不上素材池（{net_route.describe(e)}）") from e
    if not isinstance(reply, dict) or not reply.get("ok"):
        raise PoolError("素材池的回答格式不对")
    return reply


def upload(path, meta):
    """传一个文件。返回服务器上的编号（传过的也回编号）。出错抛 PoolError。"""
    path = Path(path)
    data = path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    found = _request("GET", f"/v1/items/check?sha256={sha}")
    if found.get("exists"):
        return found.get("id"), sha
    text = json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
    reply = _request("POST", "/v1/items", data=data, headers={
        "Content-Type": TYPES[path.suffix.lower()], "Content-Length": str(len(data)), "X-Content-SHA256": sha,
        "X-Pool-Meta": urllib.parse.quote(text), "X-Evo-Version": storage.APP_VERSION})
    return reply.get("id"), sha


def run_once(log=None, stop=None, limit=PER_ROUND, gap=GAP, game_running=game_detect.game_running):
    """传一轮：先传局的证据截图，再传记录程序放进队列的。返回 {"sent": 传了几份, "left": 还剩几份, "error": 停下的原因}。"""
    result = {"sent": 0, "left": 0, "error": None}
    me = account.state()
    if not is_on() or me is None:
        return result
    conn = storage.connect()
    try:
        jobs = [("match", row, shot) for row, shot in candidates(conn)] + [("queue", None, f) for f in queued()]
        for i, (kind, row, item) in enumerate(jobs):
            if i >= limit or (stop is not None and stop.is_set()) or game_running():
                result["left"] = len(jobs) - i
                break
            try:
                if kind == "match":
                    meta = match_meta(conn, row, item)
                    item_id, sha = upload(item, meta)
                    _remember(me["id"], "matches", row["match_id"], item_id)
                else:
                    path, meta = item
                    meta = queue_meta(conn, meta, path)
                    if meta is None:  # 还对不上是哪一局：等下一轮（记录程序可能还没把这一局写进数据库）
                        continue
                    item_id, sha = upload(path, meta)
                    for p in [path, path.with_suffix(".json")]:
                        p.unlink(missing_ok=True)
                _remember(me["id"], "files", sha, item_id)
                result["sent"] += 1
            except PoolError as e:
                if e.stop:
                    result["error"] = str(e)
                    result["left"] = len(jobs) - i
                    break
                # 这一份不收：记下来不再传（局记成传过；队列里的删掉），接着传下一份
                if kind == "match":
                    _remember(me["id"], "matches", row["match_id"], None)
                else:
                    for p in [item[0], item[0].with_suffix(".json")]:
                        p.unlink(missing_ok=True)
                if log:
                    log(f"素材池：有一份服务器不收（{e}），跳过")
            except OSError as e:  # 文件这时候被删了（玩家删了这一局）：跳过
                if log:
                    log(f"素材池：读不了要传的文件（{e}），跳过")
            if gap:
                time.sleep(gap)
    finally:
        conn.close()
    return result


def refresh_me():
    """问服务器我的份数、名次，记进 settings.json（侧边栏卡片点开时用）。出错抛 PoolError。"""
    reply = _request("GET", "/v1/me", timeout=15)
    raw_rank = reply.get("rank")
    try:
        rank = int(raw_rank) if raw_rank is not None and not isinstance(raw_rank, bool) else None
    except (TypeError, ValueError):
        rank = None
    if rank is not None and rank <= 0:
        rank = None
    # 服务器回的 account 不是对象时（列表、字符串）：以前 .get 抛 AttributeError，调用方只接 PoolError，/pool/status 500
    account = reply.get("account") if isinstance(reply.get("account"), dict) else {}
    app_settings.set_value(ME_KEY, {"items": reply.get("items"), "web_items": reply.get("web_items"), "rank": rank,
                                    "show_name": bool(account.get("show_name")),
                                    "name_block": account.get("name_block") or "",
                                    "at": datetime.now().isoformat(timespec="seconds")})
    return app_settings.get(ME_KEY)


def set_show_name(show):
    """贡献榜上显示昵称还是匿名。昵称不能公开时服务器回 422（PoolError，code 是 name_not_allowed）。"""
    reply = _request("POST", "/v1/me", data=json.dumps({"show_name": bool(show)}).encode(),
                     headers={"Content-Type": "application/json"}, timeout=15)
    cached = app_settings.get(ME_KEY) or {}
    account = reply.get("account") if isinstance(reply.get("account"), dict) else {}  # 和 refresh_me 一样：不是对象时当没有
    app_settings.set_value(ME_KEY, {**cached, "show_name": bool(account.get("show_name"))})
    return reply


def start(log, stop, background=False):
    """托盘程序里定时传。没开、没登录时什么都不做；传了、没传上写进日志（同样的错误只写一次）。"""

    def loop():
        if stop.wait(FIRST_DELAY_BACKGROUND if background else FIRST_DELAY):
            return
        last_error = None
        while True:
            try:
                result = run_once(log, stop) if active() and not game_detect.game_running() else None
                if result and result["sent"]:
                    log(f"素材池：传了 {result['sent']} 份" + (f"，还剩 {result['left']} 份" if result["left"] else ""))
                error = result and result["error"]
                if error and error != last_error:
                    log(f"素材池：没传完（{error}），过一会儿再试")
                last_error = error
            except Exception as e:  # noqa: BLE001  后台线程：出错写进日志，下次照样试
                if str(e) != last_error:
                    log(f"素材池：出错了（{e}），过一会儿再试")
                last_error = str(e)
            if stop.wait(CHECK_EVERY):
                return

    threading.Thread(target=loop, name="pool-upload", daemon=True).start()


if __name__ == "__main__":
    print(f"素材池：{'开着' if is_on() else '没开'}；Evo 账户：{'登录了' if account.state() else '没登录'}")
    try:
        connection = storage.connect()
        connection.row_factory = sqlite3.Row
        print(f"会传的局：{len(candidates(connection))} 局；队列里：{len(queued())} 份；传过：{sent_count()} 份")
    except sqlite3.Error as error:
        print(f"读不了数据库：{error}")
