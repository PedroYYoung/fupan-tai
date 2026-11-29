# -*- coding: utf-8 -*-
"""排名样本门槛回归：增量写入与全量构建必须共用同一口径。

事故：index_amount_micro_proxy 声明 sample_n=4，但日更点数增长到 30 后，
compute.write_series_merge 只看 len(points) 就给全部点重算了 rank_all/pctile。
本文件锁定「显式声明的 sample_n 优先」这一规则，防止增量/全量两条路径再次分化。
"""
import json
import os

import pytest

from modules import common, compute

RANK_KEYS = ("rank_all", "pctile", "rank_year", "rank_1y")


def _write_series(key, points, meta=None):
    path = os.path.join(common.DATA_DIR, "series", f"{key}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    obj = {"key": key, "name": key, "unit": "亿元", "points": points}
    if meta:
        obj.update(meta)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    return path


def _read_series(key):
    with open(os.path.join(common.DATA_DIR, "series", f"{key}.json"), encoding="utf-8") as f:
        return json.load(f)


def _dates(n):
    return [f"2026{i:04d}" for i in range(1, n + 1)]


def test_declared_small_sample_stays_null_when_points_grow():
    """声明 sample_n=4 的序列：即使点数增长到 30+，四个排名字段仍须全为 null。"""
    key = "test_micro_gate"
    _write_series(key, [{"date": "20260101", "value": 0.46, **{k: None for k in RANK_KEYS}}],
                  meta={"sample_n": 4, "coverage_start": "20260101"})
    compute.write_series_merge(key, "测试微盘", "亿元",
                               {d: 0.4 + i / 100 for i, d in enumerate(_dates(29))})
    obj = _read_series(key)
    assert len(obj["points"]) == 30
    assert obj["sample_n"] == 4, "增量写序列不得抹掉小样本声明"
    assert all(p.get(k) is None for p in obj["points"] for k in RANK_KEYS)


def test_point_count_gate_still_applies_without_declaration():
    """未声明 sample_n 的序列仍按点数判定：29 点留空，第 30 点开始生成排名。"""
    key = "test_point_gate"
    vals29 = {d: 100 + i for i, d in enumerate(_dates(29))}
    compute.write_series_merge(key, "测试点数门槛", "亿元", vals29)
    assert all(p.get("rank_all") is None for p in _read_series(key)["points"])

    compute.write_series_merge(key, "测试点数门槛", "亿元", {"20260301": 200})
    obj = _read_series(key)
    assert len(obj["points"]) == 30
    assert all(p.get("rank_all") is not None and p.get("pctile") is not None
               for p in obj["points"])


def test_explicit_meta_overrides_point_count():
    """调用方显式传入的 sample_n 参与门槛判定（全量/修复脚本的共同入口）。"""
    key = "test_meta_gate"
    vals = {d: 100 + i for i, d in enumerate(_dates(30))}
    compute.write_series_merge(key, "测试显式声明", "亿元", vals, meta={"sample_n": 4})
    assert all(p.get("rank_all") is None for p in _read_series(key)["points"])

    compute.write_series_merge(key, "测试显式声明", "亿元", {}, meta={"sample_n": 30})
    assert all(p.get("rank_all") is not None for p in _read_series(key)["points"])


def test_rank_enabled_reads_declared_sample():
    """增量快照生成前的前置判定必须使用声明值，而非当前点数。"""
    key = "test_rank_enabled"
    _write_series(key, [{"date": "20260101", "value": 1.0}], meta={"sample_n": 4})
    assert compute.rank_enabled(key, 30) is False
    assert compute.rank_enabled(key) is False

    _write_series(key, [{"date": "20260101", "value": 1.0}], meta={"sample_n": 30})
    assert compute.rank_enabled(key, 30) is True


def test_full_build_bulk_respects_declared_sample(monkeypatch):
    """全量构建 write_series_bulk 同样不得给小样本序列生成排名，且须保留元信息。"""
    import backfill_real

    key = "test_bulk_gate"
    _write_series(key, [{"date": "20260101", "value": 1.0}],
                  meta={"sample_n": 4, "coverage_start": "20260101"})
    monkeypatch.setattr(backfill_real, "DATA_DIR", common.DATA_DIR, raising=False)
    backfill_real.write_series_bulk(key, "测试全量", "亿元",
                                    {d: 100 + i for i, d in enumerate(_dates(30))})
    obj = _read_series(key)
    assert obj["sample_n"] == 4 and obj["coverage_start"] == "20260101"
    assert all(p.get(k) is None for p in obj["points"] for k in RANK_KEYS)


@pytest.mark.parametrize("sample_n,expected", [(4, False), (29, False), (30, True), (31, True)])
def test_rank_sample_size_boundary(sample_n, expected):
    assert (compute.rank_sample_size({"sample_n": sample_n}, 100) >= compute.MIN_RANK_SAMPLE) is expected


def test_no_small_sample_series_has_ranks_in_repo():
    """仓库内所有声明 sample_n<30 的序列都不得残留排名字段（覆盖微盘代理之外的序列）。"""
    sdir = os.path.join(common.DATA_DIR, "series")
    if not os.path.isdir(sdir):
        pytest.skip("测试环境无真实数据目录")
    bad = {}
    for name in sorted(os.listdir(sdir)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(sdir, name), encoding="utf-8") as f:
            obj = json.load(f)
        n = obj.get("sample_n")
        if isinstance(n, int) and n < compute.MIN_RANK_SAMPLE:
            bad[name] = [p["date"] for p in obj.get("points", [])
                         if any(p.get(k) is not None for k in RANK_KEYS)]
    assert not bad, f"小样本序列残留排名：{bad}"
