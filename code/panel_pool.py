"""侧边栏常驻的「帮 Evo 变得更准」卡片（素材池，2026-12-02 用户定的样子：「赛季倒计时」上面一张小卡片，带「常驻」标签，
见 docs/面板.md）。传的事在托盘程序里做（pool_upload.py），这里只管开关和显示。

- 卡片（_pool.html，每一页都有）：没登录 Evo 账户"登录后开启 →"；登录了没开"开启 →"；开着"已贡献 N 份"（本机传过的数，不联网），
  在网站上传过、有名次时加"第 N 名"（贡献榜只算网站上传的）
- 点卡片在右边弹出详情；开着时浮层里的数（份数、名次、还有几份没传）打开时才问 /pool/status（开着才联网问服务器，10 分钟问一次）
- 第一次开启先弹说明框（会传什么、截图里有别的玩家的名字、不公开），确认了才开；说明框里"以前存下的也传上去"默认勾上（用户定的）
- 关掉：浮层里的开关；关了不再传，已经传上去的在素材池网站上删（网站还没做）
"""

import secrets
from datetime import datetime, timedelta

from flask import Blueprint, abort, current_app, jsonify, request

import account
import app_settings
import pool_upload
import storage

bp = Blueprint("pool", __name__)

ME_EVERY = timedelta(minutes=10)  # 浮层打开时最多 10 分钟问一次服务器我的份数、名次


def _db():
    return storage.connect(current_app.config["DB"])


def card():
    """侧边栏卡片要的：{"state": out / off / on, "sent", "rank", "show_name", "backfill"}。不联网。"""
    if account.state() is None:
        return {"state": "out"}
    if not pool_upload.is_on():
        conn = _db()
        try:
            backfill = pool_upload.backfill_count(conn)
        finally:
            conn.close()
        return {"state": "off", "backfill": backfill}
    me = app_settings.get(pool_upload.ME_KEY) or {}
    return {"state": "on", "sent": pool_upload.sent_count(), "rank": me.get("rank"), "show_name": bool(me.get("show_name")),
            "name_block": me.get("name_block") or ""}


@bp.app_context_processor
def _globals():
    return {"pool_card": card}


def _fresh(me):
    try:
        return datetime.now() - datetime.fromisoformat(me["at"]) < ME_EVERY
    except (KeyError, TypeError, ValueError):
        return False


@bp.route("/pool/status")
def status():
    """浮层打开时问：本机传过几份、还有几份没传；开着时顺便问服务器我的份数、名次（10 分钟内问过就用上次的）。"""
    if not secrets.compare_digest(str(request.args.get("t") or "").encode(), current_app.config["TOKEN"].encode()):
        abort(403)
    info = card()
    if info["state"] != "on":
        return jsonify({"ok": True, **info})
    conn = _db()
    try:
        info["pending"] = pool_upload.pending_count(conn)
    finally:
        conn.close()
    me = app_settings.get(pool_upload.ME_KEY) or {}
    error = None
    if not _fresh(me):
        try:
            me = pool_upload.refresh_me()
        except pool_upload.PoolError as e:
            error = str(e)
    info.update(rank=me.get("rank"), show_name=bool(me.get("show_name")), name_block=me.get("name_block") or "",
                web_items=me.get("web_items") or 0, error=error)
    return jsonify({"ok": True, **info})


@bp.post("/pool/on")
def turn_on():
    if account.state() is None:
        return jsonify({"ok": False, "text": "先登录 Evo 账户"}), 400
    pool_upload.turn_on(backfill=request.form.get("backfill") == "1")
    return jsonify({"ok": True, **card()})


@bp.post("/pool/off")
def turn_off():
    pool_upload.turn_off()
    return jsonify({"ok": True, **card()})


@bp.post("/pool/show-name")
def show_name():
    """贡献榜上显示昵称还是匿名（问服务器；昵称就是邮箱前缀、过不了词表时不能显示）。"""
    try:
        pool_upload.set_show_name(request.form.get("show") == "1")
    except pool_upload.PoolError as e:
        text = {"name_not_allowed": "这个昵称不能显示在榜上（像邮箱、QQ 号，或者有不合适的词），先在账户页改个昵称"}.get(e.code, str(e))
        return jsonify({"ok": False, "text": text}), 400
    return jsonify({"ok": True, **card()})
