# -*- coding: utf-8 -*-
"""Evo Evaluator —— Evo 社区（Apex 英雄）Elo 加减分模型，规则 v6.0

结算单位是一个大厅（一个 Lobby：同批选手连续打的若干局，O 局或 6 局），
一个大厅里全场 ΔR 之和恒为 0：有人加就有人减，社区总分不膨胀。

结构和 FIDE 等级分规则一致（8.1 量表、8.3.1–8.3.3 K 因子、2017 版 12.1 期望公式），
针对团队赛改了三处：名次分位 + 表现分位合成「实际得分」、以大厅为结算单位、
阶段权重 W。v6.0 相对 v5 的改动：

  1. 表现分八列，战斗三核（击杀 / 击杀参与率 / 净伤害）合计 64%；
  2. 每一列都与两名队友比一次（队内对比 p_relative=0.40），
     取消原来单独占一列的「队内核心度」——只剥离一项会漏、全剥离会过头；
  3. 期望 E 用「本队三人赛前均分」对「其余各队均分」，队内差别只从表现分进入；
  4. 去掉了运营指数与指挥（IGL）赋分：所有选手同一把尺子，不按角色分组；
  5. K 在赛事开始时定档、整场不变（本模块逐厅调用，锁定由调用方负责）。

名次是队伍级的量（同队三人 S 相同）；表现是个人级的量。这是本规则最重要的一条分工。

依赖：仅标准库。Python 3.8+
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# 列定义：(键, 中文名, 方向, 权重)。方向 +1 = 越高越好。
# 平均排名不在这里：它单独构成「名次部分」S。
COLUMNS: Tuple[Tuple[str, str, int, float], ...] = (
    ("kills", "击杀", 1, 0.24),        # 找机会的能力
    ("kp", "击杀参与率", 1, 0.18),     # 参团率：队友打起来你在不在
    ("dmg_diff", "净伤害", 1, 0.22),   # 换血效率
    ("dmg", "造成伤害", 1, 0.12),      # 净伤害的来源，单独降权保留
    ("assists", "助攻", 1, 0.08),
    ("knocks", "击倒", 1, 0.06),       # 与击杀部分重叠，低权
    ("survival", "存活时间", 1, 0.08),  # 与名次高度重叠，不宜再高
    ("revives", "救助", 1, 0.02),      # 依赖机会、容易被刷，压到最低
)

#: 战斗三核，合计 0.64
CORE_THREE: Tuple[str, ...] = ("kills", "kp", "dmg_diff")

DEFAULT: Dict[str, object] = dict(
    init_rating=2400.0,   # 首次参赛的起评分（社区赛统一从 2400 开始）
    lam=0.42,             # 表现部分权重；名次部分权重 = 1 − lam
    scale=400.0,          # Elo 量表：分差 400 = 10:1（FIDE 8.1 / 12.1）
    k_new=40.0, k_mid=20.0, k_top=10.0,   # K 三档（FIDE 8.3.3）
    new_games=30, top_rating=2400.0,
    k_games_cap=700.0,    # K × 一个结算周期内的对局数 不超过 700
    p_relative=0.40,      # 每一列里「队内对比」占的比例
    p_rel_exclude=("kp",),  # 本身就是相对量（个人击杀 / 队伍总击杀），不再相对化
    min_games_board=24,   # 上实力榜的最低累计局数（只影响是否上榜，不影响积分）
)


def expected(ra: float, rb: float, scale: float = 400.0) -> float:
    """A 对 B 的期望胜率（FIDE 2017 版规则 12.1 的近似公式）。"""
    return 1.0 / (1.0 + 10.0 ** ((rb - ra) / scale))


def placement_score(avg_place: float, n_teams: int) -> float:
    """名次分位：压过的队伍占比。第 1 名 = 1，末名 = 0。平均排名可直接代入。"""
    if n_teams < 2:
        return 0.5
    s = (n_teams - float(avg_place)) / (n_teams - 1)
    return 0.0 if s < 0.0 else (1.0 if s > 1.0 else s)


def col_percentile(values: Sequence[Optional[float]], sign: int = 1) -> List[float]:
    """
    单列排名 → 分位（0～1）。越好越大；并列取平均名次；缺失值记 0.5（中性）。
    同一列参与排名的玩家分位之和 = 人数 / 2。
    """
    known = [v for v in values if v is not None]
    out: List[float] = []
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
    """'1:39:51' → 5991 秒；'57:19' → 3439 秒；纯数字按秒。"""
    if isinstance(text, (int, float)):
        return float(text)
    parts = [float(x) for x in str(text).strip().split(":")]
    secs = 0.0
    for x in parts:
        secs = secs * 60 + x
    return secs


def k_factor(games: int, rating: float, ever_top: bool = False,
             prm: Optional[Dict[str, object]] = None) -> float:
    """K 三档：生涯不足 30 局 40；分数 < 2400 为 20；到过 2400 之后 10。"""
    p = dict(DEFAULT if prm is None else prm)
    if games < p["new_games"]:
        return float(p["k_new"])
    if ever_top or rating >= float(p["top_rating"]):
        return float(p["k_top"])
    return float(p["k_mid"])


def fill_kp(rows: List[Dict], prm: Optional[Dict[str, object]] = None) -> None:
    """
    击杀参与率（KP）缺失时按 (击杀 + 助攻) / 队伍总击杀 反算。

    部分数据源没有 KP%，能拿到两项就推回来，比填 0.5 中性更接近真实。
    结果截到 1.0 以下（KP 是比例；同一局的助攻可能记到多个人头上，算出来偶有越界）。
    队伍总击杀为 0（数据缺失或全队没杀）时保持 None，按中性处理。
    """
    by_team: Dict[object, List[Dict]] = {}
    for r in rows:
        if r.get("kp") is None:
            by_team.setdefault(r.get("team"), []).append(r)
    if not by_team:
        return
    totals: Dict[object, float] = {}
    for r in rows:
        t = r.get("team")
        if t is not None:
            totals[t] = totals.get(t, 0.0) + float(r.get("kills") or 0.0)
    for group in by_team.values():
        for r in group:
            r["kp"] = None          # 统一字段形状：反算不了就明确给 None（中性）
    for t, group in by_team.items():
        denom = totals.get(t, 0.0)
        if denom <= 0:
            continue
        for r in group:
            raw = (float(r.get("kills") or 0.0) + float(r.get("assists") or 0.0)) / denom
            r["kp"] = min(1.0, raw)


def fill_percentiles(rows: List[Dict], columns: Sequence[tuple] = COLUMNS,
                     prm: Optional[Dict[str, object]] = None) -> None:
    """
   算出每人的表现分 P，写进 r["P"]，逐列明细写进 r["p_cols"]。

    每列两层：
      ① 厅内绝对分位 —— 跟全场所有人比；
      ② 队内分位 —— 先算「个人值 − 本队该项均值」，再把这个残差放到全场排分位。
    按 p_relative 混合：最终分位 = (1 − p_relative) × ①  +  p_relative × ②。

    为什么要第二层：厅内绝对分位里混着队伍强弱。强队三人整体数据都高、绝对分位一起被
    抬高，弱队核心打得再好绝对值也上不去——等于把队伍成绩在表现分里又算了一遍。
    p_relative=0.40 取的是「个人表现分与队友表现分不再相关」那个点。

    没有队伍信息（或同队只 1 人）时自动退化为纯厅内分位。
    """
    p = dict(DEFAULT if prm is None else prm)
    p_rel = float(p["p_relative"])
    exclude = tuple(p["p_rel_exclude"])

    fill_kp(rows, p)

    # 存活时间可能是 '1:39:51' 这类字符串，先统一成秒，后面排序和队内均值都用数值
    for r in rows:
        v = r.get("survival")
        if isinstance(v, str):
            r["survival"] = parse_survival(v)

    teams: Dict[object, List[Dict]] = {}
    for r in rows:
        t = r.get("team")
        if t is not None:
            teams.setdefault(t, []).append(r)
    use_rel = p_rel > 0.0 and all(r.get("team") is not None for r in rows) \
        and all(len(m) >= 2 for m in teams.values())

    team_mean: Dict[object, Dict[str, float]] = {}
    if use_rel:
        for t, members in teams.items():
            team_mean[t] = {
                key: sum(float(r.get(key) or 0.0) for r in members) / len(members)
                for key, _cn, _sign, _w in columns
            }

    pct: Dict[str, List[float]] = {}
    for key, _cn, sign, _w in columns:
        values = [r.get(key) for r in rows]
        absolute = col_percentile(values, sign)
        if use_rel and key not in exclude:
            resid = [float(r.get(key) or 0.0) - team_mean[r["team"]][key] for r in rows]
            rel = col_percentile(resid, sign)
            pct[key] = [(1.0 - p_rel) * a + p_rel * b for a, b in zip(absolute, rel)]
        else:
            pct[key] = absolute

    for i, r in enumerate(rows):
        detail = {key: pct[key][i] for key, _cn, _sign, _w in columns}
        r["p_cols"] = detail
        r["P"] = sum(w * detail[key] for key, _cn, _sign, w in columns)


def rate_lobby(players: List[Dict], n_teams: int = 20, prm: Optional[Dict[str, object]] = None,
               round_digits: Optional[int] = 2, stage_weight: float = 1.0) -> List[Dict]:
    """
    对一次结算（一个大厅，或一局比赛）里的所有玩家计算加减分。

    players: 每名玩家一个字典：
        name            玩家名
        rating          赛前积分（首次参赛从 init_rating = 2400 起）
        games           已完成局数（用于取 K）
        ever_top        是否到过 2400（可省略）
        avg_place       平均排名（一局时就是本局名次）
        kills / kp / dmg_diff / dmg / assists / knocks / survival / revives
                        八列数值；survival 可给秒数或 '1:39:51' 这类字符串；
                        缺失的列给 None（按中性 0.5 计）；kp 缺失时按队伍总击杀反算
        lobby_games     本次结算包含的对局数（省略 = 1）
        team            队伍标识。全员都有 team 时，名次期望按「队伍平均分对其余各队
                        平均分」计算，并启用队内对比；否则按本人积分对其余每名玩家计算。
    stage_weight: 阶段权重 W（常规 1.0 / 半决赛 1.2 / 分组 1.25 / 淘汰 1.4 / 决赛 1.5）。
                  同一大厅全员相同，只放大波动幅度，不影响零和与排序。

    返回：每人新增 S, E, P, K, part_place, part_perf, dR（以及逐列分明细 p_cols）。
    """
    p = dict(DEFAULT if prm is None else prm)
    lam = float(p["lam"])
    m = len(players)
    if m < 2:
        raise ValueError("大厅里至少要有 2 名玩家")
    if n_teams < 2:
        raise ValueError("n_teams 至少为 2")
    rows = [dict(pl) for pl in players]

    # 1) 名次分位 S：队伍级，同队三人相同
    for r in rows:
        r["S"] = placement_score(float(r["avg_place"]), n_teams)

    # 2) 期望 E：有队伍信息时按「本队均分 vs 其余各队均分」，否则按个人两两配对
    has_team = all(r.get("team") is not None for r in rows)
    if has_team:
        teams: Dict[object, List[float]] = {}
        for r in rows:
            teams.setdefault(r["team"], []).append(float(r["rating"]))
        tnames = list(teams)
        if len(tnames) < 2:
            raise ValueError("至少要有 2 支队伍才能按队伍口径算期望")
        tmean = [sum(teams[t]) / len(teams[t]) for t in tnames]
        e_of: Dict[object, float] = {}
        for i, t in enumerate(tnames):
            others = [tmean[j] for j in range(len(tnames)) if j != i]
            e_of[t] = expected(tmean[i], sum(others) / len(others), float(p["scale"]))
        for r in rows:
            r["E"] = e_of[r["team"]]
    else:
        for r in rows:
            r["E"] = sum(expected(float(r["rating"]), float(o["rating"]), float(p["scale"]))
                         for o in rows if o is not r) / (m - 1)

    # 3) 表现分位 P：厅内分位 + 队内对比混合
    fill_percentiles(rows, COLUMNS, p)

    # 4) ΔR = min(K × 对局数, cap) × W × [(1−λ)(S − E) + λ(P − E)]
    cap = float(p["k_games_cap"])
    for r in rows:
        g = float(r.get("lobby_games", 1) or 1.0)
        k = k_factor(int(r.get("games", 0)), float(r["rating"]), bool(r.get("ever_top")), p)
        r["K"] = min(k, cap / max(g, 1.0))
        kw = r["K"] * g * stage_weight
        r["part_place"] = kw * (1.0 - lam) * (r["S"] - r["E"])
        r["part_perf"] = kw * lam * (r["P"] - r["E"])
        r["dR"] = r["part_place"] + r["part_perf"]

    # 5) 零和校正：各人 K / 对局数不同会留下残差，按「K × 对局数 × W」比例分摊，
    #    不按算术平均减——否则步长小的人被罚得更重
    wsum = sum(r["K"] * float(r.get("lobby_games", 1) or 1.0) * stage_weight for r in rows)
    resid = sum(r["dR"] for r in rows)
    for r in rows:
        share = r["K"] * float(r.get("lobby_games", 1) or 1.0) * stage_weight / wsum
        r["dR"] -= share * resid
        if round_digits is not None:
            r["dR"] = round(r["dR"], round_digits)
    return rows


def qualified(board: List[Dict], prm: Optional[Dict[str, object]] = None) -> List[Dict]:
    """
    上榜资格：累计局数 ≥ min_games_board（默认 24）才进实力榜。

    只影响是否上榜，不影响积分本身。门槛的意义是样本量——6 局的人排进前二十，
    会让整张榜失去公信力。
    """
    p = dict(DEFAULT if prm is None else prm)
    need = int(p["min_games_board"])
    return [r for r in board if int(r.get("games", 0)) >= need]


if __name__ == "__main__":
    demo = [
        # A 队拿第 1：带飞 / 中庸 / 躺赢
        dict(name="甲", team="A", rating=2400, games=0, avg_place=1.0, lobby_games=6,
             kills=6, kp=0.75, dmg_diff=900, dmg=1400, assists=2, knocks=8,
             survival="15:50", revives=0),
        dict(name="丙", team="A", rating=2400, games=0, avg_place=1.0, lobby_games=6,
             kills=2, kp=0.55, dmg_diff=250, dmg=700, assists=3, knocks=3,
             survival="13:00", revives=1),
        dict(name="乙", team="A", rating=2400, games=0, avg_place=1.0, lobby_games=6,
             kills=0, kp=0.30, dmg_diff=60, dmg=300, assists=1, knocks=1,
             survival="10:20", revives=0),
        # B 队第 2：三人平均
        dict(name="丁", team="B", rating=2400, games=0, avg_place=2.0, lobby_games=6,
             kills=3, kp=0.60, dmg_diff=420, dmg=900, assists=3, knocks=4,
             survival="13:20", revives=1),
        dict(name="戊", team="B", rating=2400, games=0, avg_place=2.0, lobby_games=6,
             kills=2, kp=0.55, dmg_diff=300, dmg=760, assists=4, knocks=3,
             survival="12:40", revives=0),
        dict(name="己", team="B", rating=2400, games=0, avg_place=2.0, lobby_games=6,
             kills=1, kp=0.45, dmg_diff=150, dmg=520, assists=2, knocks=2,
             survival="11:40", revives=0),
        # C 队第 3：一人爆杀早死
        dict(name="庚", team="C", rating=2400, games=0, avg_place=3.0, lobby_games=6,
             kills=5, kp=0.85, dmg_diff=850, dmg=1100, assists=0, knocks=5,
             survival="5:00", revives=0),
        dict(name="壬", team="C", rating=2400, games=0, avg_place=3.0, lobby_games=6,
             kills=2, kp=0.50, dmg_diff=180, dmg=600, assists=2, knocks=2,
             survival="7:00", revives=1),
        dict(name="辛", team="C", rating=2400, games=0, avg_place=3.0, lobby_games=6,
             kills=0, kp=0.20, dmg_diff=40, dmg=200, assists=1, knocks=0,
             survival="4:10", revives=0),
        # D 队第 4：全队低迷
        dict(name="子", team="D", rating=2400, games=0, avg_place=4.0, lobby_games=6,
             kills=1, kp=0.40, dmg_diff=80, dmg=380, assists=1, knocks=1,
             survival="5:00", revives=0),
        dict(name="丑", team="D", rating=2400, games=0, avg_place=4.0, lobby_games=6,
             kills=0, kp=0.25, dmg_diff=30, dmg=220, assists=0, knocks=1,
             survival="4:20", revives=0),
        dict(name="寅", team="D", rating=2400, games=0, avg_place=4.0, lobby_games=6,
             kills=0, kp=0.15, dmg_diff=10, dmg=120, assists=0, knocks=0,
             survival="3:20", revives=0),
    ]
    rows = rate_lobby(demo, n_teams=4, round_digits=None, stage_weight=1.5)
    print(f"{'选手':<4}{'队':<4}{'P':>7}{'S':>7}{'E':>7}{'ΔR':>9}")
    for r in rows:
        print(f"{r['name']:<4}{r['team']:<4}{r['P']:>7.3f}{r['S']:>7.3f}"
              f"{r['E']:>7.3f}{r['dR']:>+9.2f}")
    print("sum dR =", round(sum(r["dR"] for r in rows), 10))
