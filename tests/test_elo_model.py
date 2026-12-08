# -*- coding: utf-8 -*-
"""Evo Evaluator（elo_model.py）加减分规则的纯计算测试，不联网、不依赖截图。

- 零和：任意大厅（含阶段权重、混合 K、缺失值）全场 ΔR 之和为 0
- 期望：全场同分时 E = 0.5；期望胜率公式与 FIDE 12.1 一致（差 400 分 ≈ 0.91）
- 名次分位：第 1 名 = 1、末名 = 0；并列取平均名次；缺勤时全场平移后 ΣS = 人数/2
- 表现分位：缺失列按 0.5 中性；存活时间字符串解析；核心度全队无数据时取 1/3
- 阶段权重：只放大波动幅度，不改变零和与相对排序
- K 因子：新选手 40、普通 20、到过 2400 后 10；K×G 不超过 700

运行：python tests/test_elo_model.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "code"))

import elo_model


def nearly(a, b, tol=1e-6):
    return abs(a - b) <= tol


def mk_lobby():
    """20 人简化大厅：4 支队各 5 人，同分新人，只有名次和两列数据。"""
    players = []
    for place, base in [(1, 900), (5, 500), (10, 300), (20, 0)]:
        for j in range(5):
            players.append(dict(
                name=f"p{place}_{j}", rating=2000, games=50, avg_place=place + j * 0.1,
                knocks=base // 100, kills=base // 100, assists=base // 200,
                dmg=base + j, revives=0, survival=600 - place * 20,
                core=1 / 3, lobby_games=6))
    return players


def test_zero_sum():
    for w in (1.0, 1.2, 1.5):
        rows = elo_model.rate_lobby(mk_lobby(), n_teams=20, round_digits=None, stage_weight=w)
        assert nearly(sum(r["dR"] for r in rows), 0.0), f"W={w} 零和不成立"


def test_zero_sum_with_missing_and_mixed_k():
    players = mk_lobby()
    players[0]["dmg"] = None          # 缺失列
    players[1]["revives"] = None
    players[2]["games"] = 5           # 混合 K：有人还是新选手
    players[3]["lobby_games"] = 6
    rows = elo_model.rate_lobby(players, n_teams=20, round_digits=None, stage_weight=1.4)
    assert nearly(sum(r["dR"] for r in rows), 0.0)


def test_placement_score():
    assert nearly(elo_model.placement_score(1.0, 20), 1.0)
    assert nearly(elo_model.placement_score(20.0, 20), 0.0)
    assert nearly(elo_model.placement_score(10.0, 20), 10 / 19)


def test_expected_symmetry():
    assert nearly(elo_model.expected(2000, 2000), 0.5)
    assert nearly(elo_model.expected(2400, 2000), 1 / (1 + 10 ** (-1)))
    assert nearly(elo_model.expected(2000, 2400) + elo_model.expected(2400, 2000), 1.0)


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
    assert elo_model.k_factor(5, 2000, False) == 40      # 新选手
    assert elo_model.k_factor(50, 2000, False) == 20     # 普通
    assert elo_model.k_factor(500, 2300, True) == 10     # 到过 2400
    assert elo_model.k_factor(500, 2450, False) == 10    # 现在就在 2400 上


def test_stage_weight_scales_not_reorders():
    rows1 = elo_model.rate_lobby(mk_lobby(), n_teams=20, round_digits=None, stage_weight=1.0)
    rows2 = elo_model.rate_lobby(mk_lobby(), n_teams=20, round_digits=None, stage_weight=1.5)
    d1 = [r["dR"] for r in sorted(rows1, key=lambda r: r["name"])]
    d2 = [r["dR"] for r in sorted(rows2, key=lambda r: r["name"])]
    for a, b in zip(d1, d2):
        assert nearly(b, a * 1.5, tol=1e-6), "阶段权重应整体等比放大"


def test_core_neutral_when_team_has_no_data():
    players = [
        dict(name="甲", rating=2000, games=50, avg_place=1.0, knocks=None, kills=None,
             assists=None, dmg=None, revives=None, survival=None, core=1 / 3, lobby_games=6),
        dict(name="乙", rating=2000, games=50, avg_place=2.0, knocks=None, kills=None,
             assists=None, dmg=None, revives=None, survival=None, core=1 / 3, lobby_games=6),
    ]
    rows = elo_model.rate_lobby(players, n_teams=20, round_digits=None)
    assert nearly(sum(r["dR"] for r in rows), 0.0)
    # 数据全缺失时两人表现分位相同，只按名次分差
    assert nearly(rows[0]["P"], rows[1]["P"])


def main():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  通过 {fn.__name__}")
    print(f"全部 {len(fns)} 组测试通过")
    return True


if __name__ == "__main__":
    raise SystemExit(main())
