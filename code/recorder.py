"""录像共用的部分：设置（Options、options_from）、码率、找游戏窗口、跑 ffmpeg（录完转 MP4、剪高光、缩略图）、读 MP4 的时长、
录像文件夹超过上限时删最旧的（见 docs/录像.md）。

录一局的不在这里：录制策略"Evo"用 Evo 带的精简 OBS 录（obs_engine.EmbeddedRecording，2026-11-30 起），"OBS"用玩家自己的 OBS 录
（obs_control.ObsRecording）。0.7.0–0.7.6 Evo 自己用 ffmpeg 抓画面（Windows Graphics Capture / 桌面复制）、显卡编码、分段写、
拼 MP4（recorder.Recording），2026-11-30 用户定了换成内置 OBS 以后删掉了（A 卡、驱动版本、5060 这些兼容性问题交给 OBS），
做法和踩过的坑在 git 历史和 docs/录屏实测.md 里。ffmpeg.exe 照旧带着（tools/build_ffmpeg.py 编的精简版）：转 MP4、剪高光、截缩略图。
"""

import ctypes
import glob
import json
import os
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

import game_lang
import modes
import paths

CONFIG_NAME = "recording.json"
FALLBACK_CODEC = "h264"  # 选的编码格式这台电脑编不了时改用它（哪里都能放）
# Windows Graphics Capture 抓的时候，Windows 在被抓的窗口（或屏幕）外面画一圈黄框，告诉用户正在被录。从这个版本号起
# （Windows 11 都是）程序能关掉它；Windows 10（最高 19045）关不掉，玩家打游戏时一直看得到（2026-11-29 群友反馈，
# 用户选了 Windows 10 上改用桌面复制：没有黄框，录整个主屏幕；内置 OBS 也照这样，见 obs_engine）
BORDERLESS_BUILD = 20348
CUSTOM = "custom"  # 画质"自定义"：按玩家选的码率（kbps）录（2026-11-28）
# 录像文件夹里 _ 开头的子文件夹是录的时候的临时文件，不是录像（录像页不列、超过上限不算）：_recording_obs 是内置 OBS
# 录到一半的（obs_engine.TEMP_DIR_NAME），_recording 是 0.7.6 以前 Evo 自己录时的分段。录像都在"年-月"的文件夹里
TEMP_PREFIX = "_"
KEEP_KIND = "edit"  # 旁边 .json 的 highlight.kind 是它的录像（快速剪辑，highlights.save_edit）超过上限时不自动删（kept）
CREATE_NO_WINDOW = 0x08000000


def load_rules():
    return game_lang.load(CONFIG_NAME)


def find_ffmpeg(preferred=None, data_dir=None):
    """ffmpeg.exe 的路径，找不到返回 None。依次看：preferred（设置里记的）、Evo 自带的（安装包里
    Evo\\ffmpeg\\ffmpeg.exe，tools/build_ffmpeg.py 编的精简版，0.7.0 起正式版也带）、数据文件夹里的 ffmpeg\\ffmpeg.exe、
    环境变量 EVO_FFMPEG、PATH、winget 装的（Gyan.FFmpeg，开发时用）。GitHub 上的源码没有编好的：一般都找不到。"""
    candidates = [preferred, str(paths.EXE_DIR / "ffmpeg" / "ffmpeg.exe")]
    if data_dir:
        candidates.append(str(Path(data_dir) / "ffmpeg" / "ffmpeg.exe"))
    candidates += [os.environ.get("EVO_FFMPEG"), shutil.which("ffmpeg")]
    pattern = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin\ffmpeg.exe")
    candidates += sorted(glob.glob(pattern))[-1:]
    for path in candidates:
        if path and Path(path).is_file():
            return str(path)
    return None


def run_ffmpeg(ffmpeg, args, timeout=30, cwd=None):
    """跑一条 ffmpeg 命令（不弹窗口），返回 (退出码, 标准错误的文字)。超时返回 (None, "超时")。"""
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", *args], capture_output=True, timeout=timeout, cwd=cwd,
                           creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None, "超时"
    return r.returncode, r.stderr.decode("utf-8", "replace")


@dataclass
class Options:
    """怎么录（设置页的选项，没设过的用 config/recording.json 的默认）。"""
    source: str = "window"  # window = 只抓游戏窗口（找不到、Windows 10 时录整个主显示器）；desktop = 直接录整个主显示器
    size: str = "1080p"  # config 里 sizes 的一项：native / 1080p / 720p（默认 1080p 60 帧标准：2026-11-20 用户看样片选的）
    fps: int = 60
    codec: str = "h264"  # config 里 encoders 的一项：h264（默认，2026-11-26 用户定的：先在游戏里试过 AV1 再说）/ av1
    quality: str = "standard"  # config 里 bits_per_pixel 的一项：best / high / standard / small；或 custom（按 kbps 录）
    kbps: int = 12000  # 画质选 custom 时的码率（config 的 custom_kbps 里的一项，2026-11-28）
    audio: bool = True
    audio_source: str = "game"  # 声音：game = 只录 Apex；system = 电脑上所有的声音（系统内录，2026-11-21 用户要的两档）
    # 电脑上所有的声音录哪个播放设备（2026-12-02 用户要的：NGENUITY、Sonar 这类耳机软件把游戏和语音分成几个设备，
    # 只录 Windows 默认的那个录不到队友语音）：设备 ID（obs_engine.playback_devices），"" = Windows 默认；名字写日志用
    audio_device: str = ""
    audio_device_name: str = ""
    mic: bool = False  # 同时录麦克风（默认关）：开了以后第 1 条音轨是混好的，原声各自另存一条
    mic_volume: int = 100  # 麦克风的音量（%，设置页的滑块，0–200）
    # 录哪个麦克风（反馈版 #19，2026-12-05：电脑上有几个麦克风时，Windows 默认的不一定是玩家说话用的那个）：
    # 设备 ID（obs_engine.microphones），"" = Windows 默认；名字写日志用
    mic_device: str = ""
    mic_device_name: str = ""


AUDIO_SOURCES = ("game", "system")
# 从哪里开始录（设置页，2026-12-01 用户要的）：drop = 跳伞时（默认）：认出左下角你的传奇才开录，不录选传奇那一段；
# select = 选传奇时：看到开局画面就开录（以前一直是这样）。记录程序（match_recording）照这个开录，设置页（panel_recordings）显示、保存
START_KEY = "recording_start"
START_POINTS = ("drop", "select")


def start_point(settings):
    """设置里的录制起点（drop / select），没设过、不认得的是 drop。"""
    value = settings.get(START_KEY)
    return value if value in START_POINTS else START_POINTS[0]


# 录哪些模式（设置页的三个勾，2026-12-04 网友 PR #39 加的，比如只录排位）：排位 / 匹配 / 外卡（开局横幅、外卡圆标认得出的
# 只有这三种），没设过 = 全都录（和以前一样）。认不出模式的局照常录（2026-12-05 维护者定的），所以"其他"总算勾上、
# 页面上不给勾。怎么认这一局是什么模式见 match_recording.MatchRecorder._match_mode
MODES_KEY = "recording_modes"
CHOOSABLE_MODES = (modes.RANKED, modes.PUBS, modes.WILDCARD)


def wanted_modes(settings):
    """设置里勾了哪些模式（set，总带着"其他"）。没设过、不是列表的 = 全都勾；不认得的值不算。"""
    value = settings.get(MODES_KEY)
    if not isinstance(value, list):
        return set(modes.MODES)
    return {m for m in value if m in CHOOSABLE_MODES} | {modes.OTHER}

MIC_VOLUME = (0, 200, 5)  # 麦克风音量滑块：最小、最大、一格（%）
TRACK_TITLES = {"mix": "混音", "game": "游戏", "system": "电脑上所有的声音", "mic": "麦克风"}  # MP4 里每条音轨的名字


def track_title_args(tracks):
    """给 MP4 里每条音轨写上名字的 ffmpeg 参数（tracks：.json 里 audio 的 tracks，如 ["mix", "game", "mic"]）。
    title 在 MP4 里是 name；有的播放器显示 handler_name，两个都写。剪高光（highlights.py）时照抄整局的。"""
    args = []
    for i, title in enumerate(tracks or []):
        name = TRACK_TITLES.get(title, title)
        args += [f"-metadata:s:a:{i}", f"title={name}", f"-metadata:s:a:{i}", f"handler_name={name}"]
    return args


AUDIO_DEVICE_KEY = "recording_audio_device"  # {"id": 设备 ID, "name": 名字}；没有 = Windows 默认（2026-12-02）
MIC_DEVICE_KEY = "recording_mic_device"  # 录哪个麦克风，写法同上（反馈版 #19，2026-12-05）


def device_choice(settings, key=AUDIO_DEVICE_KEY):
    """设置里选的播放设备（key 换成 MIC_DEVICE_KEY 是麦克风）(ID, 名字)，没选（Windows 默认）、不对的是 ("", "")。"""
    value = settings.get(key)
    if isinstance(value, dict) and isinstance(value.get("id"), str) and value["id"]:
        return value["id"], str(value.get("name") or "")
    return "", ""


def options_from(settings, rules=None):
    """设置（settings.json 的内容）→ Options。没设过的、配置里已经没有的那一档（比如以前的 "low"）用默认。"""
    rules = rules or load_rules()
    default = Options()
    mic_device, mic_device_name = device_choice(settings, MIC_DEVICE_KEY)

    def pick(key, allowed, fallback, cast=str):
        try:
            value = cast(settings.get(key))
        except (TypeError, ValueError):
            return fallback
        return value if value in allowed else fallback
    return Options(source=settings.get("recording_source", default.source),
                   size=pick("recording_size", rules["sizes"], default.size),
                   fps=pick("recording_fps", rules["fps"], default.fps, int),
                   codec=pick("recording_codec", rules["encoders"], default.codec),
                   quality=pick("recording_quality", [*rules["bits_per_pixel"], CUSTOM], default.quality),
                   kbps=pick("recording_kbps", rules["custom_kbps"], rules["custom_kbps_default"], int),
                   audio=bool(settings.get("recording_audio", default.audio)),
                   audio_source=pick("recording_audio_source", AUDIO_SOURCES, default.audio_source),
                   audio_device=device_choice(settings)[0], audio_device_name=device_choice(settings)[1],
                   mic=settings.get("recording_mic") is True,
                   mic_volume=pick("recording_mic_volume", range(MIC_VOLUME[0], MIC_VOLUME[1] + 1), default.mic_volume, int),
                   mic_device=mic_device, mic_device_name=mic_device_name)


_user32 = ctypes.WinDLL("user32")
_ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]


def find_window(pid):
    """pid 这个进程最大的那个看得见的顶层窗口（窗口句柄），没有返回 None。

    只问 Windows"这个窗口归哪个进程"（GetWindowThreadProcessId），不打开那个进程（原则 1）。不用 ffmpeg 的
    window_exe：它要对每个窗口的进程（包括 Apex）打开一个查询句柄读程序名（2026-11-20 看 ffmpeg 源码发现的）。
    进程号由记录程序给（game_detect 从进程列表里找的，也不打开进程）。"""
    if not pid:
        return None
    found = []

    def visit(hwnd, _):
        owner = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and _user32.IsWindowVisible(hwnd):
            rect = wintypes.RECT()
            if _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                area = (rect.right - rect.left) * (rect.bottom - rect.top)
                if area > 0:
                    found.append((area, hwnd))
        return True

    _user32.EnumWindows(_ENUM_PROC(visit), 0)
    return max(found)[1] if found else None


def window_capture_has_border(build=None):
    """这台电脑用 Windows Graphics Capture 抓的时候，屏幕上会不会有关不掉的黄框（Windows 10）。build：Windows 的版本号。"""
    return (sys.getwindowsversion().build if build is None else build) < BORDERLESS_BUILD


def bitrate(rules, width, height, fps, codec, quality, kbps=None):
    """码率（bps）= 宽 × 高 × 帧数 × 每像素的位数 × 编码格式的系数（见 config/recording.json）。
    画质选自定义（CUSTOM）时就是玩家选的 kbps，不管分辨率、帧数、编码格式（像 Outplayed 那样，2026-11-28）。"""
    if quality == CUSTOM:
        return int((kbps or rules["custom_kbps_default"]) * 1000)
    return int(width * height * fps * rules["bits_per_pixel"][quality] * rules["codec_factor"][codec])


def mp4_duration(path):
    """MP4 有多长（秒），读不出返回 None。只读文件开头（录像拼好时加了 +faststart）的 moov/mvhd，不用 ffmpeg。"""
    import struct
    try:
        with open(path, "rb") as f:
            while True:
                head = f.read(8)
                if len(head) < 8:
                    return None
                size, kind = struct.unpack(">I4s", head)
                if size == 1:
                    size = struct.unpack(">Q", f.read(8))[0] - 8
                if kind == b"moov":
                    body = f.read(min(size - 8, 1 << 16))
                    at = body.find(b"mvhd")
                    if at < 0:
                        return None
                    version = body[at + 4]
                    if version == 1:
                        scale, length = struct.unpack(">IQ", body[at + 24:at + 36])
                    else:
                        scale, length = struct.unpack(">II", body[at + 16:at + 24])
                    return length / scale if scale else None
                if size < 8:
                    return None
                f.seek(size - 8, 1)
    except (OSError, struct.error, IndexError):
        return None


FILE_ATTRIBUTE_HIDDEN = 0x2
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
try:  # 自己加载一份：ctypes.windll.kernel32 是大家共用的，别的库可能改过函数的参数类型
    _k32 = ctypes.WinDLL("kernel32")
    _k32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    _k32.GetFileAttributesW.restype = wintypes.DWORD
    _k32.SetFileAttributesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    _k32.SetFileAttributesW.restype = wintypes.BOOL
except (AttributeError, OSError):
    _k32 = None


def set_hidden(path, hidden=True):
    """把文件设成隐藏（hidden=False 去掉隐藏）。录像旁边的 .json、.jpg 用（2026-12-01 用户定的，反馈版 #12："每个视频
    都会额外生成一个图片和 .json，太影响找素材"；录像页要用，不能删，设成隐藏以后资源管理器默认看不到）。
    文件不在、设不了返回 False。"""
    if _k32 is None:
        return False
    attrs = _k32.GetFileAttributesW(str(path))
    if attrs == INVALID_FILE_ATTRIBUTES:
        return False
    want = attrs | FILE_ATTRIBUTE_HIDDEN if hidden else attrs & ~FILE_ATTRIBUTE_HIDDEN
    return want == attrs or bool(_k32.SetFileAttributesW(str(path), want))


def is_hidden(path):
    """文件在、而且是隐藏的。"""
    attrs = _k32.GetFileAttributesW(str(path)) if _k32 is not None else INVALID_FILE_ATTRIBUTES
    return attrs != INVALID_FILE_ATTRIBUTES and bool(attrs & FILE_ATTRIBUTE_HIDDEN)


def write_sidecar(video, meta):
    """写录像旁边同名的 .json（事件、选项……），写完设成隐藏（#12）。已经是隐藏的先去掉隐藏再写：Windows 上覆盖写
    一个隐藏文件会被拒绝（PermissionError）。返回 .json 的路径。"""
    path = Path(video).with_suffix(".json")
    set_hidden(path, False)
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    set_hidden(path, True)
    return path


def hide_sidecars(videos):
    """以前的录像旁边还没隐藏的 .json、.jpg 设成隐藏（#12：0.7.7 以前录的；录像页打开、录完一局清理时做）。"""
    for video in videos:
        for extra in (Path(video).with_suffix(".json"), Path(video).with_suffix(".jpg")):
            set_hidden(extra, True)


def make_thumbnail(ffmpeg, video, at, out=None, width=480):
    """在录像的 at 秒处截一张小图（JPG，宽 width），存在录像旁边同名的 .jpg（设成隐藏，#12）。成功返回路径。"""
    out = Path(out or Path(video).with_suffix(".jpg"))
    set_hidden(out, False)  # 已经有一张隐藏的：ffmpeg 覆盖写会被拒绝
    code, _ = run_ffmpeg(ffmpeg, ["-y", "-loglevel", "error", "-ss", f"{max(0.0, at):.2f}", "-i", str(video),
                                  "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "4", str(out)], timeout=60)
    if code == 0 and out.exists():
        set_hidden(out, True)
        return out
    return None


# 录完看录像是不是整段全黑（2026-12-05 用户定的方案 D：反馈版 #117、#137、#162 都是"录像黑屏、声音正常"，
# 玩家打完才发现）：均匀抽几帧，每帧都几乎是纯黑才算。黑画面录出来亮度是 16（有限范围）或 0，一点起伏都没有；
# 游戏里再暗的画面也有界面、准星，标准差不会这么小
BLACK_SAMPLES = 8
BLACK_MEAN = 24  # 一帧的平均亮度（0–255）不到这个
BLACK_STDEV = 3.0  # 而且亮度的标准差不到这个，算黑的


def frame_luma(ffmpeg, video, at):
    """录像 at 秒附近那个关键帧的亮度 (平均, 标准差)（0–255，ffmpeg 的 showinfo 算的：Evo 带的精简 ffmpeg 里有它，
    没有输出原始画面的格式）；读不出返回 None。只解关键帧（-skip_frame nokey、不精确跳转），一帧零点几秒。"""
    code, err = run_ffmpeg(ffmpeg, ["-loglevel", "info", "-skip_frame", "nokey", "-noaccurate_seek",
                                    "-ss", f"{max(0.0, at):.2f}", "-i", str(video), "-map", "0:v:0", "-frames:v", "1",
                                    "-vf", "scale=320:-2,showinfo", "-f", "null", "-"], timeout=60)
    m = re.search(r"mean:\[(\d+(?:\.\d+)?)[^\]]*\]\s*stdev:\[(\d+(?:\.\d+)?)", err or "")
    return (float(m.group(1)), float(m.group(2))) if code == 0 and m else None


def is_black(luma):
    mean, stdev = luma
    return mean < BLACK_MEAN and stdev < BLACK_STDEV


def black_video(ffmpeg, video, duration, samples=BLACK_SAMPLES):
    """录像是不是整段全黑：在中间 90% 里均匀抽 samples 帧，碰到一帧不黑马上说不是（正常的录像只读一帧）；
    读出来的不少于一半、每帧都黑才算黑。返回 {"black": True / False, "frames": 读出来几帧}；
    没有 ffmpeg、读不出来（Evo 带的 ffmpeg 解不了 HEVC：玩家自己的 OBS 录 HEVC 时）返回 None。"""
    if not ffmpeg or not duration or duration <= 0:
        return None
    read = 0
    for i in range(samples):
        luma = frame_luma(ffmpeg, video, duration * (0.05 + 0.9 * (i + 0.5) / samples))
        if luma is None:
            continue
        read += 1
        if not is_black(luma):
            return {"black": False, "frames": read}
    return {"black": True, "frames": read} if read * 2 >= samples else None


def thumbnail_time(events, duration):
    """缩略图截哪一刻：最后一个事件的前 1 秒（冠军、成盒那一下），没有事件取 40% 处。"""
    if events:
        return max(0.0, events[-1]["t"] - 1)
    return (duration or 0) * 0.4


def safe_name(text):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", str(text)).strip("_") or "录像"


class RecordingUnavailable(Exception):
    """这台电脑录不了（找不到 ffmpeg、内置 OBS，没有硬件编码器，OBS 连不上……），说明在 str(e) 里。"""


def video_files(out_dir):
    """录像文件夹里的录像（年-月文件夹里的 MP4）：不算 _ 开头的临时文件夹（内置 OBS 正在录的、以前没拼完的分段）。"""
    return [p for p in Path(out_dir).glob("*/*.mp4") if not p.parent.name.startswith(TEMP_PREFIX)]


def group_path(video, meta):
    """一局的整局录像路径。高光的 highlight.of 只接受同一月份文件夹里的 MP4 文件名。"""
    video = Path(video)
    highlight = meta.get("highlight") if isinstance(meta, dict) else None
    name = highlight.get("of") if isinstance(highlight, dict) else None
    if isinstance(name, str) and re.fullmatch(r'[^\\/:*?"<>|\x00-\x1f]+\.mp4', name, re.IGNORECASE):
        return video.with_name(name)
    return video


def is_favorite(full):
    """整局旁边的收藏标记也保护它的片段，只有高光时也能收藏。"""
    try:
        Path(full).with_suffix(".favorite").lstat()
    except FileNotFoundError:
        return False
    return True


def set_favorite(full, enabled):
    """调用方持有 library_lock：收藏标记独立于会被赛后识别更新的 .json。"""
    marker = Path(full).with_suffix(".favorite")
    if not enabled:
        marker.unlink(missing_ok=True)
        return
    try:
        with marker.open("xb"):
            pass
    except FileExistsError:
        return
    set_hidden(marker)


@contextmanager
def library_lock(video):
    """面板和录像进程共用录像目录下的锁，让收藏与最后一次删除检查排队。锁不可用时由调用方报错或跳过。"""
    import msvcrt

    lock_path = Path(video).parent.parent / ".evo-recordings.lock"
    with lock_path.open("a+b") as lock:
        set_hidden(lock_path)
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def kept(video):
    """超过上限时保留已收藏的整局和片段、快速剪辑，以及暂时无法确认归属的录像。"""
    try:
        meta = json.loads(Path(video).with_suffix(".json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return is_favorite(video)
    except (OSError, ValueError):
        return True
    if not isinstance(meta, dict):
        return True
    hl = meta.get("highlight")
    if hl is None:
        return is_favorite(video)
    if not isinstance(hl, dict) or hl.get("kind") == KEEP_KIND:
        return True
    group = group_path(video, meta)
    return group == Path(video) or is_favorite(group)


def enforce_limit(out_dir, max_bytes, log=print):
    """录像文件夹超过上限时，从最旧的录像删起（MP4 和同名的 .json、.jpg 一起删），直到不超过。返回删掉的 MP4。
    快速剪辑与收藏的整局及片段算进已用的空间，清理时跳过。"""
    videos = sorted(video_files(out_dir), key=lambda p: p.stat().st_mtime)
    hide_sidecars(videos)  # 以前录的旁边的 .json、.jpg 也藏起来（#12）
    total = sum(p.stat().st_size for p in videos)
    removed, stuck = [], []
    for video in videos:
        if total <= max_bytes:
            break
        try:
            with library_lock(video):
                if kept(video):
                    continue
                size = video.stat().st_size
                video.unlink()
                for path in (video.with_suffix(".json"), video.with_suffix(".jpg")):  # 事件、缩略图
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
        except OSError as e:
            # 面板正在放、或者玩家自己的播放器开着这个 MP4 时删不掉：跳过它、下次再删。
            # 以前这里没包 try，一次删不掉就把后台线程带走（日志里什么都没有），录像上限形同虚设（2026-12-06）
            stuck.append(f"{video.name}（{e}）")
            continue
        total -= size
        removed.append(video)
    if stuck:  # 合成一行：整个文件夹都删不掉时（比如没有权限）不至于每局刷几十行
        more = " 等" if len(stuck) > 2 else ""
        log(f"录像：{len(stuck)} 个删不掉（可能正在播放），跳过、下次再删：{'；'.join(stuck[:2])}{more}")
    if removed:
        log(f"录像：超过上限 {max_bytes / 2 ** 30:.0f} GB，删掉最旧的 {len(removed)} 个")
    return removed
