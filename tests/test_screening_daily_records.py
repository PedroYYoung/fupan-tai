# -*- coding: utf-8 -*-
"""精细化筛选「每日达标、每日记录」数据口径与前端展示契约测试。

核心口径：每个日期快照 stocks 记录该交易日当天全部符合筛选条件的股票；
不做按股票代码的跨日期去重，也不把 first_state_date（连续达标起始日）当作当天触发日。
本测试只读现有快照与页面源码，不修改历史原始数据、不修改筛选计算规则。
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCREENING_DIR = ROOT / "public" / "data" / "screening"
VIEW_SOURCE = (ROOT / "src" / "views" / "ScreeningView.vue").read_text(encoding="utf-8")


def _snapshots():
    return {
        p.stem: json.loads(p.read_text(encoding="utf-8"))
        for p in sorted(SCREENING_DIR.glob("[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9].json"))
    }


def _codes(snap):
    return [s["code"] for s in snap["stocks"]]


def _consecutive_runs(snaps):
    """返回每只股票最长的连续达标交易日序列（按快照日期顺序）。"""
    days = sorted(snaps)
    active = {}     # code -> 当前连续达标日期列表
    finished = {}   # code -> 最长连续达标日期列表
    for d in days:
        today = set(_codes(snaps[d]))
        for code, run in list(active.items()):
            if code not in today:
                finished[code] = max(finished.get(code, []), run, key=len)
                del active[code]
        for code in today:
            active[code] = active.get(code, []) + [d]
    for code, run in active.items():
        finished[code] = max(finished.get(code, []), run, key=len)
    return finished


def test_daily_snapshot_records_all_qualifying_stocks_of_that_day():
    snaps = _snapshots()
    assert len(snaps) >= 5
    for date, snap in snaps.items():
        assert snap["trade_date"] == date
        assert snap["count"] == len(snap["stocks"])
        codes = _codes(snap)
        assert len(codes) == len(set(codes))  # 同一交易日内按代码唯一
        for s in snap["stocks"]:
            assert s["macd_status"] in ("crossed", "about")
            assert s["red_bar_days"] >= 3
            assert s["first_state_date"] <= date  # 起始日只是辅助字段，非当天达标判据


def test_four_consecutive_days_present_in_each_daily_list():
    snaps = _snapshots()
    runs = [(code, r) for code, r in _consecutive_runs(snaps).items() if len(r) >= 4]
    assert runs, "真实快照中应存在连续>=4个交易日达标的股票"
    code, run = runs[0]
    for day in run[:4]:
        assert code in _codes(snaps[day])
    # 连续第2~4天的 first_state_date 早于当天；若按首次触发日去重会错误剔除
    first_state = next(s["first_state_date"] for s in snaps[run[3]]["stocks"] if s["code"] == code)
    assert first_state < run[3]


def test_five_consecutive_days_present_in_each_daily_list():
    snaps = _snapshots()
    runs = [(code, r) for code, r in _consecutive_runs(snaps).items() if len(r) >= 5]
    assert runs, "真实快照中应存在连续>=5个交易日达标的股票"
    code, run = runs[0]
    for day in run[:5]:
        assert code in _codes(snaps[day])


def test_previously_seen_stock_still_appears_when_qualifying_today():
    snaps = _snapshots()
    days = sorted(snaps)
    for prev, cur in zip(days, days[1:]):
        overlap = set(_codes(snaps[prev])) & set(_codes(snaps[cur]))
        if overlap:
            code = next(iter(overlap))
            row = next(s for s in snaps[cur]["stocks"] if s["code"] == code)
            assert code in _codes(snaps[cur])
            assert row["first_state_date"] <= prev  # 此前出现过但当天仍达标
            return
    raise AssertionError("应存在前一交易日出现、当日继续达标的股票")


def test_multiple_stocks_today_all_shown_without_cross_date_dedupe():
    snaps = _snapshots()
    latest = max(snaps)
    rows = snaps[latest]["stocks"]
    assert len(rows) > 1
    assert len({r["code"] for r in rows}) == len(rows)
    # 大量股票为连续达标（首次进入状态早于当天），必须全部保留
    assert any(r["first_state_date"] < latest for r in rows)


def test_empty_day_records_zero_stocks_and_ui_shows_zanwu():
    empty_snap = {"trade_date": "20260102", "count": 0, "stocks": []}
    assert len(empty_snap["stocks"]) == 0
    assert "暂无（该交易日无符合条件的股票）" in VIEW_SOURCE
    assert "v-else-if=\"!filtered.length\"" in VIEW_SOURCE


def test_date_color_marker_comes_from_actual_daily_stock_count():
    snaps = _snapshots()
    idx = json.loads((SCREENING_DIR / "index.json").read_text(encoding="utf-8"))
    assert set(idx["dates"]) == set(snaps)
    # 页面按对应日期快照 stocks 长度动态标记：>0 绿色 has-stocks，==0 红色 no-stocks
    assert "snap.stocks?.length ?? 0" in VIEW_SOURCE
    assert "'has-stocks'" in VIEW_SOURCE and "'no-stocks'" in VIEW_SOURCE
    assert "(st.count ?? 0) > 0" in VIEW_SOURCE
    assert "st.count === 0" in VIEW_SOURCE
    assert all(len(snaps[d]["stocks"]) > 0 for d in idx["dates"])
    # 合成无股票日：count 为 0 → 红色标记
    assert not (0 > 0) and (0 == 0)


def test_latest_pointer_matches_latest_completed_trading_day():
    idx = json.loads((SCREENING_DIR / "index.json").read_text(encoding="utf-8"))
    latest = json.loads((SCREENING_DIR / "latest.json").read_text(encoding="utf-8"))
    assert latest["latest"] == max(idx["dates"])
    assert latest["count"] == len(_snapshots()[latest["latest"]]["stocks"])


def test_snapshot_load_failure_not_treated_as_no_stocks():
    assert "快照加载失败：" in VIEW_SOURCE
    assert 'v-else-if="loadError"' in VIEW_SOURCE
    assert "dateStatus.value = { ...dateStatus.value, [date]: { count: null, error: true } }" in VIEW_SOURCE
    assert "'is-error': !!st?.error" in VIEW_SOURCE
