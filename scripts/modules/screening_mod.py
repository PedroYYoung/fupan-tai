# -*- coding: utf-8 -*-
"""精细化筛选核心计算（纯函数，便于单元测试，不做任何 I/O 副作用）。

筛选条件（与「上板与上涨·高活跃个股」完全独立的新模块）：
- 条件一：日线 MACD 即将金叉或已经金叉
    DIF = EMA(12) - EMA(26)；DEA = DIF 的 EMA(9)；柱 = 2*(DIF-DEA)
    · 已经金叉：当前 DIF > DEA（不要求金叉必须发生在最近一天）
    · 即将金叉：DIF < DEA 且 DIF 上升 且 0 < (DEA-DIF) 较昨日收窄
      且 (DEA-DIF) <= 收盘价 * 0.3%
- 条件二：日线成交金额量柱连续至少 3 天为红色
    红柱 = 当日收盘价 > 前一交易日收盘价；平盘(==) 不计为红柱；
    按连续交易日判断（用个股自身日线序列，天然满足）；不要求成交额逐日增加。
- 两项条件必须同时满足。

数据真实性约束：不使用任何伪造/随机/硬编码行情；输入为个股真实日线收盘/成交额。
"""
from __future__ import annotations

# ---- MACD 参数（标准口径，与同花顺/通达信一致）----
EMA_FAST = 12
EMA_SLOW = 26
DEA_SPAN = 9
# 即将金叉：DEA-DIF 缺口不得超过当日收盘价的 0.3%
ABOUT_CROSS_GAP_PCT = 0.003
# 连续红柱最少天数
MIN_RED_BARS = 3

# 金叉状态标记
ST_CROSS = "crossed"   # 已经金叉
ST_ABOUT = "about"     # 即将金叉


def ema(values: list[float], span: int) -> list[float]:
    """指数移动平均，首个值以序列首元素为种子（与行情软件一致）。"""
    if not values:
        return []
    k = 2.0 / (span + 1.0)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def macd(closes: list[float]) -> tuple[list[float], list[float], list[float]]:
    """返回 (DIF, DEA, MACD柱)。closes 为按时间升序的收盘价序列。"""
    if not closes:
        return [], [], []
    ef = ema(closes, EMA_FAST)
    es = ema(closes, EMA_SLOW)
    dif = [a - b for a, b in zip(ef, es)]
    dea = ema(dif, DEA_SPAN)
    bar = [2.0 * (d - e) for d, e in zip(dif, dea)]
    return dif, dea, bar


def macd_status(dif: list[float], dea: list[float], closes: list[float], i: int) -> str | None:
    """索引 i 处的金叉状态：'crossed' / 'about' / None。

    需要 i>=1（即将金叉要比较前一交易日）。
    """
    if i < 1 or i >= len(dif):
        return None
    d, e = dif[i], dea[i]
    dp, ep = dif[i - 1], dea[i - 1]
    c = closes[i]
    # 已经金叉：当前 DIF 在 DEA 上方即可（不要求金叉发生在最近一天）
    if d > e:
        return ST_CROSS
    # 即将金叉（量化识别 DIF 向上靠近 DEA）
    gap = e - d            # 当前 DEA-DIF，>0（仍在下方）
    gap_prev = ep - dp     # 前一交易日 DEA-DIF
    if (d < e                       # 当前 DIF < DEA
            and d > dp               # 当前 DIF 上升
            and gap > 0              # DEA-DIF > 0
            and gap < gap_prev       # DEA-DIF 较昨日收窄
            and gap <= c * ABOUT_CROSS_GAP_PCT):  # 缺口不超过收盘价 0.3%
        return ST_ABOUT
    return None


def red_bar_streak(closes: list[float], i: int) -> int:
    """索引 i 处往前连续红柱天数（close[t] > close[t-1] 计数，平盘/下跌中断）。"""
    streak = 0
    j = i
    while j >= 1 and closes[j] > closes[j - 1]:
        streak += 1
        j -= 1
    return streak


def qualifies(dif, dea, closes, i, min_red: int = MIN_RED_BARS) -> dict | None:
    """索引 i 处是否同时满足两项条件。返回 {'macd_status','red_bar_days'} 或 None。"""
    st = macd_status(dif, dea, closes, i)
    if st is None:
        return None
    streak = red_bar_streak(closes, i)
    if streak < min_red:
        return None
    return {"macd_status": st, "red_bar_days": streak}


def first_state_index(dif, dea, closes, i, min_red: int = MIN_RED_BARS) -> int:
    """当前连续满足筛选状态的首个索引：从 i 往前数连续 qualifies 的起点。"""
    j = i
    while j - 1 >= 0 and qualifies(dif, dea, closes, j - 1, min_red) is not None:
        j -= 1
    return j


def change_pct(closes: list[float], i: int) -> float | None:
    """索引 i 处当日涨跌幅%（相对前一交易日收盘）。i<1 返回 None。"""
    if i < 1 or closes[i - 1] == 0:
        return None
    return round((closes[i] / closes[i - 1] - 1.0) * 100.0, 2)
