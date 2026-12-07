"""电脑负担（system_load.py：可用内存、显存、显卡占用、Apex 和内置 OBS 的占用，写进日志查"开录像卡"用，2026-12-07）。
不用截图，不开浏览器、不开 OBS。

- 内存：真的读一次，数对得上（可用比一共少、已提交不超过上限）
- 显卡性能计数器：实例名里的 LUID、引擎种类（3D、视频编码、计算；复制、解码不算）；各进程加起来、同种引擎取最忙的、最多 100%
- 真的读一次显卡计数器：读得到时显存是数、第一次没有占用、第二次才有；读不到（老 Windows）返回 None 不报错
- 写成一句话：显存 / 一共、共享内存、在忙的引擎；没怎么用的显卡（虚拟显示器、软件模拟的）不写
- 每 5 分钟那一行（Watch）：第一次没有 CPU；内置 OBS 只认本进程启动的（玩家自己开的 OBS 不算）；Apex 按名字认；
  CPU 是两次之间的、显卡占用按进程号加起来；出错返回空、以后不再写
- 记录程序每 5 分钟的「占用」下面多一行"电脑："（给了 Watch 才写）

运行：python tests/test_system_load.py
"""

from types import SimpleNamespace

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import live_collect
import system_load
from process_info import Proc

GB = 2**30
NV, IG, VIRT = 0x11A3D, 0x14C6B, 0x14C09


def memory_checks():
    out = {}
    mem = system_load.memory()
    out[f"内存：读得到，可用比一共少，已提交不超过上限（{ {k: round(v / GB, 1) for k, v in (mem or {}).items()} }）"] = (
        mem is not None and 0 < mem["avail"] < mem["total"] and 0 < mem["commit"] <= mem["limit"]
        and mem["total"] <= mem["limit"])
    text = system_load.memory_text({"avail": 2.1 * GB, "total": 15.7 * GB, "commit": 14.2 * GB, "limit": 24 * GB})
    out[f"内存写成：{text}"] = text == "可用内存 2.1 GB（共 15.7 GB），已提交 14.2 / 24.0 GB"
    out["内存读不到：不写"] = system_load.memory_text(None) == ""
    return out


def counter_checks():
    out = {}
    out["实例名里的 LUID：和 DXGI 读成整数的一样；没有 LUID 的是 None"] = (
        system_load.luid_of("luid_0x00000000_0x00011A3D_phys_0") == NV
        and system_load.luid_of("luid_0x00000001_0x00000002_phys_0") == (1 << 32) | 2
        and system_load.luid_of("_Total") is None)
    out["引擎种类：3D、视频编码、计算（Compute_0、Cuda）；复制、解码不算"] = (
        [system_load.engine_kind(t) for t in ("3D", "VideoEncode", "Video Encode", "Compute_0", "Cuda", "Copy",
                                              "VideoDecode", "")]
        == ["3D", "VideoEncode", "VideoEncode", "Compute", "Compute", None, None, None])

    def item(pid, luid, eng, kind, value):
        return (f"pid_{pid}_luid_0x{luid >> 32:08X}_0x{luid & 0xFFFFFFFF:08X}_phys_0_eng_{eng}_engtype_{kind}", value)

    by_gpu, by_pid = system_load.sum_engines([
        item(100, NV, 0, "3D", 70.0), item(200, NV, 0, "3D", 6.0),  # 游戏、OBS 都用 N 卡的 3D 引擎：加起来
        item(200, NV, 5, "VideoEncode", 12.0), item(200, NV, 6, "VideoEncode", 3.0),  # 两个编码引擎：取最忙的
        item(300, NV, 2, "Compute_0", 2.0), item(300, NV, 3, "Copy", 40.0),  # 复制不算
        item(100, IG, 0, "3D", 80.0), item(400, IG, 0, "3D", 50.0),  # 加起来超过 100：最多 100
        ("_Total", 5.0), item(500, NV, 0, "3D", None)])
    out[f"显卡占用：同一引擎各进程加起来、同种引擎取最忙的、最多 100%（{by_gpu}）"] = (
        by_gpu == {NV: {"3D": 76.0, "VideoEncode": 12.0, "Compute": 2.0}, IG: {"3D": 100.0}})
    out[f"按进程号分开：OBS 的 3D 和视频编码（两个编码引擎加起来）（{by_pid.get(200)}）"] = (
        by_pid[200] == {"3D": 6.0, "VideoEncode": 15.0} and by_pid[100] == {"3D": 100.0} and 500 not in by_pid)

    names = {NV: ("NVIDIA GeForce RTX 5060 Laptop GPU", 8 * GB), IG: ("Intel(R) UHD Graphics", 128 * 2**20)}
    gpus = {NV: {"dedicated": int(6.1 * GB), "shared": int(0.3 * GB), "engines": {"3D": 92.4, "VideoEncode": 12.0,
                                                                                    "Compute": 0.2}},
            IG: {"dedicated": 0, "shared": int(0.6 * GB), "engines": {"3D": 5.0}},
            VIRT: {"dedicated": 0, "shared": 8192, "engines": {}}}
    text = system_load.gpus_text(gpus, names)
    out[f"显卡写成一句：显存 / 一共、共享内存、在忙的引擎；虚拟显示器那块不写（{text}）"] = text == (
        "NVIDIA GeForce RTX 5060 Laptop GPU：显存 6.1 / 8.0 GB，共享内存 0.3 GB，3D 92%，视频编码 12%；"
        "Intel(R) UHD Graphics：显存 0.0 / 0.1 GB，共享内存 0.6 GB，3D 5%")

    gpu = system_load.GpuCounters()
    first = gpu.read()
    second = gpu.read()
    gpu.close()
    if first is None:
        out["显卡计数器：这台电脑读不到，返回 None 不报错"] = second is None and gpu.broken
    else:
        out[f"显卡计数器：真的读得到，显存是数，第一次没有占用、第二次才有（{len(first['gpus'])} 块，第二次 "
            f"{len(second['pids'])} 个进程在用显卡）"] = (
            all(isinstance(g["dedicated"], int) and g["dedicated"] >= 0 for g in first["gpus"].values())
            and first["pids"] == {} and all(g["engines"] == {} for g in first["gpus"].values())
            and second is not None and isinstance(second["pids"], dict))
    broken = system_load.GpuCounters()
    broken._open = lambda: (_ for _ in ()).throw(RuntimeError("测试：计数器坏了"))
    out["读计数器出了想不到的错：返回 None，以后不再试"] = broken.read() is None and broken.broken and broken.read() is None
    snap = system_load.snapshot_text()
    out[f"开录时那一句（真的读）：有内存（{snap}）"] = snap.startswith("可用内存 ")
    return out


class FakeGpu:
    def __init__(self, reads):
        self.reads = list(reads)
        self.closed = False

    def read(self):
        return self.reads.pop(0) if self.reads else None

    def close(self):
        self.closed = True


def watch_checks():
    out = {}
    clock = [1000.0]
    procs = {}

    def at(t, game_cpu, obs_cpu, mine_cpu):
        procs.clear()
        procs.update({
            1: Proc(1, 0, "evo.exe", 10, 0, 50),
            2: Proc(2, 1, "evo.exe", 20, 0, 200),  # 记录程序（Watch 的根）
            3: Proc(3, 2, "obs64.exe", 30, obs_cpu, 420),  # 内置 OBS
            4: Proc(4, 0, "obs64.exe", 5, mine_cpu, 900),  # 玩家自己开的 OBS：不算
            5: Proc(5, 0, "r5apex_dx12.exe", 8, game_cpu, 5300)})
        clock[0] = t

    gpus = {NV: {"dedicated": int(6.1 * GB), "shared": 0, "engines": {}}}
    busy = {NV: {"dedicated": int(6.2 * GB), "shared": 0, "engines": {"3D": 90.0, "VideoEncode": 12.0}}}
    fake = FakeGpu([{"gpus": gpus, "pids": {}},
                    {"gpus": busy, "pids": {5: {"3D": 84.0}, 3: {"3D": 6.0, "VideoEncode": 12.0}, 4: {"3D": 30.0}}}])
    watch = system_load.Watch(root=2, clock=lambda: clock[0], snap=lambda: dict(procs), gpu=fake,
                              names=lambda: {NV: ("NVIDIA GeForce RTX 5060 Laptop GPU", 8 * GB)},
                              mem=lambda: {"avail": 2.1 * GB, "total": 15.7 * GB, "commit": 14.2 * GB, "limit": 24 * GB})
    at(1000.0, 100.0, 10.0, 50.0)
    first = watch.text()
    at(1300.0, 100.0 + 900.0, 10.0 + 24.0, 50.0 + 300.0)  # 5 分钟：Apex 用了 900 秒 CPU（3 个核），OBS 24 秒（8%）
    second = watch.text()
    out[f"第一次：内存、显存，Apex、内置 OBS 只有内存（还没有 CPU、显卡占用）（{first}）"] = first == (
        "电脑：可用内存 2.1 GB（共 15.7 GB），已提交 14.2 / 24.0 GB；NVIDIA GeForce RTX 5060 Laptop GPU：显存 6.1 / 8.0 GB；"
        "Apex：内存 5.2 GB；内置 OBS：内存 420 MB")
    out[f"5 分钟后：显卡占用、Apex 和内置 OBS 的 CPU、各自的显卡占用；玩家自己的 OBS 不算（{second}）"] = second == (
        "电脑：可用内存 2.1 GB（共 15.7 GB），已提交 14.2 / 24.0 GB；"
        "NVIDIA GeForce RTX 5060 Laptop GPU：显存 6.2 / 8.0 GB，3D 90%，视频编码 12%；"
        "Apex：CPU 300% 个核，内存 5.2 GB，显卡 3D 84%；内置 OBS：CPU 8% 个核，内存 420 MB，显卡 3D 6%，视频编码 12%")

    procs.clear()
    quiet = system_load.Watch(root=2, clock=lambda: clock[0], snap=lambda: {}, gpu=FakeGpu([None]), names=dict,
                              mem=lambda: None)
    out["什么都读不到（老 Windows、没开游戏）：不写这一行"] = quiet.text() == ""
    bad_gpu = FakeGpu([])
    bad = system_load.Watch(root=2, snap=lambda: (_ for _ in ()).throw(OSError("测试")), gpu=bad_gpu)
    out["出了想不到的错：返回空、以后不再写，计数器关掉"] = bad.text() == "" and bad.broken and bad_gpu.closed and bad.text() == ""

    lines = []
    lines_plain = []
    shown = SimpleNamespace(started=0, text=lambda: "电脑：可用内存 2.1 GB（共 15.7 GB）")
    shown.start = lambda: setattr(shown, "started", shown.started + 1)
    usage = live_collect.Usage(lines.append, watch=shown)
    plain = live_collect.Usage(lines_plain.append)
    for u in (usage, plain):
        u.mark = (live_collect.perf_counter() - 400, live_collect.process_time())
        u.tick(10, True)
    out[f"记录程序每 5 分钟：「占用」下面多一行「电脑：」，开始记录时先读一次；不给 Watch 照旧只有一行（{lines}）"] = (
        shown.started == 1 and len(lines) == 2 and "占用：" in lines[0]
        and lines[1] == "           电脑：可用内存 2.1 GB（共 15.7 GB）" and len(lines_plain) == 1)
    return out


def main():
    print("电脑负担（可用内存、显存、显卡占用、Apex 和内置 OBS 的占用，写进日志）")
    return report({**memory_checks(), **counter_checks(), **watch_checks()})


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
