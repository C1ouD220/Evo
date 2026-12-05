"""Evo 自己的小设置（如"关窗口的提示是否已经显示过"），存在数据文件夹的 settings.json 里。

读不到或文件坏了就当作空设置，不影响程序运行。
"""

import json
import threading

from paths import DATA_DIR

SETTINGS_PATH = DATA_DIR / "settings.json"
_lock = threading.Lock()  # 托盘的后台线程和面板会同时写（如检查更新），一次只让一个改，免得互相覆盖


def load():
    try:
        return json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
    except OSError:
        return {}
    except ValueError:
        # 文件坏了（写到一半断电、被别的程序截断）：留一份 .bad，别让下一次 set_value 把它悄悄盖掉——
        # 那样云绑定、CDK、录像位置、麦克风这些设置会一起没了，而且没有任何提示（2026-12-06）
        try:
            SETTINGS_PATH.replace(SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".bad"))
        except OSError:
            pass
        return {}


def get(key, default=None):
    return load().get(key, default)


def set_value(key, value):
    with _lock:
        data = load()
        data[key] = value
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        # 先写临时文件再换过去（原子）：写到一半断电 / 被杀，不会留下一个截断的 settings.json
        temp = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(SETTINGS_PATH)
