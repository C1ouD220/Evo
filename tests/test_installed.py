"""安装版（installed.py、tools/installer.py、tools/evo.iss，2026-11-30 用户定的）：

- 认得是不是安装版（有卸载程序和它的记录）
- "应用和功能"里的登记：一键更新后改版本号、记下数据文件夹（给卸载程序问要不要删数据用），已经一样不再写
- 原地变成安装版：哪些情况不能变（源码运行、已经是、没带小安装程序、临时文件夹、别处已有一份安装版、写不进去）；
  运行小安装程序的参数（静默、装到现在的文件夹、要桌面快捷方式时 /MERGETASKS）；没做完、被拦住时照旧当压缩包版
- 一键更新好以后：变成安装版、窗口顶部问一次要不要桌面快捷方式；回答"不用了"不再问，"加上"再跑一次小安装程序
- 面板：顶部的提问、按钮、没带口令被拒绝
- 打包：版本号换成只有数字的；装了 Inno Setup 7 时真的编一次两种安装程序（只登记的、正式的），确认 evo.iss 编得过
注册表都写在测试用的位置（HKCU\\Software\\Evo-test-installed），小安装程序换成假的，不碰真的登记和开始菜单。
（不和 test_autostart 共用 Software\\Evo-test：全部测试几组同时跑，两边收尾删对方还在用的项会撞上，0.8.5 发版时遇到过）

运行：python tests/test_installed.py
"""

import subprocess
import sys
import tempfile
import winreg
from pathlib import Path
from unittest import mock

from fake_game import ROOT, report  # 要在项目代码之前导入（设置临时数据文件夹）

import app_settings  # noqa: E402
import installed  # noqa: E402
import panel_app  # noqa: E402
import paths  # noqa: E402
import storage  # noqa: E402

sys.path.insert(0, str(ROOT / "tools"))
import installer  # noqa: E402

BASE_KEY = r"Software\Evo-test-installed"
TEST_KEY = BASE_KEY + r"\Uninstall\{TEST}_is1"
BASE = Path(tempfile.mkdtemp(prefix="evo-installed-"))


def folder(name, evo=True, installed_=False):
    f = BASE / name
    f.mkdir(parents=True, exist_ok=True)
    if evo:
        (f / "Evo.exe").write_bytes(b"")
    if installed_:
        (f / "unins000.exe").write_bytes(b"")
        (f / "unins000.dat").write_bytes(b"")
    return f


def set_key(location, version="0.7.6"):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, TEST_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, f"{location}\\")
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, version)


def key_value(name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, TEST_KEY) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def remove_key():
    for sub in (TEST_KEY, BASE_KEY + r"\Uninstall", BASE_KEY):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
        except OSError:
            pass


def fake_stub(code=0, make=True):
    """假的小安装程序：记下参数；make=True 时像真的一样在 /DIR 里放卸载程序。"""
    calls = []

    def run(args, **kw):
        calls.append(args)
        if make:
            target = Path(next(a for a in args if a.startswith("/DIR="))[5:])
            (target / "unins000.exe").write_bytes(b"")
            (target / "unins000.dat").write_bytes(b"")
        return subprocess.CompletedProcess(args, code)

    return calls, run


def module_checks():
    out = {}
    half = folder("half")
    (half / "unins000.exe").write_bytes(b"")
    out["只有卸载程序、没有它的记录：不算安装版"] = not installed.is_installed(half)
    out["卸载程序和记录都在：是安装版"] = installed.is_installed(folder("inst", installed_=True))

    app = folder("reg-app", installed_=True)
    data = BASE / "reg-data"
    set_key(app, "0.7.6")
    logs = []
    out["一键更新后：版本号改成现在的"] = (
        installed.sync_registry(logs.append, app, TEST_KEY, "0.7.7", data) and key_value("DisplayVersion") == "0.7.7"
        and "0.7.6 改成了 0.7.7" in logs[-1])
    out["记下数据文件夹（卸载程序用）"] = key_value("EvoDataDir") == str(data)
    out["已经一样：不再改、不记日志"] = not installed.sync_registry(logs.append, app, TEST_KEY, "0.7.7", data) and len(logs) == 1
    out["数据文件夹换了：跟着改"] = (not installed.sync_registry(logs.append, app, TEST_KEY, "0.7.7", BASE / "moved")
                             and key_value("EvoDataDir") == str(BASE / "moved"))
    out["不是这个文件夹的登记（别处的安装版）：不动"] = (
        not installed.sync_registry(logs.append, folder("elsewhere", installed_=True), TEST_KEY, "0.7.8", data)
        and key_value("DisplayVersion") == "0.7.7")
    out["压缩包版：不动登记"] = not installed.sync_registry(logs.append, folder("zip"), TEST_KEY, "0.7.8", data)
    remove_key()

    stub = BASE / "stub" / "Evo-register.exe"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_bytes(b"")
    zipped = folder("zipped")
    with mock.patch.object(paths, "_in_temp", lambda p: False):
        reason = lambda f, **kw: installed.cannot_register(f, **{"frozen": True, "stub": stub, "key_path": TEST_KEY, **kw})  # noqa: E731
        out["压缩包版：可以原地变成安装版"] = reason(zipped) is None
        out["用源码运行：不变"] = reason(zipped, frozen=False) == "用源码运行"
        out["已经是安装版：不变"] = reason(app) == "已经是安装版"
        out["这个版本没带小安装程序：不变"] = "没带" in reason(zipped, stub=BASE / "没有.exe")
        out["磁盘根目录：不变"] = "根目录" in reason(Path("C:\\"))
        other = folder("other-installed", installed_=True)
        set_key(other)
        out["别处已经有一份安装版（还在）：不变"] = "已经有一份安装版" in reason(zipped)
        (other / "Evo.exe").unlink()
        out["别处登记的那份已经不在了：照样能变"] = reason(zipped) is None
        remove_key()
        with mock.patch.object(installed.tempfile, "TemporaryFile", side_effect=PermissionError):
            out["程序文件夹写不进去：不变"] = reason(zipped) == "程序文件夹写不进去"
    with mock.patch.object(paths, "_in_temp", lambda p: True):
        out["在临时文件夹里（压缩包里直接双击）：不变"] = "临时文件夹" in installed.cannot_register(
            zipped, frozen=True, stub=stub, key_path=TEST_KEY)

    calls, run = fake_stub()
    logs = []
    with mock.patch.object(installed.subprocess, "run", run):
        ok = installed.register(logs.append, exe_dir=zipped, stub=stub, log_dir=BASE / "logs")
    args = calls[0]
    out["小安装程序：静默、装到现在的文件夹、记录写进数据文件夹的 logs"] = (
        ok and "/VERYSILENT" in args and f"/DIR={zipped}" in args
        and f"/LOG={BASE / 'logs' / installed.REGISTER_LOG}" in args and not any("MERGETASKS" in a for a in args))
    calls, run = fake_stub()
    with mock.patch.object(installed.subprocess, "run", run):
        installed.register(logs.append, desktop=True, exe_dir=folder("desk"), stub=stub, log_dir=BASE / "logs")
    out["要桌面快捷方式：加上 /MERGETASKS=desktopicon"] = "/MERGETASKS=desktopicon" in calls[0]
    calls, run = fake_stub(code=1, make=False)
    with mock.patch.object(installed.subprocess, "run", run):
        bad = installed.register(logs.append, exe_dir=folder("fail"), stub=stub, log_dir=BASE / "logs")
    out["小安装程序没做完：照旧当压缩包版，日志写返回码"] = not bad and "返回码 1" in logs[-1]
    with mock.patch.object(installed.subprocess, "run", side_effect=OSError("被拦住")):
        bad = installed.register(logs.append, exe_dir=folder("blocked"), stub=stub, log_dir=BASE / "logs")
    out["被杀毒软件拦住（跑不起来）：照旧当压缩包版"] = not bad and "没跑成" in logs[-1]

    fresh = folder("after-update")
    calls, run = fake_stub()
    logs = []
    app_settings.set_value(installed.DESKTOP_ASK_KEY, None)
    with mock.patch.object(installed.subprocess, "run", run), mock.patch.object(paths, "_in_temp", lambda p: False), \
            mock.patch.object(installed, "UNINSTALL_KEY", TEST_KEY), mock.patch.object(paths, "EXE_DIR", fresh):
        changed = installed.after_update(logs.append, fresh, frozen=True, stub=stub, log_dir=BASE / "logs")
        out["一键更新好以后：原地变成安装版，不直接加桌面快捷方式"] = (
            changed and installed.is_installed(fresh) and not any("MERGETASKS" in a for a in calls[0])
            and "已原地变成安装版" in logs[-1])
        out["然后窗口顶部问一次要不要桌面快捷方式"] = installed.ask_desktop()
        out["已经是安装版：不再跑小安装程序"] = (not installed.after_update(logs.append, fresh, frozen=True, stub=stub)
                                     and len(calls) == 1)
        out["回答\"不用了\"：不再问，也不跑小安装程序"] = installed.answer_desktop(logs.append, False) and not installed.ask_desktop() \
            and len(calls) == 1
        app_settings.set_value(installed.DESKTOP_ASK_KEY, True)
        with mock.patch.object(installed, "REGISTER_EXE", stub):
            out["回答\"加上\"：再跑一次小安装程序，带上桌面快捷方式"] = (
                installed.answer_desktop(logs.append, True) and "/MERGETASKS=desktopicon" in calls[-1]
                and not installed.ask_desktop())
    return out


def panel_checks():
    out = {}
    panel_app.app.config["DB"] = str(BASE / "panel.db")
    storage.connect(panel_app.app.config["DB"]).close()
    client, token = panel_app.app.test_client(), panel_app.app.config["TOKEN"]
    ask = "要在桌面加一个 Evo 的快捷方式吗？"
    inst = folder("panel-app", installed_=True)
    app_settings.set_value("update_auto", False)
    with mock.patch.object(paths, "EXE_DIR", inst), mock.patch.object(panel_app, "ask_autostart", lambda: False):
        app_settings.set_value(installed.DESKTOP_ASK_KEY, True)
        page = client.get("/").get_data(as_text=True)
        out["刚变成安装版：页面顶部问要不要桌面快捷方式"] = ask in page and 'aria-labelledby="h-ask-desktop"' in page
        out["这时不同时问匿名统计（一次只问一件事）"] = "愿意发送匿名的对局数据" not in page
        out["没带口令：拒绝"] = client.post("/installed/desktop-shortcut", data={"on": "0"}).status_code == 403
        got = client.post("/installed/desktop-shortcut", data={"token": token, "on": "0", "next": "/"},
                          follow_redirects=True).get_data(as_text=True)
        out["点了\"不用了\"：回到原来的页面，不再问"] = ask not in got and not app_settings.get(installed.DESKTOP_ASK_KEY)
    app_settings.set_value(installed.DESKTOP_ASK_KEY, True)
    with mock.patch.object(paths, "EXE_DIR", folder("panel-zip")), mock.patch.object(panel_app, "ask_autostart", lambda: False):
        out["不是安装版（比如又换回了压缩包）：不问"] = ask not in client.get("/").get_data(as_text=True)
    app_settings.set_value(installed.DESKTOP_ASK_KEY, None)
    app_settings.set_value("update_auto", None)
    return out


def installer_checks():
    out = {}
    out["exe 属性里的版本号只要数字：0.7.7 → 0.7.7.0，测试版去掉 b"] = (
        installer.num_version("0.7.7") == "0.7.7.0" and installer.num_version("0.7.0b2") == "0.7.0.0")
    out["小安装程序的位置和 Evo 里找的一样"] = str(installer.STUB_REL).replace("\\", "/") == "_internal/setup/Evo-register.exe" \
        and installed.REGISTER_EXE.parts[-2:] == ("setup", "Evo-register.exe")
    if installer.find_iscc() is None:
        print("  ⏭ 没装 Inno Setup 7（winget install JRSoftware.InnoSetup.7 --scope user）：不真的编安装程序")
        return out
    app = folder("build/Evo")
    (app / "_internal").mkdir(exist_ok=True)
    (app / "_internal" / "x.txt").write_text("x")
    stub = installer.register_stub("0.7.7", app)
    out["真的编只登记的小安装程序（evo.iss 加 REGISTER_ONLY），放进 _internal/setup"] = (
        stub.is_file() and stub.stat().st_size > 500_000)
    zip_path = BASE / "build" / "Evo-0.7.7-win64.zip"
    import zipfile

    with zipfile.ZipFile(zip_path, "w") as z:
        for f in app.rglob("*"):
            if f.is_file():
                z.write(f, (Path("Evo") / f.relative_to(app)).as_posix())
    exe, digest = installer.build_setup(zip_path, "0.7.7", BASE / "build")
    out["真的编正式的安装程序，写 .sha256"] = (
        exe.name == "Evo-0.7.7-setup.exe" and exe.is_file()
        and (BASE / "build" / "Evo-0.7.7-setup.exe.sha256").read_text(encoding="utf-8").startswith(digest))
    out["AppId 和 Evo 里认的一样"] = installed.APP_ID in installer.ISS.read_text(encoding="utf-8")
    return out


def main():
    print("安装版（认得安装版、应用和功能里的登记、原地变成安装版、桌面快捷方式的提问、打包）")
    remove_key()
    try:
        checks = {**module_checks(), **panel_checks(), **installer_checks()}
    finally:
        remove_key()
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
