"""游戏画面的宽高比（16:9、16:10、4:3、5:4、21:9）和黑边：Evo 按它们换算界面在截图上的位置（见 layout.py）。

截图的尺寸只说明显示器的比例：DX12 全屏用拉伸分辨率（如启动项 -w 2560 -h 1600）时，游戏按 16:10 摆界面，
再压扁成显示器的 2560×1440，截图看起来还是 16:9。所以要另外知道游戏自己用的分辨率（2026-10-20 用户决定）：
- 设置页"游戏画面比例"（settings.json 里的 game_aspect）：自动检测（默认）/ 16:9 / 16:10 / 4:3 / 5:4 / 21:9
  （5:4 是 2026-11-29 加的：网友 16:10 显示器上选 1280×1024 这类 5:4 分辨率拉伸铺满，界面照样按宽度缩放）
- 自动检测：读 Apex 自己的视频设置文件（存档文件夹里的 Respawn\\Apex\\local\\videoconfig.txt，只读不改，原则 1 的例外）。
  全屏时用里面的分辨率（setting.defaultres × setting.defaultresheight）。2026-10-20 实测：DX12 全屏时文件里是
  fullscreen 1、nowindowborder 1，分辨率就是启动项写的那个
- 文件里没有能用的全屏分辨率（没有这个文件、没有分辨率、不是全屏）：看游戏画面认（AspectGuess，2026-11-11 用户决定：
  1diot 的文件里没有分辨率，4:3 拉伸被当成 16:9，什么都认不出）。认出来之前按截图的比例
记录程序每隔几秒看一眼（AspectWatcher：设置改了、文件改了才重新读），变了就写一行日志。

一直拿游戏画面核对（2026-11-30 用户定的）：显示器、截图、只抓窗口时窗口的大小都不代表游戏的分辨率，视频设置文件里的
也不一定是真的（文件设成只读、改了没生效、显卡驱动缩放、窗口化加启动项……；用户 11-30 那局文件写 2560×1600，
要是文件写错了，整局都认不出），只有画面本身可靠。所以上面定的比例只当初值（AspectWatcher.verify）：
- 平时只看一眼：每次进入一个画面（进大厅、开局画面、返回大厅按钮……）用 AspectGuess 投一票，一局几票；不在对局中、
  BLIND_SECONDS 秒什么都没认出时也投（一直认不出就每隔 BLIND_SECONDS 秒一票）。不能靠"认不出大厅"发现不对：比例错了时
  开局画面、总结页、左下角的传奇认不出，可大厅、经验值页、返回大厅按钮常常照样认得出；原生 16:9 的大厅投不出票
  （和 16:10 太像），返回大厅按钮投得出
- 这一票对不上才启动核对（2026-12-01 用户要的：平时别一直核对）：每 GUESS_SECONDS 秒投一票（这时对局中也投，
  左下角的传奇最快），连续 GUESS_VOTES 票都是同一种别的比例才换成它，日志写清楚为什么换；中间投出现在这种就停，
  投不出的不算；CHECK_LIMIT 票还定不下来也停
- 记住（2026-12-01 用户要的）：看游戏画面认出、换成的比例记在数据库旁边的 MEMORY_NAME 里（按"自动检测的说明 + 截图大小"），
  下次开 Evo 直接用，不用再认、再换；视频设置文件的内容或截图大小变了就按新的
- 设置页手动选的照旧用手动的，对不上只在日志里提醒一次
记录程序还把用的比例记在截图文件夹的 aspect.json 里（record，见 screenshots.ASPECT_RECORD），测试按它读截图。

21:9（2026-11-30 网友的 3440×1440 截图）：截图本身就是游戏画面的比例（3440×1440、2560×1080、3840×1600 都算 21:9，
各用自己的比例换算），视频设置文件里的全屏分辨率、看游戏画面认（截图本身的比例总在比的几种里）都照常用，
界面怎么摆见 layout.py。设置页手动选 21:9 时按 64:27 换算（CHOICES）。

黑边（2026-11-30 网友 1920×1440 的截图：4:3 的分辨率、没加去黑边的启动项，Apex 自己在上下加黑边，中间是 16:10 的画面）：
记录程序每秒看一眼截图上下是不是纯黑（find_bars，规则在 config/aspect.json），连着几次一样才换（BarWatch），
设给 layout.set_bars()：换算时只用黑边里面那一块。只抓 Apex 的窗口、截整个屏幕时黑边都在截图里，一样看。
黑边该有多高按游戏的比例算，不按截图的：显卡把带黑边的 4:3 拉伸铺满 16:10、16:9 的屏幕时，截图不比 16:10 窄，
黑边照样在（2026-12-01 反馈版 #7、#34，2560×1600 的笔记本）。

查看自动检测的结果：python code/game_aspect.py

app_settings 用到时才 import：测试工具（evo_tester.py）只读视频设置文件，不能连带 import paths.py
（它一 import 就会在程序旁边建数据文件夹）。
"""

import ctypes
import json
import os
import sys
import time
import uuid
from collections import Counter
from ctypes import wintypes
from datetime import datetime
from fractions import Fraction
from pathlib import Path

import layout

SETTING_KEY = "game_aspect"
AUTO = "auto"
ASPECTS = {"16:9": 16 / 9, "16:10": 16 / 10, "4:3": 4 / 3, "5:4": 5 / 4}  # 看游戏画面认时比的几种（也都能在设置页选）
# 设置页能选的：上面几种加 21:9（2026-11-30 用户要的）。21:9 的分辨率比例不一样（3440×1440 是 2.39、2560×1080 是 2.37），
# 手动选了按 64:27（2.37）换算：和截图差不到 2%，贴左右边的界面也只差一两个像素。看游戏画面认时不比它
# （21:9 的显示器上截图本身就是 21:9，截图的比例总在比的几种里）
CHOICES = {**ASPECTS, "21:9": 64 / 27}
CHECK_SECONDS = 5  # 记录程序每隔几秒看一眼设置和视频设置文件
GUESS_SECONDS = 1.0  # 看游戏画面认比例、核对时每隔几秒认一次（每次 40–160 毫秒）
GUESS_VOTES = 3  # 同一种比例认出这么多次才算数
GUESS_HINT = "记录时看游戏画面认"  # 设置页、测试工具里说明读不到文件里的分辨率时怎么办
BLIND_SECONDS = 30  # 不在对局中、这么多秒没认出任何画面：也看一眼（一直认不出就每隔这么多秒一眼）
CHECK_LIMIT = 10  # 看一眼对不上、启动核对以后，最多再投几票（还定不下来就先照旧）
MEMORY_NAME = "aspect_memory.json"  # 数据库旁边：看游戏画面认出、换成的比例（下次开 Evo 直接用）
MEMORY_KEEP = 8  # 最多记几种（视频设置 × 截图大小）
RECORD_KEEP = 200  # record 文件里最多留几条"比例变了"（见 _write）：不封顶的话长时间记录时文件会一直变大
WIDE = ("21:9", 2.3, 2.45)  # 宽高比在这两个数之间的都叫 21:9（3440×1440 是 2.39、2560×1080 是 2.37、3840×1600 是 2.4）
BARS_SECONDS = 1.0  # 记录程序每隔几秒看一眼黑边
# 识别规则文件（config/aspect.json）：不 import paths.py（见本文件开头），自己找 config 文件夹
CONFIG_FILE = ((Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent)
               / "config" / "aspect.json")


def _saved_games():
    """Windows 的"保存的游戏"文件夹（一般是 C:\\Users\\<用户名>\\Saved Games，用户可能挪过位置，所以问系统）。"""
    try:
        guid = uuid.UUID("4C5C32FF-BB9D-43B0-B5B4-2D72E54EAAA4")  # FOLDERID_SavedGames
        buf = (ctypes.c_ubyte * 16).from_buffer_copy(guid.bytes_le)
        path = ctypes.c_wchar_p()
        shell32 = ctypes.WinDLL("shell32")
        shell32.SHGetKnownFolderPath.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                                                 ctypes.POINTER(ctypes.c_wchar_p)]
        if shell32.SHGetKnownFolderPath(ctypes.byref(buf), 0, None, ctypes.byref(path)) == 0:
            found = Path(path.value)
            ctypes.WinDLL("ole32").CoTaskMemFree(path)
            return found
    except (OSError, AttributeError, ValueError):
        pass
    return Path.home() / "Saved Games"


# 测试时用 EVO_VIDEOCONFIG 指到临时文件夹，免得读到开发者电脑上真实的游戏设置
VIDEO_CONFIG = (Path(os.environ["EVO_VIDEOCONFIG"]) if os.environ.get("EVO_VIDEOCONFIG")
                else _saved_games() / "Respawn" / "Apex" / "local" / "videoconfig.txt")


def name(aspect):
    """宽高比 → "16:10" 这样的写法（不是常见的几种就写成 "1.85:1"）。"""
    for label, value in CHOICES.items():
        if abs(aspect - value) < layout.SAME_ASPECT:
            return label
    if WIDE[1] <= aspect <= WIDE[2]:
        return WIDE[0]
    r = Fraction(aspect).limit_denominator(20)
    return f"{r.numerator}:{r.denominator}" if r.denominator <= 20 else f"{aspect:.2f}:1"


def read_video_config(path=None):
    """读 Apex 的视频设置文件，返回 {"setting.defaultres": "2560", ...}；读不到返回 None。
    文件是 UTF-16（带 BOM）或 UTF-8 的文本，每行 "键" "值"。"""
    try:
        raw = Path(path or VIDEO_CONFIG).read_bytes()
    except OSError:
        return None
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8", "replace")
    out = {}
    for line in text.splitlines():
        parts = [p for p in line.strip().split('"') if p.strip()]
        if len(parts) == 2:
            out[parts[0].strip()] = parts[1].strip()
    return out


def from_video_config(path=None):
    """自动检测：(宽高比或 None, 说明)。None = 文件里没有能用的全屏分辨率（记录程序看游戏画面认，见 AspectGuess）。"""
    cfg = read_video_config(path)
    if cfg is None:
        return None, "没找到 Apex 的视频设置文件"
    try:
        w, h = int(cfg["setting.defaultres"]), int(cfg["setting.defaultresheight"])
        fullscreen = cfg.get("setting.fullscreen") == "1"
    except (KeyError, ValueError):
        return None, "Apex 的视频设置文件里没有分辨率"
    if not fullscreen:
        return None, f"Apex 视频设置：不是全屏（文件里的分辨率 {w}×{h} 不一定在用）"
    if w <= 0 or h <= 0:
        return None, "Apex 视频设置里的分辨率不对"
    return w / h, f"Apex 视频设置：全屏 {w}×{h}"


def choice():
    """设置页选的：AUTO 或 CHOICES 里的一个。"""
    import app_settings

    value = app_settings.get(SETTING_KEY, AUTO)
    return value if value in CHOICES else AUTO


def current(path=None):
    """现在该用的宽高比和说明：(宽高比或 None, 说明)。"""
    picked = choice()
    if picked != AUTO:
        return CHOICES[picked], f"设置页手动选的 {picked}"
    aspect, why = from_video_config(path)
    return aspect, f"自动检测（{why}）"


def bar_rules():
    """config/aspect.json 里的黑边规则。"""
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))["letterbox"]


def find_bars(frame, rules=None, aspect=None):
    """看一张截图上下有没有黑边（规则见 config/aspect.json 的 letterbox）。返回：
    - (左, 上, 右, 下) 各占截图宽、高的几成：有黑边，里面是 pictures 里的一种画面
    - None：没有黑边（游戏不比 pictures 窄，或者黑边该在的地方有画面）
    - "?"：看不出来（黑边该在的地方是黑的，里面也几乎全黑，比如加载画面）
    aspect：游戏的宽高比（含黑边，就是视频设置里的分辨率）；不给就用 layout 里设的，没设 = 和截图一样。
    按游戏的比例算黑边该有多高：显卡把游戏画面拉伸铺满屏幕时黑边跟着拉伸，占的高度几成不变（2026-12-01 反馈版 #7、#34：
    4:3 带黑边拉伸到 16:10 的笔记本屏幕 2560×1600，以前按截图的比例算、一个都不找，只认得出总结页）。
    只看上下：Apex 只在比 16:10 窄的分辨率上加黑边；游戏是 16:9、21:9 时不看（左右发黑的画面不会被当成黑边）。"""
    rules = rules or bar_rules()
    h, w = frame.shape[:2]
    aspect = aspect or layout.game_aspect()
    game_w = w if aspect is None else h * aspect  # 按截图的高，游戏画面该有多宽（拉伸过的截图上不等于截图的宽）
    for picture in rules["pictures"]:
        if game_w / h > picture - layout.SAME_ASPECT:
            continue
        size = (h - game_w / picture) / 2  # 上下各多高（截图像素）
        n = int(size) - 2  # 黑边里离画面两个像素以外的
        if n < 4:
            continue
        bands, inside = (frame[:n], frame[h - n:]), frame[int(size) + 2:h - int(size) - 2]
        bars = (0.0, size / h, 0.0, size / h)
        dark = [float((band[::2, ::2, :3].max(axis=2) <= rules["dark"]).mean()) for band in bands]
        if min(dark) < rules["dark_share"]:
            continue
        if float((inside[::4, ::4, :3].max(axis=2) > rules["dark"]).mean()) < rules["content_share"]:
            return "?"
        return bars
    return None


class BarWatch:
    """连着看几张截图定下有没有黑边（config/aspect.json：连续 votes 次看到黑边才用，连续 gone_votes 次没有才去掉；
    看不出来的不算）。截图大小、游戏的宽高比（layout 里设的，黑边该有多高按它算）变了从头看。"""

    def __init__(self, rules=None):
        self.rules = rules or bar_rules()
        self.size = None  # (截图宽, 高, 游戏的宽高比)
        self.bars = None  # 现在用的黑边
        self.seen, self.count = None, 0  # 最近连着看到的结果、连着几次

    def update(self, frame):
        """看一张截图。黑边变了返回 True（新的在 self.bars）。"""
        h, w = frame.shape[:2]
        if (w, h, layout.game_aspect()) != self.size:
            self.size, self.seen, self.count = (w, h, layout.game_aspect()), None, 0
            if self.bars is not None:
                self.bars = None
                return True
        found = find_bars(frame, self.rules)
        if found == "?":
            return False
        if found == self.bars:
            self.seen, self.count = None, 0
            return False
        self.count = self.count + 1 if found == self.seen else 1
        self.seen = found
        if self.count < self.rules["votes" if found is not None else "gone_votes"]:
            return False
        self.bars, self.seen, self.count = found, None, 0
        return True


def bars_text(bars, shape):
    """黑边的说明，写日志用：如"上下各 120 像素黑边，里面 1920×1200"。"""
    h, w = shape[:2]
    top = bars[1]
    return f"上下各 {round(top * h)} 像素黑边，里面 {w}×{round(h * (1 - 2 * top))}"


class AspectGuess:
    """看游戏画面认比例（视频设置文件里没有能用的全屏分辨率时，见本文件开头）。vote(截图) 把截图按几种比例
    （截图本身的、16:9、16:10、4:3、5:4）各比一次外观，不用识别引擎：
    - 先比左下角自己的传奇（legends.py）：最像的那种比例下认得出，而且比第二像的那种比例高出 aspect_margin
      （config/legends.json），投这种比例一票。对局中几乎每张都投得出
    - 认不出传奇时比画面（大厅、总结页、开局横幅……，录入模式里还有数据页；screens.py）：每种画面最像的那种比例
      达到门槛、比第二像的高出 aspect_margin（config/screens.json、season_stats.json），投它一票；几种画面投的不一样，这一张不算
    比例不对时界面挪了位置、压扁了，参照图就比不上。2026-11-11 用约 6000 张实战截图（16:9、16:10、4:3）按时间顺序试过：
    一票都没投错，每一段都认对（见 docs/识别经验.md"不同画面比例"）。2026-11-29 加了 5:4：它和 4:3 只差约 7%，
    左下角传奇的门槛（legends.json 的 aspect_margin）从 0.2 降到 0.15，加上网友 5:4 的截图再试一遍，照样一票没投错。"""

    LEGEND = "左下角的传奇"

    def __init__(self, legends, sources):
        """legends：legends.LegendDetector；sources：函数，返回现在要比的 screens.ScreenDetector 列表
        （规则里有 aspect_margin 的才比，画面规则里写了 "aspect_vote": false 的不比）。"""
        self.legends, self.sources = legends, sources

    @staticmethod
    def candidates(frame):
        """要比的几种比例：截图本身的，加上 ASPECTS 里和它不一样的。"""
        h, w = frame.shape[:2]
        found = [w / h]
        for aspect in ASPECTS.values():
            if all(abs(aspect - x) >= layout.SAME_ASPECT for x in found):
                found.append(aspect)
        return found

    @staticmethod
    def _best(scores, margin):
        """最像的那种比例；比第二像的高出不到 margin 时返回 None。"""
        order = sorted(scores, key=scores.get, reverse=True)
        if len(order) < 2 or scores[order[0]] - scores[order[1]] < margin:
            return None
        return order[0]

    def vote(self, frame):
        """这一张投哪种比例：(宽高比, 从哪认出的，如"左下角的传奇")；投不出返回 (None, "")。"""
        before = layout.game_aspect()
        try:
            return self._vote(frame, self.candidates(frame))
        finally:
            layout.set_game_aspect(before)

    def _vote(self, frame, aspects):
        legend = {}
        for aspect in aspects:
            layout.set_game_aspect(aspect)
            ranked = self.legends.scores(frame)
            legend[aspect] = (ranked[0][1] if ranked else -1.0, self.legends.decide(ranked) is not None)
        best = self._best({a: score for a, (score, _) in legend.items()}, self.legends.cfg["aspect_margin"])
        if best is not None and legend[best][1]:
            return best, self.LEGEND
        checks = [(d, name, spec) for d in self.sources() if "aspect_margin" in d.cfg
                  for name, spec in d.cfg["screens"].items()
                  if spec.get("aspect_vote", True) and d.templates.get(name) is not None]
        sims = [{} for _ in checks]
        for aspect in aspects:
            layout.set_game_aspect(aspect)
            for one, (d, name, _) in zip(sims, checks):
                one[aspect] = d.similarity(frame, name)
        votes = {}
        for one, (d, name, spec) in zip(sims, checks):
            best = self._best(one, d.cfg["aspect_margin"])
            if best is not None and one[best] >= spec.get("min_similarity", d.cfg["min_similarity"]):
                votes.setdefault(best, spec.get("label", name))
        if len(votes) == 1:
            return next(iter(votes.items()))
        return None, ""


class AspectWatcher:
    """记录程序里每截一张调用一次 check(截图)：每隔 CHECK_SECONDS 秒看一眼设置和视频设置文件，
    宽高比变了就设给 layout，并写一行日志。fixed：测试时直接指定（如 "16:10"），不看设置和文件，也不核对。
    guess：AspectGuess。自动检测、文件里没有能用的全屏分辨率时，每隔 GUESS_SECONDS 秒用它认一次，
    同一种比例认出 GUESS_VOTES 次就用它（之前按截图的比例）；不给就一直按截图的比例，也不核对。
    认出来以后，同样大小的截图上不再从头认（视频设置文件又改了、还是没有分辨率时照用）。
    认完画面以后再调用一次 verify(截图, 认出的画面, 是不是在对局中)：拿游戏画面核对现在用的比例（见本文件开头）。
    bars：BarWatch，每隔 BARS_SECONDS 秒看一眼有没有黑边，变了就设给 layout、写一行日志；None = 不看（测试时）。
    record：截图文件夹里记下用的比例的文件（见 screenshots.ASPECT_RECORD）；None = 不记。now：记的时刻（datetime）。
    memory：记住看游戏画面认出、换成的比例的文件（数据库旁边的 MEMORY_NAME）；None = 不记（只在这次记录里记着）。"""

    def __init__(self, log, clock=time.monotonic, path=None, fixed=None, guess=None, bars="default",
                 record=None, now=datetime.now, memory=None):
        self.log, self.clock, self.path, self.fixed, self.guess = log, clock, path, fixed, guess
        self.bars = BarWatch() if bars == "default" else bars
        self.record, self.now, self.changes = record, now, []
        self.memory = memory
        self.remembered = load_memory(memory)  # key 写成的文字 → {"aspect", "seen", "at"}
        self.next_bars = None
        self.next_check = None
        self.state = None  # (设置, 文件修改时间, 截图尺寸)：都没变就不用重新读
        self.shot = None  # 最近一张截图的 (宽, 高)
        self.announced = None
        self.guessing = None  # 正在看游戏画面认：为什么要认（自动检测的说明）；没在认是 None
        self.guessed = None  # 认出来的：(截图尺寸, 宽高比, 从哪认出的)
        self.votes = Counter()
        self.next_guess = None
        # 核对（verify）
        self.manual = False  # 设置页手动选的：对不上只提醒，不换
        self.key = None  # (自动检测的说明, 截图尺寸)：记住的比例按它找
        self.basis = ""  # 现在的比例是怎么定的（换的时候写进日志）
        self.file_aspect = None  # 视频设置文件（或截图）给的比例：换回它时不用记
        self.last_kind = None  # 最近一次认出的画面：认出别的画面才算"进入"，看一眼
        self.last_screen = None  # 最近一次认出画面（或在对局中）的时刻
        self.last_look = None  # 最近一次看一眼（投票）的时刻
        self.last_blind = None  # 这一段没认出画面时，最近一次看一眼的时刻
        self.streak = None  # 正在核对：最近连续几票都是同一种别的比例 (宽高比, [从哪认出的, ...])；没在核对是 None
        self.checks = 0  # 这次核对投了几票
        self.warned = False  # 手动选的和游戏画面对不上，已经提醒过

    def check(self, frame):
        now = self.clock()
        h, w = frame.shape[:2]
        self.shot = (w, h)
        if self.next_check is None or now >= self.next_check:
            self.next_check = now + CHECK_SECONDS
            self._look(frame)
        if self.bars is not None and (self.next_bars is None or now >= self.next_bars):
            self.next_bars = now + BARS_SECONDS
            if self.bars.update(frame):
                layout.set_bars(self.bars.bars)
                self._restart()  # 黑边里面的比例变了：下一个画面重新看一眼
                text = (f"游戏画面：{bars_text(self.bars.bars, frame.shape)}，只认里面那一块" if self.bars.bars
                        else f"游戏画面：没有黑边了（截图 {w}×{h}）")
                self.log(text)
                self._write(text)
        if self.guessing is not None and (self.next_guess is None or now >= self.next_guess):
            self.next_guess = now + GUESS_SECONDS
            self._guess(frame)

    def _say(self, text):
        if text != self.announced:
            self.log(text)
            self.announced = text
            self._write(text)

    def _write(self, text):
        """把现在用的比例记进截图文件夹的 record 文件（每变一次加一条，整个文件重写）。写不了不管（不影响记录）。"""
        if self.record is None or self.shot is None:
            return
        aspect = layout.game_aspect()
        self.changes.append({"at": f"{self.now():%Y-%m-%d %H:%M:%S}", "aspect": aspect,
                             "name": name(aspect or self.shot[0] / self.shot[1]), "bars": layout.bars(),
                             "shot": list(self.shot), "log": text})
        if len(self.changes) > RECORD_KEEP:  # 只留最近这些条（2026-12-06）：切窗口时比例反复抖动也不会一直变大
            del self.changes[:-RECORD_KEEP]
        try:
            Path(self.record).write_text(json.dumps(
                {"_说明": "这次记录用的游戏画面比例，每变一次一条（Evo 的记录程序写的，见 game_aspect.py）。aspect 是游戏的宽高比"
                          "（null = 和截图一样），bars 是黑边（左、上、右、下各占截图的几成，null = 没有）。测试按它读这里的截图",
                 "changes": self.changes}, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass

    def _memory_key(self):
        why, (w, h) = self.key
        return f"{why}|{w}×{h}"

    def _remember(self, aspect, seen):
        """记住看游戏画面认出、换成的比例（换回视频设置文件里的那个时删掉这一条）。写不了不管。"""
        key = self._memory_key()
        self.remembered.pop(key, None)
        if self.file_aspect is None or abs(aspect - self.file_aspect) >= layout.SAME_ASPECT:
            self.remembered[key] = {"aspect": aspect, "seen": seen, "at": f"{self.now():%Y-%m-%d %H:%M:%S}"}
        while len(self.remembered) > MEMORY_KEEP:
            self.remembered.pop(next(iter(self.remembered)))
        if self.memory is None:
            return
        try:
            Path(self.memory).write_text(json.dumps(
                {"_说明": "Evo 看游戏画面认出、换成的游戏画面比例（见 game_aspect.py）：按\"自动检测的说明|截图大小\"记，"
                          "下次开 Evo 直接用。删掉这个文件就从头认", "remembered": self.remembered},
                ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass

    def _restart(self):
        """比例重新定了（或黑边变了）：不在核对，下一个认出的画面看一眼。"""
        self.streak, self.checks = None, 0
        self.last_kind = self.last_look = None
        self.warned = False

    def _look(self, frame):
        try:
            mtime = Path(self.path or VIDEO_CONFIG).stat().st_mtime
        except OSError:
            mtime = None
        h, w = frame.shape[:2]
        state = (self.fixed or choice(), mtime, (w, h))
        if state == self.state:
            return
        self.state = state
        self.guessing = None
        self._restart()
        self.manual = not self.fixed and state[0] != AUTO
        if self.fixed:
            aspect, why = CHOICES[self.fixed], f"测试时指定的 {self.fixed}"
        else:
            aspect, why = current(self.path)
        self.key, self.basis, self.file_aspect = (why, (w, h)), why, aspect
        known = None if self.fixed or self.manual else self.remembered.get(self._memory_key())
        if known is not None:
            how = "和游戏画面对不上，照" if aspect is not None else "，照"
            aspect = known["aspect"]
            self.basis = f"之前看游戏画面认出的 {name(aspect)}"
            why = f"{why}{how}之前看游戏画面认出的：{known['seen']}（{known['at'][:10]}）"
        elif aspect is None and self.guess is not None:
            if self.guessed is not None and self.guessed[0] == (w, h):
                aspect, why = self.guessed[1], f"{why}，看游戏画面认出：{self.guessed[2]}"
                self.basis = f"之前看游戏画面认出的 {name(aspect)}"
            else:
                self.guessing, self.guessed, self.next_guess = why, None, None
                self.votes.clear()
                layout.set_game_aspect(None)
                self._say(f"游戏画面比例：先按截图的 {name(w / h)}，看游戏画面认（{why}；截图 {w}×{h}）")
                return
        layout.set_game_aspect(aspect)
        self._say(f"游戏画面比例：{name(aspect or w / h)}（{why}；截图 {w}×{h}）")

    def _guess(self, frame):
        aspect, where = self.guess.vote(frame)
        if aspect is None:
            return
        self.votes[aspect] += 1
        if self.votes[aspect] < GUESS_VOTES:
            return
        h, w = frame.shape[:2]
        self.guessed = ((w, h), aspect, where)
        layout.set_game_aspect(aspect)
        self._say(f"游戏画面比例：{name(aspect)}（{self.guessing}，看游戏画面认出：{where}；截图 {w}×{h}）")
        self.basis = f"之前看游戏画面认出的 {name(aspect)}"
        self.guessing = None
        if not self.manual:
            self._remember(aspect, where)

    def verify(self, frame, screen, in_match=False):
        """认完画面以后调用（screen：认出的画面，None = 没认出；in_match：正在对局中）：拿游戏画面核对现在用的比例
        （规矩见本文件开头）。平时只在进入一个画面、或很久没认出画面时看一眼；对不上才每秒投一票，连续几票才换。"""
        if self.guess is None or self.fixed or self.guessing is not None or self.state is None:
            return
        now = self.clock()
        if screen is not None or in_match or self.last_screen is None:
            self.last_screen, self.last_blind = now, None
        if self.last_look is not None and now - self.last_look < GUESS_SECONDS:
            return  # 两票至少隔 GUESS_SECONDS 秒（刚进入的画面下一张再看）
        if self.streak is not None:  # 正在核对：每秒一票，对局中也投（左下角的传奇最快）
            look = True
        elif screen is not None:
            look = screen != self.last_kind  # 进入一个画面
        else:
            look = (not in_match and now - self.last_screen >= BLIND_SECONDS
                    and (self.last_blind is None or now - self.last_blind >= BLIND_SECONDS))
            if look:
                self.last_blind = now
        if screen is not None:
            self.last_kind = screen
        if not look:
            return
        self.last_look = now
        found, where = self.guess.vote(frame)
        if self.streak is not None:
            self.checks += 1
        if found is not None:
            self._count(found, where)
        if self.streak is not None and self.checks >= CHECK_LIMIT:
            w, h = self.shot
            self.log(f"游戏画面比例：核对了 {self.checks} 次没定下来，先照旧用 {name(layout.game_aspect() or w / h)}")
            self.streak, self.checks = None, 0

    def _count(self, found, where):
        w, h = self.shot
        using = layout.game_aspect() or w / h
        if abs(found - using) < layout.SAME_ASPECT:
            self.streak, self.checks = None, 0  # 对得上：不用核对了
            return
        if self.manual and self.warned:
            return  # 手动选的，已经提醒过：不再核对
        if self.streak is not None and abs(self.streak[0] - found) < layout.SAME_ASPECT:
            self.streak[1].append(where)
        else:
            self.streak = (found, [where])  # 对不上：启动核对（或者换了一种，从头数）
        if len(self.streak[1]) >= GUESS_VOTES:
            self._switch(*self.streak, using)

    def _switch(self, found, wheres, using):
        """连续几票都是另一种比例：换成它，并记住（设置页手动选的只提醒）。"""
        w, h = self.shot
        seen = "、".join(dict.fromkeys(wheres))
        self.streak, self.checks = None, 0
        if self.manual:
            if not self.warned:
                self.warned = True
                self.log(f"⚠ 游戏画面比例：设置页手动选的是 {name(using)}，可游戏画面看着是 {name(found)}"
                         f"（{seen}连续 {len(wheres)} 次认出）。认不出画面的话，把设置页的「游戏画面比例」改成自动检测或 {name(found)}")
            return
        if self.guessed is not None and self.guessed[0] == (w, h):
            self.guessed = ((w, h), found, seen)
        layout.set_game_aspect(found)
        self._say(f"游戏画面比例：从 {name(using)} 换成 {name(found)}（{self.basis}和游戏画面对不上："
                  f"{seen}连续 {len(wheres)} 次认出 {name(found)}；截图 {w}×{h}）")
        self.basis = f"之前看游戏画面认出的 {name(found)}"
        self._remember(found, seen)

    def reset(self):
        """停止记录时：换算回"和截图一样"、没有黑边，不影响同一个进程里以后的事（如测试）。"""
        layout.set_game_aspect(None)
        layout.set_bars(None)


def load_memory(path):
    """读记住的比例（见 AspectWatcher._remember）；没有、坏了返回 {}。"""
    if path is None:
        return {}
    try:
        found = json.loads(Path(path).read_text(encoding="utf-8")).get("remembered", {})
    except (OSError, ValueError, AttributeError):
        return {}
    return {k: v for k, v in found.items() if isinstance(v, dict) and isinstance(v.get("aspect"), (int, float))
            and v["aspect"] > 0}


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"视频设置文件：{VIDEO_CONFIG}")
    aspect, why = from_video_config()
    print(f"自动检测：{name(aspect) if aspect else GUESS_HINT}（{why}）")
    print(f"设置页选的：{'自动检测' if choice() == AUTO else choice()}")


if __name__ == "__main__":
    main()
