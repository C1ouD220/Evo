"""设置页「发送日志」/「导出日志文件」（send_logs.py、面板的 /settings/send-logs、/settings/save-logs）。不用截图，不联网：统计服务器由本机的小服务器冒充。

- 打包：带上 evo.log 和轮换下来的几个（新的在前），路径里的 Windows 用户名换成 ***；info.txt / info.json 有版本、系统、
  显卡、显示器、Apex 视频设置、几项设置（Mirror酱 的 CDK、匿名编号、设备编号、关注的主播不带；OBS 的连接密码这类键名像密码的项，
  嵌套的也算，只留设没设）；写了问题描述才有 feedback.txt；太大时从最旧的日志开始丢
- 发出去：POST /v1/logs，类型是 application/zip、带版本号，内容就是压缩包；回短码。发得太频繁（429）、太大（413）、
  服务器出错、连不上、回答格式不对都说成给玩家看的一句话
- 导出日志文件：只打包存到桌面，名字 EVOLogs-日期.zip（本地日期），同一天第二次是 -2、-3…，不覆盖以前存的、不上传
- 面板：设置页「关于 Evo」有「发送日志」和「导出日志文件」两个入口（同一个分组），打开设置页不发任何请求；没带口令拒绝；
  发出去回短码、写一行日志；连不上回原因；导出以后在资源管理器里选中它
- 统计服务器那边（server/stats/logs.js）的测试是 node server/stats/test_logs.mjs，下载脚本 tools/fetch_logs.py 这里只测短码的写法

运行：python tests/test_send_logs.py
"""

import http.server
import io
import json
import logging
import os
import sys
import tempfile
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import panel_app
import send_logs
import storage
import telemetry

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import fetch_logs  # noqa: E402

os.environ["no_proxy"] = "127.0.0.1,localhost"  # 电脑上设了代理时，本机的测试服务器也直接连
SECRET_SETTINGS = {"mirrorchyan_cdk": "CDK-秘密-123", "telemetry_id": "f" * 32, "cloud_device": "设备编号秘密",
                   "esports_follows": ["关注的主播"]}
KEPT_SETTINGS = {"game_aspect": "16:10", "update_channel": "cn", "recording_codec": "av1", "recording_fps": 60}
# 录像设置里的密码（2026-11-30：0.7.6 发出去的日志带了 OBS 的连接密码）：OBS 那一项、嵌套在里面的、顶层键名就像密码的
PASSWORDS = ("OBS密码秘密-7f3k", "嵌套密钥秘密-1", "嵌套口令秘密-2", "顶层密码秘密-3")
PASSWORD_SETTINGS = {
    "recording_obs": {"port": 4455, "password": PASSWORDS[0]},
    "recording_test_nested": {"servers": [{"host": "127.0.0.1", "apiKey": PASSWORDS[1]},
                                          {"host": "::1", "conn": {"Token": PASSWORDS[2], "port": 1}}],
                              "hotkey": "F9", "keyframe": 2, "password": ""},
    "recording_obs_password": PASSWORDS[3],
}
PASSWORD_EXPECTED = {
    "recording_obs": {"port": 4455, "password_set": True},
    "recording_test_nested": {"servers": [{"host": "127.0.0.1", "apiKey_set": True},
                                          {"host": "::1", "conn": {"Token_set": True, "port": 1}}],
                              "hotkey": "F9", "keyframe": 2, "password_set": False},
    "recording_obs_password_set": True,
}


class Handler(http.server.BaseHTTPRequestHandler):
    requests = []  # 收到的请求：(路径, 头, 内容)
    status = 200
    reply = None  # None：回 {"ok": true, "code": "K7Q2F9"}

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.requests.append((self.path, dict(self.headers), body))
        reply = (self.reply if self.reply is not None else json.dumps({"ok": True, "code": "K7Q2F9"})).encode("utf-8")
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *_args):
        pass


def start_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def write_logs(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "evo.log").write_text("2026-11-29 20:00:00 数据文件夹 C:\\Users\\张三\\AppData\\Local\\Evo\n"
                                    "2026-11-29 20:00:01 截图 c:/users/Bob Smith/Desktop/x.png，玩家名 测试玩家甲\n"
                                    '2026-11-29 20:00:02 设置 {"ffmpeg": "D:\\\\Users\\\\李四\\\\ffmpeg.exe"}\n'
                                    "2026-11-29 20:00:03 程序在 E:\\Evo Tracker\\Evo.exe\n", encoding="utf-8")
    for n in (1, 2, 3):
        (folder / f"evo.log.{n}").write_text(f"2026-11-2{n} 10:00:00 第 {n} 份旧日志\n" + os.urandom(4000).hex(),
                                             encoding="utf-8")
    (folder / "evo.log.bak").write_text("不该带上", encoding="utf-8")
    (folder / "evo.log.txt").write_text("不该带上", encoding="utf-8")


def pack_checks(info):
    out = {}
    cases = {"C:\\Users\\张三\\AppData": "C:\\Users\\***\\AppData", "c:/users/Bob Smith/Desktop": "c:/users/***/Desktop",
             "D:\\\\Users\\\\李四\\\\ffmpeg.exe": "D:\\\\Users\\\\***\\\\ffmpeg.exe",
             "E:\\Evo Tracker Data\\logs": "E:\\Evo Tracker Data\\logs", "C:\\Program Files\\Evo": "C:\\Program Files\\Evo"}
    out["路径里的 Windows 用户名换成 ***（反斜杠、正斜杠、JSON 里的双反斜杠、带空格），别的路径不动"] = all(
        send_logs.mask_user(k) == v for k, v in cases.items())
    # 2026-12-06：数据文件夹默认就在程序旁边，装在 D:\<用户名>\Evo 的玩家以前整条路径带着真实姓名传上去
    me = os.environ.get("USERNAME") or Path.home().name
    out[f"用户名不在 C:\\Users 下面时也换掉（D:\\{me}\\Evo Tracker Data\\…）"] = (
        send_logs.mask_user(f"D:\\{me}\\Evo Tracker Data\\logs\\evo.log") == "D:\\***\\Evo Tracker Data\\logs\\evo.log")
    # 只换"夹在路径分隔符之间"的那一段：用户名恰好是 Evo / admin 这类常见词时，正文里同样的字不能一起换掉
    # （否则日志没法看了，2026-12-06 自动审查的意见）
    said = f"这里是正文，提到了 {me} 这个名字，但不是路径"
    out[f"正文里出现同样的字（{me}）不动，只换路径里那一段"] = send_logs.mask_user(said) == said
    with mock.patch.dict(os.environ, {"USERNAME": "张三"}), mock.patch.object(Path, "home", lambda: Path("C:/Users/张三")):
        ends = {"打开 D:\\张三 失败": "打开 D:\\*** 失败", "数据文件夹：D:\\张三": "数据文件夹：D:\\***",
                '"D:\\\\张三"': '"D:\\\\***"', "D:\\张三的游戏\\Evo": "D:\\张三的游戏\\Evo"}
        out["用户名在路径末尾也换掉（后面是空格、结尾、引号）；文件夹名只是含用户名的不动"] = all(
            send_logs.mask_user(k) == v for k, v in ends.items())

    tmp = Path(tempfile.mkdtemp(prefix="evo-logs-"))
    write_logs(tmp)
    out["带上 evo.log 和 .1–.3（新的在前），不带 .bak、.txt"] = [p.name for p in send_logs.log_files(tmp)] == [
        "evo.log", "evo.log.1", "evo.log.2", "evo.log.3"]

    no_obs = tmp / "没有内置 OBS"
    data, files = send_logs.build_zip("昨晚那局排位没记下来", log_dir=tmp, info=info, obs_folder=no_obs)
    zf = zipfile.ZipFile(io.BytesIO(data))
    names = set(zf.namelist())
    out["压缩包里：4 个日志、info.txt、info.json、feedback.txt"] = names == {
        "evo_logs/evo.log", "evo_logs/evo.log.1", "evo_logs/evo.log.2", "evo_logs/evo.log.3",
        "info.txt", "info.json", "feedback.txt"}
    log_text = zf.read("evo_logs/evo.log").decode("utf-8")
    out["日志里的用户名换掉了，游戏名照原样（用户定的）"] = (
        "张三" not in log_text and "Bob Smith" not in log_text and "李四" not in log_text
        and "C:\\Users\\***\\AppData" in log_text and "测试玩家甲" in log_text and "E:\\Evo Tracker\\Evo.exe" in log_text)
    out["问题描述原样放进 feedback.txt"] = zf.read("feedback.txt").decode("utf-8-sig") == "昨晚那局排位没记下来"
    text = zf.read("info.txt").decode("utf-8-sig")
    out["info.txt 有版本、系统、显卡、Apex、日志清单"] = all(
        s in text for s in (storage.APP_VERSION, "[电脑]", "显卡：", "[Apex]", "evo.log（", "evo.log.3（"))
    data2, _ = send_logs.build_zip("   ", log_dir=tmp, info=info, obs_folder=no_obs)
    out["没写问题描述：没有 feedback.txt"] = "feedback.txt" not in zipfile.ZipFile(io.BytesIO(data2)).namelist()
    long_note = "长" * 5000
    data3, _ = send_logs.build_zip(long_note, log_dir=tmp, info=info, obs_folder=no_obs)
    out[f"问题描述最多 {send_logs.MAX_NOTE} 个字"] = len(
        zipfile.ZipFile(io.BytesIO(data3)).read("feedback.txt").decode("utf-8-sig")) == send_logs.MAX_NOTE

    limit = send_logs.MAX_ZIP
    send_logs.MAX_ZIP = len(data) - 3000  # 小到放不下全部
    try:
        small, small_files = send_logs.build_zip("", log_dir=tmp, info=info, obs_folder=no_obs)
    finally:
        send_logs.MAX_ZIP = limit
    kept = [n for n, _ in small_files]
    out["太大时从最旧的日志开始丢"] = len(small) <= len(data) - 3000 and kept[0] == "evo.log" and "evo.log.3" not in kept

    # 内置 OBS 的日志（2026-12-01 用户同意加的：#4、#16、#10 都卡在看不到它）：最新 3 份日志 + 最新 1 份崩溃报告
    obs = tmp / "obs-studio"
    (obs / "logs").mkdir(parents=True)
    (obs / "crashes").mkdir()
    for n in range(5):
        p = obs / "logs" / f"2026-12-01 20-0{n}-00.txt"
        p.write_text(f"20:0{n}:00.000: Loading up D3D11 on adapter NVIDIA GeForce RTX 5070 Laptop GPU (1)\n"
                     f"20:0{n}:00.001: Writing Hybrid MP4/MOV file 'C:/Users/张三/Videos/x.mp4'\n", encoding="utf-8")
        os.utime(p, (1_700_000_000 + n, 1_700_000_000 + n))
    for n in range(2):
        p = obs / "crashes" / f"Crash 2026-12-0{n + 1} 10-00-00.txt"
        p.write_text("Unhandled exception: c0000005\n", encoding="utf-8")
        os.utime(p, (1_700_000_000 + n, 1_700_000_000 + n))
    (obs / "logs" / "readme.md").write_text("不是日志", encoding="utf-8")
    picked = [p.name for p in send_logs.obs_log_files(obs)]
    data4, files4 = send_logs.build_zip("", log_dir=tmp, info=info, obs_folder=obs)
    zf4 = zipfile.ZipFile(io.BytesIO(data4))
    obs_names = sorted(n for n in zf4.namelist() if n.startswith("obs_"))
    obs_text = zf4.read("obs_logs/2026-12-01 20-04-00.txt").decode("utf-8")
    info4 = zf4.read("info.txt").decode("utf-8-sig")
    out[f"带上内置 OBS 最新的 3 份日志和最新 1 份崩溃报告（{obs_names}），路径里的用户名一样换掉，info.txt 里列出来"] = (
        picked == ["2026-12-01 20-04-00.txt", "2026-12-01 20-03-00.txt", "2026-12-01 20-02-00.txt",
                   "Crash 2026-12-02 10-00-00.txt"]
        and obs_names == ["obs_crashes/Crash 2026-12-02 10-00-00.txt", "obs_logs/2026-12-01 20-02-00.txt",
                          "obs_logs/2026-12-01 20-03-00.txt", "obs_logs/2026-12-01 20-04-00.txt"]
        and "张三" not in obs_text and "C:/Users/***/Videos" in obs_text and "RTX 5070" in obs_text
        and "内置 OBS 的日志：obs_logs/2026-12-01 20-04-00.txt（" in info4 and len(files4) == 8)
    empty = zipfile.ZipFile(io.BytesIO(data)).read("info.txt").decode("utf-8-sig")
    out["没有内置 OBS（没开过录像）：压缩包里没有 obs_ 开头的，info.txt 写'没有'"] = (
        not any(n.startswith("obs_") for n in names) and "内置 OBS 的日志：没有" in empty)
    send_logs.MAX_ZIP = len(data4) - 2000  # 放不下：先丢 Evo 旧的日志，evo.log 和 OBS 的留着
    try:
        tight, tight_files = send_logs.build_zip("", log_dir=tmp, info=info, obs_folder=obs)
    finally:
        send_logs.MAX_ZIP = limit
    tight_names = [n for n, _ in tight_files]
    out[f"太大时先丢 Evo 旧的日志，evo.log 和内置 OBS 的日志留着（{tight_names}）"] = (
        len(tight) <= len(data4) - 2000 and tight_names[0] == "evo.log" and "evo.log.3" not in tight_names
        and sum(n.startswith("obs_") for n in tight_names) == 4)
    return out


def info_checks():
    settings = json.loads(send_logs.SETTINGS_PATH.read_text(encoding="utf-8")) if send_logs.SETTINGS_PATH.is_file() else {}
    for key, value in {**SECRET_SETTINGS, **KEPT_SETTINGS, **PASSWORD_SETTINGS}.items():
        app_settings.set_value(key, value)
    info = send_logs.collect_info()
    dumped = json.dumps(info, ensure_ascii=False)
    kept = info["Evo"]["设置"]
    out = {
        "info.json：Evo 版本、Windows、显示器、显卡、Apex、占用都有": (
            info["Evo"]["版本"] == storage.APP_VERSION and {"Windows", "显示器", "显卡", "Apex", "对局中 Evo 的占用"} <= set(info)),
        "设置只带识别、录像、更新那几项": all(kept.get(k) == v for k, v in KEPT_SETTINGS.items()),
        "Mirror酱 的 CDK、匿名编号、设备编号、关注的主播都不带": not any(
            key in dumped or (isinstance(v, str) and v in dumped) for key, v in SECRET_SETTINGS.items()),
        "录像设置里的密码（OBS 的、嵌套的、顶层的）去掉，只留设没设；端口、hotkey 这些照留": (
            all(kept.get(k) == v for k, v in PASSWORD_EXPECTED.items()) and "recording_obs_password" not in kept),
    }
    data, _ = send_logs.build_zip(log_dir=tempfile.mkdtemp(prefix="evo-logs-empty-"), info=info)
    zf = zipfile.ZipFile(io.BytesIO(data))
    texts = {name: zf.read(name).decode("utf-8-sig") for name in ("info.txt", "info.json")}
    out["打包以后 info.txt、info.json 里都找不到密码，端口和 password_set 还在"] = (
        not any(pw in text for pw in PASSWORDS for text in texts.values())
        and 'recording_obs = {"port": 4455, "password_set": true}' in texts["info.txt"]
        and json.loads(texts["info.json"])["Evo"]["设置"]["recording_obs"] == {"port": 4455, "password_set": True})
    secret = ("password", "obs_password", "OBS_PASSWORD", "apiKey", "api_key", "mirrorchyan_cdk", "server_secret",
              "access_token", "pwd", "auth", "SESSDATA")
    plain = ("port", "host", "hotkey", "keyframe", "author", "bypass", "keep_all_screenshots", "recording_codec")
    out["键名像不像密码：password、apiKey、cdk、token 这些算，port、hotkey、keyframe、author 不算"] = (
        all(send_logs.is_secret_name(n) for n in secret) and not any(send_logs.is_secret_name(n) for n in plain))
    for key in {**SECRET_SETTINGS, **KEPT_SETTINGS, **PASSWORD_SETTINGS}:
        app_settings.set_value(key, settings.get(key))
    return out, info


def upload_checks(base):
    out = {}
    data = b"PK\x03\x04" + b"x" * 500
    Handler.requests.clear()
    code = send_logs.upload(data, url=base)
    path, headers, body = Handler.requests[-1]
    out["发到 /v1/logs：类型 application/zip、带版本号，内容就是压缩包；回短码"] = (
        code == "K7Q2F9" and path == "/v1/logs" and headers.get("Content-Type") == "application/zip"
        and headers.get("X-Evo-Version") == storage.APP_VERSION and body == data)

    def error_of(status, reply=None):
        Handler.status, Handler.reply = status, reply
        try:
            send_logs.upload(data, url=base)
            return None
        except send_logs.SendError as e:
            return str(e)
        finally:
            Handler.status, Handler.reply = 200, None

    out["发得太频繁（429）：过一分钟再试"] = "过一分钟再试" in (error_of(429) or "")
    out["太大（413）：说日志太大"] = "太大" in (error_of(413) or "")
    out["服务器出错（500）：写明 HTTP 500"] = "HTTP 500" in (error_of(500) or "")
    out["回答不是 JSON：格式不对"] = "格式不对" in (error_of(200, "<html>") or "")
    out["回答里没有短码：没有收下"] = "没有收下" in (error_of(200, json.dumps({"ok": True, "code": "../x"})) or "")
    dead = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = dead.server_address[1]
    dead.server_close()  # 这个端口没人听
    try:
        send_logs.upload(data, url=f"http://127.0.0.1:{port}", timeout=5)
        refused = None
    except send_logs.SendError as e:
        refused = str(e)
    out["连不上：说明是连不上、写明原因"] = bool(refused) and refused.startswith("连不上服务器（") and "连接被拒绝" in refused
    return out


def desktop_checks():
    folder = Path(tempfile.mkdtemp(prefix="evo-desktop-"))
    stamp = datetime.now().strftime("%Y%m%d")
    first = send_logs.save_to_desktop(b"PK1", folder)
    second = send_logs.save_to_desktop(b"PK2", folder)
    third = send_logs.save_to_desktop(b"PK3", folder)
    # 模拟并发竞态：Path.exists 误判为 False，原子 open(..., "xb") 仍应捕获 FileExistsError 并递增 -2，绝不覆盖既有文件
    race_folder = Path(tempfile.mkdtemp(prefix="evo-desktop-race-"))
    existing = race_folder / f"EVOLogs-{stamp}.zip"
    existing.write_bytes(b"KEEP")
    with mock.patch.object(Path, "exists", return_value=False):
        raced = send_logs.save_to_desktop(b"NEW", race_folder)
    return {
        f"导出到桌面：名字是 EVOLogs-{stamp}.zip（本地日期，纯 ASCII）": (
            first.name == f"EVOLogs-{stamp}.zip" and first.suffix == ".zip" and first.parent == folder
            and first.read_bytes() == b"PK1"),
        "同一天第二次导出是 -2、第三次 -3，不覆盖以前导出的": (
            second.name == f"EVOLogs-{stamp}-2.zip" and third.name == f"EVOLogs-{stamp}-3.zip"
            and second.read_bytes() == b"PK2" and third.read_bytes() == b"PK3"),
        "save_to_desktop 原子写入防并发覆盖：exists 失灵时仍递增 -2 不覆盖既有字节": (
            raced.name == f"EVOLogs-{stamp}-2.zip" and raced.read_bytes() == b"NEW"
            and existing.read_bytes() == b"KEEP"),
    }


def panel_checks(base):
    """设置页「发送日志」/「导出日志文件」。这台电脑上可能有内置 OBS 的日志（dist/obs）：这一段不带它们，只看 Evo 的 4 个（OBS 的在 pack_checks 里查）。"""
    real_obs = send_logs.obs_log_files
    send_logs.obs_log_files = lambda folder=None: []
    try:
        return _panel_checks(base)
    finally:
        send_logs.obs_log_files = real_obs


def _panel_checks(base):
    out = {}
    write_logs(send_logs.LOG_DIR)
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    Handler.requests.clear()
    page = client.get("/settings").get_data(as_text=True)
    out["设置页「关于 Evo」有「发送日志」和「导出日志文件」两个入口，写在同一个分组里"] = (
        page.count('id="send-logs-open"') == 1 and page.count('id="export-logs-open"') == 1
        and 'id="send-logs"' in page
        and page.index('id="send-logs-open"') < page.index('id="export-logs-open"')
        and "只保存到桌面" in page and "不会上传" in page and "换一个短码" in page)
    out["打开设置页不发任何请求"] = not Handler.requests
    out["没带口令：拒绝"] = client.post("/settings/send-logs", data={"note": "x"}).status_code == 403
    unauth_folder = Path(tempfile.mkdtemp(prefix="evo-desktop-unauth-"))
    real_desktop = send_logs.desktop_dir
    send_logs.desktop_dir = lambda: unauth_folder
    try:
        unauth_save = client.post("/settings/save-logs", data={"note": "x"})
    finally:
        send_logs.desktop_dir = real_desktop
    out["POST /settings/save-logs 没带口令：返回 403 且不写桌面文件、不联网"] = (
        unauth_save.status_code == 403 and not list(unauth_folder.iterdir()) and not Handler.requests)

    records = []
    evo_log_path = Path(send_logs.LOG_DIR) / "evo.log"

    class _MirrorFileHandler(logging.Handler):
        """模拟真实运行时的 FileHandler：把 logger 收到的每行日志实时追加到 evo.log。"""

        def emit(self, record):
            msg = record.getMessage()
            records.append(msg)
            with open(evo_log_path, "a", encoding="utf-8") as f:
                f.write(msg + "\n")

    handler = _MirrorFileHandler()
    logger = logging.getLogger("evo")
    logger.addHandler(handler)
    old_level = logger.level
    logger.setLevel(logging.INFO)
    try:
        if hasattr(send_logs, "_LAST_SEND"):
            send_logs._LAST_SEND.clear()
        reply = client.post("/settings/send-logs", data={"token": token, "note": "测试问题"}).get_json()
        sent = Handler.requests[-1][2] if Handler.requests else b""
        out["点了发送：回短码，发的是带问题描述的压缩包"] = (
            reply.get("ok") is True and reply.get("code") == "K7Q2F9" and reply.get("files") == 4
            and zipfile.ZipFile(io.BytesIO(sent)).read("feedback.txt").decode("utf-8-sig") == "测试问题")
        out["写一行日志：发出去了、短码、几个文件"] = any(
            "发送日志：发出去了，短码 K7Q2F9" in r and "4 个日志文件" in r for r in records)

        # 同内容 30 分钟内连发 2、3 次 send()（期间自写审计日志持续追加进 evo.log）：仍 0 网络请求且 reused=True；改 note 或追加业务日志后重新上传
        before_dedup = len(Handler.requests)
        dup_reply2 = send_logs.send("测试问题")
        dup_reply3 = send_logs.send("测试问题")
        after_dedup = len(Handler.requests)
        Handler.reply = json.dumps({"ok": True, "code": "N3W9X2"})
        try:
            note_reply = send_logs.send("换了一个问题描述")
            after_note = len(Handler.requests)
            with open(evo_log_path, "a", encoding="utf-8") as f:
                f.write("2026-12-10 01:00:00 追加新业务日志\n")
            Handler.reply = json.dumps({"ok": True, "code": "P9M4Z7"})
            log_reply = send_logs.send("换了一个问题描述")
            after_log = len(Handler.requests)
        finally:
            Handler.reply = None
        out["同内容 30 分钟内连发 2/3 次 send()（含自写审计日志落盘）：不发网络请求且 reused=True"] = (
            after_dedup == before_dedup
            and dup_reply2.get("ok") is True and dup_reply2.get("code") == "K7Q2F9" and dup_reply2.get("reused") is True
            and dup_reply3.get("ok") is True and dup_reply3.get("code") == "K7Q2F9" and dup_reply3.get("reused") is True)
        out["改 note 或追加业务日志内容后重新上传拿新短码"] = (
            after_note == after_dedup + 1 and note_reply.get("code") == "N3W9X2"
            and not note_reply.get("reused")
            and after_log == after_note + 1 and log_reply.get("code") == "P9M4Z7"
            and not log_reply.get("reused"))

        telemetry.STATS_URL = "http://127.0.0.1:9"  # 没人听的端口
        reply = client.post("/settings/send-logs", data={"token": token}).get_json()
        out["连不上：回没发出去的原因，写一行日志"] = (
            reply.get("ok") is False and "连不上服务器" in reply.get("error", "")
            and any(r.startswith("发送日志：没发出去（连不上服务器") for r in records))
    finally:
        telemetry.STATS_URL = base
        logger.removeHandler(handler)
        logger.setLevel(old_level)

    folder = Path(tempfile.mkdtemp(prefix="evo-desktop-"))
    revealed = []
    real_desktop, real_reveal = send_logs.desktop_dir, send_logs.reveal
    send_logs.desktop_dir, send_logs.reveal = (lambda: folder), revealed.append
    Handler.requests.clear()
    try:
        reply = client.post("/settings/save-logs", data={"token": token, "note": "存桌面"}).get_json()
    finally:
        send_logs.desktop_dir, send_logs.reveal = real_desktop, real_reveal
    saved = Path(reply.get("path", ""))
    with zipfile.ZipFile(saved) as zf:
        saved_names = zf.namelist()
    out["导出日志文件：存好、在资源管理器里选中它、名字是 EVOLogs-日期.zip、不联网"] = (
        reply.get("ok") is True and reply.get("name") == saved.name and saved.parent == folder
        and saved.is_file() and revealed == [str(saved)]
        and saved.name == f"EVOLogs-{datetime.now():%Y%m%d}.zip"
        and "feedback.txt" in saved_names and not Handler.requests)
    return out


def fetch_checks():
    return {"下载脚本：短码大小写、空格、横线都认；有 I、L、O、0、1 或位数不对的不认": (
        fetch_logs.normalize(" krn8-j5 ") == "KRN8J5" and fetch_logs.normalize("K7Q2F9") == "K7Q2F9"
        and fetch_logs.normalize("O0IL11") is None and fetch_logs.normalize("K7Q2F") is None
        and fetch_logs.normalize("K7Q2F9X") is None)}


def main():
    print("发送日志 / 导出日志（打包、用户名换掉、几项设置、发出去、各种出错、导出到桌面、设置页的按钮和接口、下载脚本的短码）")
    server, base = start_server()
    url = telemetry.STATS_URL
    telemetry.STATS_URL = base  # 绝不连到真正的统计服务器
    panel_app.app.config["DB"] = storage.DB_PATH
    try:
        checks, info = info_checks()
        checks.update(pack_checks(info))
        checks.update(upload_checks(base))
        checks.update(desktop_checks())
        checks.update(panel_checks(base))
        checks.update(fetch_checks())
    finally:
        telemetry.STATS_URL = url
        server.shutdown()
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
