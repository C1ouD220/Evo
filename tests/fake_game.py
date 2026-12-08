"""测试用的"假游戏"：把截图当作屏幕画面，按顺序喂给真正的记录程序 live_collect.collect()。

- 截图不在仓库里（太大，而且有其他玩家的名字和 ID），只在开发者电脑上项目文件夹的 captures/ 里。
  找不到截图时，测试会跳过并说明原因，不算失败
- 运行时的数据库和截图写到一个临时文件夹，不碰正式数据，测试结束自动删掉。这个进程里别的临时文件夹
  （测试和被测的程序用 tempfile 建的，不写 dir= 也算）都建在它里面，跟着一起删
- 时钟是假的：程序里"等 0.3 秒"不真的等，只把假时钟往前拨。所以测试跑得快，
  "在总结页等了几秒"这类判断每次结果都一样
- 提示音不真的出声，只记在 SOUNDS_PLAYED 里

测试文件要最先 import 这个文件（它要在项目代码导入之前设置好临时数据文件夹）。
"""

import atexit
import contextlib
import gc
import itertools
import os
import shutil
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent  # 项目文件夹
CODE = ROOT / "code"  # 程序代码
SHOTS = ROOT / "captures"  # 截图在这里（用源码运行时的数据文件夹）

_TEMP = Path(tempfile.mkdtemp(prefix="evo-test-"))
# 以后的 mkdtemp、TemporaryDirectory 默认都建在 _TEMP 里面，跟着它一起删。以前不写 dir= 的都建在系统的 %TEMP% 里、
# 没人删，每跑一遍全部测试多 20 多个，两个月攒了几千个、几 GB（2026-12-08 查 C 盘快满时发现的）
tempfile.tempdir = str(_TEMP)


def _cleanup():
    """测试结束删掉 _TEMP。先回收一遍垃圾：Flask 测试客户端拿到的文件响应（send_file）常在循环引用里，不回收就一直
    开着文件，Windows 不让删（test_promo 的赞助图就这样每次留下一个文件夹）。删不掉的（别的程序刚退出、还占着文件）
    等一下再试；最后还删不掉就说一声，不再像以前那样悄悄留在 %TEMP% 里。"""
    gc.collect()
    for wait in (0, 0.5, 1, 2):
        time.sleep(wait)
        shutil.rmtree(_TEMP, ignore_errors=True)
        if not _TEMP.exists():
            return
    try:
        left = [p for p in _TEMP.rglob("*") if p.is_file()]
    except OSError:
        left = []
    print(f"  ⚠ 测试的临时文件夹没删干净（还有 {len(left)} 个文件删不掉）：{_TEMP}")
    for p in left[:5]:
        print(f"      {p.relative_to(_TEMP)}")


atexit.register(_cleanup)
os.environ["EVO_DATA_DIR"] = str(_TEMP)  # paths.py 一导入就决定数据文件夹，所以必须在导入项目代码之前设置
os.environ.pop("EVO_CAPTURES_DIR", None)  # 截图也跟着临时文件夹走，绝不写进项目的 captures/
# Apex 的视频设置文件也指到临时文件夹（默认没有这个文件 = 按截图的比例），免得测试结果随开发者当时的游戏分辨率变
os.environ["EVO_VIDEOCONFIG"] = str(_TEMP / "videoconfig.txt")
# Mirror酱（检查更新时也问它）指到本机没人听的端口：测试绝不连真的 Mirror酱，要用的测试自己换成本机的小服务器
os.environ["EVO_MIRRORCHYAN_URL"] = "http://127.0.0.1:9/api/resources/Evo/latest"
sys.path.insert(0, str(CODE))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

import game_aspect  # noqa: E402
import live_collect  # noqa: E402
import seasons  # noqa: E402
import sounds  # noqa: E402
import storage  # noqa: E402
import wgc_capture  # noqa: E402

# 记录程序默认截整个屏幕，设置页可以改成只抓 Apex 的窗口（wgc_capture.py）：测试里一律当作找不到游戏窗口，只看假摄像头
# （dxcam.create 换成的），设置里选了只抓窗口、开着游戏跑测试也不会抓到真的画面；测只抓窗口的测试自己给窗口
wgc_capture.game_window_handle = lambda: None

# 赛季（面板默认看本赛季，见 seasons.py）：测试的假数据是固定的日期（多半是 2026-10），跑测试的那天可能已经是下一个赛季，
# 页面就都是空的。所以测试里只有一个从 2000 年开始的赛季：所有局都是"本赛季"，没有"上赛季"，测别的东西不受赛季影响。
# 测赛季本身的（test_season_ranges.py）自己换成要测的赛季
TEST_SEASONS = [(99, "2000-01-01 00:00:00")]
seasons.SEASONS[:] = TEST_SEASONS

# 提示音：测试时不真的出声，只记下响了哪一声（按顺序；记录程序的日志里也有"提示音：…"）
SOUNDS_PLAYED = []
sounds._output = SOUNDS_PLAYED.append

# 输出统一用 UTF-8：输出被转存到文件或交给别的程序时，Windows 默认用 GBK，打印 ✅ ❌ 会出错
sys.stdout.reconfigure(encoding="utf-8")

BLACK = np.zeros((1440, 2560, 3), np.uint8)  # 代表"别的画面"（对局中、观战等）：什么都认不出
_runs = itertools.count(1)
last_db = None  # 最近一次 run_collect 用的临时数据库


class MissingShots(Exception):
    """找不到测试要用的截图（截图不在仓库里，只在开发者电脑上）。"""


@contextlib.contextmanager
def patch_dxcam_create(create_fn):
    """在测试里替换 dxcam.create：无头/缺 dxcam 导致 import dxcam 报错时用临时模块兜底。"""
    try:
        import dxcam as mod
    except Exception:  # noqa: BLE001
        stub = types.ModuleType("dxcam")
        stub.create = create_fn
        with mock.patch.dict(sys.modules, {"dxcam": stub}):
            yield stub
        return
    with mock.patch.object(mod, "create", create_fn):
        yield mod


def screen_ready(tries=20):
    """这台电脑现在用 dxcam 截不截得到屏幕。显示器息屏、锁屏、远程桌面断开时一张画面都拿不到（mss 照样能截），
    和 Evo 的代码无关。要"真的截屏"的那几项检查这时候跳过截图那一项、在名字里说明，不算失败
    （2026-11-20：夜里没人、显示器息屏时发版，这几项过不了；截屏的代码那时从 0.6.1 起没改过）。"""
    import time

    try:
        import dxcam

        cam = dxcam.create(output_color="BGR", processor_backend="numpy")
    except Exception:  # noqa: BLE001  加载不了、建都建不起来：也算截不到
        return False
    try:
        for _ in range(tries):
            if cam.grab(new_frame_only=False) is not None:
                return True
            time.sleep(0.05)
        return False
    finally:
        try:
            cam.release()
        except Exception:  # noqa: BLE001, S110
            pass


def shot(relative):
    """captures/ 里的一张截图的完整路径。找不到就抛出 MissingShots，让测试跳过。"""
    path = SHOTS / relative
    if not path.is_file():
        raise MissingShots(path)
    return path


def load(path):
    """读截图（路径里有中文也能读）。"""
    return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)


class FakeCamera:
    """假摄像头：按顺序交出画面；交出最后一帧后就喊停（相当于托盘程序让记录停下）。
    showing：现在屏幕上是哪一帧（测试里用来统计"在哪种画面上跑了识别"）。"""

    width, height = 2560, 1440
    showing = None

    def __init__(self, frames, picture, stop):
        self.frames, self.picture, self.stop = frames, picture, stop
        self.i, self.current = 0, None

    def grab(self, new_frame_only=False):
        self.current = FakeCamera.showing = self.frames[self.i]
        self.i += 1
        if self.i == len(self.frames):
            self.stop.set()
        return self.picture(self.current)

    def release(self):
        pass


class FakeClock:
    """代替记录程序里的 time 模块：sleep 不真的等，只把时钟往前拨，并记下每次等了多久、当时是哪一帧。"""

    def __init__(self, camera):
        self.now, self.camera, self.sleeps = 1000.0, camera, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append((self.camera.current, seconds))
        self.now += seconds


def run_collect(frames, picture, remember_aspect=False, **options):
    """把 frames 依次当作屏幕画面喂给 live_collect.collect()。picture(帧) 返回这一帧的图片。
    remember_aspect：接着用上一段记住的游戏画面比例（记录程序把看画面认出、换成的比例记在数据库旁边，
    见 game_aspect.MEMORY_NAME）；默认每段从头认，互不影响。
    options 原样交给 collect()（如 summary_timeout=1）。
    返回 (数据库里的全部对局, 每次等待的记录 [(帧, 秒数)], 日志的每一行)。
    这次用的临时数据库记在 fake_game.last_db（要查别的表时用，如队友表）。"""
    global last_db
    stop = threading.Event()
    camera = FakeCamera(frames, picture, stop)
    clock = FakeClock(camera)
    log = []
    db = last_db = _TEMP / f"run{next(_runs)}.db"
    if not remember_aspect:
        (db.parent / game_aspect.MEMORY_NAME).unlink(missing_ok=True)
    with patch_dxcam_create(lambda **kw: camera), \
            mock.patch.object(live_collect, "time", clock):
        live_collect.collect(db_path=db, stop=stop, log=log.append, **options)
    conn = storage.connect(db)
    rows = conn.execute("SELECT * FROM matches ORDER BY match_id").fetchall()
    conn.close()
    return rows, clock.sleeps, log


def report(checks):
    """打印每一项检查的结果（✅ / ❌），全部通过返回 True。checks：{说明: 是否通过}。"""
    for text, ok in checks.items():
        print(f"  {'✅' if ok else '❌'} {text}")
    return all(checks.values())
