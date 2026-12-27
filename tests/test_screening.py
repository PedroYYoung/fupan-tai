# -*- coding: utf-8 -*-
"""精细化筛选核心逻辑单元测试。

全部使用构造的序列，不读写任何真实行情文件、不联网。
- EMA/MACD 用手算值验证参数正确
- 金叉/即将金叉用合成 dif/dea/closes 精确验证量化条件
- 连续红柱验证平盘中断、连续交易日口径
- 验证两项条件必须同时满足、首个进入状态日期、涨跌幅
"""
import pytest

from modules import screening_mod as sm


# ---------------------------------------------------------------- EMA / MACD
def test_ema_seed_and_recurrence():
    # 手算：k=2/3，ema([1,2,3],2)=[1, 5/3, 23/9]
    out = sm.ema([1, 2, 3], 2)
    assert out[0] == 1.0
    assert out[1] == pytest.approx(5 / 3)
    assert out[2] == pytest.approx(23 / 9)


def test_ema_empty_and_single():
    assert sm.ema([], 12) == []
    assert sm.ema([7.5], 12) == [7.5]


def test_macd_constant_series_converges_to_zero():
    # 常数序列：DIF/DEA/柱都应收敛到 0
    closes = [10.0] * 60
    dif, dea, bar = sm.macd(closes)
    assert len(dif) == len(dea) == len(bar) == 60
    assert dif[-1] == pytest.approx(0.0, abs=1e-9)
    assert dea[-1] == pytest.approx(0.0, abs=1e-9)
    assert bar[-1] == pytest.approx(0.0, abs=1e-9)


def test_macd_bar_is_twice_dif_minus_dea():
    closes = [10, 10.5, 11, 10.8, 11.2, 11.5, 11.1, 11.6, 12.0, 11.8, 12.2, 12.5,
              12.1, 12.6, 13.0, 12.8, 13.2, 13.5, 13.1, 13.6, 14.0, 13.8, 14.2, 14.5,
              14.1, 14.6, 15.0, 14.8, 15.2, 15.5, 15.1, 15.6, 16.0, 15.8, 16.2, 16.5]
    dif, dea, bar = sm.macd(closes)
    for d, e, b in zip(dif, dea, bar):
        assert b == pytest.approx(2.0 * (d - e))


def test_macd_uptrend_dif_positive():
    # 持续上涨：DIF 应在 DEA 上方（已经金叉），且柱为正
    closes = [float(i) for i in range(1, 80)]
    dif, dea, bar = sm.macd(closes)
    assert dif[-1] > dea[-1]
    assert bar[-1] > 0


# ---------------------------------------------------------------- 已经金叉
def test_crossed_when_dif_above_dea():
    dif = [0.1, 0.2, 0.3]
    dea = [0.15, 0.18, 0.2]
    closes = [10, 10, 10]
    assert sm.macd_status(dif, dea, closes, 2) == sm.ST_CROSS


def test_crossed_does_not_require_cross_today():
    # 前一天已金叉，今天 DIF 仍在 DEA 上方 → 仍算「已经金叉」
    dif = [0.1, 0.5, 0.5]
    dea = [0.1, 0.2, 0.2]
    closes = [10, 10, 10]
    assert sm.macd_status(dif, dea, closes, 1) == sm.ST_CROSS
    assert sm.macd_status(dif, dea, closes, 2) == sm.ST_CROSS


# ---------------------------------------------------------------- 即将金叉
def _about_series():
    # i=1 处满足全部即将金叉条件
    dif = [0.44, 0.47]
    dea = [0.50, 0.49]
    closes = [10.0, 10.0]
    return dif, dea, closes


def test_about_cross_all_conditions_met():
    dif, dea, closes = _about_series()
    assert sm.macd_status(dif, dea, closes, 1) == sm.ST_ABOUT


def test_about_fails_when_dif_not_rising():
    dif, dea, closes = _about_series()
    dif[1] = 0.43  # DIF 未上升
    assert sm.macd_status(dif, dea, closes, 1) is None


def test_about_fails_when_gap_not_narrowing():
    dif, dea, closes = _about_series()
    dea[1] = 0.53  # gap=0.06，gap_prev=0.06，未收窄
    assert sm.macd_status(dif, dea, closes, 1) is None


def test_about_fails_when_gap_widening():
    dif, dea, closes = _about_series()
    dif[1] = 0.44
    dea[1] = 0.55  # gap=0.11 > gap_prev=0.06
    assert sm.macd_status(dif, dea, closes, 1) is None


def test_about_fails_when_gap_exceeds_0_3pct_of_close():
    dif, dea, closes = _about_series()
    closes[1] = 5.0  # 0.3% = 0.015，gap=0.02 > 0.015
    assert sm.macd_status(dif, dea, closes, 1) is None


def test_about_boundary_gap_just_under_0_3pct():
    # gap=0.25、close=100 → 阈值 0.30，0.25<=0.30 满足（<=，用浮点安全的取值）
    dif = [0.10, 0.25]
    dea = [0.40, 0.50]
    closes = [10.0, 100.0]
    assert sm.macd_status(dif, dea, closes, 1) == sm.ST_ABOUT


def test_about_boundary_gap_just_over_0_3pct():
    # gap=0.35、close=100 → 阈值 0.30，0.35>0.30 不满足
    dif = [0.10, 0.15]
    dea = [0.40, 0.50]
    closes = [10.0, 100.0]
    assert sm.macd_status(dif, dea, closes, 1) is None


def test_needs_at_least_two_points():
    dif = [0.5]
    dea = [0.4]
    closes = [10.0]
    assert sm.macd_status(dif, dea, closes, 0) is None


# ---------------------------------------------------------------- 连续红柱
def test_red_streak_counts_consecutive_up_closes():
    closes = [1, 2, 3, 4, 5]
    assert sm.red_bar_streak(closes, 4) == 4


def test_red_streak_broken_by_flat_close():
    # 平盘(==) 不计为红柱，中断连续
    closes = [1, 2, 2, 3]
    assert sm.red_bar_streak(closes, 3) == 1
    assert sm.red_bar_streak(closes, 2) == 0  # 当日平盘


def test_red_streak_broken_by_down_close():
    closes = [5, 4, 3]
    assert sm.red_bar_streak(closes, 2) == 0


def test_red_uses_trading_days_not_calendar():
    # 个股自身序列即连续交易日：序列内相邻即为连续交易日
    closes = [10, 10.5, 10.2, 10.8, 11.0]
    assert sm.red_bar_streak(closes, 4) == 2  # 10.8>10.2, 11.0>10.8


# ---------------------------------------------------------------- 同时满足 / 首个状态日 / 涨跌幅
def _qualifying_series():
    # i=2,3,4 为已经金叉；closes 使 i=3,4 连续红柱>=3，i=2 只有2根
    dif = [0.0, 0.0, 1.0, 1.0, 1.0]
    dea = [0.0, 0.0, 0.5, 0.5, 0.5]
    closes = [1, 2, 3, 4, 5]
    return dif, dea, closes


def test_qualifies_requires_both_conditions():
    dif, dea, closes = _qualifying_series()
    q = sm.qualifies(dif, dea, closes, 4)
    assert q is not None and q["macd_status"] == sm.ST_CROSS and q["red_bar_days"] == 4


def test_qualifies_fails_when_red_insufficient():
    # MACD 金叉但红柱只有 2 根
    dif = [0.0, 0.0, 1.0, 1.0]
    dea = [0.0, 0.0, 0.5, 0.5]
    closes = [3, 4, 5, 6]   # i=3 处红柱 3 根？ 6>5>4>3 → 3根 → 满足
    # 换成只有2根红柱：closes 使最近3天非全红
    closes2 = [1, 5, 6, 7]  # 7>6,6>5 但 5>1 也算红 → i=3 处 7>6>5>1=3根
    # 构造 2 根：最后三天里第一天跌
    dif3 = [1.0, 1.0, 1.0, 1.0]
    dea3 = [0.5, 0.5, 0.5, 0.5]
    closes3 = [5, 6, 7, 6.5]  # 6.5<7 → i=3 红柱0根
    assert sm.qualifies(dif3, dea3, closes3, 3) is None


def test_qualifies_fails_when_macd_not_crossing():
    # 3 根红柱但 MACD 未金叉也未即将金叉
    dif = [0.0, 0.0, 0.0, 0.0]
    dea = [1.0, 1.0, 1.0, 1.0]  # DIF 远在 DEA 下方，gap 不收窄
    closes = [1, 2, 3, 4]
    assert sm.qualifies(dif, dea, closes, 3) is None


def test_first_state_index_tracks_current_streak():
    dif, dea, closes = _qualifying_series()
    # i=4 连续满足：i=4(红4),i=3(红3) 满足，i=2(红2) 不满足 → 首状态日 index=3
    assert sm.first_state_index(dif, dea, closes, 4) == 3


def test_first_state_index_is_self_when_only_today():
    dif, dea, closes = _qualifying_series()
    assert sm.first_state_index(dif, dea, closes, 3) == 3


def test_change_pct():
    closes = [10.0, 11.0, 9.9]
    assert sm.change_pct(closes, 1) == 10.0
    assert sm.change_pct(closes, 2) == pytest.approx(-10.0)
    assert sm.change_pct(closes, 0) is None
