"""设置文件（app_settings.py）怎么写、坏了怎么办：settings.json 是原子写，坏了留一份 .bad。

- 没有这个文件：当作空设置，不报错
- 写入：改一个键写一次；先写 settings.json.tmp 再换过去，写完不留 .tmp
- 文件坏了（内容是坏 JSON）：当作空设置，但把坏文件改名成 settings.json.bad 留着——
  不能让下一次 set_value 把它悄悄盖掉，那样云绑定、CDK、录像位置、麦克风这些设置会一起没了，
  而且没有任何提示（2026-12-06）

运行：python tests/test_settings_file.py
"""

from pathlib import Path
from unittest import mock

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings


def checks():
    out = {}
    tmp = Path(app_settings.SETTINGS_PATH).parent / "settings-file-test"
    tmp.mkdir(parents=True, exist_ok=True)
    for stale in tmp.glob("*"):
        stale.unlink()
    path = tmp / "settings.json"
    with mock.patch.object(app_settings, "SETTINGS_PATH", path):
        out["没有这个文件：当作空设置，不报错"] = app_settings.load() == {} and app_settings.get("没这个键") is None
        app_settings.set_value("a", 1)
        app_settings.set_value("b", {"nested": [1, 2]})
        out["写进去的读得回来，别的键不丢"] = (app_settings.get("a") == 1
                                     and app_settings.get("b") == {"nested": [1, 2]})
        out["先写 .tmp 再换过去：写完不留 .tmp"] = not list(tmp.glob("*.tmp"))
        path.write_text("{ 这不是 JSON", encoding="utf-8")
        out["文件坏了：当作空设置，但把坏文件改名成 .bad 留着，不删"] = (
            app_settings.load() == {} and (tmp / "settings.json.bad").is_file() and not path.exists())
        app_settings.set_value("c", 3)
        out["坏文件挪走以后照常写"] = app_settings.get("c") == 3 and app_settings.get("a") is None
    return out


def main():
    print("设置文件（原子写、坏了留证据）")
    return report(checks())


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
