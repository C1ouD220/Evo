"""素材池（侧边栏「帮 Evo 变得更准」）在对局中存的图（2026-12-02 用户定的）：
开关开着、登录了 Evo 账户时，记录程序在对局中多存几张，放进数据文件夹的 pool_queue/，托盘程序关了游戏以后才传
（pool_upload.py）。没开时什么都不做（每局开始时看一眼开关，改了从下一局生效）。只看不动：用的还是记录程序截到的画面。

- **每分钟随机截一张整屏**（用户提的）：从这一局第一次看到自己的界面算起，每一分钟里随机挑一个时刻（不固定在整分），
  到了就存那时候的画面（自己的界面、观战、开着地图……都算）
- **右上角击杀数、助攻数那两格变了**（只比外观、不读字，做法和录像的 match_recording._watch_kp 一样）：存那一刻的整屏
  （击杀、击倒的提示都在画面上。英文、繁体还认不出"击倒"两个字，靠它攒）
- **认出画面中间的"击倒"**（hud.knock，只比外观）：存那一刻的整屏，注明击倒 / 助攻击倒
- **一局彻底结束时**：存右上角最后一块（小图），这一局写进数据库的本机编号、认出的游戏语言和画面比例记进 pool_queue/matches.json，
  托盘传的时候按它带上这一局的答案（读出来的、玩家改过的）；这一局的总结页截图也按它填上语言、比例（设置里是"自动识别"的玩家，
  托盘自己不知道这一局是什么语言）
- 一局最多存 MAX_PER_MATCH 张；队列里攒了 MAX_QUEUE 张还没传（一直没关游戏、连不上）就先不存
- 素材池是可选的：这里出错只写日志（同一种错一次记录只写一次详情，后台存图线程也一样，那张不算进"存了 N 张"）、
  这一局不再存，不让记录程序停下来。0.8.1、0.8.2 每局彻底
  结束时都报错（右上角那一块是 hud.Snip、当成了整张图），整个记录程序崩掉、60 秒后才重启：没记下这一局的编号（对局中的图
  都不带答案、等满一天才传），重启前错过了下一局的大厅和开局画面（2026-12-05 查到）
- 整屏存成 JPG（质量 85；PNG 慢十倍、大五倍），在后台线程里压缩、写盘，主循环只多复制一下画面（只用主循环已经截到的那一张，
  不为存图多截）。后台最多排 QUEUE_SIZE 张，满了（击杀扎堆、电脑慢）这一张就不存，不在内存里攒整屏（一张 2560×1440 就是 11 MB）。
  先写图片、再写同名的 .json（托盘看到 .json 才传）。停止记录时日志里写这次存了几张、丢了几张、压缩和写盘平均 / 最长多少毫秒
  （2026-12-02 卡顿掉帧小组建议的：以后有人说卡能对照；笔记本上记录程序会被降频，按慢的估）
- .json 里：screen、reason（random / kill_change / knock / assist_knock / hud_final）、match（这一局随机起的 16 位十六进制）、
  captured_at、at（这一局第几秒）、aspect、lang、width、height
"""

import json
import os
import queue
import random
import secrets
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

import game_aspect
import layout
import pool_upload

MAX_PER_MATCH = 80
MAX_QUEUE = 3000
QUEUE_SIZE = 3  # 后台最多排几张整屏等着压缩
JPG_QUALITY = 85
MAP_FILE = "matches.json"  # 这一局的随机编号 → 写进数据库的本机编号（托盘传的时候按它带上答案）


class PoolCapture:
    def __init__(self, log, conn, queue_dir=None, active=None, clock=time.monotonic, rng=None, rules=None, lang=lambda: ""):
        """active()：该不该存（开关开着、登录了 Evo 账户；默认 pool_upload.active）。rules：右上角击杀那两格变没变的门槛
        （config/recording.json 的 kills，level、change）。lang()：现在认定的游戏语言（记录程序的 detector.lang）。"""
        self.log, self.conn = log, conn
        self.dir = Path(queue_dir or pool_upload.QUEUE_DIR)
        self.active = active or pool_upload.active
        self.clock, self.rng, self.lang = clock, rng or random.Random(), lang
        self.rules = rules or {"level": 200, "change": 0.06}
        self.on = False
        self.started = None  # 这一局（InMatchWatcher.started）
        self.key = None
        self.t0 = None  # 这一局第一次看到自己的界面的时刻（clock）
        self.next_random = None
        self.minute = 0
        self.count = 0
        self.top = None
        self.kp_last = {}
        self.knock_seen, self.knock_x = None, None
        self.max_id = None
        self.mapped = set()
        self.jobs = queue.Queue(QUEUE_SIZE)
        self.worker = None
        self.saved = 0  # 这次记录真写进硬盘几张（日志用；后台没成的会在 _missed 里扣回去）
        self.aspect = ""  # 这一局最后存的那张的画面比例（记进 matches.json）
        self.dropped = 0  # 后台排满了没存的
        self.times = {"encode": [], "write": []}  # 每张压缩、写盘花的毫秒
        self.errors = set()  # 这次记录里已经写过详情的出错（见 _failed）
        self.halted = False  # 这一局对局中存图出过错：这一局不再存（下一局重来）

    # ---------- 记录程序调用的 ----------

    def update(self, screen, frame, in_match, now):
        """每截一张调用一次（在 in_match.update 之后）。出错只写日志、这一局不再存（见 _failed）。"""
        try:
            self._update(screen, frame, in_match, now)
        except Exception:
            self.halted = True  # 这一局不再存；一局结束时照样记编号（已经存下的那几张要带上答案）
            self._failed("对局中存图")

    def round_end(self):
        """一局彻底结束（记录程序的 round_end）：记下这一局写进数据库的本机编号，存右上角最后一块。出错只写日志（见 _failed）。"""
        try:
            self._round_end()
        except Exception:
            self._failed("一局结束时记编号")

    def _update(self, screen, frame, in_match, now):
        tick = self.clock()
        if in_match.started is not None and in_match.started != self.started:
            self._new_match(in_match.started, tick)
        if (not self.on or self.halted or frame is None or screen is not None or not in_match.active
                or self.started is None):
            return
        if self.count >= MAX_PER_MATCH:
            return
        if tick >= self.next_random:
            self._save(frame, "random", now, tick)
            self._plan_random()
        top = in_match.tops[-1] if in_match.tops else None
        if top is not None and top is not self.top:
            self.top = top
            if self._kp_changed(in_match.hud, frame):
                self._save(frame, "kill_change", now, tick)
        if in_match.saw_game:
            hud = in_match.hud
            x = hud.knock(frame)
            if x is not None:
                cfg = hud.cfg.get("knock") or {}
                fresh = (self.knock_seen is None or tick - self.knock_seen > cfg.get("rearm_seconds", 0.6)
                         or abs(x - self.knock_x) > cfg.get("moved", 20))
                if fresh:
                    self._save(frame, "assist_knock" if hud.knock_assist(frame, x) else "knock", now, tick)
                self.knock_seen, self.knock_x = tick, x

    def _round_end(self):
        """先记编号（托盘靠它给这一局的图带上答案，最要紧），再存右上角最后一块。"""
        if not self.on or self.key is None or self.key in self.mapped:
            return
        self.mapped.add(self.key)
        new = self.conn.execute("SELECT MAX(match_id) FROM matches").fetchone()[0]
        if new is not None and (self.max_id is None or new > self.max_id):
            self._write_map(self.key, {"id": new, "lang": self.lang() or "", "aspect": self.aspect})
        if self.top is not None:  # in_match.tops 里的 hud.Snip：img 是原分辨率的那一块
            self._queue(self.top.img, {"screen": "hud_top", "reason": "hud_final"}, ".png", datetime.now(), self.clock())
        if self.count:
            # 说的是"排上队"多少张：后台没存成的会在 _missed 里扣，收尾那行日志写的是真实张数
            self.log(f"           素材池：这一局排了 {self.count} 张，关了游戏以后传")

    def close(self, wait=30):
        """停止记录时：等后台把还没写完的写完。"""
        worker = self.worker  # 先拿住：后台线程退出时会把 self.worker 置空，这里再读一次可能是 None
        if worker is not None:
            self.jobs.put(None)
            worker.join(wait)
            self.worker = None
        if self.saved or self.dropped:
            enc, wr = self.times["encode"] or [0], self.times["write"] or [0]
            self.log(f"素材池：这次记录存了 {self.saved} 张" + (f"、后台排满丢了 {self.dropped} 张" if self.dropped else "")
                     + f"；压缩平均 {sum(enc) / len(enc):.0f} 毫秒、最长 {max(enc):.0f}，"
                     f"写盘平均 {sum(wr) / len(wr):.0f} 毫秒、最长 {max(wr):.0f}")

    # ---------- 内部 ----------

    def _failed(self, what):
        """素材池是可选的：出错不往外抛（记录程序会整个停下、60 秒后才重启）；同一种错这次记录只写一次详情。"""
        if what in self.errors:
            return
        self.errors.add(what)
        self.log(f"           素材池：{what}出错，这一局不再存（不影响记录）\n{traceback.format_exc().rstrip()}")

    def _new_match(self, started, tick):
        self.started, self.key, self.t0 = started, secrets.token_hex(8), tick
        self.count, self.minute, self.top, self.kp_last = 0, 0, None, {}
        self.knock_seen = self.knock_x = None
        self.halted = False
        was = self.on
        self.on = bool(self.active()) and self._room()
        if self.on:
            self.max_id = self.conn.execute("SELECT MAX(match_id) FROM matches").fetchone()[0]
            self._plan_random()
        elif was:
            self.log("           素材池：开关关了（或退出了 Evo 账户、队列攒满了），这一局不存")

    def _room(self):
        try:
            return sum(1 for _ in self.dir.glob("*.json")) < MAX_QUEUE
        except OSError:
            return True

    def _plan_random(self):
        """下一分钟里随机挑一个时刻。"""
        self.next_random = self.t0 + 60 * self.minute + self.rng.uniform(0, 60)
        self.minute += 1

    def _kp_changed(self, hud, frame):
        """击杀数、助攻数那两格的白字和上一次比，有一格变了 change 以上。这一行没显示时（击杀、助攻都是 0）两格都是 None；
        第一次出现就是第一个击杀或助攻，也算变了（和录像的一样）。"""
        changed = False
        for name, cell in hud.kp_cells(hud.kp_snip(frame)).items():
            if cell is None:
                continue
            mask = cell >= self.rules["level"]
            last = self.kp_last.get(name)
            if last is None or mask.shape != last.shape or np.count_nonzero(mask != last) / mask.size >= self.rules["change"]:
                self.kp_last[name] = mask
                changed = True
        return changed

    def _save(self, frame, reason, now, tick):
        if self.jobs.full():  # 后台还没压完前几张：这一张不存（先看再复制，不白复制 11 MB）
            self.dropped += 1
            return
        self.count += 1
        self._queue(frame.copy(), {"screen": "in_match", "reason": reason}, ".jpg", now, tick)

    def _queue(self, image, meta, ext, now, tick):
        h, w = image.shape[:2]
        aspect = layout.game_aspect()
        meta = {**meta, "match": self.key, "captured_at": int(now.timestamp() * 1000), "at": round(tick - self.t0, 1),
                "aspect": pool_upload.aspect_key(game_aspect.name(aspect or w / h), layout.bars()), "lang": self.lang() or "",
                "width": w, "height": h, "bars": layout.bars()}
        if meta["screen"] != "hud_top":  # 右上角那一小块的宽高不是游戏画面的比例
            self.aspect = meta["aspect"]
        name = f"{now:%Y%m%d_%H%M%S}_{now.microsecond // 1000:03d}_{secrets.token_hex(3)}"  # 按文件名排就是按时间排
        if self.worker is None:
            self.worker = threading.Thread(target=self._work, name="素材池存图", daemon=True)
            self.worker.start()
        try:
            self.jobs.put_nowait((name, image, meta, ext))
        except queue.Full:
            self.dropped += 1
            return
        self.saved += 1

    def _work(self):
        try:
            while True:
                job = self.jobs.get()
                if job is None:
                    return
                name, image, meta, ext = job
                job = None
                try:
                    self.dir.mkdir(parents=True, exist_ok=True)
                    params = [cv2.IMWRITE_JPEG_QUALITY, JPG_QUALITY] if ext == ".jpg" else []
                    t = time.perf_counter()
                    ok, data = cv2.imencode(ext, image, params)
                    del image  # 压完马上放掉整屏
                    if not ok:
                        self._missed("压不出这张图")
                        continue
                    t2 = time.perf_counter()
                    tmp = self.dir / f"{name}{ext}.tmp"
                    data.tofile(tmp)
                    os.replace(tmp, self.dir / f"{name}{ext}")
                    tmp = self.dir / f"{name}.json.tmp"
                    tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
                    os.replace(tmp, self.dir / f"{name}.json")
                    if ext == ".jpg":
                        self.times["encode"].append((t2 - t) * 1000)
                        self.times["write"].append((time.perf_counter() - t2) * 1000)
                except Exception as e:  # noqa: BLE001 别的异常也不能把线程带走：带走以后这一趟记录剩下的素材全静默丢（2026-12-06）
                    self._missed(e)
        finally:
            self.worker = None  # 线程退出（正常停或意外）以后允许下一次再起一个

    def _missed(self, e):
        """后台存这一张没成（写盘出错、压不出图）：这张不算进"存了 N 张"（_queue 交进来时已经加过 1，
        见 _queue）；照 _failed 那样同一种错这次记录只写一次详情。线程本身不能因为这一张停下来。
        e：异常，或者一句说明（往日志里写的话）。"""
        self.saved = max(0, self.saved - 1)
        what = e if isinstance(e, str) else repr(e)
        # 去重键带上 errno：EACCES 和 ENOSPC 都是 OSError，只按类型名去重会把第二种错吞掉（复核 2026-12-06）
        key = e if isinstance(e, str) else (type(e).__name__, getattr(e, "errno", None))
        if key in self.errors:
            return
        self.errors.add(key)
        detail = "" if isinstance(e, str) else f"\n{traceback.format_exc().rstrip()}"
        self.log(f"           素材池：存不了一张（{what}），这一张不算、接着存后面的{detail}")

    def _write_map(self, key, match):
        """match：{"id": 写进数据库的本机编号, "lang": 认出的游戏语言, "aspect": 画面比例}。"""
        path = self.dir / MAP_FILE
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):  # 外面的/改坏的 matches.json（数组、字符串）：以前赋值时 TypeError，被 round_end 吞成一行日志
            data = {}
        data[key] = match
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as e:
            self.log(f"           素材池：记不下这一局的编号（{e}）")
