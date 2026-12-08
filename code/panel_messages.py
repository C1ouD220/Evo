"""Evo 窗口的「消息」页面（消息中心，2026-12-05 用户定的，组队大厅二期；记录在 messages.py，页面 panel/templates/messages.html）。

- 侧边栏一个铃铛（_side.html：展开时在标志右边、收起时在最下面），上面是没读的条数（panel_app 的 template_globals 给 unread_messages；
  页面开着时每 30 秒问一次 /messages/unread 更新，只读本机文件、不联网）
- GET  /messages?kind=squad|notice|live|update|pc：最近 30 天的消息，新的在前；按种类筛。打开就算读过（这一页上没读的照样标出来）
- POST /messages/clear：清空（要口令，页面上先确认）
- GET  /messages/unread：{"unread": 没读的条数}（只是一个数，不要口令）
可以点的地址：Evo 里的页面（/squad 等）在窗口里打开；公告的链接是开发者写的网址，在浏览器里打开。
"""

import time
from datetime import datetime

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

import messages

bp = Blueprint("messages", __name__)

LINK_TEXT = {"squad": "去组队页", "live": "去电竞页", "update": "去更新", "notice": "详情", "pc": "去录像设置"}


def when_text(at, now=None):
    """消息的时间：今天 21:03 / 昨天 21:03 / 12月3日 21:03。"""
    when = datetime.fromtimestamp(at)
    today = datetime.fromtimestamp(now if now is not None else time.time()).date()
    days = (today - when.date()).days
    day = {0: "今天", 1: "昨天"}.get(days, f"{when.month}月{when.day}日")
    return f"{day} {when:%H:%M}"


def _view(m, now):
    link = m["link"] or None
    external = bool(link) and link.startswith(("https://", "http://"))
    if link and not external and not link.startswith("/"):
        link = None  # 只认 Evo 里的地址和网址
    return {**m, "when": when_text(m["at"], now), "link": link, "external": external,
            "link_text": LINK_TEXT.get(m["kind"], "去看看")}


@bp.route("/messages")
def page():
    kind = request.args.get("kind")
    kind = kind if kind in messages.KINDS else None
    now = time.time()
    rows = [_view(m, now) for m in messages.recent(200, kind)]
    everything = messages.recent(500)
    counts = {k: sum(1 for m in everything if m["kind"] == k) for k in messages.KINDS}
    messages.mark_read([m["id"] for m in rows if not m["read"]])  # 打开就算读过；侧边栏的数在这之后才算
    return render_template("messages.html", rows=rows, kind=kind, kinds=messages.KINDS, counts=counts, total=len(everything))


@bp.route("/messages/clear", methods=["POST"])
def clear():
    messages.clear()
    return redirect(url_for("messages.page"))


@bp.route("/messages/unread")
def unread():
    return jsonify({"unread": messages.unread()})
