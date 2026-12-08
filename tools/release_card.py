"""更新公告图（开发工具）：把这一版的更新内容做成图（官网同款黑白蓝）：横版 1920×1080 发 QQ 群、B站，
竖版 1080×1920 发抖音。

2026-12-01 用户从三个模板里选的黑白蓝；2026-12-07 用户加了抖音竖版（同样的风格，只是竖着排）。
规则见 release/做图流程.md「更新公告图」，风格不要自己改。
做法同 feature_cards.py：网页排版 → Edge 无界面截图。条数不定（有的版本 3 条，有的 10 条）：网页里的小脚本
从大字号往小试，一栏放不下就分两栏（竖版只有一栏），在放得下的字号里挑折行最少的；最小的字号也放不下就报错（删几条或改短）。

用法：python tools/release_card.py           读 release/更新内容.txt，输出 release/<版本号>截图/更新公告.png 和
                                           更新公告-竖版.png（同名的替换）
     python tools/release_card.py --keep    留下合成用的网页（排查用）
publish.py 第一段显示更新日志原文时也会出这两张图（make()），日期用 latest.json 里的发布日期。
"""

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

import code_path  # noqa: F401  先把 code/ 加进搜索路径，下面才能 import 程序代码（见 code_path.py）

ROOT = code_path.ROOT
FONTS = (ROOT / "panel" / "static" / "fonts").as_uri()  # 数字、英文用面板的 Chakra Petch（官网也用它）；中文用 Windows 自带的微软雅黑
EDGE = [Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")]
W, H, SCALE = 1280, 720, 1.5  # 画布（CSS 像素），输出放大 1.5 倍：1920×1080
FILE_NAME = "更新公告.png"
# 自动排版依次试的几种：[栏数, 最大字号, 最小字号]（CSS 像素）。一栏最小 18、两栏最小 14，再小手机上就看不清了
LAYOUTS = [[1, 34, 18], [2, 26, 14]]
SHRINK = 0.85  # 放得下的最大字号往下最多再小 15%，在这里面挑折行最少的
VER_FS, VER_MAX_W = 140, 300  # 大版本号的字号、最宽多少（CSS 像素）：版本号长（如 0.10.12）时自动缩小，免得压到右边的白色区域
# 抖音竖版：画布 720×1280，输出 1080×1920。只排一栏（竖着放两栏太窄），一栏最小 18 同横版
PORTRAIT = {"size": (720, 1280), "layouts": [[1, 36, 18]], "ver": (150, 460), "file": "更新公告-竖版.png"}
LANDSCAPE = {"size": (W, H), "layouts": LAYOUTS, "ver": (VER_FS, VER_MAX_W), "file": FILE_NAME}


class CardError(Exception):
    """出不了图：没有 Edge、更新内容放不下。"""


# 官网同款（site/style.css）：黑、白、蓝三块纯色平面，没有渐变、阴影、圆角；图标里那几根右端斜切的横杠（斜率 64/112）
CSS = """
@font-face { font-family: "Chakra Petch"; font-weight: 600; src: url("%(fonts)s/ChakraPetch-600.woff2") format("woff2"); }
@font-face { font-family: "Chakra Petch"; font-weight: 700; src: url("%(fonts)s/ChakraPetch-700.woff2") format("woff2"); }
:root { --black: #0A0B0D; --white: #FFFFFF; --blue: #0F47C4; --blue-hi: #6B98F2; --cut: 0.571; --fs: 28px; }
* { box-sizing: border-box; }
html, body { margin: 0; }
body { width: %(w)dpx; height: %(h)dpx; overflow: hidden; position: relative; background: var(--white); color: var(--black);
  font-family: "Microsoft YaHei UI", "Microsoft YaHei", sans-serif; -webkit-font-smoothing: antialiased; }
.num { font-family: "Chakra Petch", "Microsoft YaHei UI", sans-serif; }
/* 左边黑色：品牌、版本号、日期 */
.k { position: absolute; left: 0; top: 0; bottom: 0; width: 450px; padding: 48px 0 48px 56px; display: flex; flex-direction: column;
  background: var(--black); color: var(--white); }
.brand { display: flex; align-items: center; gap: 12px; }
.logo { width: 26px; height: 28px; }
.brand-name { font-family: "Chakra Petch", sans-serif; font-weight: 700; font-size: 22px; letter-spacing: 0.14em; }
.kicker { margin-top: auto; display: flex; align-items: center; gap: 12px; font-weight: 600; font-size: 15px; letter-spacing: 0.22em;
  color: rgba(255, 255, 255, 0.68); }
.slash { flex: none; display: inline-block; width: 0.9em; height: 0.72em; background: var(--blue-hi);
  clip-path: polygon(calc(0.72em * var(--cut)) 0, 100%% 0, calc(100%% - 0.72em * var(--cut)) 100%%, 0 100%%); }
.line { display: flex; align-items: center; margin-top: 26px; margin-right: -56px; font-size: 140px; }
.ver { flex: none; font-family: "Chakra Petch", sans-serif; font-weight: 700; line-height: 0.8; letter-spacing: -0.01em; }
.bar { --bh: 0.5em; flex: 1; height: var(--bh); margin-left: 0.14em; }
.bar i { display: block; height: 100%%; }
.bar-blue i { background: var(--blue); clip-path: polygon(calc(var(--bh) * var(--cut)) 0, 100%% 0, 100%% 100%%, 0 100%%); }
.bar-white { flex: 0 1 34%%; }
.bar-white i { background: var(--white); clip-path: polygon(calc(var(--bh) * var(--cut)) 0, 100%% 0, calc(100%% - var(--bh) * var(--cut)) 100%%, 0 100%%); }
.slogan { display: flex; align-items: center; margin-top: 30px; font-size: 40px; font-weight: 700; line-height: 1.2; letter-spacing: 0.04em; }
.date { margin-top: auto; font-family: "Chakra Petch", sans-serif; font-weight: 600; font-size: 18px; letter-spacing: 0.1em;
  color: rgba(255, 255, 255, 0.68); }
/* 右下蓝条：网址 + 三根斜杠 */
.b { position: absolute; left: 450px; right: 0; bottom: 0; height: 68px; padding: 0 56px 0 68px; display: flex; align-items: center;
  justify-content: space-between; background: var(--blue); color: var(--white); }
.site { font-family: "Chakra Petch", sans-serif; font-weight: 700; font-size: 20px; letter-spacing: 0.08em; }
.bars { display: flex; gap: 8px; }
.bars i { display: block; width: 46px; height: 14px; background: var(--white);
  clip-path: polygon(calc(14px * var(--cut)) 0, 100%% 0, calc(100%% - 14px * var(--cut)) 100%%, 0 100%%); }
.bars i:nth-child(2) { opacity: 0.6; } .bars i:nth-child(3) { opacity: 0.3; }
/* 右边白色：更新内容，按新增、改进、修复分组（小标签同官网更新日志页：新增蓝底，改进和其他黑底，修复黑框） */
.fit { position: absolute; left: 548px; right: 64px; top: 52px; bottom: 116px; display: flex; flex-direction: column; justify-content: center; }
.list { flex: none; column-gap: calc(var(--fs) * 1.8); }
.keep, .item { break-inside: avoid; }
.grp + .grp { margin-top: calc(var(--fs) * 0.95); }
.gh { display: flex; margin-bottom: calc(var(--fs) * 0.32); }
.gh span { display: inline-block; padding: 0.3em 0.75em; background: var(--black); color: var(--white);
  font-size: calc(var(--fs) * 0.58); font-weight: 700; letter-spacing: 0.12em; line-height: 1.3; }
.chg-new .gh span { background: var(--blue); }
.chg-fix .gh span { background: none; color: var(--black); box-shadow: inset 0 0 0 2px var(--black); }
/* 折行时两行差不多长（不剩一两个字）。试过 keep-all（只在标点处折）：窄栏里会把逗号、引号折到行首，不用 */
.item { position: relative; font-size: var(--fs); line-height: 1.4; font-weight: 600; padding: 0.3em 0 0.3em 1.15em; text-wrap: balance; }
.item::before { content: ""; position: absolute; left: 0; top: calc(0.3em + 0.7em - 0.17em); width: 0.62em; height: 0.34em;
  background: rgba(10, 11, 13, 0.36); clip-path: polygon(calc(0.34em * var(--cut)) 0, 100%% 0, calc(100%% - 0.34em * var(--cut)) 100%%, 0 100%%); }
.chg-new .item::before { background: var(--blue); }
"""

# 抖音竖版（body.p）：同样的黑、白、蓝三块，竖着排：上面黑色（品牌、版本号、"更新公告"、日期，版本号后面的蓝横杠伸到右边），
# 中间白色放更新内容（一栏），最下面整条蓝条。右边多留一点（抖音右侧有点赞、评论这一列按钮），最下面也空一段（标题、文案压在那里）
PORTRAIT_CSS = """
body.p .k { right: 0; bottom: auto; width: auto; height: 430px; padding: 52px 48px 40px 48px; }
body.p .line { margin-top: 24px; margin-right: -48px; font-size: 150px; }
body.p .slogan { margin-top: 28px; font-size: 44px; }
body.p .bar-white { flex: 0 1 40%; }
body.p .b { left: 0; height: 80px; padding: 0 48px; }
body.p .fit { left: 48px; right: 80px; top: 478px; bottom: 196px; }
"""

# 自动排版（在网页里跑）：每种 [栏数, 最大字号, 最小字号] 找放得下的最大字号，再往下最多小 15% 挑折行最少的；
# 多一栏扣 2 分（字号差不多时一栏更好读），取分最高的。结果写进 body 的 data-fit，Python 用 --dump-dom 读出来
FIT_JS = """
(function () {
  function run() {
    var v = document.querySelector('.ver'), maxW = %(ver_max)d;
    if (v.offsetWidth > maxW) v.parentNode.style.fontSize = (%(ver_fs)d * maxW / v.offsetWidth) + 'px';
    var box = document.querySelector('.fit'), list = document.querySelector('.list');
    var layouts = %(layouts)s, shrink = %(shrink)s, root = document.documentElement;
    function fits() { return list.offsetHeight <= box.clientHeight + 0.5 && list.scrollWidth <= list.clientWidth + 0.5; }
    function apply(c, fs) { list.style.columnCount = c[0]; root.style.setProperty('--fs', fs + 'px'); }
    function lines(fs) {
      var n = 0;
      list.querySelectorAll('.item').forEach(function (it) {
        var r = document.createRange(); r.selectNodeContents(it);
        var tops = Array.prototype.map.call(r.getClientRects(), function (b) { return b.top; }).sort(function (a, b) { return a - b; });
        for (var i = 0; i < tops.length; i++) if (i === 0 || tops[i] - tops[i - 1] > fs * 0.6) n++;
      });
      return n;
    }
    var best = null;
    layouts.forEach(function (c) {
      var fit = null;
      for (var fs = c[1]; fs >= c[2] - 0.001; fs -= 0.5) { apply(c, fs); if (fits()) { fit = fs; break; } }
      if (fit === null) return;
      var pick = fit, fewest = Infinity;
      for (var fs = fit; fs >= Math.max(c[2], fit * shrink) - 0.001; fs -= 0.5) {
        apply(c, fs);
        if (!fits()) continue;
        var n = lines(fs);
        if (n < fewest) { fewest = n; pick = fs; }
      }
      var score = pick - (c[0] - 1) * 2;
      if (!best || score > best.score) best = {c: c, fs: pick, score: score};
    });
    if (best) { apply(best.c, best.fs); document.body.dataset.fit = best.c[0] + ' ' + best.fs; }
    else { var last = layouts[layouts.length - 1]; apply(last, last[2]); document.body.dataset.fit = 'overflow'; }
  }
  document.fonts.ready.then(function () { setTimeout(run, 50); });
})();
"""

LOGO = ('<svg class="logo" viewBox="256 240 512 544" aria-hidden="true"><path fill="#FFFFFF" '
        'd="M256 240L384 240L384 456L664 456L600 568L384 568L384 672L568 672L504 784L256 784Z"/>'
        '<path fill="#6B98F2" d="M384 240L768 240L704 352L384 352Z"/></svg>')  # 官网顶栏的图标（site/index.html 的 #i-logo）


def rich(text):
    """转义；数字用 Chakra Petch（同宣传图标题的写法）。"""
    return re.sub(r"\d[\d:.]*", lambda m: f'<span class="num">{m.group(0)}</span>', html.escape(text, quote=False))


def page(groups, version, day, portrait=False):
    """合成用的网页。groups 是 publish.changelog_groups 的结果：[(组名, 官网的样式, [条目…])…]。portrait：抖音竖版。"""
    spec = PORTRAIT if portrait else LANDSCAPE
    (w, h), (ver_fs, ver_max) = spec["size"], spec["ver"]
    parts = []
    for name, css, items in groups:
        first, *rest = items  # 小标签和第一条绑在一起，分两栏时不会把小标签单独留在上一栏底下
        parts.append(f'<section class="grp {css}"><div class="keep"><div class="gh"><span>{html.escape(name)}</span></div>'
                     f'<div class="item">{rich(first)}</div></div>'
                     + "".join(f'<div class="item">{rich(t)}</div>' for t in rest) + "</section>")
    black = (f'<div class="k"><div class="brand">{LOGO}<span class="brand-name">EVO TRACKER</span></div>'
             f'<div class="kicker"><span class="slash"></span>版本更新</div>'
             f'<div class="line"><span class="ver">{html.escape(version)}</span><span class="bar bar-blue"><i></i></span></div>'
             f'<div class="slogan">更新公告<span class="bar bar-white"><i></i></span></div>'
             f'<div class="date">{day:%Y.%m.%d}</div></div>')
    blue = '<div class="b"><span class="site">evotracker.cn</span><span class="bars"><i></i><i></i><i></i></span></div>'
    js = FIT_JS % {"ver_fs": ver_fs, "ver_max": ver_max, "layouts": json.dumps(spec["layouts"]), "shrink": SHRINK}
    css = CSS % {"fonts": FONTS, "w": w, "h": h} + (PORTRAIT_CSS if portrait else "")
    body = '<body class="p">' if portrait else "<body>"
    return (f'<!doctype html><html><head><meta charset="utf-8"><style>{css}</style></head>'
            f'{body}{black}<div class="fit"><div class="list">{"".join(parts)}</div></div>{blue}<script>{js}</script></body></html>')


def find_edge():
    for path in EDGE:
        if path.is_file():
            return path
    raise CardError("找不到 Edge（msedge.exe）：出图要用它")


def edge_env():
    """启动 Edge 用的环境变量：去掉 __COMPAT_LAYER（Windows 的兼容性标记；Claude 桌面版的 Git Bash 里是 DetectorsAppHealth）。
    有它时 Edge 另开一个进程干活、自己马上退出：什么都不输出（出不了图），配置文件夹（tmp/edge）删掉以后又被那个进程写出来，
    每次在 %TEMP% 留下约 9 MB。2026-12-07 发 0.8.4 时只查到"Git Bash 里不出图、PowerShell 里正常"，12-08 查清是它。
    feature_cards.py、legend_icons.py 启动 Edge 时也这样去掉。"""
    return {k: v for k, v in os.environ.items() if k.upper() != "__COMPAT_LAYER"}


def edge(tmp, args, size=(W, H)):
    cmd = [str(find_edge()), "--headless=new", f"--user-data-dir={tmp / 'edge'}", "--hide-scrollbars",
           f"--window-size={size[0]},{size[1]}", f"--force-device-scale-factor={SCALE}", "--virtual-time-budget=3000", *args]
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=120, env=edge_env()).stdout


def make(groups, version, day, out, keep=False, portrait=False):
    """出图写到 out。day 是 date 或 "YYYY-MM-DD"；portrait：抖音竖版。返回排版（如 "1 栏，字号 30"）；出不了图时 raise CardError。"""
    if not groups:
        raise CardError("没有更新内容")
    if isinstance(day, str):
        day = date.fromisoformat(day)
    spec = PORTRAIT if portrait else LANDSCAPE
    tmp = Path(tempfile.mkdtemp(prefix="evo_card_"))
    try:
        page_file = tmp / "card.html"
        page_file.write_text(page(groups, version, day, portrait), encoding="utf-8")
        m = re.search(r'data-fit="([^"]*)"', edge(tmp, ["--dump-dom", page_file.as_uri()], spec["size"]))
        if not m:
            raise CardError("网页没排完版（Edge 没跑完网页里的脚本）")
        if m.group(1) == "overflow":
            raise CardError(f"更新内容太多或太长，最小的字号（{spec['layouts'][-1][2]}）也放不下：删几条或改短")
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.unlink(missing_ok=True)
        edge(tmp, [f"--screenshot={out}", page_file.as_uri()], spec["size"])
        if not out.is_file():
            raise CardError("Edge 没有截出图")
        cols, size = m.group(1).split()
        return f"{cols} 栏，字号 {float(size):g}"
    finally:
        if keep:
            print(f"    合成用的网页留在 {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


def default_path(version, portrait=False):
    return ROOT / "release" / f"{version}截图" / (PORTRAIT if portrait else LANDSCAPE)["file"]


def main():
    parser = argparse.ArgumentParser(description="把 release/更新内容.txt 做成更新公告图")
    parser.add_argument("--keep", action="store_true", help="留下合成用的网页（排查用）")
    args = parser.parse_args()
    import publish  # 分组同官网更新日志页（publish.changelog_groups）；放在这里 import，publish 也 import 本文件
    from release import NOTES
    from storage import APP_VERSION

    notes = [s.strip() for s in NOTES.read_text(encoding="utf-8").splitlines() if s.strip() and not s.strip().startswith("#")]
    for portrait in (False, True):
        out = default_path(APP_VERSION, portrait)
        try:
            layout = make(publish.changelog_groups(notes), APP_VERSION, date.today(), out, keep=args.keep, portrait=portrait)
        except CardError as e:
            sys.exit(f"出图失败（{'竖版' if portrait else '横版'}）：{e}")
        print(f"{out}（{len(notes)} 条，{layout}）")


if __name__ == "__main__":
    main()
