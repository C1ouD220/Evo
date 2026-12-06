"""面板启动时挑端口（被别的程序占着的端口不硬绑：默认端口被占就往后挑空闲的，全占满时给一句人话并退出）。

- pick_port：真的占住端口（socket bind + listen）再调，跳过占着的、返回下一个空闲的；试的几个都占着时返回 None
- Windows 的毛病：端口上已经有服务器听着（两边都开 SO_REUSEADDR，werkzeug 就是这样）时，再 bind 也"成功"，
  却一个请求都收不到（浏览器白屏）。所以用 connect_ex 探，和 evo_app.port_free 一个判据，不靠 bind 判断
- main()：不带 --port 时从 5000 起在 5000–5019 里挑，打印的"面板地址"、真正起服务的端口、浏览器打开的地址
  都是真正用上的那个；5000–5019 都被占着时说一句人话、返回 1、不起服务
- main()：用 --port 明确要的端口被占用时报错退出（返回 1）、不起服务、不打浏览器——不硬绑，也不偷偷换端口
- 探测完到真正绑定之间端口刚被抢走时（Werkzeug 把 OSError 转成 SystemExit）：也给人话，不甩一堆报错
- 测试自己起的 socket、假的服务都在 finally 里关掉，不留端口和进程

运行：python tests/test_panel_port.py
"""

import contextlib
import io
import socket
from unittest.mock import patch

from fake_game import report  # 要在项目代码之前导入（设置临时数据文件夹）

import panel_app


class FakeTimer:
    """threading.Timer 的替身：只记下要打开哪个地址，不真的等 1 秒。"""

    calls = []

    def __init__(self, delay, func, args=()):
        self.func, self.args = func, args
        FakeTimer.calls.append(self)

    def start(self):
        pass


def occupy(port):
    """真的占住 127.0.0.1:port（bind + listen），返回要记得关掉的 socket。
    开 SO_REUSEADDR：werkzeug、http.server 起的服务都是这样，Windows 上这才会让后来者 bind "成功"却收不到请求。
    不设 accept：探测（connect_ex）连上就走了，排队的连接留在 backlog 里；backlog 只给 1 的话第二次探测会被
    Windows 重置成"连不上"，看起来像空闲，所以给大一点（真正的服务器也是）。"""
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(16)
    return sock


def free_run(count, start=5600):
    """找一段连着的空闲端口（从 5600 往上找，不碰 5000–5019：本机可能真的开着 Evo），返回第一个。"""
    for base in range(start, start + 500):
        socks = []
        try:
            for port in range(base, base + count):
                socks.append(occupy(port))
        except OSError:
            continue  # 这一段被别的程序占着，换下一段
        finally:
            for sock in socks:
                sock.close()
        return base
    return None


def run_main(argv, run=None):
    """跑一次 main()：起服务换成只记参数的假函数（不真的监听），浏览器换成只记地址的假 Timer。
    返回 (main 的返回值, 打印的文字, 起服务时用的参数)。"""
    seen = {}

    def fake_run(**kwargs):
        seen["run"] = kwargs

    output = io.StringIO()
    FakeTimer.calls = []
    with patch("sys.argv", ["panel_app.py", *argv]), \
            patch.object(panel_app.app, "run", run or fake_run), \
            patch.object(panel_app.threading, "Timer", FakeTimer), \
            contextlib.redirect_stdout(output):
        code = panel_app.main()
    return code, output.getvalue(), seen


def checks():
    out = {}
    base = free_run(4)
    out["找一段连着的空闲端口（5600 往上，不碰 5000–5019）"] = base is not None
    if base is None:
        return out

    out[f"port_free：{base} 没人听着时算空闲"] = panel_app.port_free(base)

    # 1) 真的占住一个端口：探测说不空闲，挑端口跳到下一个
    held = occupy(base)
    try:
        out[f"port_free：{base} 有人听着（真的 bind + listen）时不算空闲"] = not panel_app.port_free(base)
        out[f"pick_port：{base} 被占着时跳过它、跳到 {base + 1}"] = panel_app.pick_port(base, 2) == base + 1
        out[f"pick_port：从 {base} 起只试 1 个、它被占着时返回 None"] = panel_app.pick_port(base, 1) is None
    finally:
        held.close()

    # 2) 连占两个、连占三个
    first, second = occupy(base), occupy(base + 1)
    try:
        out[f"pick_port：{base}、{base + 1} 都占着时跳到 {base + 2}"] = panel_app.pick_port(base, 3) == base + 2
    finally:
        first.close()
        second.close()

    held = [occupy(port) for port in (base, base + 1, base + 2)]
    try:
        out["pick_port：试的 3 个端口都占着时返回 None"] = panel_app.pick_port(base, 3) is None
    finally:
        for sock in held:
            sock.close()

    # 3) 白屏那个现象：端口有人听着，再 bind 仍然"成功"（所以不能靠 bind 判断），pick_port 照样跳过去
    held = occupy(base)
    sneaky = socket.socket()
    sneaky.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        try:
            sneaky.bind(("127.0.0.1", base))
            sneaky.listen(1)
            reused = True
        except OSError:
            reused = False
        if reused:
            out[f"现象：{base} 有人听着时再 bind 也“成功”（SO_REUSEADDR）——照样被 pick_port 跳过"] = (
                panel_app.pick_port(base, 2) == base + 1)
    finally:
        sneaky.close()
        held.close()
    if not reused:
        print("  ⏭ 跳过：这台电脑上 SO_REUSEADDR 没能重复 bind，试不出白屏那个现象")

    # 4) 默认从 5000 起、试 5000–5019，和 evo_app.py 挑端口用的一样
    out["默认从 5000 起、试 5000–5019（和 evo_app.py 挑端口用的一样）"] = (
        panel_app.PANEL_PORTS == range(5000, 5020)
        and panel_app.pick_port.__defaults__ == (panel_app.PANEL_PORTS.start, len(panel_app.PANEL_PORTS)))

    # 5) 不带 --port：5000 被占用时改用挑出来的端口，打印、起服务、浏览器都是它
    with patch.object(panel_app, "port_free", lambda port: port not in (5000, 5001)):
        code, said, seen = run_main([])
    out["默认端口 5000 被占用时改用 5002：打印、起服务、浏览器都是 5002"] = (
        code is None
        and seen.get("run", {}).get("port") == 5002
        and "端口 5000 被占用，改用 5002。" in said
        and "面板地址: http://127.0.0.1:5002/" in said
        and FakeTimer.calls and FakeTimer.calls[0].args == ["http://127.0.0.1:5002/"])
    out["起服务仍然只绑本机 127.0.0.1、不开 debug"] = (
        seen.get("run", {}).get("host") == "127.0.0.1" and seen.get("run", {}).get("debug") is False)

    # 6) 5000–5019 都被占着：一句话，返回 1，不起服务也不开浏览器
    with patch.object(panel_app, "port_free", lambda port: False):
        code, said, seen = run_main([])
    out["5000–5019 都被占着：说一句人话、返回 1、不起服务、不打浏览器"] = (
        code == 1 and "5000–5019 都被占着" in said and "run" not in seen and not FakeTimer.calls)

    # 7) --port 被真的占着：报错退出，不硬绑也不偷偷换端口
    held = occupy(base)
    try:
        code, said, seen = run_main(["--port", str(base)])
    finally:
        held.close()
    out[f"--port {base} 被占用：报错退出（返回 1）、不起服务、不打浏览器"] = (
        code == 1 and f"端口 {base} 被占用" in said and "run" not in seen and not FakeTimer.calls)

    # 8) --port 空闲时就用它
    code, said, seen = run_main(["--port", str(base)])
    out[f"--port {base} 空闲时照用，打印的就是 {base}"] = (
        code is None and seen.get("run", {}).get("port") == base
        and f"面板地址: http://127.0.0.1:{base}/" in said)

    # 9) 探测完到真正绑定之间被抢走：Werkzeug 的 SystemExit(1)（__context__ 是 OSError）也要给人话
    def busy_run(**kwargs):
        try:
            raise OSError(10048, "端口刚被别的程序抢走")
        except OSError:
            raise SystemExit(1)

    code, said, seen = run_main(["--port", str(base)], run=busy_run)
    out["探测完端口又被抢走（Werkzeug 的 SystemExit）：给一句人话，不甩一堆报错"] = (
        code == 1 and "绑定失败" in said and "Traceback" not in said)
    return out


def main():
    print("面板启动时挑端口（被占用时往后挑、全占满时说一句、--port 被占报错）")
    return report(checks())


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
