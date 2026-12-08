"""素材池的对局中存图（pool_capture.py，记录程序里用）。假时钟、假画面、假的右上角和"击倒"，不截屏、不联网。

- 开关没开：一张都不存
- 每分钟随机一张：每一分钟里存一张、时刻不固定在整分
- 右上角击杀数那一格第一次出现（第一个击杀）、变了：存一张；没变不存
- 认出"击倒"：存一张；还在显示的不重复存；隔一会儿又出现、左右挪了（换了人）再存；左边有"助攻，"记成助攻击倒
- 不在对局中（结算画面、回到大厅）不存；一局最多存 MAX_PER_MATCH 张；队列攒满了这一局不存
- 存下的：先有图片再有同名 .json（不留写了一半的），.json 里有这一局的编号、截图时刻、第几秒、比例、大小
- 一局彻底结束：存右上角最后一块，记下这一局写进数据库的本机编号；同一局只记一次；下一局换一个编号
- 后台最多排 QUEUE_SIZE 张，满了就不存；停止记录时日志里写存了几张、丢了几张、压缩和写盘多少毫秒
- 后台存图出错（写盘、压缩）：线程不退出，同一种错这一趟记录只写一次详情，出错的那张不算进"存了 N 张"

运行：python tests/test_pool_capture.py
"""

import json
import queue
import random
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import numpy as np

import hud as hud_module
import pool_capture


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeHud:
    """右上角击杀那一格、"击倒"都由测试直接设。"""

    def __init__(self):
        self.kill_cell = None  # None = 这一行没显示
        self.knock_x = None
        self.assist = False
        self.cfg = {"knock": {"rearm_seconds": 0.6, "moved": 20}}

    def kp_snip(self, frame):
        return frame

    def kp_cells(self, snip):
        return {"kills": self.kill_cell, "assists": None}

    def knock(self, frame):
        return self.knock_x

    def knock_assist(self, frame, x):
        return self.assist


class FakeInMatch:
    def __init__(self, hud):
        self.hud = hud
        self.started = None
        self.active = False
        self.saw_game = False
        self.tops = []


def cell(value):
    """击杀数那一格的"白字"：value 不同，亮的那几列不同。"""
    c = np.zeros((10, 10), np.uint8)
    c[:, value % 10] = 255
    return c


def top_snip():
    """和记录程序里一样的右上角那一块（hud.Snip）：160×90 的画面上右上角 60×20。"""
    frame = np.full((90, 160, 3), 200, np.uint8)
    return hud_module.Snip(frame, [100, 0, 60, 20], [160, 90])


def files(folder):
    return sorted(p for p in Path(folder).iterdir() if p.suffix == ".json" and p.name != pool_capture.MAP_FILE)


def metas(folder):
    return sorted((json.loads(p.read_text(encoding="utf-8")) for p in files(folder)), key=lambda m: m["captured_at"])


def make(active=True):
    folder = Path(tempfile.mkdtemp(prefix="evo-poolq-"))
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE matches (match_id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO matches (match_id) VALUES (41)")
    clock, hud = Clock(), FakeHud()
    log = []
    cap = pool_capture.PoolCapture(log.append, conn, queue_dir=folder, active=lambda: active, clock=clock,
                                   rng=random.Random(5), lang=lambda: "zh-CN")
    return cap, conn, clock, hud, FakeInMatch(hud), folder, log


def play(cap, clock, in_match, seconds, step=0.3, screen=None, start=datetime(2026, 12, 2, 20, 0, 0), frame=None):
    frame = np.full((90, 160, 3), 40, np.uint8) if frame is None else frame
    end = clock.t + seconds
    while clock.t < end:
        cap.update(screen, frame, in_match, start + timedelta(seconds=clock.t - 1000))
        clock.t += step


def checks():
    out = {}
    # 开关没开
    cap, conn, clock, hud, im, folder, _ = make(active=False)
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    play(cap, clock, im, 200)
    cap.close()
    out["开关没开：一张都不存"] = files(folder) == []

    # 每分钟随机一张
    cap, conn, clock, hud, im, folder, log = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    play(cap, clock, im, 3 * 60 + 1)
    cap.close()
    got = metas(folder)
    ats = sorted(m["at"] for m in got if m["reason"] == "random")
    out[f"每分钟随机一张（第几秒：{ats}）"] = (len(ats) == 3 and [int(a // 60) for a in ats] == [0, 1, 2]
                                    and not all(abs(a % 60) < 0.5 for a in ats))
    m = got[0]
    out["信息：这一局的编号、截图时刻、第几秒、比例、大小、语言"] = (len(m["match"]) == 16 and m["captured_at"] > 0 and m["width"] == 160
                                               and m["height"] == 90 and m["aspect"] == "16:9" and m["lang"] == "zh-CN"
                                               and m["screen"] == "in_match")
    jpgs = sorted(p.stem for p in folder.glob("*.jpg"))
    out["先有图片再有 .json，没有写了一半的"] = (jpgs == [p.stem for p in files(folder)] and not list(folder.glob("*.tmp")))

    # 右上角击杀数那一格
    cap, conn, clock, hud, im, folder, _ = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    cap.rng = random.Random(1)
    cap.update(None, np.zeros((90, 160, 3), np.uint8), im, datetime(2026, 12, 2, 20, 0))  # 开始这一局
    cap.next_random = 10 ** 9  # 这一段不要随机的
    im.tops.append(np.zeros((4, 4), np.uint8))
    play(cap, clock, im, 1)
    out["击杀那一行还没显示：不存"] = files(folder) == [] or cap.close() or files(folder) == []
    hud.kill_cell = cell(1)
    im.tops.append(np.ones((4, 4), np.uint8))
    play(cap, clock, im, 1)
    im.tops.append(np.ones((4, 4), np.uint8) * 2)  # 右上角别处变了，击杀那一格没变
    play(cap, clock, im, 1)
    hud.kill_cell = cell(2)
    im.tops.append(np.ones((4, 4), np.uint8) * 3)
    play(cap, clock, im, 1)
    cap.close()
    kills = [m for m in metas(folder) if m["reason"] == "kill_change"]
    out[f"第一个击杀、击杀数又变了：各存一张；右上角别处变了不存（{len(kills)} 张）"] = len(kills) == 2

    # "击倒"
    cap, conn, clock, hud, im, folder, _ = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    cap.update(None, np.zeros((90, 160, 3), np.uint8), im, datetime(2026, 12, 2, 20, 0))
    cap.next_random = 10 ** 9
    hud.knock_x = 100
    play(cap, clock, im, 2)  # 一直显示着
    hud.knock_x = None
    play(cap, clock, im, 1)
    hud.knock_x, hud.assist = 100, True
    play(cap, clock, im, 0.3)
    hud.knock_x, hud.assist = 160, False  # 还在显示，但挪了（换了一个人）
    play(cap, clock, im, 0.3)
    cap.close()
    kinds = [m["reason"] for m in metas(folder)]
    out[f"击倒：显示着不重复存，又出现、挪了再存，助攻击倒分开记（{kinds}）"] = kinds == ["knock", "assist_knock", "knock"]

    # 不在对局中、上限、队列满
    cap, conn, clock, hud, im, folder, _ = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    play(cap, clock, im, 200, screen="summary")
    im.active = False
    play(cap, clock, im, 200)
    cap.close()
    out["结算画面上、不在对局中：不存"] = files(folder) == []
    cap, conn, clock, hud, im, folder, _ = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    hud.knock_x = 0
    cap.jobs = queue.Queue()  # 假时钟一瞬间存几十张，后台来不及压：这一项只测一局的上限，不测后台排满
    for i in range(2 * pool_capture.MAX_PER_MATCH + 40):
        hud.knock_x = None if i % 2 else 0  # 每隔一张就出现一次"击倒"（不正常，防的就是这种）
        play(cap, clock, im, 0.7, step=0.7)
    cap.close()
    out[f"一局最多存 {pool_capture.MAX_PER_MATCH} 张"] = len(files(folder)) == pool_capture.MAX_PER_MATCH
    cap, conn, clock, hud, im, folder, log = make()
    for i in range(3):
        (folder / f"x{i}.json").write_text("{}", encoding="utf-8")
    old_max, pool_capture.MAX_QUEUE = pool_capture.MAX_QUEUE, 3
    try:
        im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
        play(cap, clock, im, 120)
        cap.close()
    finally:
        pool_capture.MAX_QUEUE = old_max
    out["队列攒满了：这一局不存"] = len(files(folder)) == 3

    # 一局彻底结束（右上角那一块和记录程序里一样是 hud.Snip，不是整张图：0.8.1、0.8.2 在这里报错，记录程序整个崩掉）
    cap, conn, clock, hud, im, folder, log = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    play(cap, clock, im, 70)
    im.tops.append(top_snip())
    play(cap, clock, im, 0.3)
    key = cap.key
    conn.execute("INSERT INTO matches (match_id) VALUES (42)")
    cap.round_end()
    cap.round_end()
    cap.close()
    mapping = json.loads((folder / pool_capture.MAP_FILE).read_text(encoding="utf-8"))
    finals = [m for m in metas(folder) if m["reason"] == "hud_final"]
    out["一局结束：存右上角最后一块（PNG，hud.Snip 里原分辨率的那一块），记下写进数据库的本机编号、认出的语言和比例；只记一次"] = (
        mapping == {key: {"id": 42, "lang": "zh-CN", "aspect": "16:9"}} and len(finals) == 1
        and finals[0]["screen"] == "hud_top" and (finals[0]["width"], finals[0]["height"]) == (60, 20)
        and list(folder.glob("*.png")))
    out["日志里说这一局排了几张"] = any("这一局排了" in line for line in log)
    out["一局结束没出错：日志里没有出错"] = not any("出错" in line for line in log)
    im.started = datetime(2026, 12, 2, 20, 30)
    play(cap, clock, im, 0.3)
    out["下一局换一个编号"] = cap.key != key and len(cap.key) == 16
    cap.close()
    out["停止记录时日志里写存了几张、压缩和写盘多少毫秒"] = any(line.startswith("素材池：这次记录存了") and "压缩平均" in line
                                                   for line in log)

    # 外面的/改坏的 matches.json（不是对象）：这一局结束的编号照样记下（2026-12-06，以前 TypeError 被吞成一行日志）
    cap, conn, clock, hud, im, folder, log = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    play(cap, clock, im, 0.3)
    key = cap.key
    (folder / pool_capture.MAP_FILE).write_text("[1, 2, 3]", encoding="utf-8")
    conn.execute("INSERT INTO matches (match_id) VALUES (43)")
    cap.round_end()
    cap.close()
    mapping = json.loads((folder / pool_capture.MAP_FILE).read_text(encoding="utf-8"))
    out["matches.json 是坏数据（数组）时：这一局结束的编号照样记下，不抛错"] = (
        isinstance(mapping, dict) and mapping.get(key, {}).get("id") == 43)

    # 后台排满了（击杀扎堆、电脑慢）：这一张不存，不在内存里攒
    cap, conn, clock, hud, im, folder, log = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    play(cap, clock, im, 0.3)
    cap.worker = object()  # 不开后台线程：前几张一直排着
    frame = np.zeros((90, 160, 3), np.uint8)
    for _ in range(pool_capture.QUEUE_SIZE + 2):
        cap._save(frame, "knock", datetime(2026, 12, 2, 20, 1), clock.t)
    out[f"后台最多排 {pool_capture.QUEUE_SIZE} 张，满了就不存"] = cap.jobs.qsize() == pool_capture.QUEUE_SIZE and cap.dropped == 2
    cap.worker = None
    cap.close()
    out["日志里写丢了几张"] = any("丢了 2 张" in line for line in log)

    # 素材池出错：不往外抛（记录程序会整个停下、60 秒后才重启，错过下一局的大厅和开局画面）
    cap, conn, clock, hud, im, folder, log = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    play(cap, clock, im, 0.3)
    key = cap.key
    cap.top = object()  # 右上角那一块存不了（不是图）
    conn.execute("INSERT INTO matches (match_id) VALUES (42)")
    try:
        cap.round_end()
        thrown = False
    except Exception:
        thrown = True
    cap.close()
    mapping = json.loads((folder / pool_capture.MAP_FILE).read_text(encoding="utf-8"))
    out["一局结束时右上角那一块存不了：不往外抛，编号照样记下（先记编号），日志里写出错和详情"] = (
        not thrown and mapping.get(key, {}).get("id") == 42
        and any("素材池：一局结束时记编号出错" in line and "Traceback" in line for line in log))

    cap, conn, clock, hud, im, folder, log = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    cap.update(None, np.zeros((90, 160, 3), np.uint8), im, datetime(2026, 12, 2, 20, 0))
    cap.next_random = 10 ** 9

    def broken(snip):
        raise ValueError("假的出错")

    hud.kp_cells = broken
    thrown = False
    try:
        for i in range(3):
            im.tops.append(top_snip())  # 右上角变了：要看击杀那一格，出错
            play(cap, clock, im, 0.3)
    except Exception:
        thrown = True
    errors = [line for line in log if "素材池：对局中存图出错" in line]
    del hud.kp_cells  # 不再出错
    hud.kill_cell = cell(1)
    im.tops.append(top_snip())
    play(cap, clock, im, 0.3)
    same_match = len(files(folder))
    key = cap.key
    conn.execute("INSERT INTO matches (match_id) VALUES (42)")
    cap.round_end()
    im.started, im.tops, hud.kill_cell = datetime(2026, 12, 2, 20, 30), [], None  # 下一局（真的 InMatchWatcher 换局时清掉右上角）
    play(cap, clock, im, 0.3)
    hud.kill_cell = cell(2)
    im.tops.append(top_snip())
    play(cap, clock, im, 0.3)
    cap.close()
    kills = [m for m in metas(folder) if m["reason"] == "kill_change"]
    mapping = json.loads((folder / pool_capture.MAP_FILE).read_text(encoding="utf-8"))
    out["对局中存图出错：不往外抛，日志只写一次，这一局不再存"] = not thrown and len(errors) == 1 and same_match == 0
    out["对局中存图出过错的这一局：结束时照样记编号；下一局照常存"] = (mapping.get(key, {}).get("id") == 42 and len(kills) == 1
                                                     and kills[0]["match"] != key)

    # 后台存图线程出错（压缩、写盘出问题）：2026-12-06 维护者要的——同一种错这次记录只写一次详情（照 _failed），
    # 出错的那张不算进"存了 N 张"，线程本身不能退出（退出以后这一趟记录剩下的素材全静默丢）
    cap, conn, clock, hud, im, folder, log = make()
    im.started, im.active, im.saw_game = datetime(2026, 12, 2, 20, 0), True, True
    hud.knock_x = 0

    def broken(*args, **kwargs):
        raise OSError("假的写盘出错")

    with mock.patch.object(pool_capture.cv2, "imencode", broken):
        for i in range(4):  # 两次"击倒"（中间隔一次没有）：两张都存不了
            hud.knock_x = None if i % 2 else 0
            play(cap, clock, im, 0.7, step=0.7)
        cap.close()
    details = [line for line in log if "素材池：存不了一张" in line]
    out["后台存图出错：线程不退出，同一种错只写一次详情，出错的两张都不算进存了 N 张"] = (
        len(details) == 1 and "Traceback" in details[0] and cap.saved == 0 and files(folder) == []
        and not any("这次记录存了" in line for line in log))
    return out


def main():
    print("素材池的对局中存图（开关没开不存、每分钟随机一张、击杀数变了、击倒、不在对局中不存、上限、队列满、一局结束记编号）")
    return report(checks())


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
