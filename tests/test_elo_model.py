# -*- coding: utf-8 -*-
"""Evo Evaluator（elo_model.py）加减分规则的纯计算测试，不联网、不依赖截图。

- 零和：任意大厅（含阶段权重、混合 K、缺失值）全场 ΔR 之和为 0
- 期望：全场同分时 E = 0.5；期望胜率公式与 FIDE 12.1 一致（差 400 分 ≈ 0.91）
- 名次分位：第 1 名 = 1、末名 = 0；并列取平均名次；缺勤时全场平移后 ΣS = 人数/2
- 表现分位：缺失列按 0.5 中性；存活时间字符串解析；核心度全队无数据时取 1/3
- 阶段权重：只放大波动幅度，不改变零和与相对排序
- K 因子：新选手 40、普通 20、到过 2400 后 10；K×G 不超过 700
- 指挥：指挥/非指挥分组排名，两组各占一半分位；运营项限幅 ±cap 且组内中心化；
  累计不足 18 局不启用；指挥不影响非指挥的表现分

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


def mk_igl_lobby(ops_a=0.80, ops_b=0.20, ops_games=30):
    """2 队 6 人：甲、丁是指挥（枪法偏弱），乙、丙、戊、己是非指挥。"""
    return [
        dict(name="甲", team="A", igl=True, rating=2400, games=50, avg_place=1.0,
             knocks=3, kills=2, core=0.26, assists=2, dmg=700, revives=1, survival=1200,
             ops=ops_a, ops_games=ops_games, lobby_games=6),
        dict(name="乙", team="A", rating=2400, games=50, avg_place=1.0,
             knocks=9, kills=6, core=0.44, assists=3, dmg=1200, revives=0, survival=1190,
             lobby_games=6),
        dict(name="丙", team="A", rating=2400, games=50, avg_place=1.0,
             knocks=5, kills=4, core=0.30, assists=4, dmg=1100, revives=2, survival=1180,
             lobby_games=6),
        dict(name="丁", team="B", igl=True, rating=2400, games=50, avg_place=2.0,
             knocks=2, kills=1, core=0.24, assists=5, dmg=500, revives=3, survival=600,
             ops=ops_b, ops_games=ops_games, lobby_games=6),
        dict(name="戊", team="B", rating=2400, games=50, avg_place=2.0,
             knocks=6, kills=5, core=0.40, assists=4, dmg=1100, revives=1, survival=610,
             lobby_games=6),
        dict(name="己", team="B", rating=2400, games=50, avg_place=2.0,
             knocks=0, kills=0, core=0.36, assists=2, dmg=300, revives=None, survival=60,
             lobby_games=6),
    ]


def test_igl_grouped_percentiles_halve_each_group():
    """分组排名：指挥组、非指挥组各自 ΣP = 人数/2，整厅 ΣP 仍 = 人数/2。"""
    rows = elo_model.rate_lobby(mk_igl_lobby(), n_teams=20, round_digits=None)
    igl = [r for r in rows if r["igl"]]
    non = [r for r in rows if not r["igl"]]
    assert nearly(sum(r["P"] for r in igl), len(igl) / 2), "指挥组 ΣP 应为人数/2"
    assert nearly(sum(r["P"] for r in non), len(non) / 2), "非指挥组 ΣP 应为人数/2"
    assert nearly(sum(r["P"] for r in rows), len(rows) / 2)
    # 甲枪法不如乙，但只在指挥之间比：P 仍高于 0.5
    assert rows[0]["P"] > 0.5, "组内排名后指挥不该垫底"


def test_igl_ops_capped_and_centered():
    """运营项逐人限幅 ±cap；中心化后指挥组净调整之和为 0。"""
    prm = dict(elo_model.DEFAULT)
    rows = elo_model.rate_lobby(mk_igl_lobby(ops_a=1.0, ops_b=0.0), n_teams=20,
                                round_digits=None, prm=prm)
    igl = [r for r in rows if r["igl"]]
    cap = prm["igl_cap"]
    assert nearly(sum(r["ops_adj"] for r in igl), 0.0), "指挥组净调整应相互抵消"
    for r in igl:
        assert abs(r["ops_adj"]) <= cap + 1e-9, f"{r['name']} 的运营调整超过限幅"


def test_igl_ops_gate_by_games():
    """累计不足 18 局：运营项不启用（ops_adj 为 0、pO 为 None）。"""
    rows = elo_model.rate_lobby(mk_igl_lobby(ops_games=6), n_teams=20, round_digits=None)
    for r in rows:
        if r["igl"]:
            assert r["ops_adj"] == 0.0
            assert r["pO"] is None


def test_igl_ops_uses_percentile_of_teams():
    """运营指数换算成大厅内分位：0.80 对 0.20 → 1.0 与 0.0；好运营的指挥净调整为正。"""
    rows = elo_model.rate_lobby(mk_igl_lobby(ops_a=0.80, ops_b=0.20), n_teams=20,
                                round_digits=None)
    by = {r["name"]: r for r in rows}
    assert nearly(by["甲"]["pO"], 1.0) and nearly(by["丁"]["pO"], 0.0)
    assert by["甲"]["ops_adj"] > 0 > by["丁"]["ops_adj"]


def test_igl_ops_only_moves_the_igl():
    """运营项只落在指挥身上：开不开运营，非指挥的 ΔR 一个都不变，指挥的分才动。"""
    with_ops = elo_model.rate_lobby(mk_igl_lobby(ops_a=1.0, ops_b=0.0), n_teams=20,
                                    round_digits=None)
    no_ops = mk_igl_lobby(ops_a=1.0, ops_b=0.0)
    for pl in no_ops:
        pl.pop("ops", None)
        pl.pop("ops_games", None)
    plain = elo_model.rate_lobby(no_ops, n_teams=20, round_digits=None)
    for a, b in zip(with_ops, plain):
        if not a["igl"]:
            assert nearly(a["P"], b["P"]), f"{a['name']} 非指挥却被改了表现分"
            assert nearly(a["dR"], b["dR"]), f"{a['name']} 非指挥却被改了加减分"
            assert a["ops_adj"] == 0.0
    assert any(not nearly(a["dR"], b["dR"]) for a, b in zip(with_ops, plain) if a["igl"])


def test_zero_sum_with_igl():
    for w in (1.0, 1.4, 1.5):
        rows = elo_model.rate_lobby(mk_igl_lobby(), n_teams=20, round_digits=None, stage_weight=w)
        assert nearly(sum(r["dR"] for r in rows), 0.0), f"W={w} 含指挥时零和不成立"


def test_igl_missing_ops_is_neutral():
    """指挥没给运营指数、也没给转化率：不调整，结果与纯组内排名一致。"""
    players = mk_igl_lobby(ops_a=None, ops_b=None)
    for pl in players:
        pl.pop("ops", None)
        pl.pop("ops_games", None)
    rows = elo_model.rate_lobby(players, n_teams=20, round_digits=None)
    assert all(r["ops_adj"] == 0.0 for r in rows)
    assert nearly(sum(r["dR"] for r in rows), 0.0)


def main():
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for fn in fns:
        fn()
        print(f"  通过 {fn.__name__}")
    print(f"全部 {len(fns)} 组测试通过")
    return True


if __name__ == "__main__":
    raise SystemExit(0 if main() is not False else 1)
