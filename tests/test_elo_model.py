# -*- coding: utf-8 -*-
"""Evo Evaluator（elo_model.py）加减分规则的纯计算测试，不联网、不依赖截图。

规则 v6.0 覆盖：
- 零和：任意大厅（含阶段权重、混合 K、缺失值）全场 ΔR 之和为 0
- 期望：全场同分时 E = 0.5；期望胜率公式与 FIDE 12.1 一致；有队伍信息时用队均分
- 名次分位：第 1 名 = 1、末名 = 0；并列取平均名次
- 表现分位：八列权重和为 1、三核占 64%；缺失列按 0.5 中性；存活时间字符串解析
- 队内对比：每一列都与两名队友比一次；关闭（p_relative=0）时退化为纯厅内分位；
  队内对比只影响本队；击杀参与率本身是相对量，不参与相对化
- 击杀参与率缺失时按 (击杀 + 助攻) / 队伍总击杀 反算
- 阶段权重：只放大波动幅度，不改变零和与相对排序
- K 因子：新选手 40、普通 20、到过 2400 后 10；K×G 不超过 700
- 上榜资格：累计局数达到门槛才进榜

运行：python tests/test_elo_model.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

import elo_model


def nearly(a, b, tol=1e-6):
    return abs(a - b) <= tol


def mk_lobby(rating=2400, games=0, lobby_games=6):
    """20 人简化大厅：4 支队各 5 人，只有名次和几列数据。"""
    players = []
    for place, base in [(1, 900), (5, 500), (10, 300), (20, 0)]:
        for j in range(5):
            players.append(dict(
                name=f"p{place}_{j}", rating=rating, games=games, team=f"T{place}",
                avg_place=place + j * 0.1, lobby_games=lobby_games,
                kills=base // 100, kp=base / 1000.0, dmg_diff=base // 2, dmg=base + j,
                assists=base // 200, knocks=base // 100, revives=0, survival=600 - place * 20))
    return players


def mk_teams():
    """
    5 队 15 人，每人有一个「水平值」v，八列都按 v 等比给。

    A 队弱队但一人独大（88 / 20 / 20），B 队强队三人均衡（100 / 100 / 100），
    C、D、E 三队全队低迷（20 / 20 / 20）。这个构造专门验证「队内对比」：
    只看厅内绝对分位时，B 队的均衡选手会被队伍整体水平带高、排在 A 队大腿前面；
    开启队内对比后，A 队大腿（相对队友断层领先）反超。
    """
    levels = [("A", [88, 20, 20], 3.0), ("B", [100, 100, 100], 1.0),
              ("C", [20, 20, 20], 4.0), ("D", [20, 20, 20], 5.0),
              ("E", [20, 20, 20], 2.0)]
    players = []
    for team, values, place in levels:
        for i, v in enumerate(values, start=1):
            players.append(dict(
                name=f"{team.lower()}{i}", team=team, rating=2400, games=0,
                avg_place=place, lobby_games=6,
                kills=v / 10.0, kp=v / 100.0, dmg_diff=v, dmg=v,
                assists=v / 10.0, knocks=v / 10.0, survival=v, revives=v / 10.0))
    return players


# ------------------------------------------------------------------ 基础性质

def test_zero_sum():
    for w in (1.0, 1.2, 1.5):
        rows = elo_model.rate_lobby(mk_lobby(), n_teams=20, round_digits=None, stage_weight=w)
        assert nearly(sum(r["dR"] for r in rows), 0.0), f"W={w} 零和不成立"


def test_zero_sum_with_missing_and_mixed_k():
    players = mk_lobby(lobby_games=6)
    players[0]["dmg"] = None          # 缺失列
    players[1]["revives"] = None
    players[2]["games"] = 5           # 混合 K：有人还是新选手
    players[3]["games"] = 200         # 老将
    players[3]["ever_top"] = True
    rows = elo_model.rate_lobby(players, n_teams=20, round_digits=None, stage_weight=1.4)
    assert nearly(sum(r["dR"] for r in rows), 0.0)


def test_placement_score():
    assert nearly(elo_model.placement_score(1.0, 20), 1.0)
    assert nearly(elo_model.placement_score(20.0, 20), 0.0)
    assert nearly(elo_model.placement_score(10.0, 20), 10 / 19)


def test_expected_symmetry():
    assert nearly(elo_model.expected(2400, 2400), 0.5)
    assert nearly(elo_model.expected(2800, 2400), 1 / (1 + 10 ** (-1)))
    assert nearly(elo_model.expected(2400, 2800) + elo_model.expected(2800, 2400), 1.0)


def test_percentile_neutral_and_ties():
    vals = [None, None, None]
    assert all(nearly(v, 0.5) for v in elo_model.col_percentile(vals, 1))
    # 全部并列：分位都是 0.5
    assert all(nearly(v, 0.5) for v in elo_model.col_percentile([7, 7, 7], 1))
    # 一高一低：高=1、低=0
    pct = elo_model.col_percentile([3, 9], 1)
    assert nearly(pct[0], 0.0) and nearly(pct[1], 1.0)


def test_survival_parse():
    assert elo_model.parse_survival("1:39:51") == 5991
    assert elo_model.parse_survival("57:19") == 3439
    assert elo_model.parse_survival(600) == 600


def test_k_factor_tiers():
    assert elo_model.k_factor(5, 2400, False) == 40      # 新选手
    assert elo_model.k_factor(50, 2300, False) == 20     # 普通
    assert elo_model.k_factor(500, 2300, True) == 10     # 到过 2400
    assert elo_model.k_factor(500, 2450, False) == 10    # 现在就在 2400 上


def test_stage_weight_scales_not_reorders():
    rows1 = elo_model.rate_lobby(mk_lobby(), n_teams=20, round_digits=None, stage_weight=1.0)
    rows2 = elo_model.rate_lobby(mk_lobby(), n_teams=20, round_digits=None, stage_weight=1.5)
    d1 = [r["dR"] for r in sorted(rows1, key=lambda r: r["name"])]
    d2 = [r["dR"] for r in sorted(rows2, key=lambda r: r["name"])]
    for a, b in zip(d1, d2):
        assert nearly(b, a * 1.5, tol=1e-6), "阶段权重应整体等比放大"


# ------------------------------------------------------------------ 列与权重

def test_column_weights():
    total = sum(w for _k, _cn, _s, w in elo_model.COLUMNS)
    assert nearly(total, 1.0), f"八列权重和为 {total}，必须为 1"
    core = sum(w for k, _cn, _s, w in elo_model.COLUMNS if k in elo_model.CORE_THREE)
    assert nearly(core, 0.64), f"战斗三核权重为 {core}，应为 0.64"
    assert len(elo_model.COLUMNS) == 8


def test_core_neutral_when_team_has_no_data():
    players = [
        dict(name="甲", rating=2400, games=0, avg_place=1.0, lobby_games=6,
             kills=None, kp=None, dmg_diff=None, dmg=None, assists=None, knocks=None,
             survival=None, revives=None),
        dict(name="乙", rating=2400, games=0, avg_place=2.0, lobby_games=6,
             kills=None, kp=None, dmg_diff=None, dmg=None, assists=None, knocks=None,
             survival=None, revives=None),
    ]
    rows = elo_model.rate_lobby(players, n_teams=20, round_digits=None)
    assert nearly(sum(r["dR"] for r in rows), 0.0)
    # 数据全缺失时两人表现分位相同，只按名次分差
    assert nearly(rows[0]["P"], rows[1]["P"])


# ------------------------------------------------------------------ 队内对比

def test_p_relative_off_equals_absolute_percentile():
    """p_relative=0 时，P 就是纯厅内绝对分位的加权和（v2 口径，留作对照）。"""
    prm = dict(elo_model.DEFAULT, p_relative=0.0)
    rows = elo_model.rate_lobby(mk_teams(), n_teams=5, round_digits=None, prm=prm)
    for r in rows:
        expect = sum(w * r["p_cols"][k] for k, _cn, _s, w in elo_model.COLUMNS)
        assert nearly(r["P"], expect)


def test_team_relative_separates_carriers():
    """同一支队数据差距大 → 队内对比把差距拉得更开；三人均衡 → 表现分完全相等。"""
    prm_off = dict(elo_model.DEFAULT, p_relative=0.0)
    off = {r["name"]: r for r in
           elo_model.rate_lobby(mk_teams(), n_teams=5, round_digits=None, prm=prm_off)}
    on = {r["name"]: r for r in elo_model.rate_lobby(mk_teams(), n_teams=5,
                                                     round_digits=None)}
    # A 队是一人独大：开启队内对比后，大腿与队友的差距必须变大
    assert on["a1"]["P"] - on["a3"]["P"] > off["a1"]["P"] - off["a3"]["P"], "队内差距没被拉开"
    assert on["a1"]["P"] - on["a3"]["P"] > 0.5
    # B 队三人数据完全一样，P 必须完全相等（队内残差全为 0）
    assert nearly(on["b1"]["P"], on["b2"]["P"])
    assert nearly(on["b2"]["P"], on["b3"]["P"])


def test_weak_team_carry_beats_strong_team_balanced():
    """
    这是 v6.0 要修的那个缺陷：只看厅内绝对分位时，强队里"被队伍带高"的均衡选手
    （b1）会排在弱队独大选手（a1）前面；开启队内对比后顺序必须纠正过来。
    """
    prm_off = dict(elo_model.DEFAULT, p_relative=0.0)
    off = {r["name"]: r for r in
           elo_model.rate_lobby(mk_teams(), n_teams=5, round_digits=None, prm=prm_off)}
    on = {r["name"]: r for r in
          elo_model.rate_lobby(mk_teams(), n_teams=5, round_digits=None)}
    assert off["b1"]["P"] > off["a1"]["P"], "旧口径下应能观察到这个偏差"
    assert on["a1"]["P"] > on["b1"]["P"], "新口径下弱队大腿应反超强队均衡者"


def test_team_relative_only_touches_own_team():
    """
    改动 C 队的数据，A、B 两队「队内相对」那一层不该被串味。

    厅内绝对分位当然会跟着变（C 队抢走了排名），所以这里只断言结构性性质：
    数据完全一样的 B 队三人仍然完全相等，A 队大腿仍然高于自己的两个队友。
    """
    bumped = mk_teams()
    for pl in bumped:
        if pl["team"] == "C":
            pl["dmg"] = 4000
            pl["kills"] = 30
    after = elo_model.rate_lobby(bumped, n_teams=3, round_digits=None)
    a_by = {r["name"]: r for r in after}
    assert nearly(a_by["b1"]["P"], a_by["b2"]["P"]), "B 队三人均衡，改动 C 队不该把他们拉开"
    assert nearly(a_by["b2"]["P"], a_by["b3"]["P"])
    assert a_by["a1"]["P"] > a_by["a2"]["P"], "A 队大腿应仍高于队友"
    assert slightly_greater(a_by["a1"]["P"], a_by["a2"]["P"])


def slightly_greater(a, b):
    return a > b + 1e-9


def test_kp_not_relativized():
    """击杀参与率本身是队内相对量，不参与相对化：两种口径下这一列完全一样。"""
    prm_off = dict(elo_model.DEFAULT, p_relative=0.0)
    off = {r["name"]: r for r in
           elo_model.rate_lobby(mk_teams(), n_teams=5, round_digits=None, prm=prm_off)}
    on = {r["name"]: r for r in
          elo_model.rate_lobby(mk_teams(), n_teams=5, round_digits=None)}
    for name in off:
        assert nearly(off[name]["p_cols"]["kp"], on[name]["p_cols"]["kp"]), \
            f"{name} 的击杀参与率被错误地相对化了"


def test_individual_mode_without_team():
    """没有队伍信息时退化为个人两两配对，零和仍然成立、队内对比自动关闭。"""
    players = mk_lobby()
    for pl in players:
        pl.pop("team")
    rows = elo_model.rate_lobby(players, n_teams=20, round_digits=None)
    assert nearly(sum(r["dR"] for r in rows), 0.0)
    # 全员同分 → 个人口径 E 也是 0.5
    assert all(nearly(r["E"], 0.5) for r in rows)


# ------------------------------------------------------------------ 数据口径

def test_kp_derived_when_missing():
    """击杀参与率缺失时按 (击杀 + 助攻) / 队伍总击杀 反算。"""
    players = [
        dict(name="甲", team="A", rating=2400, games=0, avg_place=1.0, lobby_games=6,
             kills=6, kp=None, dmg_diff=800, dmg=1200, assists=2, knocks=6,
             survival=900, revives=0),
        dict(name="乙", team="A", rating=2400, games=0, avg_place=1.0, lobby_games=6,
             kills=2, kp=None, dmg_diff=200, dmg=600, assists=0, knocks=2,
             survival=700, revives=1),
        dict(name="丙", team="B", rating=2400, games=0, avg_place=2.0, lobby_games=6,
             kills=3, kp=None, dmg_diff=300, dmg=800, assists=1, knocks=3,
             survival=650, revives=0),
    ]
    elo_model.fill_kp(players)
    # A 队总击杀 8：甲 (6+2)/8 = 1.0，乙 (2+0)/8 = 0.25
    assert nearly(players[0]["kp"], 1.0)
    assert nearly(players[1]["kp"], 0.25)
    assert nearly(players[2]["kp"], 1.0)


def test_kp_left_neutral_when_team_has_no_kills():
    players = [
        dict(name="甲", team="A", rating=2400, kills=0, assists=0),
        dict(name="乙", team="A", rating=2400, kills=None, assists=1),
    ]
    elo_model.fill_kp(players)
    assert players[0]["kp"] is None, "队伍总击杀为 0 时应保持中性，不硬造 1.0"


def test_qualified_gate():
    board = [
        dict(name="甲", games=30, rating=2600),
        dict(name="乙", games=23, rating=2700),
        dict(name="丙", games=24, rating=2500),
    ]
    names = [r["name"] for r in elo_model.qualified(board)]
    assert names == ["甲", "丙"], f"门槛过滤不对：{names}"
    loose = elo_model.qualified(board, dict(elo_model.DEFAULT, min_games_board=18))
    assert len(loose) == 3


def main():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  通过 {fn.__name__}")
    print(f"全部 {len(fns)} 组测试通过")
    return True


if __name__ == "__main__":
    raise SystemExit(0 if main() is not False else 1)
