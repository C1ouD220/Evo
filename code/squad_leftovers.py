"""删掉组队大厅留下的东西（2026-12-10 用户定的：组队大厅用的人不多，下线；客户端先拿掉，服务器过一阵再关）。

0.8.3–0.8.5 用过组队页的玩家，本机有：
- 数据文件夹的 data/squad_poll.json（托盘取到第几条组队消息）、data/squad_wake、data/squad_rate.json（等评分的车）
- settings.json 里的 squad_key（没登录时的组队钥匙）、squad_prefs（上次填的 Oopz ID、位置等）
- 消息中心（data/messages.db）里种类是 squad 的消息（按钮指向已经没有的组队页）
这些只给组队大厅用，Evo 里别处不读。托盘程序每次启动时看一眼，有就删（删过以后什么都没有，不费事）；
删不掉的写一行日志，下次启动再删。只删这几样，别的文件、设置、消息不碰。
"""

import sqlite3
from contextlib import closing

import app_settings
import messages
from paths import DB_DIR

FILES = (DB_DIR / "squad_poll.json", DB_DIR / "squad_wake", DB_DIR / "squad_rate.json")
SETTING_KEYS = ("squad_key", "squad_prefs")
MESSAGE_KIND = "squad"


def clean(log, messages_path=None):
    """有就删，返回删了几样（文件、设置、消息各算一样；日志、测试用）。出错只写日志，不往外抛。"""
    found = [f for f in FILES if f.exists()]
    had_settings = any(app_settings.get(k) is not None for k in SETTING_KEYS)
    path = messages_path or messages.PATH
    done = 0
    try:
        for f in found:
            f.unlink(missing_ok=True)
            done += 1
        if had_settings:
            app_settings.remove(*SETTING_KEYS)
            done += 1
        if path.is_file():  # 没有消息文件时不建
            with closing(sqlite3.connect(str(path), timeout=5)) as conn, conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'messages'").fetchone():
                    done += conn.execute("DELETE FROM messages WHERE kind = ?", (MESSAGE_KIND,)).rowcount > 0
    except (OSError, sqlite3.Error) as e:
        log(f"组队大厅：删以前留下的文件没删完（{e}），下次启动再删")
        return done
    if done:
        log("组队大厅：已经下线，删掉了本机留下的组队文件、设置和消息")
    return done
