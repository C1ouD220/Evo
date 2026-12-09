"""设置页「发送日志」/「导出日志文件」：把 Evo 的日志打成压缩包，玩家点了才发给开发者（2026-11-29 用户决定）。

- 什么时候发：只在玩家点「发送日志」、在弹窗里确认以后（面板的 /settings/send-logs），不在后台自动发。
  打包、上传在托盘进程里（面板就跑在托盘进程里），记录子进程不联网；30 分钟内日志内容和问题描述未变化时自动复用上一次返回的短码，不重复上传
- 只存到本地（「导出日志文件」，/settings/save-logs，2026-12-10 用户要的）：同一个 build_zip 打包，存到桌面、
  在资源管理器里选中，不上传；文件名 EVOLogs-日期.zip（本地日期，纯 ASCII），同一天再导出是 -2、-3…，不覆盖。
- 发什么（压缩包，build_zip）：
  - evo_logs/：logs\\evo.log 和轮换下来的 evo.log.1 等，照原样（用户定的：玩家和队友的游戏名、ID 照原样发，弹窗里写明），
    只把路径里的 Windows 用户名换成 ***（C:\\Users\\张三\\… → C:\\Users\\***\\…）
  - info.txt / info.json：Evo 版本、Windows 版本、显示器、显卡、Apex 视频设置里的分辨率、兼容性设置、
    Evo 设置里和识别、录像、更新有关的几项（SETTING_KEYS，Mirror酱 的 CDK、匿名编号、设备编号这些不带；
    键名像密码、密钥的项，包括嵌套在里面的，只写设没设，见 strip_secrets）、最近几局对局中的占用
  - obs_logs/、obs_crashes/：内置 OBS（录像用，Evo\\obs）自己的日志，最新的 OBS_LOGS 份和最新的一份崩溃报告
    （2026-12-01 用户同意加的：反馈版 #4、#16、#10 查卡顿、占用都卡在看不到 OBS 用了哪块显卡、编码器怎么设的）。
    里面有显卡、声音设备的名字、杀毒软件的名字；路径里的 Windows 用户名一样换成 ***。没开过录像就没有
  - feedback.txt：玩家在弹窗里写的问题描述（可以不写）
- 发到哪：统计服务器的 POST /v1/logs（server/stats/logs.js），存进不公开的 R2 存储桶，30 天自动删除。
  服务器回一个 6 位短码，玩家把它发到 QQ 群；开发者用 python tools/fetch_logs.py 短码 下载
- 发不出去（有的国内网络连不上 evotracker.cn，见 docs/底座.md）：弹窗里给「导出日志文件」（save_to_desktop），玩家自己发到 QQ 群
- 每次都写一行日志："发送日志：发出去了，短码 …" / "没发出去（原因）" / "导出日志：存到了桌面（EVOLogs-…）"

自己试：python code/send_logs.py            → 打包到临时文件夹，打印里面有什么（不上传）
        python code/send_logs.py --send     → 真的发出去（EVO_STATS_URL 可以换成本机的测试服务器）
"""

import ctypes
import hashlib
import io
import json
import logging
import os
import platform
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

import evo_usage
import net_route
import storage
import telemetry
from paths import DATA_DIR, FROZEN, LOG_DIR

log = logging.getLogger("evo")

LOGS_PATH = "/v1/logs"
MAX_ZIP = 5 * 1024 * 1024  # 和服务器一样（logs.js 的 MAX_LOG_BYTES）
MAX_NOTE = 2000  # 问题描述最多几个字
TIMEOUT = 60  # 秒：压缩包有几百 KB，国内有的网络到 Cloudflare 绕得远
MAX_REPLY = 4096
OBS_LOGS = 3  # 内置 OBS 最新的几份日志（每局开录、探编码器、测试麦克风各启动一次就是一份，一份十几到几十 KB）
OBS_CRASHES = 1  # 最新的几份崩溃报告
DEDUP_SECONDS = 30 * 60  # 30 分钟内同内容不重复上传，直接复用短码
_LAST_SEND_LOCK = threading.Lock()
_LAST_SEND = {}  # (target_url, fingerprint) -> {"ts": float, "code": str, "files": int, "kb": int}
SETTINGS_PATH = DATA_DIR / "settings.json"
# 设置里只带这几项（加上 recording_ 开头的录像设置）；Mirror酱 的 CDK、匿名编号、云同步的设备编号、关注的主播这些都不带
SETTING_KEYS = ("game_language", "game_aspect", "keep_all_screenshots", "update_auto", "update_channel",
                "update_result", "sound_pack", "window_theme", "show_maps", "telemetry_consent")
SETTING_PREFIXES = ("recording_",)
# 带上的设置里，键名像密码、口令、密钥的项（嵌套的字典、列表里的也算）一律去掉，换成"设没设"（xxx_set: true/false）。
# 2026-11-30：录制策略选 OBS 时存的 recording_obs = {"port", "password"} 跟着 recording_ 一起发了出去；
# 按键名查，以后新加的设置、recording_obs 改了结构也不会漏
SECRET_WORDS = ("password", "passwd", "secret", "token", "cdk", "cookie", "credential", "sessdata")  # 键名里有就算
SECRET_PARTS = {"key", "pwd", "pass", "auth"}  # 短的要是键名里单独的一段才算：api_key、apiKey 算，hotkey、author 不算
# 路径里的 Windows 用户名：C:\Users\张三\… 或 C:/Users/张三/…（盘符、大小写不限）
USER_DIR = re.compile(r"(?i)(\b[a-z]:[\\/]+(?:users|documents and settings)[\\/]+)([^\\/\r\n\"'<>|:*?]+)")


class SendError(Exception):
    """没发出去（说的是给玩家看的原因）。"""


# ---------- 打包 ----------

def _user_names():
    """这台电脑上可能出现在路径里的 Windows 用户名。"""
    names = {os.environ.get("USERNAME") or ""}
    try:
        names.add(Path.home().name)
    except (OSError, RuntimeError):
        pass
    return {name for name in names if len(name) >= 2}


def mask_user(text):
    """把路径里的 Windows 用户名换成 ***。

    以前只认 `C:\\Users\\<名>` 这种写法。可 Evo 的数据文件夹默认就在程序旁边——装在 `D:\\张三\\Evo` 的玩家，
    日志和 info.txt 里到处是真实姓名，就这么原样传上去了；PRIVACY.md 承诺的是"路径里的 Windows 用户名会先
    换成 ***"。所以除了那种写法，再把本机的用户名换掉（2026-12-06）。

    只替换"夹在路径分隔符之间"的那一段（自动审查的意见）：直接 `str.replace` 的话，用户名要是 `Evo`、`admin`
    这种常见词，会把日志里所有含这个词的文字一起换成 ***，反而没法排查问题。
    用户名在路径末尾也要换（"打开 D:\\张三 失败"）：后面是分隔符、结尾，或者名字里不会有的字（空格、引号、标点）。"""
    masked = USER_DIR.sub(r"\1***", text)
    for name in _user_names():
        segment = re.compile(r"(?<=[\\/])" + re.escape(name) + r"(?=[\\/]|$|[^\w.~-])", re.IGNORECASE)
        masked = segment.sub("***", masked)
    return masked


def log_files(log_dir=None):
    """要带上的日志：[evo.log, evo.log.1, …]，新的在前。"""
    folder = Path(log_dir or LOG_DIR)
    found = [p for p in folder.glob("evo.log*") if p.is_file() and re.fullmatch(r"evo\.log(\.\d+)?", p.name)]
    return sorted(found, key=lambda p: int(p.suffix[1:]) if p.suffix[1:].isdigit() else 0)


def is_secret_name(name):
    """键名像不像密码、口令、密钥：password、obs_password、apiKey、mirrorchyan_cdk 算，port、hotkey、keyframe 不算。"""
    name = str(name)
    if any(word in name.lower() for word in SECRET_WORDS):
        return True
    parts = re.split(r"[^a-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower())  # apiKey → api_key
    return bool(SECRET_PARTS.intersection(parts))


def obs_log_files(folder=None):
    """内置 OBS 的日志：最新的 OBS_LOGS 份（logs\\*.txt）和最新的 OBS_CRASHES 份崩溃报告（crashes\\*.txt），新的在前。
    folder：OBS 的设置文件夹（config\\obs-studio），不给就找 Evo 带的那份（obs_engine.find_dir）；没有就是 []。"""
    if folder is None:
        import obs_engine  # 用到时才加载

        obs_dir = obs_engine.find_dir()
        if obs_dir is None:
            return []
        folder = obs_engine.config_dir(obs_dir)
    folder = Path(folder)

    def newest(sub, count):
        found = [p for p in (folder / sub).glob("*.txt") if p.is_file()] if (folder / sub).is_dir() else []
        return sorted(found, key=lambda p: p.stat().st_mtime, reverse=True)[:count]
    return newest("logs", OBS_LOGS) + newest("crashes", OBS_CRASHES)


def strip_secrets(value):
    """去掉键名像密码的项，只留设没设：{"port": 4455, "password": "…"} → {"port": 4455, "password_set": True}。
    嵌套的字典、列表也查。"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if is_secret_name(k):
                out[f"{k}_set"] = bool(v)
            else:
                out[k] = strip_secrets(v)
        return out
    if isinstance(value, list):
        return [strip_secrets(v) for v in value]
    return value


def settings_subset(path=None):
    """Evo 设置里带上的几项（SETTING_KEYS + 录像设置，去掉密码这类的项）；读不到返回 {}。"""
    try:
        data = json.loads(Path(path or SETTINGS_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return strip_secrets({k: v for k, v in data.items() if k in SETTING_KEYS or k.startswith(SETTING_PREFIXES)})


def _safe(func, *args):
    """读一项信息，出错时返回 {"错误": ...}，不让打包停下来。"""
    try:
        return func(*args)
    except Exception as e:
        return {"错误": f"{type(e).__name__}: {e}"}


def collect_info():
    """电脑和 Evo 的基本信息（info.json）。显示器、显卡、Apex 设置用测试工具那几个读法（tester_info.py，只读）。"""
    import tester_info  # 用到时才加载

    info = {
        "Evo": {"版本": storage.APP_VERSION, "运行方式": "安装版" if FROZEN else "源码",
                "数据文件夹": mask_user(str(DATA_DIR)), "设置": settings_subset()},
        "Windows": {"系统": platform.platform(), "版本号": platform.version(), "处理器架构": platform.machine()},
        "显示器": _safe(tester_info.monitors),
        "显卡": _safe(tester_info.gpus),
        "Apex": {"视频设置": _safe(tester_info.apex_video) or "没找到视频设置文件",
                 "兼容性设置": _safe(tester_info.compat_flags)},
        "对局中 Evo 的占用": _safe(evo_usage.recent),
    }
    if FROZEN:
        info["Evo"]["Windows 图形设置"] = _safe(lambda: tester_info.gpu_preferences(_graphics_exes()))
    return json.loads(mask_user(json.dumps(info, ensure_ascii=False, default=str)))


def _graphics_exes():
    """看 Windows 图形设置的程序：Evo.exe，还有 Evo 带的 obs64.exe（录整个屏幕时它跑错了显卡会给它选，反馈版 #117）。"""
    import obs_engine

    exes = [(Path(sys.executable), "")]
    obs_dir = obs_engine.find_dir()
    if obs_dir is not None:
        exes.append((obs_engine.exe_path(obs_dir), ""))
    return exes


def render_info(info, files, obs_files=()):
    """info.json → 给人看的 info.txt。files：带上的日志 [(名字, 大小)]；obs_files：带上的内置 OBS 日志（同样）。"""
    evo, win = info["Evo"], info["Windows"]
    lines = [f"Evo {evo['版本']}（{evo['运行方式']}），打包时间 {datetime.now():%Y-%m-%d %H:%M:%S}",
             "", "[电脑]", f"  {win['系统']}（{win['版本号']}，{win['处理器架构']}）"]
    gpus = info["显卡"]
    lines.append("  显卡：" + ("、".join(gpus) if isinstance(gpus, list) else str(gpus)))
    if isinstance(info["显示器"], list):
        import tester_info

        lines += [tester_info._monitor_line(i, m) for i, m in enumerate(info["显示器"], 1)] or ["  显示器：一个都没读到"]
    else:
        lines.append(f"  显示器：读不到（{info['显示器']}）")
    video = info["Apex"]["视频设置"]
    lines += ["", "[Apex]"]
    if isinstance(video, dict) and "错误" not in video:
        lines.append(f"  视频设置：{video.get('宽')}×{video.get('高')}，全屏 {video.get('全屏')}，无边框 {video.get('无边框')}（1 = 是）")
    else:
        lines.append(f"  视频设置：{video}")
    flags = info["Apex"]["兼容性设置"]
    if isinstance(flags, list):
        lines += [f"  兼容性设置（{who}）：{exe}：{value}" for who, exe, value in flags] or ["  兼容性设置：没勾任何选项"]
    else:
        lines.append(f"  兼容性设置：读不到（{flags}）")
    lines += ["", "[Evo]", f"  数据文件夹：{evo['数据文件夹']}"]
    if evo.get("Windows 图形设置"):
        lines.append(f"  Windows 图形设置：{evo['Windows 图形设置']}")
    lines += [f"  {k} = {json.dumps(v, ensure_ascii=False)}" for k, v in evo["设置"].items()]
    lines.append("  日志：" + ("、".join(f"{name}（{size // 1024} KB）" for name, size in files) or "一个都没有"))
    lines.append("  内置 OBS 的日志：" + ("、".join(f"{name}（{size // 1024} KB）" for name, size in obs_files)
                                      or "没有（没开过录像，或者录制策略不是 Evo）"))
    usage = info.get("对局中 Evo 的占用")
    if usage:
        lines += ["", "[最近几局对局中 Evo 的占用]（usage.json）", f"  {json.dumps(usage, ensure_ascii=False)[:2000]}"]
    return "\n".join(lines) + "\n"


def content_fingerprint(logs, obs_logs, note=""):
    """只基于待打包日志（文件名 + 脱敏后 UTF-8 内容，跳过不可读文件）和裁剪后的问题描述计算 SHA-256。
    刻意避开 info.json 瞬态内存指标和 zip 头时间戳，确保日志内容未变时指纹稳定。"""
    h = hashlib.sha256()
    for folder, paths in (("evo_logs", logs), (None, obs_logs)):
        for path in paths:
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            name = f"{folder}/{path.name}" if folder else f"obs_{path.parent.name}/{path.name}"
            text = mask_user(raw.decode("utf-8", errors="replace"))
            if folder == "evo_logs":
                # 跳过本模块自身写入 evo.log 的审计行，避免连续点击发送时因落盘日志变化而穿透去重
                text = "\n".join(line for line in text.splitlines()
                                 if "发送日志：" not in line and "导出日志：" not in line)
            masked = text.encode("utf-8")
            h.update(name.encode("utf-8"))
            h.update(b"\x00")
            h.update(len(masked).to_bytes(8, "big"))
            h.update(masked)
    trimmed = (note or "").strip()[:MAX_NOTE].encode("utf-8")
    h.update(b"\x01")
    h.update(len(trimmed).to_bytes(8, "big"))
    h.update(trimmed)
    return h.hexdigest()


def _write_zip(logs, info, note, obs_logs=()):
    """打一个压缩包：返回 (bytes, 带上的日志 [(名字, 大小)]，内置 OBS 的日志在后面、名字带 obs_logs/ 这样的文件夹)。"""
    buf = io.BytesIO()
    files, obs_files = [], []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for folder, paths, into in (("evo_logs", logs, files), (None, obs_logs, obs_files)):
            for path in paths:
                try:
                    raw = path.read_bytes()
                except OSError:
                    continue
                name = path.name if folder else f"obs_{path.parent.name}/{path.name}"  # obs_logs/、obs_crashes/
                zf.writestr(f"{folder}/{name}" if folder else name,
                            mask_user(raw.decode("utf-8", errors="replace")).encode("utf-8"))
                into.append((name, len(raw)))
        zf.writestr("info.json", json.dumps(info, ensure_ascii=False, indent=2))
        zf.writestr("info.txt", "\ufeff" + render_info(info, files, obs_files))
        if note:
            zf.writestr("feedback.txt", "\ufeff" + note)
    return buf.getvalue(), files + obs_files


def build_zip(note="", log_dir=None, info=None, obs_folder=None):
    """打包：返回 (压缩包 bytes, 带上的日志 [(名字, 大小)]，内置 OBS 的在后面)。obs_folder：内置 OBS 的设置文件夹
    （测试用，见 obs_log_files）。超过 MAX_ZIP 时先丢 Evo 旧的日志（evo.log.3 起），再丢 OBS 旧的日志，evo.log 最后丢
    （正常最多约 4 MB 文字，压缩后几百 KB）。"""
    note = (note or "").strip()[:MAX_NOTE]
    info = collect_info() if info is None else info
    logs = log_files(log_dir)
    obs_logs = obs_log_files(obs_folder)
    while True:
        data, files = _write_zip(logs, info, note, obs_logs)
        if len(data) <= MAX_ZIP or not (logs or obs_logs):
            return data, files
        if len(logs) > 1:
            logs = logs[:-1]
        elif obs_logs:
            obs_logs = obs_logs[:-1]
        else:
            logs = logs[:-1]


# ---------- 发出去 / 存到桌面 ----------

def upload(data, url=None, timeout=TIMEOUT):
    """把压缩包发给统计服务器，返回短码；没发出去抛 SendError（原因是给玩家看的一句话）。"""
    request = urllib.request.Request((url or telemetry.STATS_URL) + LOGS_PATH, data=data, method="POST", headers={
        "Content-Type": "application/zip", "User-Agent": f"Evo/{storage.APP_VERSION}",
        "X-Evo-Version": storage.APP_VERSION})
    try:
        with net_route.urlopen(request, timeout=timeout) as response:
            reply = json.loads(response.read(MAX_REPLY).decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise SendError("发得太频繁了，过一分钟再试") from e
        if e.code == 413:
            raise SendError("日志太大，服务器没有收下") from e
        raise SendError(f"服务器没有收下（HTTP {e.code}）") from e
    except OSError as e:
        raise SendError(f"连不上服务器（{net_route.describe(e)}）") from e
    except ValueError as e:
        raise SendError("服务器的回答格式不对") from e
    code = reply.get("code") if isinstance(reply, dict) and reply.get("ok") is True else None
    if not isinstance(code, str) or not re.fullmatch(r"[A-Z0-9]{4,12}", code):
        raise SendError("服务器没有收下")
    return code


def desktop_dir():
    """桌面文件夹（用户可能挪过位置、或者在 OneDrive 里，所以问系统）；问不到用 用户文件夹\\Desktop，再不行用用户文件夹。"""
    try:
        guid = uuid.UUID("B4BFCC3A-DB2C-424C-B029-7FE99A87C641")  # FOLDERID_Desktop
        buf = (ctypes.c_ubyte * 16).from_buffer_copy(guid.bytes_le)
        path = ctypes.c_wchar_p()
        shell32 = ctypes.WinDLL("shell32")
        shell32.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                                                 ctypes.POINTER(ctypes.c_wchar_p)]
        if shell32.SHGetKnownFolderPath(ctypes.byref(buf), 0, None, ctypes.byref(path)) == 0:
            found = Path(path.value)
            ctypes.WinDLL("ole32").CoTaskMemFree(path)
            if found.is_dir():
                return found
    except (OSError, AttributeError, ValueError):
        pass
    fallback = Path.home() / "Desktop"
    return fallback if fallback.is_dir() else Path.home()


def save_to_desktop(data, folder=None):
    """压缩包存到桌面，返回路径：EVOLogs-20261210.zip（本地日期，纯 ASCII，方便上传到 QQ/论坛）。
    同一天再存是 EVOLogs-20261210-2.zip、-3…，用原子独占创建防止并发覆盖。"""
    folder = Path(folder or desktop_dir())
    stem = f"EVOLogs-{datetime.now():%Y%m%d}"
    for n in range(1, 10000):
        path = folder / (f"{stem}.zip" if n == 1 else f"{stem}-{n}.zip")
        try:
            with open(path, "xb") as f:
                f.write(data)
            return path
        except FileExistsError:
            continue
    raise FileExistsError(f"无法创建日志文件：{stem}.zip 重名过多")


def reveal(path):
    """在资源管理器里打开文件夹、选中这个文件（explorer 要这种引号写法，同测试工具）。"""
    subprocess.Popen(f'explorer /select,"{path}"')


def send(note=""):
    """打包并发出去：返回 {"ok": True, "code": 短码, "files": 几个日志, "kb": 压缩包多大}（30 分钟内同内容复用短码并带 reused=True）；
    没发出去返回 {"ok": False, "error": 原因}。都写一行日志。"""
    target_url = telemetry.STATS_URL
    try:
        fp = content_fingerprint(log_files(), obs_log_files(), note)
    except Exception as e:
        log.warning("发送日志：打包出错（%s: %s）", type(e).__name__, e)
        return {"ok": False, "error": f"打包出错（{type(e).__name__}）"}
    key = (target_url, fp)
    now = time.monotonic()
    with _LAST_SEND_LOCK:
        entry = _LAST_SEND.get(key)
        cached = dict(entry) if entry and now - entry["ts"] < DEDUP_SECONDS else None
    if cached is not None:
        log.info("发送日志：日志内容未变化，复用短码 %s（%d 个日志文件，压缩包 %d KB）",
                 cached["code"], cached["files"], cached["kb"])
        return {"ok": True, "code": cached["code"], "files": cached["files"], "kb": cached["kb"], "reused": True}
    try:
        data, files = build_zip(note)
    except Exception as e:  # 打包都不行（极少见）：说清楚，不让页面卡住
        log.warning("发送日志：打包出错（%s: %s）", type(e).__name__, e)
        return {"ok": False, "error": f"打包出错（{type(e).__name__}）"}
    kb = max(1, round(len(data) / 1024))
    try:
        code = upload(data)
    except SendError as e:
        log.info("发送日志：没发出去（%s；%d 个日志文件，压缩包 %d KB）", e, len(files), kb)
        return {"ok": False, "error": str(e)}
    ts = time.monotonic()
    with _LAST_SEND_LOCK:
        expired = [k for k, v in _LAST_SEND.items() if ts - v["ts"] >= DEDUP_SECONDS]
        for k in expired:
            del _LAST_SEND[k]
        _LAST_SEND[key] = {"ts": ts, "code": code, "files": len(files), "kb": kb}
    log.info("发送日志：发出去了，短码 %s（%d 个日志文件，压缩包 %d KB%s）", code, len(files), kb,
             "，带了问题描述" if (note or "").strip() else "")
    return {"ok": True, "code": code, "files": len(files), "kb": kb}


def save(note=""):
    """打包存到桌面（「导出日志文件」，不上传）：返回 {"ok": True, "path": 路径}；存不了返回 {"ok": False, "error": 原因}。"""
    try:
        data, files = build_zip(note)
        path = save_to_desktop(data)
    except OSError as e:
        log.info("导出日志：存到桌面没成功（%s）", e)
        return {"ok": False, "error": f"存不了（{e.strerror or e}）"}
    log.info("导出日志：存到了桌面（%s，%d 个日志文件，压缩包 %d KB）",
             path.name, len(files), max(1, round(len(data) / 1024)))
    return {"ok": True, "path": str(path), "name": path.name}


def main():
    import argparse
    import tempfile

    parser = argparse.ArgumentParser(description="打包 Evo 的日志（默认不上传）")
    parser.add_argument("--send", action="store_true", help="真的发出去")
    parser.add_argument("--note", default="", help="问题描述")
    args = parser.parse_args()
    data, files = build_zip(args.note)
    out = Path(tempfile.gettempdir()) / "EVOLogs-preview.zip"
    out.write_bytes(data)
    print(f"压缩包 {len(data) // 1024} KB，存在 {out}")
    with zipfile.ZipFile(out) as zf:
        for item in zf.infolist():
            print(f"  {item.filename}  {item.file_size // 1024} KB")
        print("\n" + zf.read("info.txt").decode("utf-8-sig"))
    if args.send:
        try:
            print(f"发出去了，短码 {upload(data)}")
        except SendError as e:
            print(f"没发出去：{e}")


if __name__ == "__main__":
    main()
