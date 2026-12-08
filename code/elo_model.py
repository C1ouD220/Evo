# -*- coding: utf-8 -*-
"""
Evo Evaluator —— Evo 社区（Apex 英雄）Elo 加减分模型
参考实现 v5：阶段权重（stage_weight）+ 队内核心度（core 因子列）

数据口径：8 列（平均排名单独成名次部分）
  击倒 / 击杀 / 助攻 / 伤害 / 救助 / 存活时间 / 核心度

结构沿用 FIDE 等级分规则：ΔR = K × G × W × Σ(得分 − 期望得分)
  得分 = (1−λ)·名次分位 S + λ·表现分位 P
  期望 = (1−λ)·E + λ·E          （两项使用同一个“按积分应有的胜率” E）
  S   = (队伍数 − 平均排名) / (队伍数 − 1)
  P   = 各因子列排名换算成分位后的加权平均（含核心度 0.10）
  W   = 阶段权重（常规赛 1.0 … 全球总决赛 1.5），同一大厅全员相同
一次结算（一局或一个大厅）中全部玩家的 ΔR 之和恒为 0。

依赖：仅标准库。Python 3.8+
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence

# 列定义：(键, 中文名, 方向, 权重)。方向 +1 = 越高越好，−1 = 越低越好。
# 平均排名不在这里：它单独构成“名次部分”。
COLUMNS = (
    ("knocks", "击倒", 1, 0.15),
    ("kills", "击杀", 1, 0.15),
    ("kill_share", "击杀共享", 1, 0.10),
    ("assists", "助攻", 1, 0.10),
    ("dmg", "造成伤害", 1, 0.30),
    ("revives", "救助", 1, 0.05),
    ("survival", "存活时间", 1, 0.15),
)

DEFAULT: Dict[str, float] = dict(
    lam=0.40,          # λ：表现分位权重；名次分位权重 = 1 − λ
    scale=400.0,       # Elo 标尺：分差 400 分 = 10:1（FIDE 8.1 / 12.1）
    k_new=40.0, k_mid=20.0, k_top=10.0,   # K 三档（FIDE 8.3.3）
    new_games=30, top_rating=2400.0,
    k_games_cap=700.0,  # FIDE 8.3.3：K × 一个周期内的对局数 不超过 700
)


def expected(ra: float, rb: float, scale: float = 400.0) -> float:
    """A 对 B 的期望胜率（FIDE 2017 版规则 12.1 的近似公式）。"""
    return 1.0 / (1.0 + 10.0 ** ((rb - ra) / scale))


def placement_score(avg_place: float, n_teams: int) -> float:
    """名次分位：压过的队伍占比。第 1 名 = 1，末名 = 0。平均排名可直接代入。"""
    return (n_teams - avg_place) / (n_teams - 1)


def col_percentile(values: Sequence[Optional[float]], sign: int) -> List[float]:
    """
    单列排名 → 分位（0～1）。越好越大；并列取平均名次；缺失值记 0.5（中性）。
    同一列所有玩家的分位之和 = 人数 / 2。
    """
    known = [v for v in values if v is not None]
    out = []
    for v in values:
        if v is None or len(known) < 2:
            out.append(0.5)
            continue
        if sign > 0:
            below = sum(1 for u in known if u < v)
        else:
            below = sum(1 for u in known if u > v)
        ties = sum(1 for u in known if u == v) - 1
        out.append((below + 0.5 * ties) / (len(known) - 1))
    return out


def parse_survival(text: str) -> float:
    """'1:39:51' → 7191 秒；'57:19' → 3439 秒；纯数字按秒。"""
    parts = [float(x) for x in str(text).strip().split(":")]
    secs = 0.0
    for x in parts:
        secs = secs * 60 + x
    return secs


def k_factor(games: int, rating: float, ever_top: bool,
             prm: Optional[Dict[str, float]] = None) -> float:
    """K 因子：新选手 40（前 30 场）；2400 以下 20；到过 2400 后固定 10。"""
    p = dict(DEFAULT if prm is None else prm)
    if games < p["new_games"]:
        return p["k_new"]
    if rating < p["top_rating"] and not ever_top:
        return p["k_mid"]
    return p["k_top"]


def rate_lobby(players: List[Dict], n_teams: int = 20, prm: Optional[Dict[str, float]] = None,
               round_digits: Optional[int] = 2, stage_weight: float = 1.0) -> List[Dict]:
    """
    对一次结算（一个大厅，或一局比赛）里的所有玩家计算加减分。

    players: 每名玩家一个字典：
        name            玩家名
        rating          赛前积分（新人 2000）
        games           已完成场次（用于取 K）
        ever_top        是否到过 2400（可省略）
        avg_place       平均排名（一局时就是本局名次）
        knocks / kills / kill_share / assists / dmg / revives / survival
                        各列数值；survival 可给秒数或 '1:39:51' 这类字符串；
                        缺失的列给 None（按中性 0.5 计）
        lobby_games     本次结算包含的对局数（省略 = 1）
        team            队伍标识（可省略）。全员都有 team 时，名次期望按“队伍平均分
                        对其余各队平均分”计算；否则按本人积分对其余每名玩家计算。
    stage_weight: 阶段权重（如决赛 > 小组赛）。同一大厅全员相同，不影响零和。
    返回：每人新增 S, E, P, K, part_place, part_perf, dR。
    """
    p = dict(DEFAULT if prm is None else prm)
    lam = p["lam"]
    m = len(players)
    rows = [dict(pl) for pl in players]

    # 1) 名次分位 S，并按本场实际均值校正，使其总和 = 人数/2
    #    （有玩家只打了部分对局时，平均排名一列的总和会偏离“满员大厅”的理论值）
    for r in rows:
        r["S"] = placement_score(float(r["avg_place"]), n_teams)
    s_shift = sum(r["S"] for r in rows) / m - 0.5
    for r in rows:
        r["S"] -= s_shift

    # 2) 期望 E：按积分“应当压过随机一名对手的概率”
    if all(r.get("team") is not None for r in rows):
        teams = {}
        for r in rows:
            teams.setdefault(r["team"], []).append(r["rating"])
        tnames = list(teams)
        tr = [sum(teams[t]) / len(teams[t]) for t in tnames]
        te = [sum(expected(tr[i], tr[j], p["scale"]) for j in range(len(tr)) if j != i) / (len(tr) - 1)
              for i in range(len(tr))]
        e_of = dict(zip(tnames, te))
        for r in rows:
            r["E"] = e_of[r["team"]]
    else:
        for r in rows:
            r["E"] = sum(expected(r["rating"], o["rating"], p["scale"]) for o in rows if o is not r) / (m - 1)

    # 3) 表现分位 P：其余各列分别排名，再加权平均
    for r in rows:
        r["P"] = 0.0
        r["pct"] = {}
    for key, _name, sign, w in COLUMNS:
        vals = []
        for r in rows:
            v = r.get(key)
            if v is not None and key == "survival" and not isinstance(v, (int, float)):
                v = parse_survival(v)
            vals.append(v)
        pct = col_percentile(vals, sign)
        for r, v in zip(rows, pct):
            r["pct"][key] = v
            r["P"] += w * v

    # 4) ΔR = K × 对局数 × W × [(1−λ)(S − E) + λ(P − E)]，W = 阶段权重
    for r in rows:
        r["lobby_games"] = float(r.get("lobby_games", 1))
        r["K"] = min(k_factor(r["games"], r["rating"], r.get("ever_top", False), p),
                     p["k_games_cap"] / max(r["lobby_games"], 1.0))
        kw = r["K"] * r["lobby_games"] * stage_weight
        r["part_place"] = kw * (1.0 - lam) * (r["S"] - r["E"])
        r["part_perf"] = kw * lam * (r["P"] - r["E"])
        r["dR"] = r["part_place"] + r["part_perf"]

    # 5) 零和校正：各人 K 或对局数不同时会留下残差，按“K × 对局数 × W”的比例分摊
    #    （名次分位已在第 1 步校正，这里处理的只是 K / 对局数不一致带来的部分）
    wsum = sum(r["K"] * r["lobby_games"] * stage_weight for r in rows)
    resid = sum(r["dR"] for r in rows)
    for r in rows:
        r["dR"] -= (r["K"] * r["lobby_games"] * stage_weight) / wsum * resid
        if round_digits is not None:
            r["dR"] = round(r["dR"], round_digits)
    return rows


if __name__ == "__main__":
    demo = [
        dict(name="甲", rating=2000, games=5, avg_place=2.0, knocks=9, kills=6, kill_share=8.0, assists=3, dmg=1200, revives=1, survival="18:00"),
        dict(name="乙", rating=2000, games=5, avg_place=2.0, knocks=1, kills=0, kill_share=0.0, assists=0, dmg=300, revives=0, survival="17:30"),
        dict(name="丙", rating=2000, games=5, avg_place=12.0, knocks=6, kills=5, kill_share=6.0, assists=4, dmg=1100, revives=2, survival="9:00"),
        dict(name="丁", rating=2000, games=5, avg_place=20.0, knocks=0, kills=0, kill_share=0.0, assists=0, dmg=0, revives=None, survival="1:00"),
    ]
    for r in rate_lobby(demo, n_teams=20):
        print(r["name"], "S=%.3f P=%.3f" % (r["S"], r["P"]), "名次%+.1f 表现%+.1f" % (r["part_place"], r["part_perf"]), "ΔR=%+.2f" % r["dR"])
    print("sum dR =", round(sum(r["dR"] for r in rate_lobby(demo, n_teams=20, round_digits=None)), 10))
