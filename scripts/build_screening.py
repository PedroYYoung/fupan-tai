# -*- coding: utf-8 -*-
"""精细化筛选数据构建（独立新模块，与「上板与上涨·高活跃个股」完全隔离）。

数据源：通达信本地 vipdoc .day（个股日线，离线、完整、低算力）。只读通达信，
不写项目任何其它数据文件。原始 .day 行情不上传，仅提交筛选结果快照。

输出（public/data/screening/）：
- <date>.json   每日筛选结果快照（满足两条件的股票 + 展示字段 + 依据日期）
- latest.json   最新指针 {latest, updated_at, count}
- index.json    历史日期列表 {dates}

筛选口径（scripts/modules/screening_mod.py）：
- MACD(12,26,9)；已经金叉 DIF>DEA；即将金叉 DIF<DEA 且 DIF 上升 且 0<DEA-DIF
  较昨日收窄 且 DEA-DIF <= 收盘*0.3%
- 连续 >=3 个交易日收盘价上涨（平盘不计红柱）
- 两项同时满足

用法：
  python scripts/build_screening.py                 # 以最近已完成交易日为基准
  python scripts/build_screening.py --date 20261218 # 指定基准日
  python scripts/build_screening.py --backfill 10   # 回补含基准日在内最近 N 个交易日
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from modules import screening_mod as sm          # noqa: E402
from modules.common import DATA_DIR, atomic_write_json, log, now_iso, now_cst  # noqa: E402

# 通达信安装目录（个股日线 + 名称）
TDX_DIR = os.environ.get("TDX_DIR", r"D:\通达信")
TDX_VIPDOC = os.path.join(TDX_DIR, "vipdoc")
TDX_HQCACHE = os.path.join(TDX_DIR, "T0002", "hq_cache")

OUT_DIR = os.path.join(DATA_DIR, "screening")

DAY_STRUCT = struct.Struct("<IIIII fII")  # date,o,h,l,c / amount(float 元),vol,res

# universe 不用；这里只输出筛选结果快照。历史回补默认天数
DEFAULT_BACKFILL = 1


# ---------------------------------------------------------------- 个股分类（沪深京 A 股）
def classify(code: str, market: str) -> bool:
    if market == "sh":
        return code.startswith(("600", "601", "603", "605", "688"))
    if market == "sz":
        return code.startswith(("000", "001", "002", "003", "300", "301", "302"))
    if market == "bj":
        return code.startswith(("43", "83", "87", "92", "4", "8", "9"))
    return False


def stock_files():
    """ yield (mktcode, path)。mktcode 形如 sh600000 / sz000001 / bj430047。"""
    for mkt in ("sh", "sz", "bj"):
        d = os.path.join(TDX_VIPDOC, mkt, "lday")
        if not os.path.isdir(d):
            continue
        for fn in glob.glob(os.path.join(d, "*.day")):
            base = os.path.basename(fn)[:-4]
            code = base[len(mkt):] if base.startswith(mkt) else base
            if classify(code, mkt):
                yield mkt + code, fn


def read_day(path: str):
    """读取 .day → (dates[], closes[], amounts[])。amount 单位：元。"""
    size = os.path.getsize(path)
    if size == 0 or size % 32 != 0:
        return [], [], []
    n = size // 32
    dates = [0] * n
    closes = [0.0] * n
    amounts = [0.0] * n
    with open(path, "rb") as f:
        buf = f.read()
    for i in range(n):
        (date, _o, _h, _l, c, amt, _vol, _res) = DAY_STRUCT.unpack_from(buf, i * 32)
        dates[i] = date
        closes[i] = c / 100.0
        amounts[i] = float(amt)
    return dates, closes, amounts


# ---------------------------------------------------------------- 名称（.tnf 360 字节定长记录）
def read_names():
    """从 shs/szs/bjs.tnf 提取 {mktcode: name}。名称在代码后固定偏移 +31。"""
    names = {}
    for mkt, fn in (("sh", "shs.tnf"), ("sz", "szs.tnf"), ("bj", "bjs.tnf")):
        p = os.path.join(TDX_HQCACHE, fn)
        if not os.path.exists(p):
            continue
        data = open(p, "rb").read()
        n = len(data)
        start = None
        for i in range(0, n - 360):
            if data[i:i + 6].isdigit() and 0x81 <= data[i + 31] <= 0xfe:
                start = i
                break
        if start is None:
            continue
        pos = start
        while pos + 50 <= n:
            cb = data[pos:pos + 6]
            if cb.isdigit():
                code = cb.decode()
                nm = data[pos + 31:pos + 31 + 18]
                nul = nm.find(b"\x00")
                raw = nm[:nul if nul != -1 else 18]
                try:
                    name = raw.decode("gbk").strip()
                except Exception:  # noqa: BLE001
                    name = ""
                if name and classify(code, mkt):
                    names[mkt + code] = name
            pos += 360
    return names


# ---------------------------------------------------------------- 交易日历（用上证指数自身日线）
def trading_calendar():
    """上证指数每个交易日都有数据 → 其日期序列即交易日历。"""
    p = os.path.join(TDX_VIPDOC, "sh", "lday", "sh000001.day")
    if not os.path.exists(p):
        # 退而求其次：扫描全部 .day 取日期并集
        s = set()
        for _c, f in stock_files():
            d, _c2, _a = read_day(f)
            s.update(d)
        return sorted(s)
    dates, _c, _a = read_day(p)
    return dates


def latest_completed_trade_date(cal):
    """最近一个已完成的交易日：日历中 <= 当前CST 的最后一个；
    若当前是交易日且早于 15:30（收盘未落），则回退到前一个交易日，避免用盘中未完成bar。"""
    now = now_cst()
    today = int(now.strftime("%Y%m%d"))
    cand = [d for d in cal if d <= today]
    if not cand:
        return None
    latest = cand[-1]
    # 盘中保护：当天是交易日且未到收盘 → 用前一天
    if latest == today and (now.hour, now.minute) < (15, 30):
        cand = [d for d in cand if d < today]
        if not cand:
            return None
        latest = cand[-1]
    return latest


# ---------------------------------------------------------------- 筛选
def screen_dates(base_dates, names):
    """对一批基准日执行筛选。返回 {date: [stock,...]}, evaluated, pool。"""
    results = {d: [] for d in base_dates}
    evaluated = {d: 0 for d in base_dates}
    pool = 0
    for mktcode, path in stock_files():
        pool += 1
        dates, closes, amounts = read_day(path)
        if not dates:
            continue
        dif, dea, _bar = sm.macd(closes)
        idx_of = {d: i for i, d in enumerate(dates)}
        for bd in base_dates:
            i = idx_of.get(bd)
            if i is None:
                continue  # 该股当日停牌/无数据 → 不计入
            evaluated[bd] += 1
            q = sm.qualifies(dif, dea, closes, i)
            if not q:
                continue
            fs = sm.first_state_index(dif, dea, closes, i)
            results[bd].append({
                "code": mktcode,
                "name": names.get(mktcode, mktcode),
                "close": round(closes[i], 2),
                "change_pct": sm.change_pct(closes, i),
                "amount": round(amounts[i] / 1e8, 2),      # 亿元（展示）
                "amount_raw": amounts[i],                   # 元（精确）
                "macd_status": q["macd_status"],
                "dif": round(dif[i], 4),
                "dea": round(dea[i], 4),
                "dif_dea_diff": round(dif[i] - dea[i], 4),
                "red_bar_days": q["red_bar_days"],
                "first_state_date": str(dates[fs]),
            })
    # 默认按当日成交额降序（与高活跃个股一致）
    for bd in base_dates:
        results[bd].sort(key=lambda r: -(r["amount_raw"] or 0))
    return results, evaluated, pool


CRITERIA_TEXT = {
    "macd": "日线MACD(12,26,9)：DIF=EMA12-EMA26，DEA=EMA9(DIF)。"
            "已经金叉=DIF>DEA；即将金叉=DIF<DEA且DIF较昨日上升且0<(DEA-DIF)较昨日收窄且(DEA-DIF)<=收盘*0.3%",
    "red_bars": "连续>=3个交易日收盘价上涨（当日收盘>前收盘为红柱，平盘不计；按连续交易日，不要求成交额递增）",
    "relation": "两项条件必须同时满足",
}


def write_snapshot(date, rows, evaluated, pool, source_note):
    obj = {
        "trade_date": str(date),
        "base_date": str(date),
        "generated_at": now_iso(),
        "source": source_note,
        "criteria": CRITERIA_TEXT,
        "pool_total": pool,
        "evaluated": evaluated,
        "count": len(rows),
        "stocks": rows,
    }
    atomic_write_json(os.path.join(OUT_DIR, f"{date}.json"), obj)
    return obj


def update_index_and_latest():
    dates = sorted(os.path.basename(f)[:-5]
                   for f in glob.glob(os.path.join(OUT_DIR, "*.json"))
                   if os.path.basename(f)[:-5].isdigit())
    atomic_write_json(os.path.join(OUT_DIR, "index.json"), {"dates": dates})
    latest = dates[-1] if dates else None
    count = None
    if latest:
        try:
            count = json.load(open(os.path.join(OUT_DIR, f"{latest}.json"),
                                   encoding="utf-8")).get("count")
        except Exception:  # noqa: BLE001
            count = None
    atomic_write_json(os.path.join(OUT_DIR, "latest.json"),
                      {"latest": latest, "updated_at": now_iso(), "count": count})
    return dates, latest


def main():
    ap = argparse.ArgumentParser(description="精细化筛选数据构建（通达信本地日线）")
    ap.add_argument("--date", help="指定基准日 YYYYMMDD")
    ap.add_argument("--backfill", type=int, default=DEFAULT_BACKFILL,
                    help="回补含基准日在内最近 N 个交易日（默认 1=仅基准日）")
    args = ap.parse_args()

    if not os.path.isdir(TDX_VIPDOC):
        log(f"通达信数据目录不存在：{TDX_VIPDOC}（可设环境变量 TDX_DIR）")
        sys.exit(1)

    os.makedirs(OUT_DIR, exist_ok=True)
    cal = trading_calendar()
    base = int(args.date) if args.date else latest_completed_trade_date(cal)
    if base is None or base not in cal:
        log(f"基准日 {base} 不在交易日历内，无法筛选")
        sys.exit(1)

    # 基准日 + 往前 (backfill-1) 个交易日
    pos = cal.index(base)
    base_dates = cal[max(0, pos - args.backfill + 1): pos + 1]

    log(f"通达信目录：{TDX_VIPDOC}")
    log(f"筛选基准日：{base}，回补 {len(base_dates)} 个交易日：{base_dates[0]}~{base_dates[-1]}")
    names = read_names()
    log(f"名称映射：{len(names)} 只")

    results, evaluated, pool = screen_dates(base_dates, names)
    source_note = "通达信本地日线（离线，个人本地数据，原始行情未上传）"
    for bd in base_dates:
        obj = write_snapshot(bd, results[bd], evaluated[bd], pool, source_note)
        log(f"{bd}：筛选出 {obj['count']} 只（参评 {evaluated[bd]}/{pool}）"
            f"  已经金叉 {sum(1 for r in results[bd] if r['macd_status']=='crossed')}"
            f" / 即将金叉 {sum(1 for r in results[bd] if r['macd_status']=='about')}")

    dates, latest = update_index_and_latest()
    log(f"已写出 {len(base_dates)} 个快照；screening 共 {len(dates)} 天；latest={latest}")


if __name__ == "__main__":
    main()
