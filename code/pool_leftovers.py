"""删掉素材池自动上传留下的东西（2026-12-08 用户定的：Evo 不再自动往素材池传截图，侧边栏卡片只剩去网站的入口）。

0.8.1–0.8.4 开过侧边栏「帮 Evo 变得更准」的玩家，数据文件夹里有：
- pool_queue/：对局中存下、还没传的截图（JPG / PNG，每张配一个同名的 .json）和 matches.json，最多 3000 张，可能占 1–2 GB
- pool_sent.json：传过哪些
- settings.json 里的 pool_on、pool_since、pool_backfill、pool_me
这些只是为了上传存的，Evo 里别处看不到。托盘程序每次启动时看一眼，有就删（删过以后什么都没有，不费事）；
删不掉的（文件被别的程序占着）写一行日志，下次启动再删。只删这几样，别的文件不碰。
"""

import shutil

import app_settings
from paths import DB_PATH

QUEUE_DIR = DB_PATH.parent / "pool_queue"
SENT_FILE = DB_PATH.parent / "pool_sent.json"
SETTING_KEYS = ("pool_on", "pool_since", "pool_backfill", "pool_me")


def clean(log):
    """有就删，返回删了多少个待传的文件（日志、测试用）。出错只写日志，不往外抛。"""
    count = 0
    try:
        if QUEUE_DIR.is_dir():
            count = sum(1 for p in QUEUE_DIR.iterdir() if p.is_file() and p.suffix.lower() != ".json")
            shutil.rmtree(QUEUE_DIR)
            log(f"素材池：Evo 不再自动上传，删掉了数据文件夹里没传的 {count} 张截图（pool_queue）")
        SENT_FILE.unlink(missing_ok=True)
        app_settings.remove(*SETTING_KEYS)
    except OSError as e:
        log(f"素材池：删以前没传的截图没删完（{e}），下次启动再删")
    return count
