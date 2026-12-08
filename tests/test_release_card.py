"""更新公告图（tools/release_card.py，发版时 publish.py 也出）：分组和网页、真出一张 1920×1080 的横版和 1080×1920 的
抖音竖版、条数多时分两栏、太多太长时报错、publish.py 出不了图时只提醒不停下。出图要 Edge（Windows 自带），没有就跳过那几项。
不用截图。Git Bash、PowerShell 里都能跑（启动 Edge 时去掉环境变量 __COMPAT_LAYER，见 release_card.edge_env；
2026-12-08 以前在 Claude 桌面版的 Git Bash 里 Edge 不输出，出图那几项没通过）。
"""

import sys
import tempfile
from pathlib import Path

from fake_game import ROOT, report  # 要在项目代码之前导入（设置临时数据文件夹）

sys.path.insert(0, str(ROOT / "tools"))
import publish  # noqa: E402  tools/publish.py（分组用它的 changelog_groups，和官网更新日志页一样）
import release_card  # noqa: E402  tools/release_card.py

from PIL import Image  # noqa: E402

# 0.7.6 的更新内容（固定写在这里，不读 release/更新内容.txt：那个每版都换）
NOTES_076 = ["新增：录像现在可以选择用自己的 OBS 进行录制", "新增：录像页现已支持批量删除", "新增：设置页现可以一键发送日志给开发者",
             "新增：支持 5:4 画面比例", "改进：英文界面适配新赛季的大厅、外卡模式和数据页", "改进：Windows 10 录像时屏幕上不再出现黄框",
             "改进：靶场里的录像不再保留"]
# 10 条、有一条很长（以前几版的更新内容）：一栏放不下，要分两栏
NOTES_MANY = ["新增：重磅新增！新增全新赛事板块",
              "新增：录像功能：现在可以自动记录你的高光时刻了！（本功能尚处在内测阶段，如果出现卡顿、掉帧情况请酌情关闭）",
              "新增：看直播支持 Twitch", "新增：新增第 31 赛季的轮换地图「电力区域」", "改进：优化设置页", "改进：段位识别逻辑改进",
              "改进：总结页读得更快", "修复：一键更新点击问题", "修复：录像\"在资源管理器中显示\"（感谢 KellyCaesar）", "修复：A 卡无法录像问题"]


def check_page():
    html = release_card.page(publish.changelog_groups(["新增：支持 5:4 画面比例", "修复：<b>不能</b>注入", "随便写的一条"]),
                             "0.7.6", release_card.date(2026, 12, 1))
    return {
        "网页：按新增、修复、其他分组，小标签用官网更新日志页的样式（新增 chg-new、修复 chg-fix）":
            'grp chg-new' in html and 'grp chg-fix' in html and '<span>其他</span>' in html,
        "网页：条目里的 < > 转义了，数字用面板的数字字体": "&lt;b&gt;不能&lt;/b&gt;" in html and '<span class="num">5:4</span>' in html,
        "网页：版本号、发布日期、网址都在": ">0.7.6<" in html and "2026.12.01" in html and "evotracker.cn" in html,
        "网页：横版不带竖版的样式": '<body class="p">' not in html and "body.p .k" not in html,
        "网页：竖版用 720×1280 的画布、只排一栏": all(s in release_card.page(
            publish.changelog_groups(NOTES_076), "0.7.6", release_card.date(2026, 12, 1), portrait=True)
            for s in ('<body class="p">', "width: 720px; height: 1280px", "[[1, 36, 18]]")),
    }


def check_images(tmp):
    try:
        release_card.find_edge()
    except release_card.CardError as e:
        print(f"  ⏭ 跳过出图的几项：{e}")
        return {}
    checks = {}
    out = tmp / "076.png"
    layout = release_card.make(publish.changelog_groups(NOTES_076), "0.7.6", "2026-12-01", out)
    size = Image.open(out).size if out.is_file() else None
    print(f"    0.7.6 的 7 条：{layout}，{size}")
    checks["0.7.6 的 7 条：出了 1920×1080 的 PNG，一栏排得下"] = size == (1920, 1080) and layout.startswith("1 栏")

    out = tmp / "076-portrait.png"
    layout = release_card.make(publish.changelog_groups(NOTES_076), "0.7.6", "2026-12-01", out, portrait=True)
    size = Image.open(out).size if out.is_file() else None
    print(f"    0.7.6 的 7 条（竖版）：{layout}，{size}")
    checks["0.7.6 的 7 条（抖音竖版）：出了 1080×1920 的 PNG"] = size == (1080, 1920) and layout.startswith("1 栏")

    out = tmp / "many-portrait.png"
    layout = release_card.make(publish.changelog_groups(NOTES_MANY), "0.7.6", "2026-12-01", out, portrait=True)
    print(f"    10 条（有一条很长，竖版）：{layout}")
    checks["10 条、有一条很长（竖版）：一栏也排得下"] = out.is_file() and layout.startswith("1 栏")

    out = tmp / "many.png"
    layout = release_card.make(publish.changelog_groups(NOTES_MANY), "0.7.6", "2026-12-01", out)
    print(f"    10 条（有一条很长）：{layout}")
    checks["10 条、有一条很长：自动分两栏，不溢出"] = out.is_file() and layout.startswith("2 栏")

    try:
        release_card.make(publish.changelog_groups([f"新增：{'很长的一条更新内容' * 13}" for _ in range(10)]),
                          "0.7.6", "2026-12-01", tmp / "too_much.png")
        too_much = False
    except release_card.CardError as e:
        print(f"    10 条 × 117 字：{e}")
        too_much = "放不下" in str(e)
    checks["10 条、每条一百多字：报'放不下'，不出一张溢出的图"] = too_much and not (tmp / "too_much.png").exists()
    return checks


def check_publish(tmp):
    """publish.py 第一段显示更新日志原文时顺手出图：出不了图只打一句提醒，不能让发布停下。"""
    latest = {"version": "0.7.6", "date": "2026-12-01", "notes": NOTES_076}
    saved_path, saved_make = release_card.default_path, release_card.make
    calls = []
    release_card.default_path = lambda version, portrait=False: (
        tmp / f"{version}截图" / (release_card.PORTRAIT if portrait else release_card.LANDSCAPE)["file"])

    def broken(*args, **kwargs):
        raise release_card.CardError("找不到 Edge（msedge.exe）：出图要用它")

    def fake(groups, version, day, out, keep=False, portrait=False):
        calls.append((groups, version, day, out, portrait))
        return "1 栏，字号 30"

    try:
        release_card.make = broken
        publish.make_card(latest)
        survived = True
    except Exception as e:  # noqa: BLE001  任何异常都算没通过
        print(f"    出图失败时 make_card 报了 {e!r}")
        survived = False
    finally:
        release_card.make = fake
    try:
        publish.make_card(latest)
    finally:
        release_card.default_path, release_card.make = saved_path, saved_make
    return {
        "publish.py：出不了图只提醒，发布照常往下走": survived,
        "publish.py：用同样的分组、版本号和 latest.json 里的发布日期出横版、竖版两张，存到 release/<版本号>截图/":
            len(calls) == 2 and all(c[0] == publish.changelog_groups(NOTES_076) and c[1:3] == (publish.APP_VERSION, "2026-12-01")
                                    for c in calls)
            and [(c[3], c[4]) for c in calls] == [(tmp / f"{publish.APP_VERSION}截图" / "更新公告.png", False),
                                                  (tmp / f"{publish.APP_VERSION}截图" / "更新公告-竖版.png", True)],
    }


def main():
    print("更新公告图：分组和网页、出图、条数多时分两栏、太多时报错、publish.py 出不了图不停下")
    with tempfile.TemporaryDirectory(prefix="evo-card-") as tmp:
        tmp = Path(tmp)
        checks = check_page()
        checks.update(check_images(tmp))
        checks.update(check_publish(tmp))
    return report(checks)


if __name__ == "__main__":
    raise SystemExit(0 if main() else 1)
