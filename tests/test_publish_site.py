"""发版时改官网下载区（tools/publish.py 的 update_site、SITE_FIELDS，2026-12-01 起"常规下载"是安装程序）：

- 用一份假的下载区：版本号、安装程序和免安装版（压缩包）的链接、大小、两个 SHA-256 都换成新的；再跑一次说"不用改"
- 国内下载链接（data-mirror）：保持指向 Mirror酱 说明窗口（#cn-mirror），不动
- 写法变了（少一处标记）就停下，不悄悄只改一半
- 本机有 site/index.html 时（官网只在开发电脑上，GitHub 上没有）：真的官网按现在的写法能被找全（只在副本上改）

运行：python tests/test_publish_site.py
"""

import re
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock

from fake_game import ROOT, report  # 要在项目代码之前导入（设置临时数据文件夹）

sys.path.insert(0, str(ROOT / "tools"))
import publish  # noqa: E402  tools/publish.py

BASE = Path(tempfile.mkdtemp(prefix="evo-publish-site-"))
OLD_SETUP, OLD_ZIP = "a" * 64, "b" * 64
NEW_SETUP, NEW_ZIP = "c" * 64, "d" * 64

PAGE = f"""<p class="meta"><span>v0.7.6 预览版</span><span data-size="setup">约 88 MB</span></p>
<h3>Evo 0.7.6 预览版</h3>
<p class="download-meta">安装程序 · <span data-size="setup">约 88 MB</span></p>
<a class="btn btn-primary" href="https://dl.evotracker.cn/Evo-0.7.6-setup.exe">常规下载</a>
<a class="btn btn-ghost" data-mirror href="#cn-mirror">备用下载</a>
<p class="download-alt">下载<a href="https://dl.evotracker.cn/Evo-0.7.6-win64.zip">免安装版</a>，<span data-size="zip">约 113 MB</span></p>
<p class="hash"><span>安装程序</span><code data-sha="setup">{OLD_SETUP}</code></p>
<p class="hash"><span>免安装版</span><code data-sha="zip">{OLD_ZIP}</code></p>
<div class="modal" id="cn-mirror"><a href="https://dl.evotracker.cn/Evo-0.7.6-setup.exe">常规下载</a></div>
"""


def run(page_text, setup_size=91 * 2**20, zip_size=118 * 2**20):
    """在副本上跑一次 update_site，返回 (改了没有, 改完的网页, 打出来的话或停下的原因)。"""
    index, setup = BASE / "index.html", BASE / "setup.exe"
    index.write_bytes(page_text.encode("utf-8"))
    setup.write_bytes(b"\0" * setup_size)
    printed = []
    with mock.patch.object(publish, "INDEX", index), mock.patch.object(publish, "SETUP", setup), \
            mock.patch("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a)))):
        try:
            changed = publish.update_site(NEW_ZIP, zip_size, NEW_SETUP, dry_run=False)
        except publish.Stop as e:
            return None, index.read_bytes().decode("utf-8"), str(e)
    return changed, index.read_bytes().decode("utf-8"), "\n".join(printed)


def fake_page_checks():
    v = publish.APP_VERSION
    changed, html, _ = run(PAGE)
    again, html2, said = run(html)
    out = {
        "换成新版本：首屏和下载区标题的版本号": changed and f"<span>v{v} 预览版</span>" in html and f"<h3>Evo {v} 预览版</h3>" in html,
        "常规下载和 Mirror酱 窗口里的常规下载都换成这一版的安装程序": html.count(publish.SETUP_URL) == 2 and "0.7.6-setup" not in html,
        "免安装版链接换成这一版的压缩包": html.count(publish.ZIP_URL) == 1 and "0.7.6-win64" not in html,
        "大小：安装程序两处、免安装版一处": html.count('data-size="setup">约 91 MB') == 2 and 'data-size="zip">约 118 MB' in html,
        "两个 SHA-256 各换各的": f'data-sha="setup">{NEW_SETUP}<' in html and f'data-sha="zip">{NEW_ZIP}<' in html
                                 and OLD_SETUP not in html and OLD_ZIP not in html,
        "国内下载链接保持指向 Mirror酱 说明窗口（#cn-mirror），不动": 'data-mirror href="#cn-mirror"' in html,
        "再跑一次：已经是这个版本，不用改": again is False and html2 == html and "不用改" in said,
    }
    broken = PAGE.replace('<code data-sha="zip">', "<code>")
    changed, html, said = run(broken)
    out["少了免安装版 SHA-256 的标记：停下、网页一个字没改"] = changed is None and "免安装版 SHA-256" in said and html == broken
    two_mirrors = PAGE.replace('<a class="btn btn-primary"', '<a data-mirror class="btn btn-primary"')
    changed, html, said = run(two_mirrors)
    out["国内下载链接多了一处：停下"] = changed is None and "data-mirror" in said
    return out


def real_site_checks():
    index = publish.INDEX  # 官网仓库在 Evo 仓库旁边（E:\Evo-Apex\site）
    if not index.is_file():
        print("  ⏭ 没有 site/index.html（官网只在开发电脑上）：不查真的官网")
        return {}
    text = index.read_bytes().decode("utf-8")
    found = {label: len(re.findall(pattern, text)) == expected for label, pattern, expected in publish.SITE_FIELDS}
    changed, html, said = run(text)
    copy_ok = changed is not None and html.count(publish.SETUP_URL) == 2 and NEW_SETUP in html and NEW_ZIP in html
    return {
        f"真的官网：{'、'.join(label for label, ok in found.items() if not ok) or '每一处'}都找得到": all(found.values()),
        "真的官网（副本）：update_site 换得全" + ("" if copy_ok else f"（{said}）"): copy_ok,
    }


def main():
    print("发版时改官网下载区（安装程序、免安装版、两个 SHA-256）")
    try:
        return report({**fake_page_checks(), **real_site_checks()})
    finally:
        shutil.rmtree(BASE, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
