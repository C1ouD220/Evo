"""用玩家自己的 OBS 录（code/obs_control.py，录制策略"OBS"，2026-11-29）。

不用真的 OBS：起一个假的 OBS 控制接口（本机 WebSocket，照 obs-websocket 5 的协议回答）。
- 连接：要密码时没给 / 给错 / 给对；OBS 没开（连不上）；对方发 ping 要回 pong；超过 64 KB 的消息读得全
- 读 OBS 的设置文件：开没开、端口、密码（不要密码时密码为空）、文件坏了；录制策略、存的端口密码
- 便携版 OBS（12-01 玩家 U9FNQT）：设置在 OBS 自己的文件夹里，%APPDATA% 里是一份旧的；以实际连上为准，
  不要密码时不存旧密码，几份设置挨个试；记下 OBS 在哪，打开便携版时加 --portable
- 录一局（要 ffmpeg 和显卡编码器做一段假的 OBS 录像）：开始、记事件、停下，OBS 的 MKV 原样转成 MP4 放进保存位置
  （只换封装：画面、声音的编码和帧数不变），旁边 .json 的事件时刻对得上、有缩略图，原文件删掉；
  OBS 已经在录（玩家自己开的）不动它；OBS 没交出文件；
  对局中玩家在 OBS 里停了：不再让它停，录到的那段照常收进 Evo（停下以后的事件不要，用户 11-29 定的）
- 开始不了：OBS 收下"开始录"但不开始（设置窗口开着，11-29 用户碰到的）说清原因；开始了马上又停了
- 接进记录程序：录制策略选 OBS、录像开着时，一开始 OBS 没开就帮玩家打开；开局时 OBS 刚打开这一局不录；开着就用 OBS 录；
  选 Evo 时不碰 OBS
- 设置页：录制策略一行（改了就存、刷新页面）；选 OBS 时画质、声音、麦克风那几项不显示，写 OBS 的状态、有"从 OBS 读取"；
  读取：没装 OBS、控制接口没打开、读到了（存下端口和密码，密码不出现在页面上）、读到的设置是旧的但实际连得上；
  开关不因为没有显卡编码器打不开

运行：python tests/test_obs.py
"""

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import match_recording
import obs_control
import panel_app
import panel_recordings
import recorder

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
PASSWORD = "evo-test-password"


class FakeObs(threading.Thread):
    """假的 OBS 控制接口：照 obs-websocket 5 回答几个请求。output：StopRecord 时交出的文件。
    start："ok" 照常开始；"silent" 收下"开始录"但不开始、什么也不发（真的 OBS 设置窗口开着时就这样）；
    "fail" 开始了马上又停了（编码器开不了之类）。player_stops()：玩家在 OBS 里点了停止。"""

    def __init__(self, password=PASSWORD, recording=False, output=None, ping=False, big=False, start="ok"):
        super().__init__(daemon=True)
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(5)
        self.port = self.server.getsockname()[1]
        self.password, self.recording, self.output, self.ping, self.big = password, recording, output, ping, big
        self.requests, self.pongs = [], 0
        self.unmasked = False  # 收到过没加掩码的帧（客户端发的都要加）
        self.started_at = None
        self.stopped = False
        self.start_mode = start
        self.conn = None  # 连着的那一个（player_stops 往这里发事件）

    def run(self):
        self.server.settimeout(0.2)
        while not self.stopped:
            try:
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def close(self):
        self.stopped = True
        self.server.close()

    # WebSocket（服务器发的不加掩码，收客户端的要去掉掩码）
    @staticmethod
    def frame(opcode, data):
        n = len(data)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([n])
        elif n < 1 << 16:
            head += bytes([126]) + struct.pack(">H", n)
        else:
            head += bytes([127]) + struct.pack(">Q", n)
        return head + data

    def send(self, conn, obj):
        conn.sendall(self.frame(0x1, json.dumps(obj).encode()))

    def recv(self, conn, state):
        def read(n):
            while len(state["buf"]) < n:
                chunk = conn.recv(65536)
                if not chunk:
                    raise ConnectionError
                state["buf"] += chunk
            out, state["buf"] = state["buf"][:n], state["buf"][n:]
            return out
        while True:
            b1, b2 = read(2)
            n = b2 & 0x7F
            if n == 126:
                n = struct.unpack(">H", read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", read(8))[0]
            mask = read(4) if b2 & 0x80 else b"\0\0\0\0"
            self.unmasked = self.unmasked or not b2 & 0x80
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(read(n)))
            opcode = b1 & 0x0F
            if opcode == 0xA:
                self.pongs += 1
                continue
            if opcode == 0x8:
                raise ConnectionError
            return json.loads(data)

    def respond(self, conn, d, data=None, ok=True, comment=None, code=None):
        status = {"result": ok, "code": code or (100 if ok else 500), **({"comment": comment} if comment else {})}
        self.send(conn, {"op": 7, "d": {"requestType": d["requestType"], "requestId": d["requestId"],
                                         "requestStatus": status, **({"responseData": data} if data is not None else {})}})

    def event(self, conn, state, **data):
        self.send(conn, {"op": 5, "d": {"eventType": "RecordStateChanged", "eventIntent": 64, "eventData": data}})

    def player_stops(self):
        """玩家在 OBS 里点了停止：OBS 停下，发"停了"的事件（带上录好的文件）。"""
        self.recording = False
        path = str(self.output) if self.output else ""
        self.event(self.conn, None, outputActive=False, outputState="OBS_WEBSOCKET_OUTPUT_STOPPED", outputPath=path)

    def serve(self, conn):
        conn.settimeout(10)
        state = {"buf": b""}
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                head += conn.recv(4096)
            key = re.search(rb"Sec-WebSocket-Key: (\S+)", head).group(1).decode()
            accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
            conn.sendall((f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Accept: {accept}\r\nSec-WebSocket-Protocol: obswebsocket.json\r\n\r\n").encode())
            hello = {"obsWebSocketVersion": "5.5.6", "rpcVersion": 1}
            if self.password:
                hello["authentication"] = {"challenge": "c" * 24, "salt": "s" * 24}
            self.send(conn, {"op": 0, "d": hello})
            identify = self.recv(conn, state)
            if self.password:
                secret = base64.b64encode(hashlib.sha256((self.password + "s" * 24).encode()).digest()).decode()
                want = base64.b64encode(hashlib.sha256((secret + "c" * 24).encode()).digest()).decode()
                if identify["d"].get("authentication") != want:
                    conn.sendall(self.frame(0x8, struct.pack(">H", 4009) + b"Authentication failed."))
                    return
            self.send(conn, {"op": 2, "d": {"negotiatedRpcVersion": 1}})
            self.conn = conn
            while True:
                d = self.recv(conn, state)["d"]
                kind = d["requestType"]
                self.requests.append(kind)
                if kind == "GetVersion":
                    if self.ping:
                        conn.sendall(self.frame(0x9, b"hi"))
                    self.respond(conn, d, {"obsVersion": "33.0.1", "obsWebSocketVersion": "5.5.6",
                                           **({"padding": "x" * 70000} if self.big else {})})
                elif kind == "GetVideoSettings":
                    self.respond(conn, d, {"outputWidth": 1920, "outputHeight": 1080, "fpsNumerator": 60, "fpsDenominator": 1})
                elif kind == "GetRecordStatus":
                    done = int((time.time() - self.started_at) * 1000) if self.recording and self.started_at else 0
                    self.respond(conn, d, {"outputActive": self.recording, "outputDuration": done})
                elif kind == "StartRecord":
                    self.respond(conn, d)  # 真的 OBS 也是先回答成功，开没开始看后面的事件
                    if self.start_mode == "silent":
                        continue
                    self.event(conn, state, outputActive=False, outputState="OBS_WEBSOCKET_OUTPUT_STARTING")
                    if self.start_mode == "fail":
                        self.event(conn, state, outputActive=False, outputState="OBS_WEBSOCKET_OUTPUT_STOPPED", outputPath="")
                        continue
                    self.recording, self.started_at = True, time.time()
                    self.event(conn, state, outputActive=True, outputState="OBS_WEBSOCKET_OUTPUT_STARTED")
                elif kind == "StopRecord" and not self.recording:  # 真的 OBS：没在录时回 501
                    self.respond(conn, d, ok=False, code=501, comment="Recording is not active.")
                elif kind == "StopRecord":
                    self.recording = False
                    path = str(self.output) if self.output else ""
                    self.respond(conn, d, {"outputPath": path})
                    self.event(conn, state, outputActive=False, outputState="OBS_WEBSOCKET_OUTPUT_STOPPED", outputPath=path)
                elif kind == "GetProfileParameter":
                    name = d["requestData"]["parameterName"]
                    self.respond(conn, d, {"parameterValue": {"Mode": "Simple", "RecFormat2": "mkv"}.get(name)})
                else:
                    self.respond(conn, d, ok=False, comment="Unknown request")
        except (ConnectionError, OSError, socket.timeout, ValueError, KeyError, AttributeError):
            pass
        finally:
            conn.close()


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def connection_checks():
    out = {}
    with_obs = FakeObs(ping=True, big=True)
    with_obs.start()
    try:
        errors = []
        for password in ("", "wrong"):
            try:
                obs_control.ObsClient(with_obs.port, password).connect()
                errors.append("连上了")
            except obs_control.ObsError as e:
                errors.append(str(e))
        client = obs_control.ObsClient(with_obs.port, PASSWORD).connect()
        version = client.request("GetVersion")
        fmt = client.record_format()
        try:
            client.request("NoSuchThing")
            bad = None
        except obs_control.ObsError as e:
            bad = str(e)
        client.close()
    finally:
        with_obs.close()
    out[f"要密码时没给、给错：连不上，说清楚点'从 OBS 读取'（{errors}）"] = (
        "要密码" in errors[0] and "从 OBS 读取" in errors[0] and "密码不对" in errors[1])
    out[f"密码对：连上了；对方发 ping 回了 pong（{with_obs.pongs}）；超过 64 KB 的回答读得全（{len(version.get('padding', ''))}）；"
        f"问得出录像格式（{fmt}）；OBS 说不行时说清楚（{bad}）；发的每一帧都加了掩码"] = (
        version.get("obsVersion") == "33.0.1" and with_obs.pongs == 1 and len(version.get("padding", "")) == 70000
        and fmt == "mkv" and bad is not None and "NoSuchThing" in bad and not with_obs.unmasked)
    try:
        obs_control.ObsClient(free_port(), PASSWORD, timeout=1).connect()
        refused = "连上了"
    except obs_control.ObsError as e:
        refused = str(e)
    out[f"OBS 没开（端口上没人）：说连不上，告诉怎么打开控制接口（{refused[:40]}…）"] = (
        "连不上" in refused and "开启 WebSocket 服务器" in refused)
    return out


def config_checks(tmp):
    out = {}
    path = tmp / "config.json"
    path.write_text(json.dumps({"server_enabled": True, "server_port": 4466, "auth_required": True,
                                "server_password": "abc"}), encoding="utf-8")
    on = obs_control.read_config(path)
    path.write_text(json.dumps({"server_enabled": False, "server_port": 4455, "auth_required": False,
                                "server_password": "abc"}), encoding="utf-8")
    off = obs_control.read_config(path)
    path.write_text("{坏了", encoding="utf-8")
    broken = obs_control.read_config(path)
    out[f"读 OBS 的设置文件：开没开、端口、密码；不要密码时密码为空；坏了、没有返回 None（{on}、{off}）"] = (
        on == {"enabled": True, "port": 4466, "auth": True, "password": "abc"}
        and off == {"enabled": False, "port": 4455, "auth": False, "password": ""}
        and broken is None and obs_control.read_config(tmp / "没有.json") is None
        and str(obs_control.config_path()).endswith(r"obs-studio\plugin_config\obs-websocket\config.json"))
    out["录制策略：没选过、乱写的算 Evo；存的端口密码读得回来，没读过是 None"] = (
        obs_control.strategy({}) == "evo" and obs_control.strategy({"recording_strategy": "xx"}) == "evo"
        and obs_control.strategy({"recording_strategy": "obs"}) == "obs"
        and obs_control.saved_conf({}) is None
        and obs_control.saved_conf({"recording_obs": {"port": "4466", "password": "p"}}) == {"port": 4466, "password": "p"})
    return out


def portable_checks(tmp):
    """便携版 OBS（12-01 玩家 U9FNQT）：设置在 OBS 自己的文件夹里；%APPDATA% 里那份是旧的。不连真的 OBS（这台电脑上可能开着）。"""
    out = {}
    root = tmp / "OBS便携版"
    exe = root / "bin" / "64bit" / "obs64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    plain = tmp / "OBS装好的" / "bin" / "64bit" / "obs64.exe"
    plain.parent.mkdir(parents=True)
    plain.write_bytes(b"")
    portable_file = root / "config" / obs_control.CONFIG_FILE
    portable_file.parent.mkdir(parents=True)
    appdata = tmp / "appdata_obs.json"

    def write(path, port, password, enabled=True):
        path.write_text(json.dumps({"server_enabled": enabled, "server_port": port, "auth_required": bool(password),
                                    "server_password": password}), encoding="utf-8")

    out["便携版：设置在 OBS 文件夹的 config 里（obs64.exe 往上两层）；装好的、路径太短的不算"] = (
        obs_control.portable_root(exe) == root / "config" and obs_control.portable_root(plain) is None
        and obs_control.portable_root(Path("C:/obs64.exe")) is None)

    real = (obs_control.running, obs_control.running_exe, obs_control.config_path, obs_control.find_exe,
            obs_control.DEFAULT_PORT, obs_control.subprocess.Popen)
    obs_control.running = lambda processes=None: bool(processes)
    obs_control.running_exe = lambda processes=None: exe if processes else None
    obs_control.config_path = lambda: appdata
    obs_control.find_exe = lambda settings=None: obs_control.saved_exe(settings)
    on = [(1, "obs64.exe")]  # 假的进程列表：OBS 开着
    open_obs, locked = FakeObs(password=""), FakeObs()
    open_obs.start()
    locked.start()
    try:
        write(appdata, open_obs.port, "Old-PW", enabled=False)  # 旧的：写着没开、要密码
        write(portable_file, open_obs.port, "")
        player = obs_control.find_settings({}, processes=on)
        out[f"开着的是便携版：读它自己文件夹里的设置，连上了；不存旧密码，记下 OBS 在哪（{player}）"] = (
            player["version"] == "33.0.1" and player["conf"] == {"port": open_obs.port, "password": "", "exe": str(exe)})
        portable_file.unlink()
        stale = obs_control.find_settings({}, processes=on)
        out[f"只读到 %APPDATA% 里旧的（写着没开、要密码），实际连得上：以连上为准，不存旧密码（{stale}）"] = (
            stale["version"] == "33.0.1" and stale["enabled"] and stale["conf"]["password"] == "")
        write(portable_file, locked.port, "wrong")
        write(appdata, locked.port, PASSWORD)
        second = obs_control.find_settings({}, processes=on)
        out[f"要密码时：第一份设置的密码不对，挨个试，用连得上的那份（{second['conf']['password']}）"] = (
            second["version"] == "33.0.1" and second["conf"]["password"] == PASSWORD)
        write(portable_file, open_obs.port, "", enabled=False)
        appdata.unlink()
        open_obs.close()
        off = obs_control.find_settings({}, processes=on)
        out[f"都连不上：照第一份设置说（没打开就说没打开）（{off['enabled']}、{(off['error'] or '')[:20]}…）"] = (
            off["version"] is None and off["enabled"] is False and off["error"] and "连不上" in off["error"])
        write(portable_file, 4466, "")
        saved = {"recording_obs": {"port": 4455, "password": "", "exe": str(exe)}}
        closed = obs_control.find_settings(saved, processes=[])
        out[f"OBS 没开着：读上次记下的便携版 OBS 的设置，不去连（{closed}）"] = (
            closed["version"] is None and closed["error"] is None and closed["conf"] == {"port": 4466, "password": "", "exe": str(exe)})
        portable_file.unlink()
        out["一份设置也没有、OBS 也没开着：None（页面说没找到 OBS 的设置）"] = obs_control.find_settings({}, processes=[]) is None
        default = FakeObs(password="")
        default.start()
        obs_control.DEFAULT_PORT = default.port
        try:
            guess = obs_control.find_settings({}, processes=on)
        finally:
            default.close()
        out[f"一份设置也没读到、OBS 开着：试默认端口、不带密码（{guess and guess['conf']}）"] = (
            guess is not None and guess["version"] == "33.0.1" and guess["conf"]["port"] == default.port)
        obs_control.find_exe = real[3]
        gone = {"recording_obs": {"exe": str(tmp / "没有" / "obs64.exe")}}
        out["找 OBS：先用'从 OBS 读取'时记下的位置（便携版只能靠它）；记下的文件没了不用"] = (
            obs_control.find_exe(saved) == exe and obs_control.saved_exe(gone) is None and obs_control.saved_exe({}) is None)
        started = []
        obs_control.subprocess.Popen = lambda args, **kw: started.append(args)
        obs_control.launch(exe)
        obs_control.launch(plain)
        out[f"帮玩家打开便携版 OBS 时加 --portable（玩家可能是用这个参数开的便携模式）；装好的不加（{started}）"] = (
            len(started) == 2 and started[0][-1] == "--portable" and "--portable" not in started[1])
    finally:
        (obs_control.running, obs_control.running_exe, obs_control.config_path, obs_control.find_exe,
         obs_control.DEFAULT_PORT, obs_control.subprocess.Popen) = real
        open_obs.close()
        locked.close()
    return out


def make_obs_file(ffmpeg, path, picture="testsrc2=s=640x360:r=30"):
    """做一段像 OBS 录的 MKV（H.264 + AAC，2 秒），用显卡编码器（按 N 卡、A 卡、Intel 试，精简版 ffmpeg 没有软件编码）；
    picture：画面（lavfi 的写法，默认测试图案；全黑的录像用 color=c=black）。做不成返回 None。"""
    wav = path.with_suffix(".wav")
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(b"\0\0" * 48000 * 2)
    code = None
    for encoder in ("h264_nvenc", "h264_amf", "h264_qsv"):
        code, _ = recorder.run_ffmpeg(ffmpeg, ["-y", "-loglevel", "error", "-f", "lavfi", "-i", picture,
                                               "-i", str(wav), "-t", "2", "-c:v", encoder, "-b:v", "2M", "-g", "30",
                                               "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)], timeout=60)
        if code == 0 and path.exists():
            break
    wav.unlink(missing_ok=True)
    return path if code == 0 and path.exists() else None


def stream_info(ffmpeg, path):
    """（视频编码, 声音编码, 帧数）：读 ffmpeg -i 的说明，再 -f null 数帧。"""
    _, err = recorder.run_ffmpeg(ffmpeg, ["-hide_banner", "-i", str(path), "-map", "0:v", "-c", "copy", "-f", "null", "-"])
    video = re.search(r"Video: (\w+)", err or "")
    audio = re.search(r"Audio: (\w+)", err or "")
    frames = re.findall(r"frame=\s*(\d+)", err or "")
    return (video and video.group(1), audio and audio.group(1), int(frames[-1]) if frames else None)


def recording_checks(tmp, ffmpeg):
    out = {}
    obs_dir, evo_dir = tmp / "OBS 录像", (tmp / "Evo 录像").resolve()
    obs_dir.mkdir()
    source = make_obs_file(ffmpeg, obs_dir / "2026-11-29 20-00-00.mkv")
    if source is None:
        print("  （这台电脑上没有能用的显卡硬件编码器：跳过真的转 MP4 的那些）")
        return out
    before = stream_info(ffmpeg, source)
    source_size = source.stat().st_size
    settings = {"recording_obs": {"port": 0, "password": PASSWORD}}
    obs = FakeObs(output=source)
    obs.start()
    logs = []
    try:
        settings["recording_obs"]["port"] = obs.port
        rec = obs_control.ObsRecording(ffmpeg, recorder.Options(), evo_dir, log=logs.append, settings=settings)
        rec.start(1234)
        time.sleep(0.4)
        rec.mark("knocked")
        rec.hud_change()
        rec.poll()
        mp4 = rec.finish({"mode": "排位", "legend": "恶灵"})
    finally:
        obs.close()
    meta = json.loads(mp4.with_suffix(".json").read_text(encoding="utf-8")) if mp4 else {}
    normal_black = meta.get("black")  # 有画面的录像：不标黑屏
    after = stream_info(ffmpeg, mp4) if mp4 else None
    t = (meta.get("events") or [{}])[0].get("t")
    out[f"录一局：让 OBS 开始、停下（{obs.requests}），日志写明用 OBS 录（{logs[:1]}）"] = (
        obs.requests[:4] == ["GetRecordStatus", "GetVersion", "GetVideoSettings", "StartRecord"]
        and "StopRecord" in obs.requests and any("用 OBS 33.0.1 录" in line for line in logs))
    out[f"OBS 的 MKV 原样转成 MP4，放进 Evo 的保存位置按月份的文件夹（{mp4.relative_to(evo_dir) if mp4 else None}），"
        f"名字和 Evo 录的一样；画面、声音的编码和帧数不变（{before} → {after}），大小差不多；原文件删掉"] = (
        mp4 is not None and mp4.parent.parent == evo_dir and mp4.suffix == ".mp4" and mp4.name.endswith("_排位_恶灵.mp4")
        and before == after and before[0] == "h264" and before[1] == "aac"
        and abs(mp4.stat().st_size - source_size) < source_size * 0.1 and not source.exists())
    out[f"旁边的 .json：事件时刻从 OBS 开始录算起（倒地在 {t} 秒，应约 0.4），写明是 OBS 录的；有缩略图；时长约 2 秒（{meta.get('duration')}）"] = (
        t is not None and 0.3 < t < 0.8 and meta.get("first_frame") == 0.0 and meta.get("options") == {"source": "obs"}
        and meta.get("obs", {}).get("file") == source.name and meta.get("size") == [1920, 1080]
        and len(meta.get("hud_changes") or []) == 1 and mp4.with_suffix(".jpg").exists()
        and 1.8 < (meta.get("duration") or 0) < 2.3)

    source = make_obs_file(ffmpeg, obs_dir / "2026-11-29 20-10-00.mkv")
    obs = FakeObs(output=source)
    obs.start()
    logs = []
    try:
        settings["recording_obs"]["port"] = obs.port
        rec = obs_control.ObsRecording(ffmpeg, recorder.Options(), evo_dir, log=logs.append, settings=settings)
        rec.STATUS_SECONDS = 0
        rec.start(1234)
        time.sleep(1.1)  # 换一秒：和上一段的名字（按开始的时刻起）不撞
        rec.mark("knocked")
        obs.player_stops()  # 玩家在 OBS 里点了停止（比如要去改设置）
        time.sleep(0.1)
        rec.poll()
        rec.events.append({"t": 100.0, "kind": "kill"})  # OBS 停了以后这一局还在打：后面的事件、界面变化
        rec.hud_changes.append(100.0)
        mp4 = rec.finish({"mode": "排位", "legend": "恶灵"})
    finally:
        obs.close()
    meta = json.loads(mp4.with_suffix(".json").read_text(encoding="utf-8")) if mp4 else {}
    out[f"对局中玩家在 OBS 里停了：日志说一次（{logs[1:2]}）；一局结束不再让 OBS 停（{obs.requests.count('StopRecord')} 次）"] = (
        len(logs) >= 2 and "不录了" in logs[1] and "照常存" in logs[1] and "StopRecord" not in obs.requests
        and not any("出错" in line for line in logs))
    out[f"录到的那段照常收进 Evo（{mp4.relative_to(evo_dir) if mp4 else None}），OBS 那边的原文件删掉；"
        f"停下以后的事件不要（{[e['kind'] for e in meta.get('events', [])]}）；日志写明只有前面一段（{logs[-1:]}）"] = (
        mp4 is not None and mp4.parent.parent == evo_dir and not source.exists()
        and [e["kind"] for e in meta.get("events", [])] == ["knocked"] and meta.get("obs", {}).get("stopped_early") is True
        and len(meta.get("hud_changes") or []) == 0 and "中途被停了" in logs[-1])
    if mp4:  # 一局结束以后读完右上角，补上击杀、助攻：OBS 停了以后的不要
        kept = match_recording.add_events(mp4, [{"t": 0.5, "kind": "kill"}, {"t": 80.0, "kind": "kill"}])
        none = match_recording.add_events(mp4, [{"t": 90.0, "kind": "assist"}])
        meta = json.loads(mp4.with_suffix(".json").read_text(encoding="utf-8"))
        out[f"之后补的击杀、助攻：OBS 停下以后的不要（{[(e['kind'], e['t']) for e in meta['events']]}），全在后面时不写"] = (
            kept and not none and sorted(e["kind"] for e in meta["events"]) == ["kill", "knocked"]
            and all(e["t"] <= meta["duration"] for e in meta["events"]))

    source = make_obs_file(ffmpeg, obs_dir / "2026-11-29 20-20-00.mkv", "color=c=black:s=640x360:r=30")
    obs = FakeObs(output=source)
    obs.start()
    logs = []
    try:
        settings["recording_obs"]["port"] = obs.port
        rec = obs_control.ObsRecording(ffmpeg, recorder.Options(), evo_dir, log=logs.append, settings=settings)
        rec.start(1234)
        time.sleep(1.1)  # 换一秒：名字不和上一段撞
        mp4 = rec.finish({"mode": "排位", "legend": "恶灵"})
    finally:
        obs.close()
    meta = json.loads(mp4.with_suffix(".json").read_text(encoding="utf-8")) if mp4 else {}
    said = [line for line in logs if "整段是黑的" in line]
    out[f"录出来整段全黑（方案 D，反馈版 #162）：照常存，.json 标上 black，日志说了、教玩家查 OBS 的预览和显卡（{said}）；"
        f"有画面的那段不标（{normal_black}）"] = (
        mp4 is not None and meta.get("black") is True and len(said) == 1 and "预览" in said[0] and "节能" in said[0]
        and normal_black is None)

    source = make_obs_file(ffmpeg, obs_dir / "2026-11-29 20-30-00.mkv", "color=c=black:s=640x360:r=30")
    obs = FakeObs(output=source)
    obs.start()
    logs = []
    real_black = recorder.black_video
    recorder.black_video = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("想不到的错"))
    try:
        settings["recording_obs"]["port"] = obs.port
        rec = obs_control.ObsRecording(ffmpeg, recorder.Options(), evo_dir, log=logs.append, settings=settings)
        rec.start(1234)
        time.sleep(1.1)
        mp4 = rec.finish({"mode": "排位", "legend": "恶灵"})
    finally:
        recorder.black_video = real_black
        obs.close()
    meta = json.loads(mp4.with_suffix(".json").read_text(encoding="utf-8")) if mp4 and mp4.with_suffix(".json").exists() else {}
    said = [line for line in logs if "全黑时出错" in line]
    out[f"兜底：看是不是全黑时出了想不到的错，录像照常存（.json、缩略图都有，不标黑屏），日志说一句（{said}）"] = (
        mp4 is not None and meta.get("video") == mp4.name and "black" not in meta and mp4.with_suffix(".jpg").exists()
        and not source.exists() and len(said) == 1 and "不影响录像" in said[0])

    # 停录后被插件（如 OBS Hadowplay）改名并移进游戏名子目录：原位置没有，从子目录找回并转封装，只删当次原片不动回放文件
    raw_moved = obs_dir / "2026-12-05 14-46-38.mkv"
    moved_dir = obs_dir / "Apex Legends"
    moved_dir.mkdir(exist_ok=True)
    moved_file = None
    replay_file = moved_dir / "Apex Legends_Replay 2026-12-05 01-02-24.mkv"
    replay_file.write_bytes(b"keep-replay")
    obs = FakeObs(output=raw_moved)
    obs.start()
    logs = []
    try:
        settings["recording_obs"]["port"] = obs.port
        rec = obs_control.ObsRecording(ffmpeg, recorder.Options(), evo_dir, log=logs.append, settings=settings)
        rec.start(1234)
        moved_file = make_obs_file(ffmpeg, moved_dir / "Apex Legends_2026-12-05 14-46-38.mkv")
        time.sleep(1.1)
        mp4 = rec.finish({"mode": "排位", "legend": "恶灵"})
    finally:
        obs.close()
    moved_meta = json.loads(mp4.with_suffix(".json").read_text(encoding="utf-8")) if mp4 else {}
    out[f"插件把录像移到游戏名子目录并改名：找回并转成 MP4（{mp4 and mp4.name}），同步删除找回源、不删回放文件"] = (
        mp4 is not None and mp4.exists() and moved_file is not None and not moved_file.exists() and replay_file.exists()
        and moved_meta.get("obs", {}).get("file") == moved_file.name
        and any("相邻位置找回" in line for line in logs))

    stale_raw = obs_dir / "2026-12-05 14-47-38.mkv"
    stale_dir = obs_dir / "Apex Legends stale"
    stale_dir.mkdir(exist_ok=True)
    stale_candidate = make_obs_file(ffmpeg, stale_dir / "Apex Legends_2026-12-05 14-47-38.mkv")
    obs = FakeObs(output=stale_raw)
    obs.start()
    logs = []
    try:
        settings["recording_obs"]["port"] = obs.port
        rec = obs_control.ObsRecording(ffmpeg, recorder.Options(), evo_dir, log=logs.append, settings=settings)
        rec.start(1234)
        now = time.time()
        os.utime(stale_candidate, (now, now))
        time.sleep(1.1)
        imported_old = rec.finish({"mode": "排位", "legend": "恶灵"})
    finally:
        obs.close()
    out["finish：开录前存在、开录后更新 mtime 的录像仍拒绝导入"] = (
        imported_old is None and stale_candidate.is_file() and not any("相邻位置找回" in line for line in logs))

    copied_raw = obs_dir / "2026-12-05 14-48-38.mkv"
    copied_dir = obs_dir / "Apex Legends copied"
    copied_dir.mkdir(exist_ok=True)
    copied_old = copied_dir / "Apex Legends_2026-12-05 14-48-38.mkv"
    obs = FakeObs(output=copied_raw)
    obs.start()
    logs = []
    try:
        settings["recording_obs"]["port"] = obs.port
        rec = obs_control.ObsRecording(ffmpeg, recorder.Options(), evo_dir, log=logs.append, settings=settings)
        rec.start(1234)
        old_source = make_obs_file(ffmpeg, obs_dir / "old_copy_source.mkv")
        old_ts = time.time() - 3600
        os.utime(old_source, (old_ts, old_ts))
        shutil.copy2(old_source, copied_old)  # 开录后复制：新的创建时间，保留旧的修改时间
        old_source.unlink(missing_ok=True)
        time.sleep(1.1)
        imported_copy = rec.finish({"mode": "排位", "legend": "恶灵"})
    finally:
        obs.close()
    out["finish：开录后复制、保留旧修改时间的录像不导入"] = (
        imported_copy is None and copied_old.is_file() and not any("相邻位置找回" in line for line in logs))
    return out


def edge_checks(tmp):
    out = {}
    busy = FakeObs(recording=True)
    busy.start()
    try:
        rec = obs_control.ObsRecording("ffmpeg.exe", recorder.Options(), tmp / "busy", log=lambda s: None,
                                       settings={"recording_obs": {"port": busy.port, "password": PASSWORD}})
        try:
            rec.start()
            said = "开始录了"
        except recorder.RecordingUnavailable as e:
            said = str(e)
    finally:
        busy.close()
    out[f"OBS 已经在录（玩家自己开的）：不动它，这一局不录（{said}）"] = "已经在录" in said and "StartRecord" not in busy.requests
    empty = FakeObs(output=None)
    empty.start()
    logs = []
    try:
        rec = obs_control.ObsRecording("ffmpeg.exe", recorder.Options(), tmp / "empty", log=logs.append,
                                       settings={"recording_obs": {"port": empty.port, "password": PASSWORD}})
        rec.start()
        path = rec.finish({})
    finally:
        empty.close()
    out[f"OBS 没交出文件：不存，日志里说（{logs[-1:]}）"] = path is None and "没有交出" in logs[-1]
    said, took = {}, {}
    for mode in ("silent", "fail"):
        fake = FakeObs(start=mode)
        fake.start()
        try:
            rec = obs_control.ObsRecording("ffmpeg.exe", recorder.Options(), tmp / mode, log=lambda s: None,
                                           settings={"recording_obs": {"port": fake.port, "password": PASSWORD}})
            rec.START_SECONDS = 1
            began = time.monotonic()
            try:
                rec.start()
                said[mode] = "开始录了"
            except recorder.RecordingUnavailable as e:
                said[mode] = str(e)
            took[mode] = time.monotonic() - began
        finally:
            fake.close()
    out[f"OBS 收下'开始录'但不开始（它的设置窗口开着）：等一会儿就说清原因，不说'超时'（{said['silent']}）"] = (
        "设置窗口" in said["silent"] and "超时" not in said["silent"])
    out[f"OBS 开始了马上又停了：不干等，说开始录失败了（{said['fail']}，{took['fail']:.1f} 秒）"] = (
        "失败" in said["fail"] and took["fail"] < 0.9)
    gone = FakeObs(output=None)
    gone.start()
    logs = []
    try:
        rec = obs_control.ObsRecording("ffmpeg.exe", recorder.Options(), tmp / "gone", log=logs.append,
                                       settings={"recording_obs": {"port": gone.port, "password": PASSWORD}})
        rec.STATUS_SECONDS = 0
        rec.start()
        gone.player_stops()
        time.sleep(0.1)
        rec.poll()
        path = rec.finish({})
    finally:
        gone.close()
    out[f"中途被停了、OBS 没交出文件：不再让 OBS 停（{gone.requests.count('StopRecord')} 次），不存，日志里说（{logs[1:]}）"] = (
        path is None and "StopRecord" not in gone.requests and "不录了" in logs[1] and "照常存" not in logs[1]
        and "没有交出" in logs[-1] and not any("出错" in line for line in logs))
    shooting = tmp / "靶场.mp4"
    shooting.write_bytes(b"0")
    ranged = FakeObs(output=shooting)
    ranged.start()
    try:
        rec = obs_control.ObsRecording("ffmpeg.exe", recorder.Options(), tmp / "range", log=lambda s: None,
                                       settings={"recording_obs": {"port": ranged.port, "password": PASSWORD}})
        rec.start()
        rec.abort()
    finally:
        ranged.close()
    out["靶场那段不要（abort）：让 OBS 停下，删掉它录的文件（Evo 让它录的）"] = (
        "StopRecord" in ranged.requests and not shooting.exists())
    late = FakeObs(output=tmp / "OBS 录像" / "late.mp4")
    late.start()
    logs = []
    try:
        rec = obs_control.ObsRecording("ffmpeg.exe", recorder.Options(), tmp / "late", log=logs.append,
                                       settings={"recording_obs": {"port": late.port, "password": PASSWORD}})
        rec.start()
        late.player_stops()  # 一局快结束时在 OBS 里停了：还没轮到问（每 5 秒问一次），一局就结束了
        time.sleep(0.1)
        got = rec._stop()
    finally:
        late.close()
    out[f"一局结束前几秒刚在 OBS 里停了：让它停时回'没在录'，从停下的事件里拿到文件（{got and got.name}），不报错（{logs[1:]}）"] = (
        got is not None and got.name == "late.mp4" and rec.lost and late.requests.count("StopRecord") == 1
        and not any("出错" in line for line in logs))
    rec = obs_control.ObsRecording(None, recorder.Options(), tmp / "none", settings={})
    try:
        rec.start()
        said = "开始录了"
    except recorder.RecordingUnavailable as e:
        said = str(e)
    out[f"没有 ffmpeg（录完要转 MP4）：录不了（{said}）"] = "ffmpeg" in said

    # 插件移动/重命名找回逻辑（不依赖 ffmpeg）：子目录重命名、延迟移动、同目录重命名、旧文件防误判、靶场清理
    plugin_root = tmp / "plugin_obs"
    game_dir = plugin_root / "Apex Legends"
    game_dir.mkdir(parents=True)
    raw_path = plugin_root / "2026-12-05 14-46-38.mp4"
    moved_path = game_dir / "Apex Legends_2026-12-05 14-46-38.mp4"
    replay_path = game_dir / "Apex Legends_Replay 2026-12-05 01-02-24.mp4"
    replay_path.write_bytes(b"replay")
    rec = obs_control.ObsRecording("ffmpeg.exe", recorder.Options(), tmp / "plugin_out", log=lambda s: None, settings={})
    rec._recording_requested_ts = time.time()
    rec.FIND_WAIT_SECONDS, rec.FIND_POLL_SECONDS = 1.0, 0.05

    def delayed_move():
        time.sleep(0.15)
        moved_path.write_bytes(b"moved")

    t_move = threading.Thread(target=delayed_move, daemon=True)
    t_move.start()
    resolved = rec._resolve_output(raw_path)
    t_move.join()
    out["插件延迟 0.15s 将文件重命名移到子目录：等待后找回（不误拿 Replay 文件）"] = (
        resolved == moved_path and replay_path.exists())

    # abort 三种场景：原路径存在时只删原路径；原路径缺失且有唯一候选时删候选；原路径缺失且有多个候选时两份都保留
    exact_source = plugin_root / "abort.mp4"
    exact_source.write_bytes(b"exact")
    guessed_source = game_dir / "Apex Legends_abort.mp4"
    guessed_source.write_bytes(b"candidate")
    ranged_moved = FakeObs(output=exact_source)
    ranged_moved.start()
    try:
        rec_abort = obs_control.ObsRecording("ffmpeg.exe", recorder.Options(), tmp / "range_moved", log=lambda s: None,
                                             settings={"recording_obs": {"port": ranged_moved.port, "password": PASSWORD}})
        rec_abort.start()
        rec_abort.abort()
    finally:
        ranged_moved.close()
    out["靶场 abort：原路径存在时只删原路径，不动整理目录里的候选"] = (
        not exact_source.exists() and guessed_source.exists())

    abort_missing_raw = plugin_root / "abort_missing.mp4"
    abort_missing_moved = game_dir / "Apex Legends_abort_missing.mp4"
    ranged_missing = FakeObs(output=abort_missing_raw)
    ranged_missing.start()
    try:
        rec_abort_missing = obs_control.ObsRecording(
            "ffmpeg.exe", recorder.Options(), tmp / "range_moved_missing", log=lambda s: None,
            settings={"recording_obs": {"port": ranged_missing.port, "password": PASSWORD}})
        rec_abort_missing.FIND_WAIT_SECONDS, rec_abort_missing.FIND_POLL_SECONDS = 0.2, 0.05
        rec_abort_missing.start()
        time.sleep(0.05)
        abort_missing_moved.write_bytes(b"moved-abort")
        rec_abort_missing.abort()
    finally:
        ranged_missing.close()
    out["靶场 abort：原路径缺失且有唯一合规候选时，同步删掉该候选"] = not abort_missing_moved.exists()

    abort_multi_raw = plugin_root / "abort_multi.mp4"
    abort_multi_a = plugin_root / "abort_multi - Apex Legends.mp4"
    abort_multi_b = game_dir / "Apex Legends - abort_multi.mp4"
    ranged_multi = FakeObs(output=abort_multi_raw)
    ranged_multi.start()
    try:
        rec_abort_multi = obs_control.ObsRecording(
            "ffmpeg.exe", recorder.Options(), tmp / "range_moved_multi", log=lambda s: None,
            settings={"recording_obs": {"port": ranged_multi.port, "password": PASSWORD}})
        rec_abort_multi.FIND_WAIT_SECONDS, rec_abort_multi.FIND_POLL_SECONDS = 0.2, 0.05
        rec_abort_multi.start()
        time.sleep(0.05)
        abort_multi_a.write_bytes(b"multi-a")
        abort_multi_b.write_bytes(b"multi-b")
        rec_abort_multi.abort()
    finally:
        ranged_multi.close()
    out["靶场 abort：原路径缺失且有多个合规候选时，两份都保留不误删"] = (
        abort_multi_a.exists() and abort_multi_b.exists())

    # 同目录重命名（只开文件名整理、不开子目录时）也能找回
    inplace = plugin_root / "Apex Legends_2026-12-05 15-00-00.mp4"
    inplace.write_bytes(b"inplace")
    raw_inplace = plugin_root / "2026-12-05 15-00-00.mp4"
    out["只重命名不建子目录：同目录找回"] = rec._resolve_output(raw_inplace) == inplace

    # 自定义分隔符（前缀/后缀）与 Target After（原名在前）能找回
    target_after_raw = plugin_root / "2026-12-05 15-10-00.mp4"
    target_after_file = game_dir / "2026-12-05 15-10-00 - Apex Legends.mp4"
    target_after_file.write_bytes(b"target-after")
    custom_sep_raw = plugin_root / "2026-12-05 15-11-00.mp4"
    custom_sep_file = game_dir / "Apex Legends-2026-12-05 15-11-00.mp4"
    custom_sep_file.write_bytes(b"custom-sep")
    out["自定义分隔符与原名在前（Target After）：正常找回"] = (
        rec._resolve_output(target_after_raw) == target_after_file
        and rec._resolve_output(custom_sep_raw) == custom_sep_file)

    # 紧挨字母/数字或原名在中间的文件名拒绝找回
    boundary_raw = plugin_root / "2026-12-05 15-20-00.mp4"
    for bad_name in ("foo2026-12-05 15-20-00.mp4", "2026-12-05 15-20-001.mp4", "Apex_2026-12-05 15-20-00_extra.mp4"):
        (game_dir / bad_name).write_bytes(b"bad-boundary")
    rec.FIND_WAIT_SECONDS = 0.1
    out["紧挨字母数字或原名在中间：拒绝找回"] = rec._resolve_output(boundary_raw) is None

    # 很久以前的旧文件（早于本次开录）不会被误当成这一局的录像
    stale_raw = plugin_root / "match.mp4"
    stale_moved = game_dir / "Apex Legends_match.mp4"
    stale_moved.write_bytes(b"old")
    old_ts = time.time() - 3600
    os.utime(stale_moved, (old_ts, old_ts))
    time.sleep(0.05)  # 文件先存在，再记开录时刻：创建时间（st_birthtime）早于开录
    rec._recording_requested_ts = time.time()
    rec.FIND_WAIT_SECONDS = 0.1
    out["早于开录时间的陈旧文件：不会误认"] = rec._resolve_output(stale_raw) is None

    # 同一秒同时保存的回放缓存（Replay <同时间戳>）即使修改时间更新，也不会被误拿；仅 Replay 存在时返回 None
    same_sec_raw = plugin_root / "2026-12-06 00-09-30.mp4"
    same_sec_moved = game_dir / "Apex Legends_2026-12-06 00-09-30.mp4"
    same_sec_replay = game_dir / "Apex Legends_Replay 2026-12-06 00-09-30.mp4"
    now_ts = time.time()
    same_sec_moved.write_bytes(b"match")
    same_sec_replay.write_bytes(b"replay")
    os.utime(same_sec_moved, (now_ts, now_ts))
    os.utime(same_sec_replay, (now_ts + 5, now_ts + 5))
    only_replay_raw = plugin_root / "2026-12-06 00-10-30.mp4"
    (game_dir / "Apex Legends_Replay 2026-12-06 00-10-30.mp4").write_bytes(b"only-replay")
    out["同秒保存的回放缓存（Replay）：即使更新更长也不会误拿，仅 Replay 存在返回 None"] = (
        rec._resolve_output(same_sec_raw) == same_sec_moved and same_sec_replay.exists()
        and rec._resolve_output(only_replay_raw) is None)

    # 多个非 Replay 候选都符合匹配规则时，拒绝猜测，返回 None（不按修改时间选）
    tie_raw = plugin_root / "2026-12-06 00-20-00.mp4"
    tie_older = plugin_root / "2026-12-06 00-20-00 - Apex Legends.mp4"
    tie_newer = game_dir / "Apex Legends_2026-12-06 00-20-00.mp4"
    tie_older.write_bytes(b"older")
    tie_newer.write_bytes(b"newer")
    os.utime(tie_older, (now_ts, now_ts))
    os.utime(tie_newer, (now_ts + 5, now_ts + 5))
    out["多个合规候选：拒绝猜测，不按修改时间选择"] = rec._resolve_output(tie_raw) is None

    # 不可读子目录（如盘符根目录 System Volume Information）跳过，仍能从可读子目录找回
    acl_root = tmp / "acl_obs"
    locked_dir = acl_root / "System Volume Information"
    readable_dir = acl_root / "Apex Legends"
    locked_dir.mkdir(parents=True)
    readable_dir.mkdir(parents=True)
    acl_raw = acl_root / "2026-12-06 00-30-00.mp4"
    acl_target = readable_dir / "Apex Legends_2026-12-06 00-30-00.mp4"
    acl_target.write_bytes(b"readable")
    acl_user = os.environ.get("USERNAME") or ""
    denied_by_acl = False
    acl_applied = False
    if os.name == "nt" and acl_user:
        r_acl = subprocess.run(["icacls", str(locked_dir), "/deny", f"{acl_user}:(RD)"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        acl_applied = r_acl.returncode == 0
        if acl_applied:
            try:
                with os.scandir(locked_dir):
                    pass
            except PermissionError:
                denied_by_acl = True
    try:
        if denied_by_acl:
            acl_found = rec._resolve_output(acl_raw)
        else:
            real_scandir = os.scandir

            def scandir_deny_locked(path):
                if Path(path) == locked_dir:
                    raise PermissionError(13, "Access is denied", str(path))
                return real_scandir(path)

            obs_control.os.scandir = scandir_deny_locked
            try:
                acl_found = rec._resolve_output(acl_raw)
            finally:
                obs_control.os.scandir = real_scandir
    finally:
        if acl_applied:
            subprocess.run(["icacls", str(locked_dir), "/remove:d", acl_user],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out[f"不可读子目录跳过（{'ACL' if denied_by_acl else 'PermissionError'}）：仍从可读子目录找回"] = (
        acl_found == acl_target)

    # NTFS junction 目录跳过（不进入外部目录）
    if os.name == "nt":
        junc_outside = tmp / "junction_outside"
        junc_outside.mkdir(exist_ok=True)
        junc_raw = acl_root / "2026-12-06 00-40-00.mp4"
        (junc_outside / "Apex Legends_2026-12-06 00-40-00.mp4").write_bytes(b"junction-file")
        junc_dir = acl_root / "JunctionDir"
        r_junc = subprocess.run(["cmd", "/c", "mklink", "/J", str(junc_dir), str(junc_outside)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r_junc.returncode == 0:
            try:
                out["NTFS junction 子目录：跳过不进入"] = rec._resolve_output(junc_raw) is None
            finally:
                junc_dir.rmdir()
    return out


class FakeObsTools:
    """假的找 OBS、看开没开、打开它。"""

    def __init__(self, running=False, exe=r"D:\OBS\bin\64bit\obs64.exe"):
        self.is_running, self.exe, self.launched, self.asked = running, exe, [], []

    def running(self):
        return self.is_running

    def find_exe(self, settings=None):
        self.asked.append(settings)  # 带着设置找（便携版 OBS 要靠设置里记下的位置）
        return self.exe

    def launch(self, exe):
        self.launched.append(exe)
        return True


class FakeRec:
    """假的录像（Evo 自己录的、OBS 录的都用它），记下是怎么建的。"""
    made = []

    def __init__(self, ffmpeg, options, out_dir, log=print, rules=None, **extra):
        self.kind, self.extra, self.events = extra.get("kind", "evo"), extra, []
        self.ffmpeg, self.out_dir = ffmpeg, out_dir
        FakeRec.made.append(self)

    def start(self, apex_pid=None):
        self.started = True


def match_checks(tmp):
    out = {}
    logs = []
    tools = FakeObsTools(running=False)
    settings = {"recording_enabled": True, "recording_strategy": "obs"}
    FakeRec.made = []
    obs_rec = lambda *a, **k: FakeRec(*a, kind="obs", **k)  # noqa: E731
    mr = match_recording.MatchRecorder(logs.append, settings=lambda: settings, data_dir=tmp, factory=FakeRec,
                                       obs_factory=obs_rec, obs=tools, find_pid=lambda: None)
    launched_at_start = list(tools.launched)
    mr._start(SimpleNamespace(started=1, state="alive", saw_start=True))
    late = mr.rec
    tools.is_running = True
    mr._start(SimpleNamespace(started=2, state="alive", saw_start=True))
    used = mr.rec
    out[f"录制策略 OBS、录像开着：记录程序一开始 OBS 没开就帮玩家打开（{launched_at_start}）；开局时 OBS 刚打开这一局不录"
        f"（{[l for l in logs if '来不及' in l]}）；OBS 开着就用 OBS 录，带上设置（端口、密码在里面）"] = (
        launched_at_start == [tools.exe] and late is None and any("来不及" in line for line in logs)
        and tools.asked and all(a is settings for a in tools.asked) and used is not None and used.kind == "obs" and used.extra.get("settings") is settings)
    tools2 = FakeObsTools(running=False)
    FakeRec.made = []
    quiet = SimpleNamespace(warm_up=lambda log=print, **k: None, look_at_gpus=lambda log=print, **k: False,
                            recover_leftovers=lambda *a, **k: [])  # 不真的去探内置 OBS、看显卡
    mr2 = match_recording.MatchRecorder(lambda s: None, settings=lambda: {"recording_enabled": True}, data_dir=tmp,
                                        factory=FakeRec, obs_factory=obs_rec, obs=tools2, find_pid=lambda: None, engine=quiet)
    mr2._start(SimpleNamespace(started=1, state="alive", saw_start=True))
    tools3 = FakeObsTools(running=False)
    match_recording.MatchRecorder(lambda s: None, settings=lambda: {"recording_strategy": "obs"}, data_dir=tmp,
                                  factory=FakeRec, obs_factory=obs_rec, obs=tools3, find_pid=lambda: None)
    out["录制策略 Evo（默认）：用 Evo 内置的录（不碰玩家的 OBS）；录像关着时也不帮着打开 OBS"] = (
        mr2.rec is not None and mr2.rec.kind == "evo" and tools2.launched == [] and tools3.launched == [])
    missing = FakeObsTools(running=False, exe=None)
    said = []
    m3 = match_recording.MatchRecorder(said.append, settings=lambda: settings, data_dir=tmp, factory=FakeRec,
                                       obs_factory=obs_rec, obs=missing, find_pid=lambda: None)
    m3._start(SimpleNamespace(started=1, state="alive", saw_start=True))
    m3._start(SimpleNamespace(started=2, state="alive", saw_start=True))
    out[f"没装 OBS：日志里只说一次（{said}）"] = said.count("录像：录制策略选的是 OBS，但这台电脑上没找到 OBS") == 1 and m3.rec is None
    return out


def section(raw):
    found = re.findall(r'<section class="card settings-card" aria-labelledby="h-video">.*?</section>', raw, re.S)
    return found[0] if found else ""


def panel_checks(tmp):
    out = {}
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    real = (recorder.find_ffmpeg, obs_control.find_exe, obs_control.running, obs_control.config_path,
            panel_recordings.check_encoders, obs_control.running_exe)
    tried = []
    recorder.find_ffmpeg = lambda *_, **__: "ffmpeg.exe"
    obs_control.find_exe = lambda settings=None: Path(r"D:\OBS\bin\64bit\obs64.exe")
    obs_control.running = lambda processes=None: False
    obs_control.running_exe = lambda processes=None: None
    config = tmp / "obs-websocket.json"
    obs_control.config_path = lambda: config

    def no_encoders(ffmpeg):  # 这台电脑没有显卡编码器
        tried.append(ffmpeg)
        return {"ffmpeg": ffmpeg, "version": panel_recordings.CHECK_VERSION, "source": "screen",
                "why": panel_recordings.NO_ENCODER, "h264": None, "av1": None}
    panel_recordings.check_encoders = no_encoders
    try:
        fetch = {"X-Evo-Fetch": "1"}
        evo_box = section(client.get("/settings").get_data(as_text=True))
        bad = client.post("/settings/recording/strategy", data={"token": token, "strategy": "xx"}, headers=fetch)
        chose = client.post("/settings/recording/strategy", data={"token": token, "strategy": "obs"}, headers=fetch)
        out[f"录制策略一行（Evo / OBS，默认 Evo），录像关着也显示；改了就存、页面重新打开（{chose.get_json()}）；乱写的不存"] = (
            'id="rec-strategy-form" data-autosave' in evo_box and '<option value="evo" selected>Evo</option>' in evo_box
            and '<option value="obs" >OBS</option>' in evo_box
            and bad.status_code == 400 and chose.status_code == 200 and chose.get_json()["reload"] is True
            and app_settings.get("recording_strategy") == "obs")
        out["选 Evo 时录制策略下面提示：不稳定就选 OBS（2026-11-29 用户要的）"] = (
            "如果出现不稳定的情况，请选择 OBS 方案" in evo_box and 'aria-describedby="rec-evo-desc"' in evo_box)
        r = client.post("/settings/recording", data={"token": token, "on": "1"})
        out[f"选 OBS 时打开录像：不检测显卡编码器（没有编码器也能开，{tried}）"] = (
            r.status_code == 302 and app_settings.get("recording_enabled") is True and tried == [])
        box = section(client.get("/settings").get_data(as_text=True))
        out["选 OBS：画质、声音、麦克风那几项不显示，写着在 OBS 里设置；OBS 的状态（还没读取）、'从 OBS 读取'按钮；硬盘上限、保存位置、剪高光还在"] = (
            'id="rec-size"' not in box and 'id="rec-audio"' not in box and 'id="rec-mic-form"' not in box
            and "画质、声音和其他参数请直接在 OBS 里设置" in box and "还没读取 OBS 的设置" in box and ">从 OBS 读取</button>" in box
            and 'id="rec-limit"' in box and "保存位置" in box and 'id="rec-highlights"' in box
            and "请选择 OBS 方案" not in box)

        def read():
            r = client.post("/settings/recording/obs/read", data={"token": token}, follow_redirects=True)
            found = re.findall(r'role="(\w+)" id="rec-note-obs">([^<]*)<', section(r.get_data(as_text=True)))
            return (found[0][0] + ":" + found[0][1]) if found else ""
        nothing = read()
        config.write_text(json.dumps({"server_enabled": False, "server_port": 4455, "auth_required": True,
                                      "server_password": "Secret-PW"}), encoding="utf-8")
        disabled = read()
        config.write_text(json.dumps({"server_enabled": True, "server_port": 4466, "auth_required": True,
                                      "server_password": "Secret-PW"}), encoding="utf-8")
        enabled = read()
        page = client.get("/settings").get_data(as_text=True)
        out[f"从 OBS 读取：没装 OBS（{nothing[:30]}…）、控制接口没打开（{disabled[:40]}…）、读到了（{enabled}）；"
            f"存下端口和密码，密码不出现在页面上；OBS 没开着时说 Apex 启动时会帮你打开"] = (
            nothing.startswith("alert:没找到 OBS 的设置") and disabled.startswith("alert:读到了，但 OBS 的控制接口还没打开")
            and "开启 WebSocket 服务器" in disabled and enabled.startswith("status:读到了。OBS 现在没开着")
            and app_settings.get("recording_obs") == {"port": 4466, "password": "Secret-PW"}
            and "Secret-PW" not in page and "Apex 启动时 Evo 会帮你打开" in section(page))
        open_obs = FakeObs(password="")
        open_obs.start()
        try:
            config.write_text(json.dumps({"server_enabled": False, "server_port": open_obs.port, "auth_required": True,
                                          "server_password": "Old-PW"}), encoding="utf-8")
            obs_control.running = lambda processes=None: True
            stale = read()
        finally:
            obs_control.running = lambda processes=None: False
            open_obs.close()
        out[f"从 OBS 读取：读到的设置写着没打开、要密码（旧的），可是 OBS 开着、不要密码，实际连得上：说已连上（{stale}），"
            f"不存旧密码（12-01 玩家 U9FNQT 的便携版 OBS）"] = (
            stale.startswith("status:读到了，已连上 OBS 33.0.1") and "还没打开" not in stale
            and app_settings.get("recording_obs") == {"port": open_obs.port, "password": ""})
        to_evo = client.post("/settings/recording/strategy", data={"token": token, "strategy": "evo"}, headers=fetch).get_json()
        back = section(client.get("/settings").get_data(as_text=True))
        out[f"改回 Evo：只写'已保存'（'Evo 自研方案'那句 2026-11-30 用户去掉了，{to_evo}）；画质那几项回来，OBS 的状态和按钮不见了"] = (
            to_evo == {"ok": True, "text": "已保存", "reload": True}
            and 'id="rec-size"' in back and "从 OBS 读取" not in back and "画质、声音和其他参数请直接在 OBS 里设置" not in back)
    finally:
        (recorder.find_ffmpeg, obs_control.find_exe, obs_control.running, obs_control.config_path,
         panel_recordings.check_encoders, obs_control.running_exe) = real
        for key in ("recording_enabled", "recording_strategy", "recording_obs", panel_recordings.CHECK_KEY):
            app_settings.set_value(key, None)
    return out


def main():
    print("用玩家自己的 OBS 录（录制策略 OBS）")
    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        checks = connection_checks()
        checks.update(config_checks(tmp))
        checks.update(portable_checks(tmp))
        checks.update(edge_checks(tmp))
        checks.update(match_checks(tmp))
        checks.update(panel_checks(tmp))
        ffmpeg = recorder.find_ffmpeg()
        if ffmpeg:
            checks.update(recording_checks(tmp, ffmpeg))
        else:
            print("  （电脑上没有 ffmpeg：跳过真的转 MP4 的那些）")
        shutil.rmtree(tmp, ignore_errors=True)
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
