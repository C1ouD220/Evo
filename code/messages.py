"""消息中心（2026-12-05 用户定的）：侧边栏一个铃铛、显示未读数，点进去是消息页（panel_messages.py）。
开发者公告（notice_check）、关注的主播开播（follow_alerts）、新版本提示、
对局中内存或显存快用完了（system_load.FullAlert，2026-12-07）都记一条，保留 30 天。
（最早是给组队大厅做的；组队大厅 2026-12-10 下线，以前的组队消息由 squad_leftovers.py 删掉）

- 存在数据文件夹 data/messages.db（SQLite：托盘、面板两个进程都会写，SQLite 自己管同时写）。只在本机，不上传
- 每条：种类（KINDS）、标题、正文（都是 Evo 自己写的固定说法，不放别人写的字；公告正文是开发者写的）、可以点去的页面（Evo 里的地址）、
  key（同一件事只记一次：如 "notice:公告编号"、"update:版本号"）、读没读
- 托盘通知、游戏里的提示音照旧（各自的模块管）；这里只是"之后还能翻到"

自己试：python code/messages.py → 打印最近的消息（只读）
"""

import sqlite3
import time
from contextlib import closing

from paths import DB_DIR

PATH = DB_DIR / "messages.db"
KEEP_DAYS = 30
MAX_ROWS = 500
KINDS = {"notice": "公告", "live": "开播", "update": "新版本", "pc": "电脑"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT UNIQUE,
  at REAL NOT NULL,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL DEFAULT '',
  link TEXT,
  read INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_at ON messages (at);
"""
_ready = set()


def _connect(path=None):
    path = path or PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5)
    conn.row_factory = sqlite3.Row
    if str(path) not in _ready:
        conn.executescript(SCHEMA)
        _ready.add(str(path))
    return conn


def add(kind, title, body="", link=None, key=None, at=None, path=None):
    """记一条。key 一样的已经记过就不再记，返回 False。顺手删掉 30 天以前的。"""
    if kind not in KINDS:
        raise ValueError(f"没有这种消息：{kind}")
    at = time.time() if at is None else at
    try:
        with closing(_connect(path)) as conn, conn:
            cur = conn.execute("INSERT OR IGNORE INTO messages (key, at, kind, title, body, link) VALUES (?, ?, ?, ?, ?, ?)",
                               (key, at, kind, str(title)[:80], str(body)[:500], link))
            conn.execute("DELETE FROM messages WHERE at < ?", (time.time() - KEEP_DAYS * 86400,))
            conn.execute("DELETE FROM messages WHERE id NOT IN (SELECT id FROM messages ORDER BY at DESC, id DESC LIMIT ?)", (MAX_ROWS,))
            return cur.rowcount == 1
    except sqlite3.Error:
        return False  # 数据文件夹写不进去：消息中心少一条，通知照样弹


def recent(limit=200, kind=None, path=None):
    """最近的消息，新的在前：[{"id", "at", "kind", "kind_label", "title", "body", "link", "read"}]。"""
    try:
        with closing(_connect(path)) as conn:
            sql = "SELECT * FROM messages WHERE at >= ?" + (" AND kind = ?" if kind else "") + " ORDER BY at DESC, id DESC LIMIT ?"
            args = [time.time() - KEEP_DAYS * 86400] + ([kind] if kind else []) + [limit]
            rows = conn.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []
    return [{"id": r["id"], "at": r["at"], "kind": r["kind"], "kind_label": KINDS.get(r["kind"], r["kind"]), "title": r["title"],
             "body": r["body"], "link": r["link"], "read": bool(r["read"])} for r in rows]


def unread(path=None):
    """没读的有几条（侧边栏的铃铛上显示）。还没有消息文件时不建，直接 0。"""
    path = path or PATH
    if not path.is_file():
        return 0
    try:
        with closing(_connect(path)) as conn:
            return conn.execute("SELECT COUNT(*) FROM messages WHERE read = 0 AND at >= ?",
                                (time.time() - KEEP_DAYS * 86400,)).fetchone()[0]
    except sqlite3.Error:
        return 0


def mark_read(ids=None, path=None):
    """标成读过：ids 是编号列表；None 是全部。"""
    try:
        with closing(_connect(path)) as conn, conn:
            if ids is None:
                conn.execute("UPDATE messages SET read = 1 WHERE read = 0")
            else:
                ids = [int(i) for i in ids][:500]
                if ids:
                    conn.execute(f"UPDATE messages SET read = 1 WHERE id IN ({','.join('?' * len(ids))})", ids)
    except sqlite3.Error:
        pass


def clear(path=None):
    """清空（消息页的"清空"）。"""
    try:
        with closing(_connect(path)) as conn, conn:
            conn.execute("DELETE FROM messages")
    except sqlite3.Error:
        pass


if __name__ == "__main__":
    for m in recent(30):
        print(time.strftime("%m-%d %H:%M", time.localtime(m["at"])), m["kind_label"], "·" if m["read"] else "●", m["title"], m["body"])
    print(f"没读的 {unread()} 条")
