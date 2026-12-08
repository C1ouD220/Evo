"""整台电脑现在的负担：还剩多少内存、显存用了多少、各块显卡忙不忙，Apex 和内置 OBS 各占多少。写进日志，
查玩家说的"开了录像游戏卡"用（2026-12-07 用户同意加的：卡顿资料包里没有游戏同期的内存、显存、显卡占用，定位不了）。

只读 Windows 自己记的数，不打开任何进程、不碰游戏（原则 1）：
- 内存：GlobalMemoryStatusEx（任务管理器"内存"页的"可用""已提交"）
- 显卡：Windows 的性能计数器（PDH），任务管理器"性能 → GPU"页、"进程"页的 GPU 一列读的就是这几项：
  "GPU Adapter Memory"（每块显卡的专用显存、共享内存用了多少）、"GPU Engine"（每个进程在每块显卡的每个引擎上
  占了百分之几：3D、视频编码……，按进程号分开）。占用是两次读之间的平均，所以要先读一次，下一次才有
- Apex、内置 OBS 的 CPU、内存：process_info.snapshot（和总览页「Evo 占用」同一个来源）

记录程序每 5 分钟问一次（live_collect.Usage）、开录时问一次（obs_engine）。哪一项读不到就不写那一项；
出了想不到的错只返回空，不影响记录和录像。

对局中内存或显存连着两次（10 分钟里）都快满了，在消息中心记一条，告诉玩家怎么办（FullAlert，2026-12-07 用户要的：
"每次内存或者显存都接近爆炸，在消息通知提醒用户"）。只记在本机的消息中心，不弹窗（打游戏时不打扰），一天每种最多一条。
"""

import ctypes
import os
import re
import time
from ctypes import wintypes

import process_info

GAME_NAMES = ("r5apex_dx12.exe", "r5apex.exe")
OBS_NAME = "obs64.exe"
ENGINE_NAMES = (("3D", "3D"), ("VideoEncode", "视频编码"), ("Compute", "计算"))  # 写进日志的几种引擎（Cuda 算进"计算"）
SHOW_BYTES = 64 * 2**20  # 显卡用的显存 + 共享内存不到这么多、引擎也闲着：不写它（软件模拟的、虚拟显示器的）
GB = 2**30
LOW_MEMORY = 1 * GB  # 可用内存不到 1 GB：算"内存快用完了"（Windows 要把东西挪进页面文件，游戏会卡）
FULL_VRAM = 0.95  # 专用显存用了 95% 以上：算"显存快用完了"（再多就挤进共享内存，游戏会卡）
ALERT_AFTER = 2  # 对局中连着几次（每 5 分钟一次）都快满才提醒：偶尔一下不算

PDH_FMT_DOUBLE, PDH_FMT_NOCAP100 = 0x00000200, 0x00008000
PDH_MORE_DATA = 0x800007D2
PDH_CSTATUS_VALID_DATA, PDH_CSTATUS_NEW_DATA = 0, 1
MEMORY_COUNTERS = (r"\GPU Adapter Memory(*)\Dedicated Usage", r"\GPU Adapter Memory(*)\Shared Usage")
ENGINE_COUNTER = r"\GPU Engine(*)\Utilization Percentage"
_LUID = re.compile(r"luid_0x([0-9a-f]+)_0x([0-9a-f]+)", re.I)
_ENGINE = re.compile(r"pid_(\d+)_luid_0x([0-9a-f]+)_0x([0-9a-f]+)_phys_\d+_eng_(\d+)_engtype_(.*)$", re.I)


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


class _VALUE(ctypes.Structure):
    _fields_ = [("CStatus", wintypes.DWORD), ("doubleValue", ctypes.c_double)]  # 联合体里只用 double（前面对齐空 4 字节）


class _ITEM(ctypes.Structure):
    _fields_ = [("szName", wintypes.LPWSTR), ("FmtValue", _VALUE)]


def memory():
    """整台电脑的内存（字节）：{"avail": 可用, "total": 一共, "commit": 已提交, "limit": 提交上限（内存 + 页面文件）}；
    读不到返回 None。可用很少、已提交接近上限时，Windows 要把东西挪到页面文件里，游戏会卡。"""
    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(status)
    try:
        if not ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
    except (OSError, AttributeError):
        return None
    return {"avail": status.ullAvailPhys, "total": status.ullTotalPhys,
            "commit": status.ullTotalPageFile - status.ullAvailPageFile, "limit": status.ullTotalPageFile}


def luid_of(name):
    """性能计数器实例名里的 LUID（"luid_0x00000000_0x0000D1B5_phys_0" → 0xD1B5），和 DXGI 读成 c_int64 的一样。"""
    m = _LUID.search(name or "")
    return (int(m.group(1), 16) << 32) | int(m.group(2), 16) if m else None


def engine_kind(engtype):
    """"3D" / "VideoEncode" / "Compute"（Compute_0、Cuda 都算），别的引擎（复制、视频解码……）返回 None。"""
    t = (engtype or "").strip().lower()
    if t == "3d":
        return "3D"
    if t.replace(" ", "") == "videoencode":
        return "VideoEncode"
    if t.startswith("compute") or t == "cuda":
        return "Compute"
    return None


def sum_engines(items):
    """GPU Engine 计数器的 [(实例名, 百分比)] → ({LUID: {引擎: %}}, {进程号: {引擎: %}})。
    和任务管理器一样：同一块显卡的同一个引擎，各进程加起来；一块显卡同一种有几个引擎时取最忙的那个；最多 100。"""
    per_engine, per_pid = {}, {}
    for name, value in items:
        m = _ENGINE.search(name or "")
        kind = engine_kind(m.group(5)) if m else None
        if kind is None or value is None or value < 0:
            continue
        pid, luid, index = int(m.group(1)), (int(m.group(2), 16) << 32) | int(m.group(3), 16), int(m.group(4))
        key = (luid, index, kind)
        per_engine[key] = per_engine.get(key, 0.0) + value
        mine = per_pid.setdefault(pid, {})
        mine[kind] = mine.get(kind, 0.0) + value
    by_gpu = {}
    for (luid, _, kind), value in per_engine.items():
        engines = by_gpu.setdefault(luid, {})
        engines[kind] = min(100.0, max(engines.get(kind, 0.0), value))
    for engines in per_pid.values():
        for kind in engines:
            engines[kind] = min(100.0, engines[kind])
    return by_gpu, per_pid


class GpuCounters:
    """读显卡的性能计数器（PDH）。engines=False 时只读显存（开录时一次就够）；True 时也读各引擎的占用，
    第一次 read 只是起个头（占用要两次之间才算得出来），以后每次 read 是上次到这次的平均。
    读不到（Windows 10 1709 以前没有这几项、计数器坏了）时 read 返回 None，以后也不再试。"""

    def __init__(self, engines=True):
        self.engines = engines
        self.query = None
        self.counters = {}
        self.broken = False
        self.primed = False  # 引擎占用读过一次了（下一次才有平均）

    def _open(self):
        pdh = ctypes.WinDLL("pdh")
        pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        pdh.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p,
                                              ctypes.POINTER(ctypes.c_void_p)]
        pdh.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        pdh.PdhGetFormattedCounterArrayW.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                                     ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        pdh.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        for f in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData", "PdhGetFormattedCounterArrayW",
                  "PdhCloseQuery"):
            getattr(pdh, f).restype = wintypes.DWORD
        query = ctypes.c_void_p()
        if pdh.PdhOpenQueryW(None, None, ctypes.byref(query)) != 0:
            raise OSError("PdhOpenQuery")
        self.pdh, self.query = pdh, query
        paths = MEMORY_COUNTERS + ((ENGINE_COUNTER,) if self.engines else ())
        for path in paths:
            counter = ctypes.c_void_p()
            if pdh.PdhAddEnglishCounterW(query, path, None, ctypes.byref(counter)) == 0:
                self.counters[path] = counter
        if MEMORY_COUNTERS[0] not in self.counters:
            raise OSError("这台电脑没有显卡的性能计数器")

    def _values(self, path):
        counter = self.counters.get(path)
        if counter is None:
            return []
        size, count = wintypes.DWORD(0), wintypes.DWORD(0)
        flags = PDH_FMT_DOUBLE | PDH_FMT_NOCAP100
        status = self.pdh.PdhGetFormattedCounterArrayW(counter, flags, ctypes.byref(size), ctypes.byref(count), None)
        if status != PDH_MORE_DATA or not size.value:
            return []
        buffer = ctypes.create_string_buffer(size.value)
        if self.pdh.PdhGetFormattedCounterArrayW(counter, flags, ctypes.byref(size), ctypes.byref(count), buffer) != 0:
            return []
        items = ctypes.cast(buffer, ctypes.POINTER(_ITEM))
        out = []
        for i in range(count.value):
            item = items[i]
            if item.FmtValue.CStatus in (PDH_CSTATUS_VALID_DATA, PDH_CSTATUS_NEW_DATA):
                out.append((item.szName, item.FmtValue.doubleValue))
        return out

    def read(self):
        """{"gpus": {LUID: {"dedicated": 字节, "shared": 字节, "engines": {引擎: %}}}, "pids": {进程号: {引擎: %}}}；
        还没有平均占用时 engines、pids 是空的。读不到返回 None。"""
        if self.broken:
            return None
        try:
            if self.query is None:
                self._open()
            if self.pdh.PdhCollectQueryData(self.query) != 0:
                return None
            gpus = {}
            for path, key in zip(MEMORY_COUNTERS, ("dedicated", "shared")):
                for name, value in self._values(path):
                    luid = luid_of(name)
                    if luid is not None:
                        one = gpus.setdefault(luid, {"dedicated": 0, "shared": 0, "engines": {}})
                        one[key] += int(value)
            pids = {}
            if self.engines and self.primed:
                by_gpu, pids = sum_engines(self._values(ENGINE_COUNTER))
                for luid, engines in by_gpu.items():
                    gpus.setdefault(luid, {"dedicated": 0, "shared": 0, "engines": {}})["engines"] = engines
            self.primed = True
            return {"gpus": gpus, "pids": pids}
        except Exception:  # noqa: BLE001  读计数器出了想不到的错：以后不再读，日志里少写这几项
            self.close()
            self.broken = True
            return None

    def close(self):
        if self.query is not None:
            try:
                self.pdh.PdhCloseQuery(self.query)
            except Exception:  # noqa: BLE001
                pass
            self.query = None


def gpu_names():
    """{LUID: (显卡名字, 专用显存字节)}，DXGI 列的（obs_engine.adapters）；读不到返回 {}。"""
    try:
        import obs_engine  # 用的时候再导入：obs_engine 开录时也用本文件
        return {item[4]: (item[1].strip(), item[6] if len(item) > 6 else 0) for item in obs_engine.adapters()}
    except Exception:  # noqa: BLE001
        return {}


def _gb(value):
    return f"{value / GB:.1f}"


def _engines_text(engines):
    return "，".join(f"{label} {engines[kind]:.0f}%" for kind, label in ENGINE_NAMES if engines.get(kind, 0) >= 0.5)


def memory_text(mem):
    if not mem:
        return ""
    return (f"可用内存 {_gb(mem['avail'])} GB（共 {_gb(mem['total'])} GB），"
            f"已提交 {_gb(mem['commit'])} / {_gb(mem['limit'])} GB")


def gpus_text(gpus, names):
    """每块在用的显卡一段："NVIDIA GeForce RTX 5060 Laptop GPU：显存 6.1 / 8.0 GB，共享内存 0.3 GB，3D 92%，视频编码 12%"。"""
    parts = []
    for luid, one in sorted(gpus.items(), key=lambda kv: -kv[1]["dedicated"]):
        busy = _engines_text(one["engines"])
        if one["dedicated"] + one["shared"] < SHOW_BYTES and not busy:
            continue
        name, total = names.get(luid, (f"显卡 {luid:#x}", 0))
        bits = [f"显存 {_gb(one['dedicated'])}" + (f" / {_gb(total)} GB" if total >= SHOW_BYTES else " GB")]
        if one["shared"] >= SHOW_BYTES:
            bits.append(f"共享内存 {_gb(one['shared'])} GB")
        if busy:
            bits.append(busy)
        parts.append(f"{name}：" + "，".join(bits))
    return "；".join(parts)


def pressure(mem, gpus, names):
    """这一刻哪样快满了：{"memory": 可用字节} 和/或 {"vram": (显卡名字, 用了的字节, 一共的字节)}，都没满是 {}。
    显存只看自己有 1 GB 以上专用显存的显卡（核显的专用显存只有一两百 MB，本来就用共享内存）；几块都满时写用得最多的那块。"""
    full = {}
    if mem and mem["avail"] < LOW_MEMORY:
        full["memory"] = mem["avail"]
    for luid, one in sorted((gpus or {}).items(), key=lambda kv: kv[1]["dedicated"]):
        name, total = names.get(luid, ("", 0))
        if total >= GB and one["dedicated"] >= total * FULL_VRAM:
            full["vram"] = (name, one["dedicated"], total)
    return full


def alert_text(kind, value, recording):
    """消息中心那一条的（标题, 正文）。recording：这时内置 OBS 在录（建议里多一句录像的）。"""
    tail = "；还卡的话把录像画质调低，或者先关掉录像。" if recording else "。"
    if kind == "memory":
        return ("对局中内存快用完了",
                f"打游戏时电脑只剩 {value / GB:.1f} GB 可用内存，游戏可能会卡。关掉不用的程序（浏览器、视频、直播软件）" + tail)
    name, used, total = value
    return ("对局中显存快用完了",
            f"打游戏时{f' {name} ' if name else '显卡'}的显存用了 {_gb(used)} / {_gb(total)} GB，游戏可能会卡。把游戏的画质设置调低一档" + tail)


class FullAlert:
    """对局中内存或显存连着 ALERT_AFTER 次都快满时，在消息中心记一条（每种一天最多一条：key 带日期）。
    只算对局中的那几次（大厅、准备时不算）；不满的一次、离开对局都重新数。add 默认是 messages.add（测试时换掉）。"""

    def __init__(self, add=None, today=None):
        self.add = add
        self.today = today or (lambda: time.strftime("%Y-%m-%d"))
        self.streak = {"memory": 0, "vram": 0}

    def check(self, full, in_match, recording):
        """每 5 分钟一次（live_collect.Usage）：返回这次记进消息中心的 ["memory" / "vram"]。"""
        if not in_match:
            self.streak = dict.fromkeys(self.streak, 0)
            return []
        sent = []
        for kind in self.streak:
            if kind not in full:
                self.streak[kind] = 0
                continue
            self.streak[kind] += 1
            if self.streak[kind] != ALERT_AFTER:
                continue  # 一直满着也只在数到 ALERT_AFTER 那次记一条
            title, body = alert_text(kind, full[kind], recording)
            add = self.add
            if add is None:
                import messages  # 用的时候再导入（obs_engine 开录时也导入本文件）
                add = messages.add
            link = "/settings#h-video" if recording else None
            if add("pc", title, body, link=link, key=f"pc:{kind}:{self.today()}"):
                sent.append(kind)
        return sent


def snapshot_text(gpu=None):
    """开录时那一句："可用内存 …；NVIDIA …：显存 …"（这一刻的，没有占用的平均）。读不到的项不写。"""
    gpu = gpu or GpuCounters(engines=False)
    try:
        read = gpu.read()
    finally:
        gpu.close()
    return "；".join(t for t in (memory_text(memory()), gpus_text(read["gpus"], gpu_names()) if read else "") if t)


class Watch:
    """每 5 分钟日志里那一行"电脑："（live_collect.Usage）：内存、显存这一刻的，显卡占用、Apex 和内置 OBS 的
    CPU 是上次到这次的平均。内置 OBS 认的是本进程启动的 obs64.exe（玩家自己开的 OBS 不算）。"""

    def __init__(self, root=None, clock=time.monotonic, snap=process_info.snapshot, gpu=None, names=gpu_names,
                 mem=memory):
        self.root = os.getpid() if root is None else root
        self.clock, self.snap, self.names, self.mem = clock, snap, names, mem
        self.gpu = gpu if gpu is not None else GpuCounters()
        self.cpu = {}  # 上次的 {进程号: CPU 秒}
        self.at = None
        self._names = None
        self.broken = False
        self.full = {}  # 这一次哪样快满了（pressure），FullAlert 用
        self.recording = False  # 这一次内置 OBS 在不在

    def start(self):
        """先读一次（显卡占用、CPU 要两次之间才有平均）。"""
        self.text()

    def _who(self, procs):
        mine = process_info.descendants(procs, self.root)
        game = [p for p in procs.values() if p.name in GAME_NAMES]
        obs = [procs[pid] for pid in mine if procs[pid].name == OBS_NAME]
        return game, obs

    def _proc_text(self, label, found, pids, seconds):
        if not found:
            return ""
        bits = []
        if seconds:
            used = sum(max(0.0, p.cpu - self.cpu.get(p.pid, 0.0)) for p in found)
            bits.append(f"CPU {used / seconds * 100:.0f}% 个核")
        memory_mb = sum(p.memory for p in found)
        bits.append(f"内存 {memory_mb / 1024:.1f} GB" if memory_mb >= 1024 else f"内存 {memory_mb:.0f} MB")
        engines = {}
        for p in found:
            for kind, value in pids.get(p.pid, {}).items():
                engines[kind] = min(100.0, engines.get(kind, 0.0) + value)
        busy = _engines_text(engines)
        if busy:
            bits.append("显卡 " + busy)
        return f"{label}：" + "，".join(bits)

    def text(self):
        """"电脑：可用内存 …；NVIDIA …：显存 …，3D …；Apex：CPU …，内存 …，显卡 3D …；内置 OBS：…"；出错返回 ""。"""
        if self.broken:
            return ""
        try:
            now = self.clock()
            seconds = now - self.at if self.at is not None else None
            read = self.gpu.read()
            procs = self.snap()
            game, obs = self._who(procs)
            if read and self._names is None:
                self._names = self.names()
            pids = read["pids"] if read else {}
            mem = self.mem()
            self.full = pressure(mem, read["gpus"] if read else {}, self._names or {})
            self.recording = bool(obs)
            parts = [memory_text(mem), gpus_text(read["gpus"], self._names or {}) if read else "",
                     self._proc_text("Apex", game, pids, seconds), self._proc_text("内置 OBS", obs, pids, seconds)]
            self.cpu = {p.pid: p.cpu for p in game + obs}
            self.at = now
            parts = [p for p in parts if p]
            return ("电脑：" + "；".join(parts)) if parts else ""
        except Exception:  # noqa: BLE001  量电脑负担出错不能影响记录：以后不再写这一行
            self.broken = True
            self.full = {}
            self.gpu.close()
            return ""
