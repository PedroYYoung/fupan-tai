# -*- coding: utf-8 -*-
"""涨跌停数据完整性（专项二）

核心不变量：
1. 「接口成功但 0 家」是真值 0；「接口失败 / 超出服务端保留窗口」必须是 None，不能写 0。
2. 历史日期不得用当前实时快照兜底（否则等于把今天的数据写进历史）。
3. 序列里不得出现「只有涨停没有跌停」以外的不一致（跌停日期必须是涨停日期的子集）。
4. 已知缺口（东财跌停池只保留最近 30 天造成）要能被自动识别，不能静默通过。
"""
import glob
import json
import os

import akshare as ak
import pandas as pd
import pytest

from modules import zt_mod
from modules.common import DATA_DIR

ZT_DF = pd.DataFrame({
    "代码": ["600000", "000001"],
    "名称": ["浦发银行", "平安银行"],
    "涨跌幅": [10.0, 10.0],
    "成交额": [15e8, 6e8],
})
DT_DF = pd.DataFrame({
    "代码": ["600001"],
    "名称": ["某股"],
    "涨跌幅": [-10.0],
    "成交额": [20e8],
})


def _series(key):
    with open(os.path.join(DATA_DIR, "series", f"{key}.json"), encoding="utf-8") as f:
        return json.load(f)["points"]


def _recent_daily_dates(n=5):
    """最近 n 个交易日（增量构建可能产生真实「0 家跌停」，不在回填清单内）。"""
    daily_dir = os.path.join(DATA_DIR, "daily")
    if not os.path.isdir(daily_dir):
        return set()
    files = sorted(f[:-5] for f in os.listdir(daily_dir) if f.endswith(".json"))
    return set(files[-n:])


def test_empty_down_pool_is_real_zero(monkeypatch):
    """跌停池返回空表＝当日确实 0 家跌停（合法值），必须区别于接口失败"""
    monkeypatch.setattr(ak, "stock_zt_pool_em", lambda date=None: ZT_DF)
    monkeypatch.setattr(ak, "stock_zt_pool_dtgc_em", lambda date=None: pd.DataFrame())
    r = zt_mod.fetch_pools("20261020")
    assert r["ld"] == 0
    assert r["ld_ok"] is True and r["ld_src"] == "eastmoney"
    assert r["lu"] == 2 and r["lu_ok"] is True


def test_down_pool_out_of_window_is_none_not_zero(monkeypatch):
    """东财跌停池只保留最近 30 天：超窗必须 None（不写 0、不写序列），并给出原因"""
    def boom(date=None):
        raise ValueError("跌停股池只能获取最近 30 个交易日的数据")

    monkeypatch.setattr(ak, "stock_zt_pool_em", lambda date=None: ZT_DF)
    monkeypatch.setattr(ak, "stock_zt_pool_dtgc_em", boom)
    r = zt_mod.fetch_pools("20220209")
    assert r["ld"] is None and r["ld_ok"] is False
    assert r["ld_rows"] == []
    assert "30" in (r["ld_reason"] or "")
    assert r["lu"] == 2, "涨停池可用时不应连累涨停"


def test_failure_never_falls_back_to_spot_for_history(monkeypatch):
    """历史日期不传 spot_df：两个池都失败时只能 None，绝不能伪造"""
    def boom(date=None):
        raise RuntimeError("network down")

    monkeypatch.setattr(ak, "stock_zt_pool_em", boom)
    monkeypatch.setattr(ak, "stock_zt_pool_dtgc_em", boom)
    r = zt_mod.fetch_pools("20250114", None)
    assert r["lu"] is None and r["ld"] is None


def test_down_pool_is_subset_of_up_pool():
    """跌停序列的日期集合必须是涨停序列的子集（不存在只有跌停没有涨停的孤立点）"""
    lu = {p["date"] for p in _series("limit_up_down")}
    ld = {p["date"] for p in _series("limit_down")}
    assert not (ld - lu), f"存在跌停日期但无涨停日期：{sorted(ld - lu)[:10]}"


def test_no_zero_substitution_for_missing_days():
    """缺口日不得以 0 出现：limit_down 里值为 0 的日期必须有涨停记录且不是缺口日

    2026-10-21 回填例外：98 个缺口日经三重校验（baostock 重算 / 涨停逐日比对 /
    通达信价格带交叉核验）确认全部为真实 0 值，并已在序列 backfill.filled_dates
    中完整声明日期清单。测试放行「清单内且元信息自洽」的 0。
    增量构建例外：最近几个交易日可能真实「0 家跌停」（实时接口正常返回空池），
    不在回填清单内，同样放行。清单外 + 非近期的 0（接口失败静默写 0）仍然失败。
    """
    with open(os.path.join(DATA_DIR, "series", "limit_down.json"), encoding="utf-8") as f:
        obj = json.load(f)
    lu = {p["date"]: p["value"] for p in _series("limit_up_down")}
    ld = {p["date"]: p["value"] for p in obj["points"]}
    zero_days = [d for d, v in ld.items() if v == 0]
    for d in zero_days:
        assert d in lu, f"0 家跌停日 {d} 无涨停记录"
    bf = obj.get("backfill") or {}
    verified = set(bf.get("filled_dates") or [])
    recent = _recent_daily_dates(n=5)
    if bf.get("filled_dates"):
        # 元信息自洽性：filled_dates 必须是 0 值日的子集，且与计数一致
        assert verified <= set(zero_days), (
            f"filled_dates 含非 0 值日：{sorted(verified - set(zero_days))[:3]}")
        assert len(verified) == bf.get("filled_days"), "backfill.filled_days 与 filled_dates 长度不一致"
        assert bf.get("nonzero_days") == 0, "本轮回填声称无 0 值日，与序列 0 值矛盾"
    # 未经清单声明、且非近期的 0 值（新增缺口/失败写 0）一律不允许
    unverified = [d for d in zero_days if d not in verified and d not in recent]
    assert not unverified, (
        f"跌停 0 值日存在未声明且非近期的日期（疑似失败写 0）：{unverified[:5]}")


def test_gaps_are_known_and_bounded():
    """缺口自动识别：目前缺口全部由「东财跌停池 30 天窗口」造成，且不得超过基线 98 天"""
    with open(os.path.join(DATA_DIR, "meta", "trading_days.json"), encoding="utf-8") as f:
        dates = json.load(f)["list"]
    lu = {p["date"] for p in _series("limit_up_down")}
    ld = {p["date"] for p in _series("limit_down")}
    span = sorted(d for d in dates if lu and min(lu) <= d <= max(lu))
    gaps = [d for d in span if d in lu and d not in ld]
    assert len(gaps) <= 98, (
        f"跌停缺口增大到 {len(gaps)} 天（基线 98）：新增缺口={sorted(set(gaps))[:5]}，"
        "说明某次采集把跌停池失败静默跳过了")
    # 缺口日必须「有涨停、无跌停」，不能反过来
    assert all(d in lu for d in gaps)


def test_snapshots_do_not_fake_zero_down():
    """快照 sparkline：跌停缺失必须是 null，不能是 0（否则前端会画出「跌停归零」假信号）"""
    ld = {p["date"]: p["value"] for p in _series("limit_down")}
    for path in sorted(glob.glob(os.path.join(DATA_DIR, "daily", "*.json"))):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        for pt in (d.get("sparklines") or {}).get("limit_up_down") or []:
            if pt.get("down") is None:
                continue
            assert pt["down"] == ld.get(pt["date"]), (
                f"{os.path.basename(path)} sparkline {pt['date']} 跌停值与序列不一致")


def test_snapshot_emotion_null_when_pool_unavailable():
    """快照中 limit_down 为 None 时，门槛家数/占比也必须是 None（不能算出 0）"""
    for path in sorted(glob.glob(os.path.join(DATA_DIR, "daily", "*.json"))):
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        em = d.get("emotion") or {}
        if em.get("limit_down") is None:
            assert em.get("ld_over5e_count") is None
            assert em.get("ld_ratio_of_total") is None
            assert em.get("ld_ratio_of_over10e") is None
            assert em.get("ld_over10e") == []


@pytest.mark.parametrize("date", ["20261014", "20261015", "20261016", "20261009"])
def test_known_good_values_match_eastmoney(date):
    """已核验日期的跌停家数与东财跌停池一致（回归锁：防止后续重跑改写真实值）"""
    known = {"20261009": 8, "20261014": 11, "20261015": 26, "20261016": 10}
    ld = {p["date"]: p["value"] for p in _series("limit_down")}
    assert ld.get(date) == known[date]


# ---------------------------------------------------------------- 源优先级（20261020 实测回归）
def test_series_limit_down_matches_eastmoney_snapshot():
    """序列跌停值必须等于「东财池直采成功」当日的快照值。

    实测案例：20261020 首建时东财池给出 6 家（limit_down_ok=True）；数小时后重跑，
    池接口 SSLError，快照兜底判定得 9 家并写回序列 —— 低可信源覆盖了已核验值，
    同一日期在序列与旧快照之间出现两个数。此测试锁定「降级不得覆盖直采」。
    """
    ld = {p["date"]: p.get("value") for p in _series("limit_down")}
    bad = []
    for fp in sorted(glob.glob(os.path.join(DATA_DIR, "daily", "*.json"))):
        d = os.path.basename(fp)[:-5]
        with open(fp, encoding="utf-8") as f:
            snap = json.load(f)
        pool = (snap.get("data_quality") or {}).get("limit_pool") or {}
        emo = snap.get("emotion") or {}
        if pool.get("limit_down_ok") is not True or pool.get("limit_down_src") != "eastmoney":
            continue
        if emo.get("limit_down") is None or d not in ld:
            continue
        if ld[d] != emo["limit_down"]:
            bad.append((d, ld[d], emo["limit_down"]))
    assert not bad, f"序列跌停值与东财直采快照不一致（序列, 快照）：{bad[:5]}"


def test_no_stale_amount_presented_as_today():
    """滞后超阈值的「最近交易日降级」不得留在快照里冒充当日成交额。

    sh932000 序列止于 20251231，20261020 一度复用该值（滞后 293 天）。
    """
    from modules.index_mod import MAX_STALE_DAYS, _days_between

    bad = []
    for fp in sorted(glob.glob(os.path.join(DATA_DIR, "daily", "*.json"))):
        d = os.path.basename(fp)[:-5]
        with open(fp, encoding="utf-8") as f:
            snap = json.load(f)
        for block in ("index_volume", "widebase"):
            for r in snap.get(block) or []:
                if r.get("note") != "last_trading_day" or r.get("amount") is None:
                    continue
                gap = _days_between(str(r.get("amount_date") or ""), d)
                if gap is None or gap > MAX_STALE_DAYS:
                    bad.append((d, r.get("code"), r.get("amount"), r.get("amount_date"), gap))
    assert not bad, f"存在陈旧降级行冒充当日值：{bad[:5]}"


# ---------------------------------------------------------------- 空池覆盖保护（20261210 事故回归）
# 事故链：20261210 首建东财涨停池=59（已核验）；20261211 早间重跑同一日期时涨停池
# 「成功但返回空表」，lu_ok=True、lu=0，把已核验的 59 覆盖成 0。修复后：
# 1) fetch_pools 在「东财成功但空」时用全市场快照交叉校验，判出涨停即降级为快照口径；
# 2) build.py 在空池时不覆盖同日期已核验正数值。
SPOT_UP_1 = pd.DataFrame({
    "code": ["600000", "000001"],
    "name": ["浦发银行", "平安银行"],
    "change_pct": [10.02, 3.1],
    "amount": [15e8, 6e8],
})  # 含 1 只主板涨停（10.02 ≥ 9.9）
SPOT_DOWN_1 = pd.DataFrame({
    "code": ["600001", "000002"],
    "name": ["某股", "某二"],
    "change_pct": [-10.05, -1.2],
    "amount": [20e8, 4e8],
})  # 含 1 只主板跌停（-10.05 ≤ -9.9）
SPOT_FLAT = pd.DataFrame({
    "code": ["600000", "000001"],
    "name": ["浦发银行", "平安银行"],
    "change_pct": [3.0, -2.0],
    "amount": [15e8, 6e8],
})  # 无涨跌停


def test_empty_up_pool_with_spot_limitup_is_downgraded(monkeypatch):
    """涨停池「成功但空」而快照能判定出涨停 → 判为空池异常，降级为快照口径（ok=False）"""
    monkeypatch.setattr(ak, "stock_zt_pool_em", lambda date=None: pd.DataFrame())
    monkeypatch.setattr(ak, "stock_zt_pool_dtgc_em", lambda date=None: DT_DF)
    r = zt_mod.fetch_pools("20261210", SPOT_UP_1)
    assert r["lu"] == 1, "快照有 1 只涨停，应降级为快照口径得 1"
    assert r["lu_ok"] is False and r["lu_src"] == "spot"
    assert "空池" in (r["lu_reason"] or "")


def test_empty_up_pool_with_flat_spot_is_real_zero(monkeypatch):
    """涨停池空且快照也判不出涨停 → 真实 0 家（ok=True），不得被误判成异常"""
    monkeypatch.setattr(ak, "stock_zt_pool_em", lambda date=None: pd.DataFrame())
    monkeypatch.setattr(ak, "stock_zt_pool_dtgc_em", lambda date=None: DT_DF)
    r = zt_mod.fetch_pools("20261210", SPOT_FLAT)
    assert r["lu"] == 0 and r["lu_ok"] is True and r["lu_src"] == "eastmoney"


def test_empty_down_pool_with_spot_limitdown_is_downgraded(monkeypatch):
    """跌停池「成功但空」而快照能判定出跌停 → 判为空池异常，降级为快照口径"""
    monkeypatch.setattr(ak, "stock_zt_pool_em", lambda date=None: ZT_DF)
    monkeypatch.setattr(ak, "stock_zt_pool_dtgc_em", lambda date=None: pd.DataFrame())
    r = zt_mod.fetch_pools("20261210", SPOT_DOWN_1)
    assert r["ld"] == 1, "快照有 1 只跌停，应降级为快照口径得 1"
    assert r["ld_ok"] is False and r["ld_src"] == "spot"
    assert "空池" in (r["ld_reason"] or "")


def test_limit_up_20261210_restored_matches_snapshot():
    """20261210 事故回归锁：涨停序列与快照必须一致为东财核验值 59，且序列无 0 值"""
    lu = {p["date"]: p["value"] for p in _series("limit_up_down")}
    assert lu.get("20261210") == 59, "20261210 涨停应为东财直采核验值 59，而非 0"
    with open(os.path.join(DATA_DIR, "daily", "20261210.json"), encoding="utf-8") as f:
        emo = json.load(f).get("emotion") or {}
    assert emo.get("limit_up") == 59, "快照 20261210 emotion.limit_up 应为 59"
    assert not [d for d, v in lu.items() if v == 0], "limit_up_down 序列存在 0 值点"
