"""记录程序的截屏：默认截整个主显示器（capture.py：dxcam，再不行 mss），设置页"截屏方式"可以改成只抓 Apex 的窗口（Windows Graphics Capture）。

截屏方式（设置 capture_method，SCREEN / WINDOW，2026-12-02 用户定的）：
- 默认截整个屏幕：0.7.7、0.8.0 默认只抓窗口时，反馈版 #67、#78 两位（Apex 全屏、165 / 240 Hz 屏）一开 Evo 游戏就卡、
  关掉就好；#67 那台 0.7.6 用 dxcam 连打一晚没事。只抓窗口要一直开着一个抓这个窗口的会话（不管取不取图），
  推断是它让全屏游戏没法直接送上屏幕（见 docs/识别经验.md"只抓窗口让游戏卡"）
- 玩家可以自己选只抓窗口（开小窗盖住游戏时也认得出）；记录中途改了，几秒内就换过去（CHECK_SECONDS 看一眼设置）
- 选截整个屏幕时和 0.7.6 一样：dxcam，建不起来先把 Evo.exe 设成「节能」重开，再不行 mss（capture.open_camera），不偷偷换成只抓窗口
- 截整个屏幕时 dxcam 连续 SCREEN_ERROR_SECONDS 秒每张都出错：先重建一次截屏对象，还是这样就这次记录改用 mss（2026-12-05 群友日志：
  双显卡联想游戏本、Apex 全屏，每次 Apex 刚打开 dxcam 就"访问丢失"，dxcam 自己重建时 Windows 回"未指定的错误"，
  它先放掉了旧的、新的又没建成，之后每张都报 'NoneType' object has no attribute 'AcquireNextFrame'，再也不会自己好；
  以前 Evo 只是跳过这一张、下一秒还用它，一下午 4 段游戏一局没记。见 docs/识别经验.md）

只抓窗口（2026-11-30 用户定的：群友把截屏改成只抓窗口打了十几局，开局开小窗看视频时，截整个屏幕截到的是小窗，开局画面、
结算画面常认不出；只抓窗口截到的是游戏自己画的画面，挡住了也照样有）的好处：
- 不管游戏开在哪块显示器上、是不是窗口模式（窗口模式只给画游戏的那一块，标题栏、边框裁掉），截到的都是游戏画面
- 不走桌面复制（DXGI），没有"访问丢失"（2026-11-30 日志 2FEPU3：一次访问丢失以后 dxcam 截到的不再是游戏，
  卡了 82 分钟），双显卡的笔记本上屏幕接在哪块显卡上都截得到（dxcam 会报 DXGI_ERROR_UNSUPPORTED，见 capture.py）
- 本机实测（2560×1440，每 0.3 秒一张）：每张的 CPU 和 dxcam 一样（约 1.8 毫秒），整个进程多约 2% 个核，
  内存多约 10 MB；不取图时几乎不花 CPU（见 docs/识别经验.md）

不加新包：WinRT 的接口用 comtypes（dxcam 本来就带）按 Windows SDK 的定义直接调，显卡那部分用 dxcam 里现成的 D3D11 定义。
只向 Windows 要这个窗口合成好的画面（和截图工具、Xbox Game Bar、录像的 gfxcapture 一样），不打开游戏进程（原则 1）；
窗口按"归哪个进程"找（recorder.find_window）。

选了只抓窗口时，什么时候退回截整个主显示器（GameCamera，日志里写清楚为什么）：
- Windows 10（版本号 20348 以前）：抓的时候 Windows 在窗口外面画一圈黄框，关不掉（和 0.7.6 录像的决定一样，见 docs/录像.md）
- 还没找到 Apex 的窗口（刚启动）、窗口没了：先截整个屏幕，每隔几秒再找
- 只抓窗口出错；或者 Apex 在前台、却很久一张新画面都没有 / 一直全黑（可能是勾了"禁用全屏优化"的独占全屏）：
  这次记录不再用（出错的话出 3 次才不再用）

要的时候才从帧池里取（不注册每帧回调）：帧池满了 WGC 就不再往里写，不白干活；Windows 11 24H2 起再限一下频（MinUpdateInterval）。

用法：python code/wgc_capture.py   → 找 Apex 的窗口（没开就用前台窗口）抓一张，打印尺寸和用时
"""

import ctypes
import sys
import time
from ctypes import POINTER, byref, c_int32, c_int64, c_ubyte, c_void_p, wintypes
from types import SimpleNamespace

import comtypes
import cv2
import numpy as np
from comtypes import GUID, HRESULT, IUnknown, STDMETHOD

import capture
import game_window
from recorder import BORDERLESS_BUILD, find_window

WINDOW_BUILD = 18362  # 按窗口抓（CreateForWindow）要 Windows 10 1903 起
INTERVAL_BUILD = 26100  # 限频（MinUpdateInterval）要 Windows 11 24H2 起
B8G8R8A8 = 87  # DirectXPixelFormat_B8G8R8A8UIntNormalized（= DXGI_FORMAT_B8G8R8A8_UNORM）
POOL_SIZE = 2  # 帧池里几张：取的时候留下最新的一张、空出一格等更新的
MIN_UPDATE_MS = 100  # 限频：两张之间至少隔多久（Evo 最快 0.3 秒要一张）
FRESH_WAIT = 0.05  # 帧池里最新的那张可能是上次取完以后的第一张（最多旧一个截屏间隔）：再等这么久看有没有更新的（秒）
DWMWA_EXTENDED_FRAME_BOUNDS = 9
SETTING_KEY = game_window.CAPTURE_KEY  # 设置页"截屏方式"（数据文件夹的 settings.json；定义在 game_window，面板也读）
SCREEN, WINDOW = game_window.CAPTURE_SCREEN, game_window.CAPTURE_WINDOW  # 截整个屏幕（dxcam，再不行 mss）、只抓 Apex 的窗口
CHOICES = game_window.CAPTURE_CHOICES
DEFAULT = SCREEN


class WindowGone(Exception):
    """要抓的窗口没了（游戏关了、窗口重建了）。"""


# ---------- WinRT 接口（按 Windows SDK 的 windows.graphics.capture.h 等，方法顺序不能动） ----------

class SizeInt32(ctypes.Structure):
    _fields_ = [("Width", c_int32), ("Height", c_int32)]


class IInspectable(IUnknown):
    _iid_ = GUID("{AF86E2E0-B12D-4C6A-9C5A-D7AA65101E90}")
    _methods_ = [STDMETHOD(HRESULT, "GetIids", [POINTER(wintypes.ULONG), POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "GetRuntimeClassName", [POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "GetTrustLevel", [POINTER(c_int32)])]


class IClosable(IInspectable):
    _iid_ = GUID("{30D5A829-7FA4-4026-83BB-D75BAE4EA99E}")
    _methods_ = [STDMETHOD(HRESULT, "Close")]


class IGraphicsCaptureItem(IInspectable):
    _iid_ = GUID("{79C3F95B-31F7-4EC2-A464-632EF5D30760}")
    _methods_ = [STDMETHOD(HRESULT, "get_DisplayName", [POINTER(c_void_p)]),
                 STDMETHOD(HRESULT, "get_Size", [POINTER(SizeInt32)]),
                 STDMETHOD(HRESULT, "add_Closed", [c_void_p, POINTER(c_int64)]),
                 STDMETHOD(HRESULT, "remove_Closed", [c_int64])]


class IGraphicsCaptureItemInterop(IUnknown):
    _iid_ = GUID("{3628E81B-3CAC-4C60-B7F4-23CE0E0C3356}")
    _methods_ = [STDMETHOD(HRESULT, "CreateForWindow", [wintypes.HWND, POINTER(GUID), c_void_p]),
                 STDMETHOD(HRESULT, "CreateForMonitor", [wintypes.HMONITOR, POINTER(GUID), c_void_p])]


class IDirect3DDevice(IInspectable):
    _iid_ = GUID("{A37624AB-8D5F-4650-9D3E-9EAE3D9BC670}")
    _methods_ = [STDMETHOD(HRESULT, "Trim")]


class IDirect3DSurface(IInspectable):
    _iid_ = GUID("{0BF4A146-13C1-4694-BEE3-7ABF15EAF586}")
    _methods_ = [STDMETHOD(HRESULT, "get_Description", [c_void_p])]


class IDirect3DDxgiInterfaceAccess(IUnknown):
    _iid_ = GUID("{A9B3D012-3DF2-4EE3-B8D1-8695F457D3C1}")
    _methods_ = [STDMETHOD(HRESULT, "GetInterface", [POINTER(GUID), c_void_p])]


class IDirect3D11CaptureFrame(IInspectable):
    _iid_ = GUID("{FA50C623-38DA-4B32-ACF3-FA9734AD800E}")
    _methods_ = [STDMETHOD(HRESULT, "get_Surface", [POINTER(POINTER(IDirect3DSurface))]),
                 STDMETHOD(HRESULT, "get_SystemRelativeTime", [POINTER(c_int64)]),
                 STDMETHOD(HRESULT, "get_ContentSize", [POINTER(SizeInt32)])]


class IGraphicsCaptureSession(IInspectable):
    _iid_ = GUID("{814E42A9-F70F-4AD7-939B-FDDCC6EB880D}")
    _methods_ = [STDMETHOD(HRESULT, "StartCapture")]


class IGraphicsCaptureSession2(IInspectable):  # 抓不抓鼠标：Windows 10 2004 起
    _iid_ = GUID("{2C39AE40-7D2E-5044-804E-8B6799D4CF9E}")
    _methods_ = [STDMETHOD(HRESULT, "get_IsCursorCaptureEnabled", [POINTER(c_ubyte)]),
                 STDMETHOD(HRESULT, "put_IsCursorCaptureEnabled", [c_ubyte])]


class IGraphicsCaptureSession3(IInspectable):  # 黄框：版本号 20348 起
    _iid_ = GUID("{F2CDD966-22AE-5EA1-9596-3A289344C3BE}")
    _methods_ = [STDMETHOD(HRESULT, "get_IsBorderRequired", [POINTER(c_ubyte)]),
                 STDMETHOD(HRESULT, "put_IsBorderRequired", [c_ubyte])]


class IGraphicsCaptureSession5(IInspectable):  # 限频：Windows 11 24H2 起（IID 同 ffmpeg 的 vsrc_gfxcapture_winrt.hpp）
    _iid_ = GUID("{67C0EA62-1F85-5061-925A-239BE0AC09CB}")
    _methods_ = [STDMETHOD(HRESULT, "get_MinUpdateInterval", [POINTER(c_int64)]),
                 STDMETHOD(HRESULT, "put_MinUpdateInterval", [c_int64])]


class IDirect3D11CaptureFramePool(IInspectable):
    _iid_ = GUID("{24EB6D22-1975-422E-82E7-780DBD8DDF24}")
    _methods_ = [STDMETHOD(HRESULT, "Recreate", [POINTER(IDirect3DDevice), c_int32, c_int32, SizeInt32]),
                 STDMETHOD(HRESULT, "TryGetNextFrame", [POINTER(POINTER(IDirect3D11CaptureFrame))]),
                 STDMETHOD(HRESULT, "add_FrameArrived", [c_void_p, POINTER(c_int64)]),
                 STDMETHOD(HRESULT, "remove_FrameArrived", [c_int64]),
                 STDMETHOD(HRESULT, "CreateCaptureSession",
                           [POINTER(IGraphicsCaptureItem), POINTER(POINTER(IGraphicsCaptureSession))]),
                 STDMETHOD(HRESULT, "get_DispatcherQueue", [POINTER(c_void_p)])]


class IDirect3D11CaptureFramePoolStatics2(IInspectable):
    _iid_ = GUID("{589B103F-6BBC-5DF5-A991-02E28B3B66D5}")
    _methods_ = [STDMETHOD(HRESULT, "CreateFreeThreaded",
                           [POINTER(IDirect3DDevice), c_int32, c_int32, SizeInt32,
                            POINTER(POINTER(IDirect3D11CaptureFramePool))])]


_combase = ctypes.WinDLL("combase")
_combase.WindowsCreateString.argtypes = [wintypes.LPCWSTR, ctypes.c_uint32, POINTER(c_void_p)]
_combase.WindowsCreateString.restype = HRESULT
_combase.WindowsDeleteString.argtypes = [c_void_p]
_combase.RoGetActivationFactory.argtypes = [c_void_p, POINTER(GUID), c_void_p]
_combase.RoGetActivationFactory.restype = HRESULT
_d3d11 = ctypes.WinDLL("d3d11")
_d3d11.D3D11CreateDevice.restype = HRESULT
_d3d11.CreateDirect3D11DeviceFromDXGIDevice.argtypes = [c_void_p, c_void_p]
_d3d11.CreateDirect3D11DeviceFromDXGIDevice.restype = HRESULT
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.GetWindowRect.argtypes = [wintypes.HWND, POINTER(wintypes.RECT)]
_user32.GetForegroundWindow.restype = wintypes.HWND
_dwmapi = ctypes.WinDLL("dwmapi")
_dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, c_void_p, wintypes.DWORD]


def _factory(class_name, interface):
    """WinRT 类的静态接口（RoGetActivationFactory）。"""
    hstring = c_void_p()
    _combase.WindowsCreateString(class_name, len(class_name), byref(hstring))
    try:
        factory = POINTER(interface)()
        _combase.RoGetActivationFactory(hstring, byref(interface._iid_), byref(factory))
        return factory
    finally:
        _combase.WindowsDeleteString(hstring)


def windows_build():
    return sys.getwindowsversion().build


def supported(build=None):
    """这台电脑能不能只抓窗口：(能不能, 不能时的原因)。"""
    build = windows_build() if build is None else build
    if build < WINDOW_BUILD:
        return False, f"Windows 版本太旧（版本号 {build}，只抓窗口要 Windows 10 1903 起）"
    if build < BORDERLESS_BUILD:
        return False, "Windows 10 上只抓窗口时屏幕上会有一圈黄框（系统画的，关不掉）"
    return True, None


def choice():
    """设置页选的截屏方式：SCREEN（默认）或 WINDOW（game_window.capture_choice）。"""
    return game_window.capture_choice()


def client_box(bounds, client, size):
    """窗口画面里，画游戏的那一块（客户区）在哪：(左, 上, 宽, 高)。
    bounds：WGC 抓的那个窗口外框在屏幕上的位置 (左, 上, 右, 下)（DWM 的 EXTENDED_FRAME_BOUNDS，不含阴影）；
    client：客户区在屏幕上的位置；size：抓到的画面 (宽, 高)。都是实际像素。读不到客户区时给整张。
    全屏、无边框窗口时客户区就是整张；窗口模式时去掉标题栏和边框。"""
    w, h = size
    if client is None or bounds is None:
        return 0, 0, w, h
    left, top = max(0, client[0] - bounds[0]), max(0, client[1] - bounds[1])
    width, height = min(client[2] - client[0], w - left), min(client[3] - client[1], h - top)
    if width <= 0 or height <= 0:
        return 0, 0, w, h
    return left, top, width, height


def _window_bounds(hwnd):
    rect = wintypes.RECT()
    if _dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, byref(rect), ctypes.sizeof(rect)) != 0:
        if not _user32.GetWindowRect(hwnd, byref(rect)):
            return None
    return rect.left, rect.top, rect.right, rect.bottom


def _load_d3d():
    """按需导入 dxcam 的 D3D11/DXGI 定义：避免仅 import wgc_capture 时触发 dxcam.__init__ 的 DXGI 初始化。"""
    from dxcam._libs.d3d11 import (D3D11_CPU_ACCESS_READ, D3D11_TEXTURE2D_DESC, D3D11_USAGE_STAGING, ID3D11Device,
                                   ID3D11DeviceContext, ID3D11Multithread, ID3D11Texture2D)
    from dxcam._libs.dxgi import DXGI_MAPPED_RECT, IDXGIDevice, IDXGISurface
    return SimpleNamespace(
        D3D11_CPU_ACCESS_READ=D3D11_CPU_ACCESS_READ,
        D3D11_TEXTURE2D_DESC=D3D11_TEXTURE2D_DESC,
        D3D11_USAGE_STAGING=D3D11_USAGE_STAGING,
        ID3D11Device=ID3D11Device,
        ID3D11DeviceContext=ID3D11DeviceContext,
        ID3D11Multithread=ID3D11Multithread,
        ID3D11Texture2D=ID3D11Texture2D,
        DXGI_MAPPED_RECT=DXGI_MAPPED_RECT,
        IDXGIDevice=IDXGIDevice,
        IDXGISurface=IDXGISurface,
    )


class WgcWindowCamera:
    """只抓一个窗口。用法和 dxcam 的截屏对象一样：width、height、grab(new_frame_only)、release()；
    grab 给 BGR 的 numpy 数组（只有客户区），没有新画面（游戏画面没变、窗口最小化了）给 None，窗口没了抛出 WindowGone。
    要在建它的那个线程里用（记录程序只有一个线程）。"""

    def __init__(self, hwnd, min_update_ms=MIN_UPDATE_MS, fresh_wait=FRESH_WAIT, build=None):
        self.hwnd, self.fresh_wait = hwnd, fresh_wait
        self.notes = []  # 建的时候哪些设置没设上（写进日志）
        d3d = self._d3d = _load_d3d()
        # 显卡设备：默认显卡；WGC 会把窗口的画面送到这块显卡上（屏幕接在别的显卡上也行，本机 N 卡 + AMD 核显实测）
        self.device = POINTER(d3d.ID3D11Device)()
        self.context = POINTER(d3d.ID3D11DeviceContext)()
        levels = (ctypes.c_uint * 3)(0xB000, 0xA100, 0xA000)  # 11.0、10.1、10.0
        _d3d11.D3D11CreateDevice(None, 1, None, 0x20, levels, 3, 7, byref(self.device), None, byref(self.context))
        self.device.QueryInterface(d3d.ID3D11Multithread).SetMultithreadProtected(True)  # 帧池在别的线程上也用这个设备
        inspectable = POINTER(IInspectable)()
        _d3d11.CreateDirect3D11DeviceFromDXGIDevice(self.device.QueryInterface(d3d.IDXGIDevice), byref(inspectable))
        self.wrt_device = inspectable.QueryInterface(IDirect3DDevice)

        interop = _factory("Windows.Graphics.Capture.GraphicsCaptureItem", IGraphicsCaptureItemInterop)
        self.item = POINTER(IGraphicsCaptureItem)()
        interop.CreateForWindow(hwnd, byref(IGraphicsCaptureItem._iid_), byref(self.item))
        size = SizeInt32()
        self.item.get_Size(byref(size))
        self.pool_size = (size.Width, size.Height)
        statics = _factory("Windows.Graphics.Capture.Direct3D11CaptureFramePool", IDirect3D11CaptureFramePoolStatics2)
        self.pool = POINTER(IDirect3D11CaptureFramePool)()
        statics.CreateFreeThreaded(self.wrt_device, B8G8R8A8, POOL_SIZE, size, byref(self.pool))
        self.session = POINTER(IGraphicsCaptureSession)()
        self.pool.CreateCaptureSession(self.item, byref(self.session))
        self._set(IGraphicsCaptureSession2, "put_IsCursorCaptureEnabled", 0, "鼠标")
        self._set(IGraphicsCaptureSession3, "put_IsBorderRequired", 0, "黄框")  # 失败了也可能关掉了（ffmpeg 的注释）
        if min_update_ms and (windows_build() if build is None else build) >= INTERVAL_BUILD:
            self._set(IGraphicsCaptureSession5, "put_MinUpdateInterval", int(min_update_ms * 10000), "限频")
        self.session.StartCapture()
        self.staging, self.staging_size = None, None
        self.width, self.height = self._client_size() or self.pool_size

    def _set(self, interface, method, value, label):
        try:
            getattr(self.session.QueryInterface(interface), method)(value)
        except (comtypes.COMError, OSError) as e:
            self.notes.append(f"{label}没设上（{e}）")

    def _client_size(self):
        with game_window.physical_pixels():
            inner = game_window.client_rect(self.hwnd)
        return None if inner is None else (inner[2] - inner[0], inner[3] - inner[1])

    def _take(self):
        frame = POINTER(IDirect3D11CaptureFrame)()
        self.pool.TryGetNextFrame(byref(frame))
        return frame if frame else None

    @staticmethod
    def _close(frame):
        frame.QueryInterface(IClosable).Close()  # 马上还给帧池（不等 Python 回收）

    def grab(self, new_frame_only=True):
        """new_frame_only 只为和 dxcam 一样的用法：没有新画面时总是给 None（沿用上一张由 capture.FreshFrames 做）。"""
        if not _user32.IsWindow(self.hwnd):
            raise WindowGone("Apex 的窗口没了")
        if _user32.IsIconic(self.hwnd):  # 最小化了：帧池里可能还有一张没用的，不要
            while (frame := self._take()) is not None:
                self._close(frame)
            return None
        latest = None
        while (frame := self._take()) is not None:  # 排着的只留最新的
            if latest is not None:
                self._close(latest)
            latest = frame
        if latest is None:
            return None
        if self.fresh_wait:  # 空出了一格：游戏一直在画的话，很快就有更新的一张
            end = time.perf_counter() + self.fresh_wait
            while time.perf_counter() < end:
                frame = self._take()
                if frame is not None:
                    self._close(latest)
                    latest = frame
                    break
                time.sleep(0.003)
        try:
            return self._copy(latest)
        finally:
            self._close(latest)

    def _copy(self, frame):
        d3d = self._d3d
        content = SizeInt32()
        frame.get_ContentSize(byref(content))
        surface = POINTER(IDirect3DSurface)()
        frame.get_Surface(byref(surface))
        texture = POINTER(d3d.ID3D11Texture2D)()
        surface.QueryInterface(IDirect3DDxgiInterfaceAccess).GetInterface(byref(d3d.ID3D11Texture2D._iid_), byref(texture))
        desc = d3d.D3D11_TEXTURE2D_DESC()
        texture.GetDesc(byref(desc))
        if self.staging_size != (desc.Width, desc.Height):  # 拷到内存用的那张，跟着大小换
            staging = d3d.D3D11_TEXTURE2D_DESC()
            ctypes.memmove(byref(staging), byref(desc), ctypes.sizeof(desc))
            staging.Usage, staging.CPUAccessFlags = d3d.D3D11_USAGE_STAGING, d3d.D3D11_CPU_ACCESS_READ
            staging.BindFlags = staging.MiscFlags = 0
            staging.MipLevels = staging.ArraySize = 1
            self.staging = POINTER(d3d.ID3D11Texture2D)()
            self.device.CreateTexture2D(byref(staging), None, byref(self.staging))
            self.staging_size = (desc.Width, desc.Height)
        self.context.CopyResource(self.staging, texture)
        if (content.Width, content.Height) != self.pool_size:  # 窗口大小变了（改分辨率、改显示模式）：帧池按新大小重建
            self.pool.Recreate(self.wrt_device, B8G8R8A8, POOL_SIZE, content)
            self.pool_size = (content.Width, content.Height)
        cw, ch = min(content.Width, desc.Width), min(content.Height, desc.Height)
        with game_window.physical_pixels():
            left, top, w, h = client_box(_window_bounds(self.hwnd), game_window.client_rect(self.hwnd), (cw, ch))
        surf = self.staging.QueryInterface(d3d.IDXGISurface)
        rect = d3d.DXGI_MAPPED_RECT()
        surf.Map(byref(rect), 1)  # 1 = 读；会等显卡拷完
        try:
            rows = np.ctypeslib.as_array(rect.pBits, shape=(desc.Height, rect.Pitch))
            bgra = rows[top:top + h, left * 4:(left + w) * 4].reshape(h, w, 4)
            out = cv2.cvtColor(bgra, cv2.COLOR_BGRA2BGR)  # 新数组，Unmap 以后照样能用
        finally:
            surf.Unmap()
        self.width, self.height = w, h
        return out

    def release(self):
        for obj in (self.session, self.pool):
            if obj:
                try:
                    obj.QueryInterface(IClosable).Close()
                except (comtypes.COMError, OSError, ValueError):
                    pass
        self.session = self.pool = self.item = self.staging = None


def game_window_handle():
    """Apex 的窗口句柄（它最大的那个看得见的顶层窗口），游戏没开、窗口还没出来返回 None。不打开游戏进程（原则 1）。"""
    return find_window(game_window.game_pid())


def _game_in_front():
    try:
        return game_window.game_in_front()
    except OSError:
        return None


class GameCamera:
    """记录程序用的截屏对象，按设置页的截屏方式（prefer() 给 SCREEN / WINDOW）：
    - SCREEN（默认）：截整个主显示器（capture.open_camera：dxcam，再不行 mss）
    - WINDOW：能只抓 Apex 的窗口就只抓窗口，不能就截整个主显示器
    记录中途改了设置：每隔 CHECK_SECONDS 看一眼，几秒内换过去（日志写一行）。
    用法和 capture.open_camera 给的一样（width、height、grab、release），外加：
    method（"wgc" / "dxcam" / "mss"）、label（日志里怎么写这种截法）、reset(为什么)、summary()。
    log：写日志；restart：同 capture.open_camera（第一次截整个屏幕时 dxcam 建不起来、刚设成「节能」→ 抛出 NeedRestart）。
    prefer、find_window、in_front、clock、build、open_window、open_screen：测试换成假的。"""

    CHECK_SECONDS = 5  # 每隔几秒看一眼设置和 Apex 的窗口：截屏方式改了；只抓窗口时窗口换了、没了、出来了
    NO_FRAME_SECONDS = 20  # 只抓窗口时，Apex 在前台、却这么久没有一张像样的新画面（没有新画面或全黑）：这次记录不再用
    MAX_FAILURES = 3  # 只抓窗口出错这么多次：这次记录不再用
    SCREEN_ERROR_SECONDS = 5  # 截整个屏幕时 dxcam 这么久每张都出错：先重建一次，还是这样就这次记录改用 mss

    def __init__(self, log, restart=True, prefer=None, find_window=None, in_front=None, clock=time.monotonic,
                 build=None, open_window=None, open_screen=None, open_mss=None):
        self.log, self.restart, self.clock = log, restart, clock
        self.prefer = prefer or choice
        self.find_window = find_window or game_window_handle
        self.in_front = in_front or _game_in_front
        self.open_window = open_window or WgcWindowCamera
        self.open_screen = open_screen or capture.open_camera
        self.open_mss = open_mss or capture.MssCamera
        self.screen_error_since = None  # 截整个屏幕从这一刻起每张都出错（clock()）；截到一张就清掉
        self.dxcam_rebuilt = False  # 这次记录里因为一直出错重建过 dxcam
        self.dxcam_broken = None  # dxcam 重建以后还是一直出错的原因：这次记录截整个屏幕改用 mss
        ok, why = supported(build)
        self.unsupported = None if ok else why  # 这台电脑不能只抓窗口的原因（Windows 10 等）
        self.blocked = self.unsupported  # 这次记录不用只抓窗口的原因（还有出错太多、一直没画面）
        self.wgc = self.hwnd = self.screen = None
        self.screen_method = None
        self.starting = True  # 还在建：只有这时截整个屏幕可以要求新开记录程序（capture.NeedRestart），记录中途不行
        self.failures = self.fallbacks = 0
        self.last_good = None  # 只抓窗口时最近一张像样的新画面（不是空、不是全黑）的时刻
        self.dark = None  # 刚交出去的那张是不是全黑（算过一次就留着，capture.FreshFrames 直接用，不再扫第二遍）
        self.front_since = self.next_front_check = None  # 没有像样的画面时：Apex 从什么时候起一直在前台
        self.used = set()  # 这次记录用过哪些截法（"本次记录"一行写）
        self.want = DEFAULT
        self.want = self._ask()  # 设置页选的截屏方式
        self.next_check = clock() + self.CHECK_SECONDS
        if self.want == WINDOW:
            self._find()
            if self.wgc is None and self.screen is None:
                self._open_screen()
                self.log(f"截屏：没有只抓 Apex 的窗口（{self.blocked or '还没找到 Apex 的窗口，过几秒再找'}），截整个主显示器")
        else:
            self._open_screen()
            self.log(f"截屏：截整个主显示器（{self.screen_method}；设置页的截屏方式是\"截整个屏幕\"）")
        self.starting = False

    def _ask(self):
        """设置页现在选的截屏方式；读设置出错时照旧。"""
        try:
            value = self.prefer()
        except Exception:  # noqa: BLE001 读设置出什么错都不能让截屏停下
            return self.want
        return value if value in CHOICES else DEFAULT

    def _apply_choice(self):
        """记录中途设置页改了截屏方式：换过去，写一行日志。"""
        want = self._ask()
        if want == self.want:
            return
        self.want = want
        if want == SCREEN:
            self._close_wgc()
            self._open_screen()
            self.log(f"截屏：设置页改成了\"截整个屏幕\"，换成截整个主显示器（{self.screen_method}）")
            return
        if self.unsupported:
            self.log(f"截屏：设置页改成了\"只抓 Apex 的窗口\"，但 {self.unsupported}，照旧截整个主显示器")
            return
        self.blocked, self.failures = None, 0  # 玩家自己选的：这次记录里出过错、退回过也再试
        self.log("截屏：设置页改成了\"只抓 Apex 的窗口\"")
        self._find()
        if self.wgc is None and not self.failures:
            self.log("截屏：还没找到 Apex 的窗口，先照旧截整个主显示器，过几秒再找")

    # ---------- 现在用的是哪种 ----------

    @property
    def method(self):
        return "wgc" if self.wgc is not None else self.screen_method

    @property
    def label(self):
        return "只抓 Apex 的窗口" if self.wgc is not None else self.screen_method

    @property
    def width(self):
        return (self.wgc or self.screen).width

    @property
    def height(self):
        return (self.wgc or self.screen).height

    def summary(self):
        names = {"wgc": "只抓 Apex 的窗口", "dxcam": "dxcam", "mss": "mss"}
        used = "、".join(names[m] for m in ("wgc", "dxcam", "mss") if m in self.used)
        return (f"截屏用了 {used}" + (f"（只抓窗口退回截整个屏幕 {self.fallbacks} 次）" if self.fallbacks else "")
                + ("（dxcam 一直出错，中途改用 mss）" if self.dxcam_broken else ""))

    # ---------- 打开、关掉 ----------

    def _open_screen(self):
        if self.screen is None:
            if self.dxcam_broken:  # dxcam 重建过还是一直出错：这次记录截整个屏幕只用 mss
                self.screen, self.screen_method = self.open_mss(), "mss"
            else:
                self.screen, notes = self.open_screen(log=self.log, restart=self.restart and self.starting)
                self.screen_method = notes["截法"]
        self.used.add(self.screen_method)

    def _close_screen(self):
        if self.screen is not None:
            try:
                self.screen.release()
            except Exception:  # noqa: BLE001 坏掉的 dxcam 关的时候也可能出错：不要紧，照样换新的
                pass
            self.screen = None
        self.screen_error_since = None

    def _open_wgc(self, hwnd):
        try:
            camera = self.open_window(hwnd)
        except Exception as e:  # noqa: BLE001 WinRT、显卡出什么错都退回截整个屏幕
            self._failed(f"建不起来（{type(e).__name__}: {e}）")
            return
        self.wgc, self.hwnd = camera, hwnd
        self.last_good, self.front_since, self.next_front_check = self.clock(), None, None
        self.used.add("wgc")
        notes = "；".join(getattr(camera, "notes", []))
        self.log(f"截屏：只抓 Apex 的窗口（Windows Graphics Capture，游戏画面 {camera.width}×{camera.height}"
                 f"{'；' + notes if notes else ''}）")
        self._close_screen()  # 截整个屏幕的那个用不着了，还给系统

    def _close_wgc(self):
        if self.wgc is not None:
            try:
                self.wgc.release()
            except Exception:  # noqa: BLE001 关的时候出错不要紧
                pass
            self.wgc = self.hwnd = None

    def _failed(self, why, give_up=False):
        """只抓窗口不行了：退回截整个屏幕，写日志；出错太多次或 give_up 时这次记录不再用。"""
        had = self.wgc is not None
        self._close_wgc()
        self.failures += 1
        if give_up or self.failures >= self.MAX_FAILURES:
            self.blocked = why
        if had:
            self.fallbacks += 1
        self._open_screen()
        more = "，这次记录不再用只抓窗口" if self.blocked else "，过几秒再试"
        self.log(f"截屏：只抓 Apex 的窗口{why}，改成截整个主显示器（{self.screen_method}）{more}")

    def _find(self):
        """看一眼 Apex 的窗口：没在只抓窗口、窗口出来了 → 换成只抓窗口；窗口换了 → 跟着换；窗口没了 → 截整个屏幕。"""
        if self.blocked:
            return
        try:
            hwnd = self.find_window()
        except Exception:  # noqa: BLE001 列进程、找窗口出错：这次先不换，过几秒再找（不能让每一张都报截屏出错）
            return
        if self.wgc is not None:
            if hwnd == self.hwnd:
                return
            self._close_wgc()
            if hwnd is None:
                self._open_screen()
                self.log(f"截屏：Apex 的窗口没了，先截整个主显示器（{self.screen_method}），过几秒再找")
                return
        if hwnd is not None:
            self._open_wgc(hwnd)

    def reset(self, why):
        """截到的好像不是游戏画面（记录程序很久没看到游戏，见 live_collect.NoGameWatch）：重新建一次截屏对象。"""
        if self.wgc is not None:
            self._close_wgc()
            self.log(f"截屏：{why}，重新找 Apex 的窗口、重新开始只抓窗口")
            self._find()
            if self.wgc is None:
                self._open_screen()
            return
        self._close_screen()
        self.log(f"截屏：{why}，重新建截屏对象")
        if self.want == WINDOW:
            self._find()
        if self.wgc is None:
            self._open_screen()

    # ---------- 截一张 ----------

    def grab(self, new_frame_only=True):
        now = self.clock()
        if now >= self.next_check:
            self.next_check = now + self.CHECK_SECONDS
            self._apply_choice()
            if self.want == WINDOW:
                self._find()
        if self.wgc is not None:
            try:
                frame = self.wgc.grab(new_frame_only=True)
            except WindowGone:
                self._close_wgc()
                self._find()
                if self.wgc is not None:  # 换了个窗口：下一张再截
                    return None
                self._open_screen()
                self.log(f"截屏：Apex 的窗口没了，先截整个主显示器（{self.screen_method}），过几秒再找")
            except Exception as e:  # noqa: BLE001 显卡重置等：退回截整个屏幕
                self._failed(f"出错（{type(e).__name__}: {e}）")
            else:
                # 全黑只算一次，留着给 capture.FreshFrames（同一张图不用扫两遍）
                self.dark = None if frame is None else capture.is_black(frame)
                if frame is not None and not self.dark:
                    self.last_good, self.front_since = now, None
                elif self._stuck(now):
                    self._failed(f"已经 {self.NO_FRAME_SECONDS} 秒没截到画面（Apex 一直在前台，可能是独占全屏）",
                                 give_up=True)
                    return self._grab_screen(now, new_frame_only)
                return frame
        if self.screen is None:
            self._open_screen()
        return self._grab_screen(now, new_frame_only)

    def _grab_screen(self, now, new_frame_only):
        """截整个屏幕截一张。出错照旧抛出（记录程序写"截屏出错，跳过"）；dxcam 连续 SCREEN_ERROR_SECONDS 秒每张都出错时
        先重建一次，重建以后还是这样就这次记录改用 mss（见文件开头）。mss 出错（锁屏时 BitBlt 失败等）不换：没有更好的了。"""
        self.dark = None  # 这张是全屏截的：没算过全黑，让 capture.FreshFrames 自己算
        try:
            frame = self.screen.grab(new_frame_only=new_frame_only)
        except Exception as e:
            self._screen_error(now, e)
            raise
        self.screen_error_since = None
        return frame

    def _screen_error(self, now, error):
        if self.screen_method != "dxcam":
            return
        if self.screen_error_since is None:
            self.screen_error_since = now
            return
        if now - self.screen_error_since < self.SCREEN_ERROR_SECONDS:
            return
        why = f"{type(error).__name__}: {error}"
        seconds = self.SCREEN_ERROR_SECONDS
        self._close_screen()
        if not self.dxcam_rebuilt:
            self.dxcam_rebuilt = True
            self.log(f"截屏：dxcam 连续 {seconds} 秒每张都出错（{why}），重新建截屏对象")
            self._open_screen()  # dxcam 建不起来时 capture.open_camera 自己换 mss，日志写"dxcam 用不了……改用 mss"
            return
        self.dxcam_broken = why
        self._open_screen()
        self.log(f"截屏：dxcam 重建以后还是连续 {seconds} 秒每张都出错（{why}），这次记录改用 mss"
                 "（Windows 自带的截屏，每张多花一点 CPU）")

    def _stuck(self, now):
        """只抓窗口时没有像样的画面：Apex 一直在前台已经 NO_FRAME_SECONDS 秒了吗。切出去、最小化时不算
        （那时本来就没有新画面）。问一次前台要列一遍进程，所以最多每 CHECK_SECONDS 秒问一次。"""
        if now - self.last_good < self.NO_FRAME_SECONDS / 2:
            return False
        if self.next_front_check is None or now >= self.next_front_check:
            self.next_front_check = now + self.CHECK_SECONDS
            if self.in_front() is True:
                self.front_since = self.front_since or now
            else:
                self.front_since = None
        return (self.front_since is not None and now - self.front_since >= self.NO_FRAME_SECONDS
                and now - self.last_good >= self.NO_FRAME_SECONDS)

    def release(self):
        self._close_wgc()
        self._close_screen()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    hwnd = game_window_handle()
    where = "Apex 的窗口"
    if hwnd is None:
        hwnd, where = _user32.GetForegroundWindow(), "前台窗口（Apex 没开）"
    ok, why = supported()
    print(f"抓{where}：句柄 {hwnd}；这台电脑{'能' if ok else '不能'}只抓窗口{'' if ok else '：' + why}")
    cam = WgcWindowCamera(hwnd)
    frame = None
    t0 = time.perf_counter()
    for _ in range(20):
        frame = cam.grab()
        if frame is not None:
            break
        time.sleep(0.05)
    took = (time.perf_counter() - t0) * 1000
    print(f"截到 {None if frame is None else frame.shape}，用时 {took:.0f} 毫秒；没设上的：{cam.notes or '无'}")
    cam.release()


if __name__ == "__main__":
    main()
