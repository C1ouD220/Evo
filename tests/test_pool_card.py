"""侧边栏常驻的「帮 Evo 变得更准」（_pool.html）和删掉素材池自动上传留下的东西（pool_leftovers.py）。
2026-12-08 用户定的：Evo 不再自动往素材池传截图，卡片只剩去素材池网站的入口。不联网，不开浏览器（Flask 自带的测试客户端）。

- 每一页的侧边栏都有这张卡片：「常驻」、"去网站上传"；浮层里「打开 Evo Pool ↗」交给系统浏览器打开 pool.evotracker.cn
- 卡片上没有开关、份数、说明框；以前的 /pool/status、/pool/on、/pool/off、/pool/show-name 都没了
- 托盘启动时删掉 0.8.1–0.8.4 留下的 pool_queue/、pool_sent.json 和 settings.json 里的 pool_* 四项，别的文件、设置不碰；
  文件被占着删不掉时只写日志、下次再删；删过以后再跑什么都不做，没开过素材池的玩家也不动 settings.json

运行：python tests/test_pool_card.py
"""

import re

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings
import panel_app
import pool_leftovers
import storage

PAGES = ("/", "/matches", "/settings")


def pool_block(html):
    found = re.findall(r'<div class="pool-top" id="pool-top">.*?</script>', html, re.S)
    return found[0] if found else ""


def card_checks():
    out = {}
    panel_app.app.config.update(DB=storage.DB_PATH, TESTING=True)
    client = panel_app.app.test_client()
    token = panel_app.app.config["TOKEN"]
    blocks = {url: pool_block(client.get(url).get_data(as_text=True)) for url in PAGES}
    out["每一页的侧边栏都有这张卡片，带「常驻」、写去网站上传"] = all(
        b and "帮 Evo 变得更准" in b and "常驻" in b and "去网站" in b and "上传 →" in b for b in blocks.values())
    card = blocks["/"]
    link = re.findall(r'<a [^>]*href="https://pool\.evotracker\.cn/"[^>]*>.*?</a>', card, re.S)
    out["浮层里「打开 Evo Pool ↗」，交给系统浏览器打开素材池网站"] = (
        len(link) == 1 and "打开 Evo Pool ↗" in link[0] and 'target="_blank"' in link[0] and 'rel="noopener noreferrer"' in link[0])
    out["卡片上没有开关、份数、名次、说明框，也不再问面板要数"] = not any(
        x in card for x in ('role="switch"', "pool-dialog", "已贡献", "名次", "/pool/", "fetch("))
    out["读屏软件：卡片按钮带 aria-expanded、指向浮层，浮层有标题"] = (
        'aria-expanded="false"' in card and 'aria-controls="pool-panel"' in card and 'aria-labelledby="h-pool"' in card)
    gone = [client.get(f"/pool/status?t={token}").status_code]
    gone += [client.post(path, data={"token": token, "show": "1"}, headers={"X-Evo-Fetch": "1"}).status_code
             for path in ("/pool/on", "/pool/off", "/pool/show-name")]
    out[f"以前的接口都没了（状态码 {gone}）"] = all(code == 404 for code in gone)
    return out


def leftover_checks():
    out = {}
    queue, sent = pool_leftovers.QUEUE_DIR, pool_leftovers.SENT_FILE
    keep = storage.DB_PATH.parent / "keep_me.txt"
    keep.write_text("别的文件", encoding="utf-8")
    app_settings.set_value("pool_test_keep", "留着")

    logs = []
    pool_leftovers.clean(logs.append)
    out["没开过素材池：什么都不删，不写日志"] = not logs and app_settings.get("pool_test_keep") == "留着" and keep.exists()

    queue.mkdir(parents=True, exist_ok=True)
    for i in range(3):
        (queue / f"20261207_2000{i}.jpg").write_bytes(b"jpg")
        (queue / f"20261207_2000{i}.json").write_text("{}", encoding="utf-8")
    (queue / "20261207_20003.png").write_bytes(b"png")
    (queue / "20261207_20003.json").write_text("{}", encoding="utf-8")
    (queue / "matches.json").write_text("{}", encoding="utf-8")
    sent.write_text("{}", encoding="utf-8")
    for key in pool_leftovers.SETTING_KEYS:
        app_settings.set_value(key, True)

    held = open(queue / "20261207_20000.jpg", "rb")  # 别的程序占着一个文件：这次删不完
    try:
        logs = []
        pool_leftovers.clean(logs.append)
        out[f"有文件被占着：不报错，写一行下次再删（{logs}）"] = len(logs) == 1 and "下次启动再删" in logs[0]
    finally:
        held.close()

    logs = []
    found = pool_leftovers.clean(logs.append)
    out[f"删掉没传的截图：pool_queue 整个没了，日志写了几张（{logs}）"] = (
        not queue.exists() and len(logs) == 1 and f"{found} 张" in logs[0] and 1 <= found <= 4)
    settings = app_settings.load()
    out["pool_sent.json、settings.json 里的 pool_* 四项都删了"] = (
        not sent.exists() and not any(key in settings for key in pool_leftovers.SETTING_KEYS))
    out["别的文件、别的设置不碰"] = keep.exists() and settings.get("pool_test_keep") == "留着"

    before = app_settings.SETTINGS_PATH.stat().st_mtime_ns
    logs = []
    pool_leftovers.clean(logs.append)
    out["删过以后再跑：什么都不做，不写日志、不写 settings.json"] = (
        not logs and app_settings.SETTINGS_PATH.stat().st_mtime_ns == before)
    keep.unlink()
    app_settings.remove("pool_test_keep")
    return out


def main():
    print("素材池的侧边栏卡片和清理（卡片只剩去网站的入口、旧接口没了、删掉以前没传的截图和设置）")
    return report({**card_checks(), **leftover_checks()})


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
