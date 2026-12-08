"""素材池：给 0.8.1、0.8.2 传上来的对局中截图补上这一局的答案（开发工具）：python tools/pool_backfill.py [--apply]

为什么：0.8.1、0.8.2 开着「帮 Evo 变得更准」时，每局结束记录程序都崩（pool_capture.round_end，2026-12-05 修了），
对局中的图没记下属于本机哪一局，都等满一天、不带答案传上来（12-05 线上 5.3 万张、1802 局）。用户 12-05 说"补上"：
服务器知道每份是哪个账户传的，按"同一个账户 + 截图时刻"对上同一局的总结页，把那一份的答案抄过来。

怎么配（pair）：
- 同一个账户的一局对局中的图（同一个 match_key）：从第一次看到自己的界面（captured_at − at）到最后一张
- 这一局最后一张之后、这个账户下一局开始之前，Evo 传的带答案的那几份（总结页、经验值页，没藏的）里最早的一份，
  截图时刻离最后一张不超过 MAX_GAP 秒，就算这一局的；更晚的不补（多半是别的局的，没存对局中截图的那几局）
- MAX_GAP 为什么是 90 秒（12-05 试跑量的）：一局对局中的图结束后，带答案的那份在 1 分钟以内的有 505 局、1–3 分钟 388 局、
  更晚 330 局。两项检验：① 答案里的生存时间不超过对局中截图的时长 + 150 秒：3 分钟以内 95–98% 成立，3 分钟以后只有
  两成（随便配给下一份答案是 56%），说明 3 分钟以后的肯定不是这一局；② 认出"击倒"存的图的张数等于答案里的击倒数（只看简体、
  有击倒的局）：30–60 秒 73–79%，60–90 秒 59%，90–120 秒 43%，2–3 分钟三成多，随便配 11%。所以先保守地只补 90 秒以内的，
  每份都记下隔了几秒，以后要放宽（--max-gap）或者训练时收紧都查得到
- 认"击杀格变了"存的图的张数不能拿来检验：很多局比击杀加助攻多几十张（误报）

怎么写（--apply；sql_for）：一局一条 UPDATE，只改还没有答案的（能重复跑：补过的不再改；0.8.1、0.8.2 的玩家更新以前还会传来
没答案的，过几天可以再跑一次）。答案在库里直接从那一份抄（不经本机），写法和修好以后的 Evo 传的一样：
- match_key 和 meta.match 换成那一份的局编号（同一局的图串得起来）
- meta.answers：那一份的答案（同一局的总结页上的，玩家改过的就是改过的）
- meta.backfill：{"from": 那一份的编号, "gap": 隔了几秒, "match_was": 原来的局编号, "at": 补的时刻（毫秒）}：哪些是补的、凭什么补的
写之前记下 D1 Time Travel 的书签，打印退回的命令（wrangler d1 time-travel restore）。

不加 --apply 是试跑：只读线上的库，打印能补几局几张、两项检验，不改任何东西。要用已登录、能管 evo-pool 的 npx wrangler
（在 server/pool 里跑）。账户编号只在内存里用，不打印、不写文件。只用 Python 自带的库。
补完以后，本机已经同步过的素材（tools/pool_sync.py）要 --refresh 一次才拿得到补上的答案。

测试：python tests/test_pool_backfill.py（配对规则；拿 server/pool/schema.sql 建本机的库跑写出来的 SQL）
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POOL_DIR = ROOT / "server" / "pool"
DATABASE = "evo-pool"
MAX_GAP = 90  # 秒：带答案的那份离这一局最后一张对局中截图最多隔多久（为什么见文件开头）
SURVIVAL_SLACK = 150  # 秒：检验①，生存时间最多比对局中截图的时长多这么多

ACCOUNT = re.compile(r"[0-9a-f]{32}")
KEY = re.compile(r"[0-9a-f]{16}")
ITEM = re.compile(r"[0-9a-z]{17}")

# 还没有答案的对局中截图，按（账户, 局编号）一局一行
GROUPS_SQL = (
    "SELECT account_id AS a, match_key AS k, COUNT(*) AS n, "
    "MIN(captured_at - CAST(json_extract(meta, '$.at') * 1000 AS INTEGER)) AS t0, MAX(captured_at) AS last, "
    "SUM(reason = 'knock') AS kn, MAX(lang) AS lang "
    "FROM items WHERE screen = 'in_match' AND source = 'evo' AND match_key != '' AND captured_at IS NOT NULL "
    "AND json_extract(meta, '$.answers') IS NULL GROUP BY account_id, match_key"
)
# 这些账户里 Evo 传的、带答案的（总结页、经验值页）：只取配对和检验要的几项
ANSWERS_SQL = (
    "SELECT id, account_id AS a, match_key AS k, captured_at AS c, "
    "json_extract(meta, '$.answers.survival_time') AS surv, json_extract(meta, '$.answers.knockdowns') AS knocks "
    "FROM items WHERE source = 'evo' AND hidden = 0 AND match_key != '' AND captured_at IS NOT NULL "
    "AND json_extract(meta, '$.answers') IS NOT NULL "
    "AND account_id IN (SELECT DISTINCT account_id FROM items WHERE screen = 'in_match' AND source = 'evo' "
    "AND json_extract(meta, '$.answers') IS NULL)"
)
COUNT_SQL = ("SELECT SUM(json_extract(meta, '$.answers') IS NULL) AS without, "
             "SUM(json_extract(meta, '$.backfill') IS NOT NULL) AS filled FROM items WHERE screen = 'in_match' AND source = 'evo'")


class Wrangler:
    """npx wrangler d1 …（在 server/pool 里跑，用它的 wrangler.toml）。run 换掉就能测试。"""

    def __init__(self, run=subprocess.run):
        self.run = run
        self.npx = shutil.which("npx") or "npx"

    def _call(self, *args):
        p = self.run([self.npx, "wrangler", *args], cwd=POOL_DIR, capture_output=True, text=True, encoding="utf-8")
        if p.returncode != 0:
            raise RuntimeError(f"wrangler {' '.join(args[:3])} 失败（{p.returncode}）：{(p.stderr or p.stdout)[-800:]}")
        return p.stdout

    def query(self, sql):
        """只读查询 → 每行一个 dict。"""
        out = json.loads(self._call("d1", "execute", DATABASE, "--remote", "--json", "--command", sql))
        return out[0]["results"]

    def execute_file(self, path):
        return self._call("d1", "execute", DATABASE, "--remote", "--yes", "--file", str(path))

    def bookmark(self):
        """现在的 Time Travel 书签（出问题时退回到这一刻）。"""
        info = json.loads(self._call("d1", "time-travel", "info", DATABASE, "--json"))
        return info.get("bookmark")


def pair(groups, answers, max_gap=MAX_GAP):
    """groups：GROUPS_SQL 的行；answers：ANSWERS_SQL 的行。返回 (配上的 [{group, answer, gap}], 没配上的 {原因: 局数})。
    原因：none = 这一局之后、下一局之前没有带答案的；late = 有，但离最后一张超过 max_gap 秒。"""
    by_account = defaultdict(list)
    for r in answers:
        if ACCOUNT.fullmatch(r["a"] or "") and KEY.fullmatch(r["k"] or "") and ITEM.fullmatch(r["id"] or "") and r["c"]:
            by_account[r["a"]].append(r)
    for rows in by_account.values():
        rows.sort(key=lambda r: r["c"])
    games = defaultdict(list)
    for g in groups:
        if ACCOUNT.fullmatch(g["a"] or "") and KEY.fullmatch(g["k"] or "") and g["t0"] is not None and g["last"]:
            games[g["a"]].append(g)
    pairs, missed = [], {"none": 0, "late": 0}
    for account, gs in games.items():
        gs.sort(key=lambda g: g["t0"])
        for i, g in enumerate(gs):
            nxt = gs[i + 1]["t0"] if i + 1 < len(gs) else None
            after = [r for r in by_account.get(account, []) if r["c"] >= g["last"] and (nxt is None or r["c"] < nxt)]
            if not after:
                missed["none"] += 1
                continue
            gap = (after[0]["c"] - g["last"]) / 1000
            if gap > max_gap:
                missed["late"] += 1
                continue
            pairs.append({"group": g, "answer": after[0], "gap": round(gap, 1)})
    return pairs, missed


def checks(pairs):
    """两项检验（见文件开头）：{"survival": (成立, 一共), "knocks": (相等, 一共)}。"""
    surv = [p for p in pairs if p["answer"]["surv"] is not None]
    survival_ok = sum(p["answer"]["surv"] <= (p["group"]["last"] - p["group"]["t0"]) / 1000 + SURVIVAL_SLACK for p in surv)
    knocks = [p for p in pairs if p["group"]["lang"] == "zh-CN" and p["answer"]["knocks"] is not None
              and (p["group"]["kn"] or p["answer"]["knocks"])]
    knocks_ok = sum(p["group"]["kn"] == p["answer"]["knocks"] for p in knocks)
    return {"survival": (survival_ok, len(surv)), "knocks": (knocks_ok, len(knocks))}


def sql_for(pairs, now_ms):
    """一局一条 UPDATE（见文件开头"怎么写"）。编号都先核对过格式（只有数字和小写字母），直接拼进 SQL。"""
    lines = []
    for p in pairs:
        a, k = p["group"]["a"], p["group"]["k"]
        aid, akey, gap = p["answer"]["id"], p["answer"]["k"], float(p["gap"])
        if not (ACCOUNT.fullmatch(a) and KEY.fullmatch(k) and ITEM.fullmatch(aid) and KEY.fullmatch(akey)):
            raise ValueError(f"编号格式不对：{k} / {aid}")
        source = f"(SELECT s.meta FROM items AS s WHERE s.id = '{aid}' AND s.hidden = 0)"
        lines.append(
            f"UPDATE items SET match_key = '{akey}', meta = json_set(meta, "
            f"'$.match', '{akey}', "
            f"'$.answers', json_extract({source}, '$.answers'), "
            f"'$.backfill', json_object('from', '{aid}', 'gap', {gap}, 'match_was', '{k}', 'at', {int(now_ms)})) "
            f"WHERE account_id = '{a}' AND match_key = '{k}' AND screen = 'in_match' AND source = 'evo' "
            f"AND json_extract(meta, '$.answers') IS NULL "
            f"AND json_extract({source}, '$.answers') IS NOT NULL;")
    return "\n".join(lines) + "\n"


def report(pairs, missed, log=print):
    images = sum(p["group"]["n"] for p in pairs)
    total = len(pairs) + missed["none"] + missed["late"]
    log(f"对局中截图没答案的 {total} 局：能补 {len(pairs)} 局、{images} 张；"
        f"之后、下一局之前没有带答案的 {missed['none']} 局；有但隔得太久的 {missed['late']} 局")
    c = checks(pairs)
    for name, text in (("survival", f"生存时间不超过对局中截图的时长 + {SURVIVAL_SLACK} 秒"),
                       ("knocks", "认出'击倒'存的图的张数等于击倒数（简体、有击倒的局）")):
        ok, n = c[name]
        log(f"  检验：{text}：{ok}/{n}" + (f" = {ok / n:.0%}" if n else ""))
    gaps = sorted(p["gap"] for p in pairs)
    if gaps:
        log(f"  隔了几秒：中位 {gaps[len(gaps) // 2]}，最多 {gaps[-1]}")


def main(argv=None, wrangler=None, log=print):
    parser = argparse.ArgumentParser(description="素材池：给 0.8.1、0.8.2 传的对局中截图补上这一局的答案（不加 --apply 是试跑）")
    parser.add_argument("--apply", action="store_true", help="真的写进线上的库（先问用户）")
    parser.add_argument("--max-gap", type=float, default=MAX_GAP, help=f"带答案的那份最多隔几秒（默认 {MAX_GAP}）")
    args = parser.parse_args(argv)
    w = wrangler or Wrangler()
    log("读线上的库（只读）……")
    groups, answers = w.query(GROUPS_SQL), w.query(ANSWERS_SQL)
    pairs, missed = pair(groups, answers, args.max_gap)
    report(pairs, missed, log)
    if not args.apply:
        log("这是试跑，线上没改。真的写进去：python tools/pool_backfill.py --apply")
        return 0
    if not pairs:
        log("没有能补的。")
        return 0
    mark = w.bookmark()
    log(f"写之前的 Time Travel 书签：{mark}")
    log(f"  出问题时退回（在 server/pool 里）：npx wrangler d1 time-travel restore {DATABASE} --bookmark={mark}")
    with tempfile.TemporaryDirectory(prefix="evo-pool-backfill-") as folder:
        path = Path(folder) / "backfill.sql"
        path.write_text(sql_for(pairs, time.time() * 1000), encoding="utf-8")
        w.execute_file(path)
    row = w.query(COUNT_SQL)[0]
    log(f"写好了：对局中截图补过答案的 {row['filled']} 张，还没答案的 {row['without']} 张")
    return 0


if __name__ == "__main__":
    sys.exit(main())
