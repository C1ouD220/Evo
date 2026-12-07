"""Evo 自己的小设置（如"关窗口的提示是否已经显示过"），存在数据文件夹的 settings.json 里。

读不到或文件坏了就当作空设置，不影响程序运行。

写的时候先写临时文件、fsync、再换过去（原子写）。Evo 有托盘、记录、窗口三个进程，threading 的锁只管本进程：
别的进程正开着 settings.json 读时，os.replace 会抛 PermissionError；两个进程以前还会写同一个 .tmp、互相盖。
所以临时文件名带上进程号，replace 失败等一会儿再试几次（2026-12-06）。
"""

import json
import logging
import os
import threading
import time

from paths import DATA_DIR

SETTINGS_PATH = DATA_DIR / "settings.json"
_lock = threading.Lock()  # 托盘的后台线程和面板会同时写（如检查更新），一次只让一个改，免得互相覆盖
REPLACE_TRIES = 5  # os.replace 失败（别的进程正开着这个文件）时试几次
# 复核算过：3 次 × 30ms 只等 60ms，杀软/网盘占着文件 250ms 就写不进去，比原来的 write_text 还差；
# 5 次、中间等 4 回 × 50ms = 最坏约 200 毫秒，够等到对方关掉，又不至于把界面卡住（只在写设置时发生）
REPLACE_WAIT = 0.05  # 每次之间等多久（秒）：别的进程读完就关，等 50ms 足够，写设置不能卡住界面
log = logging.getLogger("evo")


def load():
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except OSError:
        return {}
    except ValueError:
        # 文件坏了（写到一半断电、被别的程序截断）：留一份 .bad，别让下一次 set_value 把它悄悄盖掉——
        # 那样云绑定、CDK、录像位置、麦克风这些设置会一起没了，而且没有任何提示（2026-12-06）
        bad = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".bad")
        try:
            SETTINGS_PATH.replace(bad)
            log.warning(f"settings.json 里的内容坏了（不是 JSON），改名成 {bad.name} 留着，这次当作空设置")
        except OSError as e:
            log.warning(f"settings.json 里的内容坏了（不是 JSON），想改名成 {bad.name} 留着但没挪动（{e}），这次当作空设置")
        return {}


def get(key, default=None):
    return load().get(key, default)


def _write_temp(temp, text):
    """写到临时文件，写完 flush + fsync 再往下走：不 fsync 的话，replace 以后断电可能留下一份空的 settings.json
    （目录项已经换好，数据还在系统的缓存里没落盘，2026-12-06）。"""
    with open(temp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def _replace(temp):
    """把临时文件换到 SETTINGS_PATH。别的进程正开着 settings.json 读时 Windows 会抛 PermissionError（共享冲突），
    等一会儿再试；试完还是不成，抛出原来那个异常（上层自己决定怎么办，不悄悄吞掉）。"""
    for attempt in range(REPLACE_TRIES):
        try:
            temp.replace(SETTINGS_PATH)
            return
        except PermissionError:
            if attempt == REPLACE_TRIES - 1:
                raise
            time.sleep(REPLACE_WAIT)


def set_value(key, value):
    with _lock:
        data = load()
        data[key] = value
        _save(data)


def remove(*keys):
    """删掉几项设置（不再用的功能留下的）。一项都没有时不写文件。"""
    with _lock:
        data = load()
        if not any(k in data for k in keys):
            return
        for k in keys:
            data.pop(k, None)
        _save(data)


def _save(data):
    """调用的地方要拿着 _lock。"""
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    # 先写临时文件再换过去（原子）：写到一半断电 / 被杀，不会留下一个截断的 settings.json。
    # 名字带进程号：托盘、记录、窗口三个进程同时写时各有各的 .tmp，不会互相盖（以前共用 settings.json.tmp）
    temp = SETTINGS_PATH.with_name(f"{SETTINGS_PATH.name}.{os.getpid()}.tmp")
    try:
        _write_temp(temp, json.dumps(data, ensure_ascii=False, indent=2))
        _replace(temp)
    except Exception:
        # 写不进去（磁盘满、一直换不过去）：先删掉这次的临时文件，再把原来的异常抛出去，不留垃圾
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
