"""截屏（capture.py）：dxcam 建不起来时怎么办（2026-11-03，几位玩家的 Evo"一打开 Apex 就识别不到了"）。

- 报 DXGI_ERROR_UNSUPPORTED（双显卡的笔记本上 Evo 跑在独显上）：把 Evo.exe 设成「节能」（别的图形设置照旧），
  记录程序抛出 NeedRestart，托盘程序马上新开一个（只马上重来一次）；已经是「节能」了还不行，改用 mss
- 别的原因、用源码运行、图形设置写不进去：直接改用 mss
- mss 截到的和 dxcam 一样（主显示器、BGR、尺寸），没有 OpenCV 时（测试工具）结果也一样
- 记录程序：先建截屏对象，要重来时不留空的截图文件夹；用 mss 时照常记录，日志里写着截法
- 测试工具：一样换 mss，诊断信息里写着截法和图形设置
- 截屏卡住时日志里看得出来（2026-11-29）：拿不到新画面时沿用上一张（副本，和以前 dxcam 给的一样），记下次数；
  连续 2 分钟没有新画面写一行（Apex 在不在前台），恢复了再写一行；dxcam 自己的警告写进日志，同一种 1 分钟只写一次
- 截到全黑时日志里看得出来（2026-12-02）：新画面里全黑的另外数（每 5 分钟的占用、"本次记录"都写）；
  截到的新画面连续 1 分钟全黑写一行（截法、Apex 在不在前台），又有画面了再写一行
- 截屏出错（2026-12-05 群友日志：dxcam 坏了以后每秒一行，把日志刷满）：同一种错 1 分钟只写一次，下次带上中间又出了几次；
  有没写进日志的错、又截到了写一行；"本次记录"写一共出错几次
图形设置全部写在测试用的注册表位置（HKCU\\Software\\Evo-test-gpu），跑完删掉，不碰真正的图形设置。

运行：python tests/test_capture.py
"""

import logging
import queue
import subprocess
import sys
import threading
import winreg
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import fake_game
from fake_game import BLACK, ROOT, report  # 要在项目代码之前导入（设置临时数据文件夹）

import numpy as np  # noqa: E402
from comtypes import COMError  # noqa: E402

import capture  # noqa: E402
import evo_app  # noqa: E402
import live_collect  # noqa: E402
import tester_capture  # noqa: E402
import tester_info  # noqa: E402
import wgc_capture  # noqa: E402
from paths import CAPTURES_DIR  # noqa: E402

TEST_KEY = r"Software\Evo-test-gpu"
capture.GPU_PREFS_KEY = TEST_KEY
EXE = ROOT / "_gpu_test" / "Evo.exe"  # 不用真的存在
# 两位玩家日志里一模一样的错
UNSUPPORTED = COMError(-2005270524, "指定的设备接口或功能级别在此系统上不受支持。", (None, None, None, 0, None))


def remove_test_key():
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, TEST_KEY)
    except FileNotFoundError:
        pass


def set_value(text):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, TEST_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, str(EXE), 0, winreg.REG_SZ, text)


def read_value():
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, TEST_KEY) as key:
        return winreg.QueryValueEx(key, str(EXE))[0]


def open_with(error, restart=True, exe=EXE):
    """dxcam 建截屏对象时报 error（None = 不报错），返回 (截屏对象, 说明, 日志, 抛出的 NeedRestart 或 None)。"""
    logs = []
    fake = object()
    create = mock.Mock(side_effect=error) if error is not None else mock.Mock(return_value=fake)
    with fake_game.patch_dxcam_create(create):
        try:
            camera, notes = capture.open_camera(log=logs.append, restart=restart, exe=exe)
        except capture.NeedRestart as e:
            return None, None, logs, e
    if camera is fake:
        camera = "dxcam"
    return camera, notes, logs, None


def rules_checks():
    out = {}
    out["错误码：玩家日志里的 -2005270524 就是 DXGI_ERROR_UNSUPPORTED"] = (
        capture.hresult(UNSUPPORTED) == capture.DXGI_ERROR_UNSUPPORTED)
    out["错误码：别的错误不算"] = capture.hresult(RuntimeError("坏了")) is None and capture.hresult(ValueError()) is None
    cases = {"": "GpuPreference=1;", "GpuPreference=2;": "GpuPreference=1;",
             "AppStatus=4096;": "AppStatus=4096;GpuPreference=1;",
             "GpuPreference=2;SwapEffectUpgradeEnable=1;": "GpuPreference=1;SwapEffectUpgradeEnable=1;"}
    got = {old: capture.with_power_saving(old) for old in cases}
    out[f"改成「节能」：只改 GpuPreference，别的设置照旧（{got}）"] = got == cases
    out["用源码运行：不改图形设置（python.exe 不归 Evo 管）"] = capture.program_exe() is None
    with mock.patch.object(sys, "frozen", True, create=True):
        out["打包版：改的是 Evo.exe 自己"] = capture.program_exe() == Path(sys.executable)

    remove_test_key()
    out["图形设置：没设过时读出 None"] = capture.gpu_preference(EXE) is None
    set_value("AppStatus=4096;")
    capture.set_power_saving(EXE)
    out[f"图形设置：写进注册表，别的设置还在（{read_value()}）"] = (
        capture.gpu_preference(EXE) == "1" and read_value() == "AppStatus=4096;GpuPreference=1;")
    capture.set_preference(EXE, "2")  # 内置 OBS 跑错显卡、屏幕接在独显上时选「高性能」（obs_engine.adapter_check）
    out[f"图形设置：也能选「高性能」，别的设置照旧（{read_value()}）"] = (
        capture.gpu_preference(EXE) == "2" and read_value() == "AppStatus=4096;GpuPreference=2;"
        and capture.with_preference("GpuPreference=1;SwapEffectUpgradeEnable=1;", "2")
        == "GpuPreference=2;SwapEffectUpgradeEnable=1;")
    remove_test_key()
    return out


def open_checks():
    out = {}
    camera, notes, logs, _ = open_with(None)
    out["dxcam 建得起来：照旧用 dxcam，不碰图形设置"] = (
        camera == "dxcam" and notes == {"截法": "dxcam", "dxcam": None, "图形设置": None}
        and capture.gpu_preference(EXE) is None and not logs)

    remove_test_key()
    set_value("GpuPreference=2;")  # 玩家在别处设成了高性能
    _, _, logs, restart = open_with(UNSUPPORTED)
    out["DXGI_ERROR_UNSUPPORTED：把 Evo.exe 设成「节能」，要新开记录程序（NeedRestart）"] = (
        restart is not None and capture.gpu_preference(EXE) == "1")
    out[f"日志里写明改了什么、原来是什么（{logs}）"] = (
        len(logs) == 1 and "设成「节能」" in logs[0] and "原来是高性能" in logs[0] and "显示卡" in logs[0])

    camera, notes, logs, restart = open_with(UNSUPPORTED)
    out["已经是「节能」还是这个错：改用 mss，不再要求重来"] = (
        restart is None and isinstance(camera, capture.MssCamera) and notes["截法"] == "mss"
        and "已经是「节能」" in notes["图形设置"] and "-2005270524" in notes["dxcam"])
    out[f"改用 mss 时日志里写着原因（{logs}）"] = len(logs) == 1 and "改用 mss" in logs[0] and "已经是「节能」" in logs[0]
    camera.release()

    remove_test_key()
    camera, notes, logs, restart = open_with(UNSUPPORTED, restart=False)
    out[f"测试工具（restart=False）：设成「节能」、这次先用 mss（{notes['图形设置']}）"] = (
        restart is None and isinstance(camera, capture.MssCamera) and capture.gpu_preference(EXE) == "1"
        and "下次打开生效" in notes["图形设置"])
    camera.release()

    remove_test_key()
    camera, notes, logs, restart = open_with(RuntimeError("测试：dxcam 坏了"))
    out["别的原因建不起来：直接改用 mss，不碰图形设置"] = (
        isinstance(camera, capture.MssCamera) and notes["图形设置"] is None and capture.gpu_preference(EXE) is None
        and "测试：dxcam 坏了" in notes["dxcam"])
    camera.release()

    camera, notes, logs, restart = open_with(UNSUPPORTED, exe=None)
    out["用源码运行时报这个错：不改图形设置，直接改用 mss"] = (
        restart is None and isinstance(camera, capture.MssCamera) and notes["图形设置"] == "用源码运行，不改图形设置")
    camera.release()

    with mock.patch.object(capture, "set_power_saving", side_effect=PermissionError("被拦住了")):
        camera, notes, logs, restart = open_with(UNSUPPORTED)
    out[f"图形设置写不进去（比如被安全软件拦住）：改用 mss（{notes['图形设置']}）"] = (
        restart is None and isinstance(camera, capture.MssCamera) and "写不进去" in notes["图形设置"])
    camera.release()
    with mock.patch.object(capture, "set_power_saving"):  # 写了，读回来还是没设过
        camera, notes, logs, restart = open_with(UNSUPPORTED)
    out["写了没生效：改用 mss，不要求重来（免得来回重启）"] = (
        restart is None and isinstance(camera, capture.MssCamera) and "没生效" in notes["图形设置"])
    camera.release()
    remove_test_key()
    return out


def mss_checks():
    """真的截：mss 和 dxcam 截的是同一个主显示器、同样的格式。"""
    out = {}
    dxcam_err = None
    frame = None
    size = None
    try:
        import dxcam

        real = dxcam.create(output_color="BGR", processor_backend="numpy")
        try:
            for _ in range(20):  # dxcam 刚建好时可能还没有画面
                frame = real.grab()
                if frame is not None:
                    break
            size = (real.width, real.height)
        finally:
            real.release()
    except Exception as e:  # noqa: BLE001  无头/远程会话下 dxcam 不可用时跳过对比
        dxcam_err = e
    cam = capture.MssCamera()
    shot = cam.grab()
    if dxcam_err is not None:
        out[f"mss 能截主显示器（{cam.width}x{cam.height}）；当前环境 dxcam 不可用（{type(dxcam_err).__name__}），跳过与 dxcam 对比"] = (
            shot.shape[:2] == (cam.height, cam.width) and shot.shape[2] == 3)
    elif frame is None and not fake_game.screen_ready():
        # 这台电脑现在 dxcam 一张画面都拿不到（显示器息屏了）：只比尺寸，画面那一项跳过
        out[f"mss 截主显示器，尺寸和 dxcam 一样（{cam.width}x{cam.height}，dxcam 的输出 {size[0]}x{size[1]}）"
            "；这台电脑现在截不到屏幕（显示器息屏？），比画面这一项跳过"] = (
            (cam.width, cam.height) == size and shot.shape[:2] == (size[1], size[0]))
    else:
        out[f"mss 截主显示器，尺寸和 dxcam 一样（{cam.width}x{cam.height}，dxcam {None if frame is None else frame.shape}）"] = (
            frame is not None and shot.shape == frame.shape and (cam.width, cam.height) == (frame.shape[1], frame.shape[0]))
    # 屏幕一直在变（两张不是同一时刻截的），不比内容；颜色顺序拿同一张截图和 mss 自己给的 RGB 比
    raw = cam._sct.grab(cam._mon)
    rgb = np.frombuffer(raw.rgb, np.uint8).reshape(raw.height, raw.width, 3)
    with mock.patch.object(cam._sct, "grab", lambda mon: raw):
        with_cv2 = cam.grab()
        cam._cv2 = None  # 测试工具不带 OpenCV
        with_numpy = cam.grab()
    out["mss 截到的和 dxcam 一样是 BGR（同一张截图，和 mss 给的 RGB 反过来一模一样）"] = (
        with_cv2.dtype == np.uint8 and with_cv2.flags["C_CONTIGUOUS"] and (with_cv2 == rgb[:, :, ::-1]).all())
    out["没有 OpenCV 时（测试工具）转出来的一模一样"] = with_numpy.shape == with_cv2.shape and (with_numpy == with_cv2).all()
    cam.release()
    return out


def recorder_checks(tmp):
    out = {}
    live = CAPTURES_DIR / "live"
    before = set(live.iterdir()) if live.exists() else set()
    logs = []
    with fake_game.patch_dxcam_create(mock.Mock(side_effect=UNSUPPORTED)), mock.patch.object(capture, "program_exe", lambda: EXE):
        try:
            live_collect.collect(db_path=tmp / "restart.db", stop=threading.Event(), log=logs.append)
            restarted = False
        except capture.NeedRestart:
            restarted = True
    after = set(live.iterdir()) if live.exists() else set()
    out["记录程序：设成「节能」后要求新开一个，不留空的截图文件夹（以前每 60 秒多一个）"] = (
        restarted and after == before and capture.gpu_preference(EXE) == "1")

    q = queue.Queue()
    with mock.patch.object(live_collect, "collect", side_effect=capture.NeedRestart("截屏：图形设置要新开的记录程序才生效")):
        evo_app.collect_process(threading.Event(), q)
    out["记录子进程把\"要重来\"告诉托盘程序（不当作出错）"] = q.get_nowait()[0] == "restart"

    class Gone:  # 已经退出的记录子进程
        def is_alive(self):
            return False

    tray_logs = []
    rec = evo_app.Recorder(log=tray_logs.append)
    q.put(("restart", "截屏：图形设置要新开的记录程序才生效"))
    rec._read(Gone(), q, {"saved": 0})
    out[f"托盘程序：马上重新开始记录，不等 60 秒（{tray_logs}）"] = (
        rec._last_error == 0.0 and rec._wake.is_set() and "马上重新开始记录" in tray_logs[-1])
    q.put(("restart", "截屏：图形设置要新开的记录程序才生效"))
    rec._read(Gone(), q, {"saved": 0})
    out["再要重来：按出错算，等 60 秒（免得来回重启）"] = rec._last_error > 0 and "秒后重试" in tray_logs[-1]

    # 已经是「节能」了还不行：记录程序改用 mss，照常记录（假摄像头代替 mss，假时钟）
    stop = threading.Event()
    camera = fake_game.FakeCamera(list(range(5)), lambda i: BLACK, stop)
    logs = []
    with fake_game.patch_dxcam_create(mock.Mock(side_effect=UNSUPPORTED)), mock.patch.object(capture, "program_exe", lambda: EXE), \
            mock.patch.object(capture, "MssCamera", lambda: camera), \
            mock.patch.object(live_collect, "time", fake_game.FakeClock(camera)):
        live_collect.collect(db_path=tmp / "mss.db", stop=stop, log=logs.append)
    text = "\n".join(logs)
    out["记录程序：已经是「节能」还是建不起来，改用 mss 照常截屏、记录"] = (
        camera.i == 5 and "改用 mss" in text and "（截屏：mss）" in text and "本次记录：截屏 5 次" in text)
    remove_test_key()
    return out


class Frames:
    """按顺序交出画面，None = 这次 dxcam 没有新画面。记下每次要不要只给新画面。"""

    def __init__(self, items):
        self.items, self.asked = list(items), []

    def grab(self, new_frame_only=False):
        self.asked.append(new_frame_only)
        return self.items.pop(0)


def fresh_checks():
    out = {}
    a, b = np.full((4, 4, 3), 1, np.uint8), np.full((4, 4, 3), 2, np.uint8)
    feed = capture.FreshFrames(Frames([None, a, None, None, b]))
    got = []
    for _ in range(5):
        frame = feed.grab()
        got.append((feed.fresh, frame))
    out["还没截到过：没有新画面时给空（和以前 dxcam 一样）"] = got[0] == (False, None)
    out["没有新画面：给上一张的副本（不是同一块内存，和以前 dxcam 给的一样），记下次数"] = (
        got[1][0] and got[1][1] is a and not got[2][0] and np.array_equal(got[2][1], a) and got[2][1] is not a
        and not got[3][0] and got[4][0] and got[4][1] is b and feed.stale == 3)
    out["问 dxcam 时只要新画面（new_frame_only=True）"] = feed.camera.asked == [True] * 5

    logs, clock = [], [100.0]
    handler = capture.DxcamWarnings.attach(logs.append, clock=lambda: clock[0])
    dx = logging.getLogger("dxcam.dxcam")
    lost = "Output change/access loss detected (backend=%s, output=%dx%d)."
    try:
        dx.warning(lost, "dxgi", 2560, 1440)
        clock[0] += 10
        dx.warning(lost, "dxgi", 2560, 1440)
        dx.warning(lost, "dxgi", 2560, 1440)
        logging.getLogger("dxcam.core.dxgi_duplicator").warning("ReleaseFrame access loss (HRESULT=0x%08X).", 0x887A0026)
        dx.info("Screen Capture FPS: %.4f", 60.0)
        clock[0] += 60
        dx.warning(lost, "dxgi", 2560, 1440)
    finally:
        handler.detach()
    dx.warning(lost, "dxgi", 2560, 1440)
    out[f"dxcam 的警告写进日志：同一种 1 分钟只写一次，下次带上中间又出现几次；不写普通信息；用完不再接（{logs}）"] = (
        len(logs) == 3 and logs[0].endswith("dxcam 警告：Output change/access loss detected (backend=dxgi, output=2560x1440).")
        and "0x887A0026" in logs[1] and logs[2].endswith("（上次写到现在又出现 2 次）") and handler.count == 5)

    stale = []
    watch = live_collect.StaleWatch(stale.append, in_front=lambda: True)
    t0 = datetime(2026, 11, 29, 21, 3, 15)
    watch.update(True, 0, t0)
    for tick in range(1, 125):
        watch.update(False, tick, t0)
    watch.update(True, 200, t0)
    out[f"连续 2 分钟没有新画面写一行（只写一次，写出旧图是几点的、Apex 在前台），又截到了写一行（{stale}）"] = (
        len(stale) == 2 and "⚠ 已经 2 分钟没截到新画面，一直在看 21:03:15 那张旧图：Apex 在前台，多半是截屏卡住了" in stale[0]
        and "截屏恢复了：3 分钟没截到新画面以后，又截到了" in stale[1])
    away, never = [], []
    watch = live_collect.StaleWatch(away.append, in_front=lambda: False)
    for tick in range(0, 122):
        watch.update(False, tick, t0)
    broken = live_collect.StaleWatch(never.append, in_front=lambda: (_ for _ in ()).throw(OSError("测试")))
    for tick in range(0, 119):
        broken.update(False, tick, t0)
    quiet = list(never)
    broken.update(False, 121, t0)
    out["不在前台：说明切出去、屏幕没动时也会这样；一张新画面都没截到过、问不到前台：照样写"] = (
        len(away) == 1 and "这次记录还一张新画面都没截到" in away[0] and "Apex 现在不在前台" in away[0]
        and quiet == [] and len(never) == 1 and "没看出 Apex 在不在前台" in never[0])
    return out


class StuckCamera(fake_game.FakeCamera):
    """dxcam 卡住：前 5 张有新画面，接着 130 张没有，最后 3 张又有了；第 6 张时 dxcam 打一句警告。"""

    def __init__(self, stop):
        super().__init__(list(range(138)), lambda i: BLACK, stop)

    def grab(self, new_frame_only=False):
        frame = super().grab(new_frame_only)
        if self.current == 5:
            logging.getLogger("dxcam.dxcam").warning(
                "Output change/access loss detected (backend=%s, output=%dx%d).", "dxgi", 2560, 1440)
        return None if new_frame_only and 5 <= self.current < 135 else frame


def black_checks():
    """截到全黑（2026-12-02）：新画面里全黑的另外数；连续 1 分钟全黑写一行，又有画面了再写一行；占用那一行写这一段几张全黑。"""
    out = {}
    dark, game = np.zeros((1440, 2560, 3), np.uint8), np.full((1440, 2560, 3), 40, np.uint8)
    lit = dark.copy()
    lit[720, 1280] = 255  # 抽样的点（每隔 16 个像素）里有一个亮的
    out["全黑：每隔 16 个像素抽一个点，最亮的也不到 16 才算；暗一点的游戏画面、只有一个亮点的不算"] = (
        capture.is_black(dark) and not capture.is_black(game) and not capture.is_black(lit))

    feed = capture.FreshFrames(Frames([dark, game, None, dark]))
    flags = []
    for _ in range(4):
        feed.grab()
        flags.append((feed.fresh, feed.dark))
    out[f"新画面里全黑的另外数，沿用上一张的不重复数（{flags}，全黑 {feed.black} 张）"] = (
        flags == [(True, True), (True, False), (False, False), (True, True)] and feed.black == 2)

    logs = []
    watch = live_collect.BlackWatch(logs.append, in_front=lambda: True)
    t0 = datetime(2026, 12, 2, 23, 13, 19)
    for tick in range(0, 60):
        watch.update(True, True, tick, t0, "dxcam")
    early = list(logs)
    for tick in range(60, 200):
        watch.update(tick % 2 == 0, True, tick, t0, "dxcam")  # 中间夹着没有新画面的，不打断
    watch.update(True, False, 200, t0, "dxcam")
    out[f"截到的新画面连续 1 分钟全黑写一行（只写一次，写着截法、Apex 在前台），又有画面了写一行（{logs}）"] = (
        early == [] and len(logs) == 2
        and "⚠ 已经 1 分钟截到的都是全黑的画面（截屏：dxcam）：Apex 在前台，截到的多半不是游戏画面" in logs[0]
        and "截屏又截到画面了：全黑了 3 分钟以后" in logs[1])

    short, away, unknown = [], [], []
    watch = live_collect.BlackWatch(short.append, in_front=lambda: True)
    for tick in range(0, 30):  # 加载、过场的黑屏只有几秒到几十秒
        watch.update(True, True, tick, t0)
    watch.update(True, False, 30, t0)
    for tick in range(31, 100):
        watch.update(True, True, tick, t0)
    watch = live_collect.BlackWatch(away.append, in_front=lambda: False)
    for tick in range(0, 61):
        watch.update(True, True, tick, t0)
    watch = live_collect.BlackWatch(unknown.append, in_front=lambda: (_ for _ in ()).throw(OSError("测试")))
    for tick in range(0, 61):
        watch.update(True, True, tick, t0)
    out["黑一会儿（30 秒）又有画面不算，从头再算；不在前台、问不到前台时照样写，说清楚"] = (
        len(short) == 1 and "已经 1 分钟" in short[0] and len(away) == 1 and "Apex 现在不在前台" in away[0]
        and len(unknown) == 1 and "没看出 Apex 在不在前台" in unknown[0] and "截屏：" not in unknown[0])

    lines = []
    usage = live_collect.Usage(lines.append)
    usage.mark = (live_collect.perf_counter() - 400, live_collect.process_time())
    usage.tick(10, False, stale=2, label="dxcam", black=5)
    usage.mark = (live_collect.perf_counter() - 400, live_collect.process_time())
    usage.tick(20, False, stale=2, label="dxcam", black=5)
    out[f"每 5 分钟的占用：这一段新画面里有全黑的才写几张（{lines}）"] = (
        len(lines) == 2 and "这段截了 10 张，新画面 8 张（全黑 5 张）；截屏：dxcam" in lines[0]
        and "这段截了 10 张，新画面 10 张；截屏：dxcam" in lines[1])
    return out


BROKEN = AttributeError("'NoneType' object has no attribute 'AcquireNextFrame'")  # dxcam 坏了以后每张都报的错


def grab_error_checks():
    """截屏出错（2026-12-05 群友日志：dxcam 坏了以后每秒一行"截屏出错，跳过"，4 个多小时 1.4 万行）。"""
    out = {}
    logs = []
    errors = live_collect.GrabErrors(logs.append)
    t0 = datetime(2026, 12, 5, 13, 28, 0)
    for s in range(130):  # 每秒出错一次，130 秒
        errors.error(BROKEN, 1000.0 + s, t0 + timedelta(seconds=s))
    errors.error(OSError("别的错"), 1130.0, t0 + timedelta(seconds=130))
    errors.ok(t0 + timedelta(seconds=131))
    errors.ok(t0 + timedelta(seconds=132))
    out[f"同一种截屏错误 1 分钟只写一次，下次带上中间又出现几次；别的错照样写；又截到了写一行从几点起连着出错几次（{logs}）"] = (
        logs == ["[13:28:00] 截屏出错，跳过：'NoneType' object has no attribute 'AcquireNextFrame'",
                 "[13:29:00] 截屏出错，跳过：'NoneType' object has no attribute 'AcquireNextFrame'（上次写到现在又出现 59 次）",
                 "[13:30:00] 截屏出错，跳过：'NoneType' object has no attribute 'AcquireNextFrame'（上次写到现在又出现 59 次）",
                 "[13:30:10] 截屏出错，跳过：别的错",
                 "[13:30:11] 截屏又截到了：从 13:28:00 起连着出错 131 次以后"]
        and errors.count == 131)

    quiet = []
    errors = live_collect.GrabErrors(quiet.append)
    errors.error(BROKEN, 0.0, t0)  # 切分辨率那一下
    errors.ok(t0)
    errors.error(BROKEN, 100.0, t0)  # 过了 1 分钟以上，照样写
    errors.ok(t0)
    out[f"每次的错都写进日志了：又截到时不再多写一行；过了 1 分钟同一种错照样写、不带次数（{quiet}）"] = (
        len(quiet) == 2 and all(x.endswith("截屏出错，跳过：'NoneType' object has no attribute 'AcquireNextFrame'") for x in quiet)
        and errors.count == 2)
    return out


class ErrorCamera(fake_game.FakeCamera):
    """截屏一直出错：前 5 张正常，接着 130 张每张都抛 dxcam 坏了以后的那个错，最后 3 张又好了。"""

    def __init__(self, stop):
        super().__init__(list(range(138)), lambda i: BLACK, stop)

    def grab(self, new_frame_only=False):
        frame = super().grab(new_frame_only)
        if 5 <= self.current < 135:
            raise BROKEN
        return frame


def grab_error_recorder_checks(tmp):
    stop = threading.Event()
    camera = ErrorCamera(stop)
    logs = []
    # 只看写日志：不让截屏对象重建、改用 mss（wgc_capture 的那部分在 test_wgc_capture.py 里测）
    with fake_game.patch_dxcam_create(lambda **kw: camera), \
            mock.patch.object(wgc_capture.GameCamera, "SCREEN_ERROR_SECONDS", 10 ** 6), \
            mock.patch.object(live_collect.game_window, "game_in_front", lambda: True), \
            mock.patch.object(live_collect, "time", fake_game.FakeClock(camera)):
        live_collect.collect(db_path=tmp / "grab_error.db", stop=stop, log=logs.append)
    text = "\n".join(logs)
    lines = [x for x in logs if "截屏出错" in x or "又截到了" in x]
    written = [x for x in lines if "截屏出错，跳过" in x]
    return {
        f"记录程序：截屏连着出错 130 秒（每秒一张），日志里只写 3 行、又截到了写一行（以前写 130 行）（{lines}）": (
            len(written) == 3 and written[1].endswith("（上次写到现在又出现 59 次）")
            and sum("截屏又截到了：" in x and "连着出错 130 次以后" in x for x in lines) == 1),
        "\"本次记录\"一行写着另有几次截屏出错（截屏次数只算截到的）": "本次记录：截屏 8 次（新画面里全黑 8 张），另有 130 次截屏出错（跳过）" in text,
    }


def stuck_checks(tmp):
    stop = threading.Event()
    camera = StuckCamera(stop)
    logs = []
    with fake_game.patch_dxcam_create(lambda **kw: camera), \
            mock.patch.object(live_collect.game_window, "game_in_front", lambda: True), \
            mock.patch.object(live_collect, "time", fake_game.FakeClock(camera)):
        live_collect.collect(db_path=tmp / "stuck.db", stop=stop, log=logs.append)
    text = "\n".join(logs)
    handlers = [h for h in logging.getLogger("dxcam").handlers if isinstance(h, capture.DxcamWarnings)]
    return {
        f"记录程序：截屏卡住 2 分钟写一行、恢复了写一行，dxcam 的警告进日志（{[x for x in logs if 'dxcam' in x or '新画面' in x]}）": (
            "dxcam 警告：Output change/access loss detected" in text
            and "⚠ 已经 2 分钟没截到新画面" in text and "Apex 在前台，多半是截屏卡住了" in text and "截屏恢复了" in text),
        "\"本次记录\"一行写着几次没有新画面、新画面里几张全黑、几次 dxcam 警告；没有新画面时照样交给识别（截屏次数不变），记完不再接 dxcam 的警告": (
            "本次记录：截屏 138 次（130 次没有新画面，沿用上一张；新画面里全黑 8 张），dxcam 警告 1 次" in text
            and handlers == []),
    }


def tester_checks():
    out = {}
    logs = []
    with fake_game.patch_dxcam_create(mock.Mock(side_effect=UNSUPPORTED)), mock.patch.object(capture, "program_exe", lambda: EXE):
        dxcam_mod, camera, notes = tester_capture.open_camera(logs.append)
    info = tester_info.collect_info(dxcam_mod, camera, notes, [])
    text = tester_info.render_info(info)
    out["测试工具：dxcam 建不起来时一样换 mss，把自己设成「节能」（下次打开生效）"] = (
        isinstance(camera, capture.MssCamera) and notes["截法"] == "mss" and capture.gpu_preference(EXE) == "1")
    out["诊断信息里写着 dxcam 的错、这次的截法、图形设置、全部显卡"] = (
        "-2005270524" in info["dxcam"]["截屏对象"] and "这次的截法：mss" in text and "图形设置：刚把 Evo.exe 设成「节能」" in text
        and "全部显卡（包括没接显示器的）：" in text and f"{camera.width}×{camera.height}" in text)
    camera.release()
    with mock.patch.object(capture, "MssCamera", side_effect=OSError("测试：mss 也坏了")), \
            fake_game.patch_dxcam_create(mock.Mock(side_effect=RuntimeError("测试：dxcam 坏了"))):
        _, camera, notes = tester_capture.open_camera(logs.append)
    out["连 mss 也建不起来：测试工具照样能跑（只看进程、存缩略图）"] = camera is None and "mss 也坏了" in notes["错误"]
    remove_test_key()
    return out


def headless_dxcam_checks():
    """契约测试：无头/缺显示输出导致 import dxcam 报 NULL COM pointer access 时，fake_game 仍可导入并驱动测试。"""
    probe = (
        "import sys\n"
        "from unittest import mock\n"
        "class _FailDxcam:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'dxcam' or name.startswith('dxcam.'):\n"
        "            raise ValueError('NULL COM pointer access')\n"
        "        return None\n"
        "sys.meta_path.insert(0, _FailDxcam())\n"
        f"sys.path.insert(0, {str(ROOT / 'tests')!r})\n"
        "import fake_game\n"
        "import capture\n"
        "assert fake_game.screen_ready() is False, 'screen_ready should be False'\n"
        "sentinel = object()\n"
        "with fake_game.patch_dxcam_create(lambda **kw: sentinel):\n"
        "    cam, notes = capture.open_camera(log=lambda _: None)\n"
        "assert cam is sentinel and notes['截法'] == 'dxcam', (cam, notes)\n"
        "assert 'dxcam' not in sys.modules, 'stub should be cleaned up'\n"
        "fake_mss = object()\n"
        "with mock.patch.object(capture, 'MssCamera', lambda: fake_mss):\n"
        "    cam2, notes2 = capture.open_camera(log=lambda _: None)\n"
        "assert cam2 is fake_mss and notes2['截法'] == 'mss' and 'NULL COM pointer access' in notes2['dxcam'], (cam2, notes2)\n"
        "print('HEADLESS_OK')\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    ok = res.returncode == 0 and "HEADLESS_OK" in res.stdout
    detail = "" if ok else f"（rc={res.returncode} err={(res.stderr or res.stdout).strip()[-200:]}）"
    return {
        f"无头环境 import dxcam 报 NULL COM pointer access 时：fake_game 可正常导入、screen_ready 返回 False、open_camera 回退 mss{detail}": ok,
    }


def main():
    print("截屏（dxcam 建不起来时：双显卡的笔记本设成节能、改用 mss；记录程序、托盘程序、测试工具；截屏卡住时写日志）")
    tmp = Path(fake_game._TEMP) / "capture"
    tmp.mkdir(exist_ok=True)
    remove_test_key()
    try:
        checks = {**rules_checks(), **open_checks(), **mss_checks(), **recorder_checks(tmp), **tester_checks(),
                  **fresh_checks(), **black_checks(), **stuck_checks(tmp),
                  **grab_error_checks(), **grab_error_recorder_checks(tmp),
                  **headless_dxcam_checks()}
    finally:
        remove_test_key()
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
