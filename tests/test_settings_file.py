"""设置文件（app_settings.py）怎么写、坏了怎么办：settings.json 是原子写，坏了留一份 .bad。

- 没有这个文件：当作空设置，不报错
- 写入：改一个键写一次；先写临时文件（名字带进程号，如 settings.json.4321.tmp）再换过去，写完不留 .tmp
- 临时文件名带进程号：托盘、记录、窗口三个进程同时写时各有各的 .tmp，不会互相盖（以前共用 settings.json.tmp，
  压测时把设置写坏过）
- 换过去时别的进程正开着 settings.json 读，os.replace 抛 PermissionError：等一会儿重试（REPLACE_TRIES 次、每次 REPLACE_WAIT），
  重试成功就照常写进去；一直不成才抛出原来那个异常，原来的 settings.json 一个字节都没动
- 写完先 flush + fsync 再 replace：断电时不会留下一份空的 settings.json
- 文件坏了（内容是坏 JSON）：当作空设置，但把坏文件改名成 settings.json.bad 留着、记一行日志——
  不能让下一次 set_value 把它悄悄盖掉，那样云绑定、CDK、录像位置、麦克风这些设置会一起没了，
  而且没有任何提示（2026-12-06）

运行：python tests/test_settings_file.py
"""

import os
from pathlib import Path
from unittest import mock

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings


def spy_replace(events=None, fail_times=0):
    """替身：Path.replace 照常换过去，顺便记下临时文件叫什么、和 fsync 谁先谁后；前 fail_times 次先抛 PermissionError。"""
    real, calls = Path.replace, []

    def replace(self, target):
        calls.append(self.name)
        if events is not None:
            events.append(f"replace:{self.name}")
        if len(calls) <= fail_times:
            raise PermissionError(32, "另一个进程正开着这个文件")
        return real(self, target)

    replace.calls = calls
    return replace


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

        # 临时文件名带进程号（托盘、记录、窗口三个进程各写各的）
        replace = spy_replace()
        with mock.patch.object(Path, "replace", replace):
            app_settings.set_value("pid", 1)
        out["临时文件名带进程号（settings.json.<pid>.tmp）"] = replace.calls == [f"settings.json.{os.getpid()}.tmp"]
        pids = []
        for pid in (111, 222):
            replace = spy_replace()
            with mock.patch.object(app_settings.os, "getpid", lambda pid=pid: pid), \
                    mock.patch.object(Path, "replace", replace):
                app_settings.set_value(f"pid{pid}", pid)
            pids += replace.calls
        out[f"两个进程用的临时文件名不一样，不互相盖（{'、'.join(pids)}）"] = (
            len(set(pids)) == 2 and app_settings.get("pid111") == 111 and app_settings.get("pid222") == 222)

        # os.replace 抛 PermissionError（别的进程正开着读）：等一会儿重试，成功就照常写
        slept, replace = [], spy_replace(fail_times=2)
        with mock.patch.object(Path, "replace", replace), \
                mock.patch.object(app_settings.time, "sleep", slept.append):
            app_settings.set_value("retried", "好了")
        out[f"PermissionError 时重试，第 3 次成功（等了 {len(slept)} 次）"] = (
            app_settings.get("retried") == "好了" and len(replace.calls) == 3)
        out[f"每次重试等 20–50 毫秒（{[round(s * 1000) for s in slept]} 毫秒）"] = (
            len(slept) == 2 and all(0.02 <= s <= 0.05 for s in slept))

        # 一直不成：抛出原来那个异常，原来的 settings.json 没动过
        before = path.read_text(encoding="utf-8")
        failed, replace = None, spy_replace(fail_times=99)
        with mock.patch.object(Path, "replace", replace), mock.patch.object(app_settings.time, "sleep", lambda s: None):
            try:
                app_settings.set_value("never", True)
            except PermissionError as e:
                failed = e
        out[f"重试 {app_settings.REPLACE_TRIES} 次仍失败：抛出原来那个 PermissionError"] = (
        isinstance(failed, PermissionError) and len(replace.calls) == app_settings.REPLACE_TRIES)
        out["写不进去时原来的 settings.json 一个字节都没动"] = path.read_text(encoding="utf-8") == before
        out["写不进去时这次的临时文件删掉了（不留 settings.json.*.tmp）"] = not list(tmp.glob("*.tmp"))

        # 先 flush + fsync 再 replace
        events = []
        replace = spy_replace(events=events)
        with mock.patch.object(Path, "replace", replace), mock.patch.object(
                app_settings.os, "fsync", lambda fd: events.append("fsync")):
            app_settings.set_value("synced", 1)
        out[f"写完先 fsync 再 replace（{' → '.join(events)}）"] = (
            len(events) == 2 and events[0] == "fsync" and events[1].startswith("replace:"))

        # 文件坏了：改名成 .bad 留着，并记一行日志（以后好查）
        path.write_text("{ 这不是 JSON", encoding="utf-8")
        logged = []
        with mock.patch.object(app_settings, "log", mock.Mock(warning=logged.append)):
            broken = app_settings.load()
        out["文件坏了：当作空设置，但把坏文件改名成 .bad 留着，不删"] = (
            broken == {} and (tmp / "settings.json.bad").is_file() and not path.exists())
        out[f"改名成 .bad 时记一行日志（{logged[0][:16] if logged else '没记'}…）"] = (
            len(logged) == 1 and "bad" in logged[0] and "settings.json" in logged[0])
        app_settings.set_value("c", 3)
        out["坏文件挪走以后照常写"] = app_settings.get("c") == 3 and app_settings.get("a") is None
    return out


def main():
    print("设置文件（原子写、坏了留证据）")
    return report(checks())


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
