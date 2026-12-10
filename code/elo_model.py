# -*- coding: utf-8 -*-
"""
Evo Evaluator —— Evo 社区（Apex 英雄）Elo 加减分模型
参考实现 v6：在 v5 基础上并入指挥（IGL）赋分

数据口径（7 列，平均排名单独成名次部分）
  击倒 / 击杀 / 队内核心度 / 助攻 / 造成伤害 / 救助 / 存活时间

结构沿用 FIDE 等级分规则：ΔR = K × G × W × Σ(得分 − 期望得分)
  得分 = (1−λ)·名次分位 S + λ·表现分位 P
  期望 = (1−λ)·E + λ·E          （两项使用同一个“按积分应有的胜率” E）
  S   = (队伍数 − 平均排名) / (队伍数 − 1)
  P   = 各因子列排名换算成分位后的加权平均
  W   = 阶段权重（常规赛 1.0 … 全球总决赛 1.5），同一大厅全员相同
一次结算（一局或一个大厅）中全部玩家的 ΔR 之和恒为 0。

指挥（IGL）赋分：指挥要分心指挥，伤害、核心度天然低于队友（线下赛实测伤害占比低
约 0.15、核心度低约 0.21），与队友同池排名等于场场垫底。分两步修正：
  ① 组内排名 —— 标了 igl 的玩家只在指挥之间取分位，其余只在非指挥之间取分位；
     名次分 S 与期望 E 完全相同。每组每列分位之和仍为该组人数的一半，零和不变。
  ② 运营微调 —— 用三个名次转化率合成运营指数（队伍级），换算大厅内分位 pO，
     P = Pc + clip(κ × (pO − Pc), −cap, +cap)，再在指挥组内中心化。
     默认 κ=0.28、cap=0.08，即每场最多 ±0.08 表现分（约 ±7.7 分）；
     累计不足 18 局不启用（单日转化率噪声极大，相邻两天相关仅 0.05）。

依赖：仅标准库。Python 3.8+
"""
from __future__ import annotations

from typing import Dict, List, Optional, Sequence

# 列定义：(键, 中文名, 方向, 权重)。方向 +1 = 越高越好，−1 = 越低越好。
# 平均排名不在这里：它单独构成“名次部分”。
COLUMNS = (
    ("knocks", "击倒", 1, 0.15),
    ("kills", "击杀", 1, 0.15),
    ("core", "队内核心度", 1, 0.10),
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
    igl_kappa=0.28,     # 指挥运营混合系数
    igl_cap=0.08,       # 运营项对表现分的限幅（每场最多 ±0.08）
    igl_min_games=18,   # 运营指数累计满多少局才启用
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
    同一列参与排名的玩家分位之和 = 人数 / 2。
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


def parse_survival(text) -> float:
    """'1:39:51' → 7191 秒；'57:19' → 3439 秒；纯数字按秒。"""
    parts = [float(x) for x in str(text).strip().split(":")]
    secs = 0.0
    for x in parts:
        secs = secs * 60 + x
    return secs


def ops_index(top10: Optional[float], t10t5: Optional[float], t5t1: Optional[float],
              w: Optional[Dict[str, float]] = None) -> float:
    """运营指数 O（0～1）：三段名次转化率的加权和，队伍级数据（同队三人相同）。

    top10 = 进前十的比例；t10t5 = 进前十后进而进前五；t5t1 = 进前五后进而夺冠。
    """
    w = w or dict(top10=0.40, t10t5=0.30, t5t1=0.30)
    return (w["top10"] * float(top10 or 0) + w["t10t5"] * float(t10t5 or 0)
            + w["t5t1"] * float(t5t1 or 0))


def ops_percentile(team_ops: Dict[str, float]) -> Dict[str, float]:
    """各队运营指数 → 大厅内分位（0～1，越高越好）。只算传进来的队。"""
    teams = [t for t, v in team_ops.items() if v is not None]
    if not teams:
        return {}
    order = sorted(teams, key=lambda t: team_ops[t])
    n = len(order)
    if n == 1:
        return {order[0]: 0.5}
    return {t: i / (n - 1) for i, t in enumerate(order)}


def k_factor(games: int, rating: float, ever_top: bool,
             prm: Optional[Dict[str, float]] = None) -> float:
    """K 因子：新选手 40（前 30 场）；2400 以下 20；到过 2400 后固定 10。"""
    p = dict(DEFAULT if prm is None else prm)
    if games < p["new_games"]:
        return p["k_new"]
    if rating < p["top_rating"] and not ever_top:
        return p["k_mid"]
    return p["k_top"]


def fill_percentiles(rows: List[Dict], columns: Sequence[tuple] = COLUMNS) -> None:
    """在给定这组玩家内逐列排名，合成表现分 P（写回每人的 pct 与 P）。"""
    for r in rows:
        r["P"] = 0.0
        r["pct"] = {}
    for key, _name, sign, w in columns:
        vals = []
        for r in rows:
            v = r.get(key)
            if v is not None and key == "survival" and not isinstance(v, (int, float)):
                v = parse_survival(v)
            vals.append(v)
        for r, v in zip(rows, col_percentile(vals, sign)):
            r["pct"][key] = v
            r["P"] += w * v


def apply_igl(rows: List[Dict], prm: Optional[Dict[str, float]] = None) -> None:
    """指挥运营微调：P = Pc + clip(κ(pO − Pc), ±cap)，并在指挥组内中心化。

    调用前每人的 P 必须已按「指挥 / 非指挥」分组算好（见 rate_lobby 第 3 步）。
    需要的玩家字段：igl、team、ops（队伍累计运营指数，可选）、ops_games（累计局数）。
    没有 ops 但有 top10 / t10t5 / t5t1 时按 ops_index 现算。
    """
    p = dict(DEFAULT if prm is None else prm)
    kappa, cap, min_games = p["igl_kappa"], p["igl_cap"], p["igl_min_games"]
    igls = [r for r in rows if r.get("igl")]
    for r in rows:
        r["pO"] = None
        r["ops_adj"] = 0.0
    if not igls:
        return

    team_ops: Dict[str, float] = {}
    for r in igls:
        t = r.get("team")
        if t is None:
            continue
        games = r.get("ops_games")
        games = r.get("games", 0) if games is None else games
        if float(games or 0) < min_games:
            continue                      # 局数不够：不启用运营项
        o = r.get("ops")
        if o is None and r.get("top10") is not None:
            o = ops_index(r.get("top10"), r.get("t10t5"), r.get("t5t1"))
        if o is not None:
            team_ops[t] = float(o)
    pO = ops_percentile(team_ops) if len(team_ops) >= 2 else {}

    adj: Dict[str, float] = {}
    for r in igls:
        t = r.get("team")
        if t is None or t not in pO:
            continue
        r["pO"] = pO[t]
        adj[r["name"]] = max(-cap, min(cap, kappa * (pO[t] - r["P"])))
    if not adj:
        return
    mean_adj = sum(adj.values()) / len(adj)
    for r in igls:                        # 组内中心化：指挥组 ΣP 不变，零和不受影响
        net = adj.get(r["name"], 0.0) - mean_adj
        r["ops_adj"] = net
        r["P"] += net


def rate_lobby(players: List[Dict], n_teams: int = 20, prm: Optional[Dict[str, float]] = None,
               round_digits: Optional[int] = 2, stage_weight: float = 1.0) -> List[Dict]:
    """
    对一次结算（一个大厅，或一局比赛）里的所有玩家计算加减分。

    players: 每名玩家一个字典：
        name            玩家名
        rating          赛前积分（首次参赛的基础分按赛事规定，EVO CUP 用 2400）
        games           已完成场次（用于取 K）
        ever_top        是否到过 2400（可省略）
        avg_place       平均排名（一局时就是本局名次）
        knocks / kills / core / assists / dmg / revives / survival
                        各列数值；survival 可给秒数或 '1:39:51' 这类字符串；
                        缺失的列给 None（按中性 0.5 计）
        lobby_games     本次结算包含的对局数（省略 = 1）
        team            队伍标识（可省略）。全员都有 team 时，名次期望按“队伍平均分
                        对其余各队平均分”计算；否则按本人积分对其余每名玩家计算。
        igl             是否指挥（默认 False）。只要有一人标了，就按指挥 / 非指挥分组排名
        ops             该队累计运营指数 0～1（可选，运营项用）
        ops_games       该队累计局数（可选，缺省用本人 games；不足 igl_min_games 局不启用）
        top10 / t10t5 / t5t1
                        三段名次转化率（可选，替代 ops 现算）
    stage_weight: 阶段权重（如决赛 > 小组赛）。同一大厅全员相同，不影响零和。
    返回：每人新增 S, E, P, K, part_place, part_perf, ops_adj, pO, dR。
    """
    p = dict(DEFAULT if prm is None else prm)
    lam = p["lam"]
    m = len(players)
    if m < 2:
        raise ValueError("大厅里至少要有 2 名玩家")
    if n_teams < 2:
        raise ValueError("n_teams 至少为 2")
    rows = [dict(pl) for pl in players]
    for r in rows:
        r["igl"] = bool(r.get("igl"))     # 统一成布尔，返回结果里始终有这一列

    # 1) 名次分位 S，并按本场实际均值校正，使其总和 = 人数/2
    #    （有玩家只打了部分对局时，平均排名一列的总和会偏离“满员大厅”的理论值）
    for r in rows:
        r["S"] = placement_score(float(r["avg_place"]), n_teams)
    s_shift = sum(r["S"] for r in rows) / m - 0.5
    for r in rows:
        r["S"] -= s_shift

    # 2) 期望 E：按积分“应当压过随机一名对手的概率”
    if all(r.get("team") is not None for r in rows):
        teams: Dict[str, List[float]] = {}
        for r in rows:
            teams.setdefault(r["team"], []).append(r["rating"])
        tnames = list(teams)
        if len(tnames) < 2:
            raise ValueError("至少要有 2 支队伍才能按队伍口径算期望")
        tr = [sum(teams[t]) / len(teams[t]) for t in tnames]
        te = [sum(expected(tr[i], tr[j], p["scale"]) for j in range(len(tr)) if j != i) / (len(tr) - 1)
              for i in range(len(tr))]
        e_of = dict(zip(tnames, te))
        for r in rows:
            r["E"] = e_of[r["team"]]
    else:
        for r in rows:
            r["E"] = sum(expected(r["rating"], o["rating"], p["scale"])
                         for o in rows if o is not r) / (m - 1)

    # 3) 表现分位 P：有人标了指挥就分组排名，否则全员同池
    igls = [r for r in rows if r.get("igl")]
    if igls:
        fill_percentiles([r for r in rows if not r.get("igl")])
        fill_percentiles(igls)
    else:
        fill_percentiles(rows)

    # 3b) 指挥：运营微调（含限幅与组内中心化）
    apply_igl(rows, p)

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
        # 甲是指挥：伤害、核心度偏低，但队伍转化率好（运营指数 0.78）
        dict(name="甲", rating=2400, games=30, team="A", igl=True, avg_place=2.0,
             knocks=3, kills=2, core=0.26, assists=2, dmg=700, revives=1, survival="18:00",
             ops=0.78, ops_games=30),
        dict(name="乙", rating=2400, games=30, team="A", avg_place=2.0,
             knocks=9, kills=6, core=0.44, assists=3, dmg=1200, revives=0, survival="17:30"),
        dict(name="丙", rating=2400, games=30, team="A", avg_place=2.0,
             knocks=5, kills=4, core=0.30, assists=4, dmg=1100, revives=2, survival="17:40"),
        dict(name="丁", rating=2400, games=30, team="B", igl=True, avg_place=14.0,
             knocks=2, kills=1, core=0.24, assists=5, dmg=500, revives=3, survival="9:00",
             ops=0.32, ops_games=30),
        dict(name="戊", rating=2400, games=30, team="B", avg_place=14.0,
             knocks=6, kills=5, core=0.40, assists=4, dmg=1100, revives=1, survival="9:10"),
        dict(name="己", rating=2400, games=30, team="B", avg_place=14.0,
             knocks=0, kills=0, core=0.36, assists=2, dmg=300, revives=None, survival="1:00"),
    ]
    rows = rate_lobby(demo, n_teams=20, round_digits=None, stage_weight=1.5)
    print(f"{'选手':<4}{'指挥':<6}{'P':>7}{'S':>7}{'E':>7}{'运营项':>9}{'ΔR':>9}")
    for r in rows:
        adj = f"{r['ops_adj']:+.3f}" if r.get("igl") else ""
        print(f"{r['name']:<4}{'是' if r.get('igl') else '':<6}{r['P']:>7.3f}{r['S']:>7.3f}"
              f"{r['E']:>7.3f}{adj:>9}{r['dR']:>+9.2f}")
    print("sum dR =", round(sum(r["dR"] for r in rows), 10))
