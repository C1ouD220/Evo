"""游戏画面比例的核对（2026-11-30 用户定的：视频设置文件只给初值，一直拿游戏画面核对，见 game_aspect.py 开头）。

起因：11-30 那局（captures/live/20261130_204632）Apex 视频设置是全屏 2560×1600、拉伸铺在 2560×1440 上，Evo 按 16:10 记对了；
可要是文件和真实画面对不上（文件设成只读、改了没生效、显卡驱动缩放、窗口化加启动项……），以前 Evo 照文件来，整局都认不出。

- 核对的规矩（不用截图，用按顺序给票的假 AspectGuess）：
  - 平时只看一眼：进入一个画面时投一票，停在同一个画面上不再投；对局中没认出画面时不投；不在对局中 30 秒没认出画面
    投一票，一直认不出就每 30 秒一票；两票至少隔 1 秒
  - 看一眼对不上才启动核对（2026-12-01 用户要的）：每秒一票（对局中也投），连续 3 票都是同一种别的比例才换，
    投出现在这种就停，投不出的不算，10 票还定不下来也停；日志写从哪种换成哪种、为什么
  - 记住（2026-12-01 用户要的）：换成的、看游戏画面认出的比例记在数据库旁边，下次开 Evo 直接用；视频设置文件只是改了时间
    照用；游戏画面又和文件里的一样了就换回去、删掉那条；文件内容变了按新的
  - 设置页手动选的不换，只在日志里提醒一次；测试时指定的（fixed）不核对
  - 截图文件夹里记下用的比例（aspect.json）：每变一次一条，黑边也记；截图都删光时它也删（screenshots.prune）
- 视频设置文件写错（能在本机造出来的几种），整局重放，假的视频设置文件写错：
  - 在大厅就换过来，这一局和文件写对时一模一样（第 31 赛季的大厅按错的比例也认得出、投得出票；用 captures/live/ 里的
    关键截图按时间喂，test_replay.py 那样）：
    - 写 16:9（全屏 2560×1440），游戏是 16:10 拉伸（11-30 那局，就是用户担心的那种）
    - 写 16:9，游戏是 4:3 拉伸（11-11 那局）
  - 大厅帮不上时，靠"不在对局中、30 秒没认出画面"那一眼启动核对，只丢换过来之前的那一段：
    - 写 16:9，游戏是 16:10 拉伸（10-20 那局，第 30 赛季的旧大厅不投票，见 config/screens.json）：那一眼正好在开局画面上，
      开局画面上就换过来了，和文件写对时一样
    - 写 4:3（全屏 2560×1920），游戏是原生 16:9（11-11 第 31 赛季那局，captures/s31/）：按 4:3 大厅、开局画面都认不出，
      原生 16:9 的大厅又和 16:10 太像、投不出票，开局前的大厅读数和地图丢了，别的都对
- captures/live/ 每个文件夹：看游戏画面认（AspectGuess），和记下的比例（tests/live_aspects.py）对得上
  （以前 test_teammates.py 手写不是 16:9 的名单，11-30 那局没写进去，按 16:9 读不出队友）

截图不在仓库里，见 fake_game.py；找不到就跳过那几项。

运行：python tests/test_aspect_check.py
"""

import glob
import json
import os
import shutil
import time

import fake_game
from fake_game import _TEMP, load, report, run_collect  # 要在项目代码之前导入
import live_aspects
from test_aspect import ASPECT_16_10, ROWS_16_10, S31_MATCHES, VIDEO_CONFIG, write_video_config
from test_replay import night_frames, picture

import numpy as np

import app_settings
import game_aspect
import layout
import screenshots
import storage
from legends import LegendDetector
from screens import GameScreens

S31 = fake_game.SHOTS / "s31"
LOBBY, START, SUMMARY, SQUAD, LEGEND = "大厅", "开局画面", "总结页", "返回大厅按钮", "左下角的传奇"


class ScriptGuess:
    """代替 AspectGuess：按顺序交出排好的票 (宽高比或 None, 从哪认出的)，记下认了几次。"""

    def __init__(self):
        self.queue, self.calls = [], 0

    def vote(self, frame):
        self.calls += 1
        return self.queue.pop(0) if self.queue else (None, "")


class Steps:
    """一个 AspectWatcher 加上假时钟、假票：step(认出的画面, 排好的票, 在不在对局中, 这张之后过几秒)。"""

    def __init__(self, log, clock, frame, **options):
        self.log, self.clock, self.frame, self.guess = log, clock, frame, ScriptGuess()
        self.watcher = game_aspect.AspectWatcher(log.append, clock=lambda: clock[0], guess=self.guess, bars=None,
                                                 **options)

    def step(self, screen=None, vote=None, in_match=False, seconds=1.0):
        if vote is not None:
            self.guess.queue.append(vote)
        self.watcher.check(self.frame)
        self.watcher.verify(self.frame, screen, in_match)
        self.clock[0] += seconds
        return layout.game_aspect()


def rule_checks():
    out = {}
    frame = np.zeros((1440, 2560, 3), np.uint8)
    folder = _TEMP / "rules"
    folder.mkdir(exist_ok=True)
    record, memory = folder / screenshots.ASPECT_RECORD, folder / game_aspect.MEMORY_NAME
    write_video_config(1, 2560, 1440)  # 文件写 16:9
    log, clock = [], [0.0]
    one = Steps(log, clock, frame, record=record, memory=memory)
    step, guess = one.step, one.guess

    step()
    for _ in range(300):  # 对局中 90 秒，每 0.3 秒一张，什么画面都没认出
        step(in_match=True, seconds=0.3)
    for _ in range(int(game_aspect.BLIND_SECONDS)):  # 对局结束，没认出画面还不到 30 秒
        step()
    out[f"开始是文件里的 16:9；对局中、没认出画面不到 {game_aspect.BLIND_SECONDS} 秒都不看（看了 {guess.calls} 次）"] = (
        guess.calls == 0 and layout.game_aspect() == 16 / 9)
    step(None, (None, ""))
    first = guess.calls
    for _ in range(int(game_aspect.BLIND_SECONDS) - 1):
        step()
    quiet = guess.calls
    clock[0] += 0.5  # 假时钟一次加 0.3 秒，加出来的小数差一点点
    step(None, (None, ""))
    out[f"{game_aspect.BLIND_SECONDS} 秒没认出画面看一眼，一直认不出就每 {game_aspect.BLIND_SECONDS} 秒一眼（{first}、{quiet}、{guess.calls} 次）"] = (
        (first, quiet, guess.calls) == (1, 1, 2))

    calls = guess.calls
    step("lobby", (16 / 9, LOBBY))  # 进大厅看一眼：对得上
    for _ in range(5):
        step("lobby")
    step(None)
    step("lobby")  # 中间一张没认出，又认出大厅：还是同一个画面，不算进入
    out[f"进入一个画面才看一眼，停在同一个画面上不再看（{guess.calls - calls} 次）"] = guess.calls - calls == 1

    seen = [step("match_start", (1.6, START))]  # 对不上：启动核对
    seen += [step(None, (None, ""), in_match=True), step(None, (16 / 9, LEGEND), in_match=True)]  # 核对时对局中也投
    calls = guess.calls
    for _ in range(5):
        step(None, in_match=True)
    out["看一眼对不上才启动核对（对局中也投），投出现在这种就停"] = (
        all(a == 16 / 9 for a in seen) and calls == guess.calls and one.watcher.streak is None)

    seen = [step("squad_out", (1.6, SQUAD)), step("summary", (1.6, SUMMARY)), step("summary", (None, ""))]
    seen.append(step("summary", (1.6, SUMMARY)))
    out["连续 3 票 16:10 才换（投不出的不算）"] = all(a == 16 / 9 for a in seen[:-1]) and seen[-1] == 1.6
    out[f"日志写清楚从哪种换成哪种、为什么（{log[-1]}）"] = log[-1] == (
        "游戏画面比例：从 16:9 换成 16:10（自动检测（Apex 视频设置：全屏 2560×1440）和游戏画面对不上："
        f"{SQUAD}、总结页连续 3 次认出 16:10；截图 2560×1440）")
    saved = game_aspect.load_memory(memory)
    out[f"换成的 16:10 记在数据库旁边（{list(saved.values())}）"] = (
        list(saved) == ["自动检测（Apex 视频设置：全屏 2560×1440）|2560×1440"]
        and next(iter(saved.values()))["aspect"] == 1.6)

    step("xp", (4 / 3, "经验值页"))
    for _ in range(game_aspect.CHECK_LIMIT):
        step("xp", (None, ""))
    calls = guess.calls
    step("xp")
    out[f"核对 {game_aspect.CHECK_LIMIT} 票还定不下来就停，照旧用 16:10（{log[-1]}）"] = (
        layout.game_aspect() == 1.6 and guess.calls == calls and log[-1].startswith(f"游戏画面比例：核对了 {game_aspect.CHECK_LIMIT} 次"))
    one.watcher.reset()
    saved = json.loads(record.read_text(encoding="utf-8"))["changes"]
    said = [line for line in log if line.startswith("游戏画面比例：") and "核对了" not in line]
    out[f"截图文件夹里记下每次用的比例（{[c['name'] for c in saved]}）"] = (
        [c["log"] for c in saved] == said and [c["name"] for c in saved] == ["16:9", "16:10"]
        and saved[1]["aspect"] == 1.6 and saved[1]["shot"] == [2560, 1440] and saved[1]["bars"] is None)

    two = Steps(log, clock, frame, memory=memory)  # 下次开 Evo
    two.step()
    out[f"下次开 Evo 直接用记住的 16:10，不用再认（{log[-1]}）"] = (
        layout.game_aspect() == 1.6 and two.guess.calls == 0
        and f"和游戏画面对不上，照之前看游戏画面认出的：{SQUAD}、总结页" in log[-1])
    os.utime(VIDEO_CONFIG, (time.time() + 10, time.time() + 10))  # Apex 重写了文件，内容没变
    clock[0] += game_aspect.CHECK_SECONDS
    out["视频设置文件只改了时间：照用记住的 16:10"] = two.step() == 1.6
    seen = [two.step("squad_out", (16 / 9, SQUAD)), two.step("summary", (16 / 9, SUMMARY)),
            two.step("summary", (16 / 9, SUMMARY))]  # 玩家后来真的改回了 16:9（文件没变）
    out["游戏画面又和文件里的一样了：换回 16:9，记住的那条删掉"] = (
        seen[-1] == 16 / 9 and game_aspect.load_memory(memory) == {})
    write_video_config(1, 2560, 1920)  # 玩家改了分辨率：4:3
    clock[0] += game_aspect.CHECK_SECONDS
    changed = two.step("lobby", (4 / 3, LOBBY))
    out["文件内容变了：按新的 4:3"] = changed == 4 / 3 and log[-1].startswith("游戏画面比例：4:3（自动检测")

    app_settings.set_value(game_aspect.SETTING_KEY, "16:9")
    clock[0] += game_aspect.CHECK_SECONDS
    manual = [two.step(screen, (1.6, label)) for screen, label in
              (("lobby", LOBBY), ("lobby", LOBBY), ("lobby", LOBBY), ("match_start", START), ("summary", SUMMARY))]
    warnings = [line for line in log if line.startswith("⚠")]
    app_settings.set_value(game_aspect.SETTING_KEY, game_aspect.AUTO)
    out[f"设置页手动选 16:9：游戏画面是 16:10 也不换，日志只提醒一次（{warnings}）"] = (
        all(a == 16 / 9 for a in manual) and len(warnings) == 1
        and warnings[0].startswith("⚠ 游戏画面比例：设置页手动选的是 16:9，可游戏画面看着是 16:10"))
    two.watcher.reset()

    VIDEO_CONFIG.unlink()  # 没有视频设置文件：看游戏画面认，认出来也记住
    three = Steps(log, clock, frame, memory=memory)
    for _ in range(4):
        three.step(None, (4 / 3, LEGEND))
    three.watcher.reset()
    four = Steps(log, clock, frame, memory=memory)
    four.step()
    out[f"看游戏画面认出的也记住，下次直接用（{log[-1]}）"] = (
        layout.game_aspect() == 4 / 3 and four.guess.calls == 0 and "，照之前看游戏画面认出的：左下角的传奇" in log[-1])
    four.watcher.reset()

    fixed_guess = ScriptGuess()
    fixed = game_aspect.AspectWatcher(log.append, clock=lambda: clock[0], fixed="16:10", guess=fixed_guess, bars=None)
    for screen in ("lobby", "match_start", "summary", None, None):
        fixed_guess.queue.append((16 / 9, LOBBY))
        fixed.check(frame)
        fixed.verify(frame, screen)
        clock[0] += game_aspect.BLIND_SECONDS
    out["测试时指定的比例（fixed）：不核对"] = fixed_guess.calls == 0 and layout.game_aspect() == 1.6
    fixed.reset()


    boxed = np.zeros((1440, 1920, 3), np.uint8)  # 4:3 带黑边
    boxed[120:1320] = 90
    VIDEO_CONFIG.unlink(missing_ok=True)
    bars_record = folder / "bars.json"
    bars = game_aspect.AspectWatcher(log.append, clock=lambda: clock[0], record=bars_record)
    for _ in range(3):
        bars.check(boxed)
        clock[0] += game_aspect.BARS_SECONDS
    bars.reset()
    kept = json.loads(bars_record.read_text(encoding="utf-8"))["changes"]
    out["黑边也记下"] = kept[-1]["bars"] == [0.0, 120 / 1440, 0.0, 120 / 1440] and kept[-1]["log"].startswith("游戏画面：上下各 120")

    # 2026-12-06：record 文件里的 changes 封顶——切窗口时比例反复抖动，以前每变一次就多一条、文件一直变大
    cap_record = folder / "cap.json"
    capped = game_aspect.AspectWatcher(log.append, clock=lambda: clock[0], record=cap_record)
    capped.shot = (2560, 1440)
    for i in range(game_aspect.RECORD_KEEP + 50):
        capped._write(f"第 {i} 次")
    capped_changes = json.loads(cap_record.read_text(encoding="utf-8"))["changes"]
    out[f"record 文件里的 changes 封顶（{len(capped_changes)} 条）：只留最近的，文件不会一直变大"] = (
        len(capped_changes) == game_aspect.RECORD_KEEP
        and capped_changes[-1]["log"] == f"第 {game_aspect.RECORD_KEEP + 49} 次")

    only = _TEMP / "prune_only"
    only.mkdir()
    (only / screenshots.ASPECT_RECORD).write_text("{}", encoding="utf-8")
    (only / "lobby").mkdir()
    screenshots.prune(only)
    left = _TEMP / "prune_left"
    (left / "summary").mkdir(parents=True)
    (left / "summary" / "01_200000.png").write_bytes(b"x")
    (left / screenshots.ASPECT_RECORD).write_text("{}", encoding="utf-8")
    screenshots.prune(left)
    out["截图都删光了：记下的比例一起删、文件夹也删；还有截图时都留着"] = (
        not only.exists() and (left / screenshots.ASPECT_RECORD).is_file())
    shutil.rmtree(left, ignore_errors=True)
    return out


ROW_KEYS = [*ROWS_16_10[0], "player_name"]
# captures/live/ 里第 31 赛季的两次记录：(文件夹, 游戏的比例, 写对的视频设置分辨率)
KEY_RUNS = (("20261130_204632", "16:10", (2560, 1600)), ("20261111_225234", "4:3", (2560, 1920)))


def run_with_file(frames, picture_of, file_size, remember=False):
    """视频设置文件写全屏 file_size，整局重放（remember：接着用上一段记住的比例）。返回 (存下的局, 队友, 大厅读数, 日志)。"""
    write_video_config(1, *file_size)
    rows, _, log = run_collect(frames, picture_of, remember_aspect=remember)
    VIDEO_CONFIG.unlink()
    conn = storage.connect(fake_game.last_db)
    mates = sorted((r["match_id"], r["slot"], r["name"], r["legend"]) for r in conn.execute("SELECT * FROM teammates"))
    lobby = [tuple(r) for r in conn.execute("SELECT rank_tier, rank_division, rank_progress FROM lobby_readings")]
    conn.close()
    return [{k: r[k] for k in ROW_KEYS} for r in rows], mates, lobby, log


def switched(log, ratio, where):
    """日志里换比例的那一行：只换了一次、换成 ratio、是从 where 认出的。"""
    lines = [x for x in log if x.startswith("游戏画面比例：从")]
    line = lines[0] if lines else "没有"
    return {f"只换了一次，换成 {ratio}（{line}）": len(lines) == 1 and f"换成 {ratio}（" in line and f"：{where}" in line}


def replay_checks():
    out = {}
    for name, ratio, right in KEY_RUNS:
        folder = live_aspects.LIVE / name
        if not folder.is_dir():
            print(f"  ⏭ 跳过 {name}：截图不在这台电脑上")
            continue
        _, frames = night_frames(folder)
        want = run_with_file(frames, picture, right)
        got = run_with_file(frames, picture, (2560, 1440))
        checks = switched(got[3], ratio, LOBBY)
        checks[f"记下的局、队友、大厅读数和文件写对时一模一样（{got[0]}）"] = bool(got[0]) and got[:3] == want[:3]
        again = run_with_file(frames, picture, (2560, 1440), remember=True)  # 下次开 Evo，文件还是写错的
        line = next((x for x in again[3] if x.startswith("游戏画面比例：")), "没有")
        checks[f"下次开 Evo 一开始就用记住的 {ratio}，不用再换，记下的照样一模一样（{line}）"] = (
            line.startswith(f"游戏画面比例：{ratio}（") and "照之前看游戏画面认出的：大厅" in line
            and not any(x.startswith("游戏画面比例：从") for x in again[3]) and again[:3] == want[:3])
        out.update({f"{name} 文件写 16:9、游戏是 {ratio} 拉伸：{k}": v for k, v in checks.items()})

    if ASPECT_16_10.is_dir():
        rows, _, _, log = run_with_file(sorted(glob.glob(str(ASPECT_16_10 / "*.jpg"))), load, (2560, 1440))
        checks = switched(log, "16:10", START)  # 30 秒没认出画面那一眼正好在开局画面上
        checks[f"开局画面上就换过来了，地图也读到，和文件写对时一样（{rows}）"] = (
            [{k: r[k] for k in ROWS_16_10[0]} for r in rows] == ROWS_16_10 and all(r["player_name"] for r in rows))
        out.update({f"10-20 文件写 16:9、游戏是 16:10 拉伸（旧大厅不投票）：{k}": v for k, v in checks.items()})
    else:
        print(f"  ⏭ 跳过 10-20 那局：找不到 {ASPECT_16_10}")

    name, ratio, want, mates, _ = S31_MATCHES[1]
    folder = S31 / name
    if folder.is_dir():
        rows, got_mates, lobby, log = run_with_file(sorted(glob.glob(str(folder / "*.jpg"))), load, (2560, 1920))
        checks = switched(log, ratio, LEGEND)
        got = {k: rows[0][k] for k in want} if len(rows) == 1 else rows
        legends = {m[3] for m in got_mates}
        checks[f"开局前的大厅读数、地图丢了（{lobby}），别的都对：{got}、队友的传奇 {legends}"] = (
            got == {**want, "map": None} and legends == mates and lobby == [])
        out.update({f"11-11 文件写 4:3、游戏是原生 16:9：{k}": v for k, v in checks.items()})
    else:
        print(f"  ⏭ 跳过第 31 赛季 16:9 那局：找不到 {folder}")
    return out


ORDER = ["hud", "summary", "xp", "match_start", "eliminated", "squad_out", "lobby"]  # 先认左下角的传奇（最快）


def live_checks():
    """captures/live/ 每个文件夹：拿几张截图看游戏画面认，投出来的都要是记下的（或 OLD 表里的）比例。"""
    folders = live_aspects.folders()
    if not folders:
        print("  ⏭ 跳过 captures/live/ 那几项：截图不在这台电脑上")
        return {}
    screens = GameScreens(None)
    guess = game_aspect.AspectGuess(LegendDetector(), lambda: list(screens.detectors.values()))
    out, voted = {}, 0
    for folder in folders:
        images = [p for p in folder.rglob("*") if p.suffix.lower() in (".png", ".jpg")]
        if not images:
            continue
        kind = {p: screenshots.shot_type(p.name) for p in images}
        images.sort(key=lambda p: (ORDER.index(kind[p]) if kind[p] in ORDER else len(ORDER), p.name))
        agree, wrong, labels = 0, [], set()
        for path in images[:30]:
            want, _, source = live_aspects.use(path)
            img = load(path)
            found, _ = guess.vote(img)
            if found is None:
                continue
            h, w = img.shape[:2]
            labels.add(f"{game_aspect.name(want or w / h)}，{source}")
            if abs(found - (want or w / h)) < layout.SAME_ASPECT:
                agree += 1
                if agree >= 4:
                    break
            else:
                wrong.append(f"{path.parent.name}/{path.name} 看着是 {game_aspect.name(found)}")
        live_aspects.done()
        voted += agree > 0
        what = "；".join(sorted(labels)) or "投不出票（16:9 的大厅分不清 16:9 和 16:10）"
        out[f"{folder.name}（{what}）：{agree} 票对得上" + (f"，对不上的：{wrong}" if wrong else "")] = not wrong
    out[f"大部分文件夹都投出了票（{voted} 个）"] = voted >= len([f for f in folders if any(f.rglob("*.png"))]) // 2
    return out


def main():
    print("游戏画面比例的核对（视频设置文件只给初值，一直拿游戏画面核对）")
    checks = rule_checks()
    checks.update({f"captures/live/ {k}": v for k, v in live_checks().items()})
    checks.update(replay_checks())
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
