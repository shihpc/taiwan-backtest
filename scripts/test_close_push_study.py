"""close_push_study 規則機制測試（合成 K 棒）。python3 scripts/test_close_push_study.py"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import close_push_study as m  # noqa: E402
from test_open_hour_study import day, hms  # noqa: E402  共用合成日

N = 300  # 08:45～13:44


def mk(P, level, tail, date="2026-01-05"):
    """前 293 根（到 13:37）都在 level，最後 7 根（13:38～13:44）的收盤照 tail。"""
    assert len(tail) == 7
    s = day([level] * (N - 7) + list(tail), P)
    s["date"] = date
    assert s["hm"][-1] == "13:44" and s["hm"][-7] == "13:38"
    return s


def test_long_time_exit_three_models():
    # 前收 10000；13:38 收 10150（R=+1.5%）→ 13:39 開 10150 進多；13:44 開 10170、收 10180
    s = mk(10000, 10150, [10150, 10155, 10160, 10165, 10168, 10170, 10180])
    row = m.day_row(s)
    assert abs(row["R"] - 1.5) < 1e-9 and row["entry"] == 10150 and row["x_open"] == 10170 and row["x_close"] == 10180
    r = m.trade(s, row)
    assert r["d"] == 1 and abs(r["stop"] - 10150 * 0.998) < 1e-9
    assert r["pts_保守"] == 20 and r["pts_主要"] == 25 and r["pts_樂觀"] == 30
    assert r["why_主要"] == "時間"


def test_short_direction():
    s = mk(10000, 9850, [9850, 9845, 9840, 9835, 9830, 9825, 9815])
    r = m.trade(s, m.day_row(s))
    assert r["d"] == -1 and r["pts_保守"] == 25 and r["pts_樂觀"] == 35


def test_below_threshold_no_trade():
    s = mk(10000, 10099, [10099] * 7)      # R=+0.99%
    assert m.trade(s, m.day_row(s)) is None
    s = mk(10000, 10100, [10100] * 7)      # R=+1.00% 剛好做
    assert m.trade(s, m.day_row(s)) is not None


def test_signal_uses_1338_close_not_later():
    # 13:38 收 10050（+0.5%）不做，即使 13:39 之後大漲
    s = mk(10000, 10050, [10050, 10300, 10300, 10300, 10300, 10300, 10300])
    assert m.trade(s, m.day_row(s)) is None


def test_stop_before_1344_hits_all_models():
    # 進多 10150，停損 10129.7；13:41 收 10120（低點 10120 ≤ 停損）→ 三種模型都停損在 10129.7
    s = mk(10000, 10150, [10150, 10150, 10150, 10120, 10200, 10200, 10200])
    r = m.trade(s, m.day_row(s))
    for name in m.EXITS:
        assert r[f"why_{name}"] == "停損" and abs(r[f"exit_{name}"] - 10129.7) < 1e-6, (name, r)


def test_stop_gap_open_uses_open():
    # 13:41 開盤就在停損之下：成交價＝開盤價
    s = mk(10000, 10150, [10150, 10150, 10150, 10100, 10100, 10100, 10100])
    j = list(s["hm"]).index("13:41")
    s["o"][j] = 10110.0
    s["h"][j] = 10110.0
    r = m.trade(s, m.day_row(s))
    assert r["why_主要"] == "停損" and r["exit_主要"] == 10110.0


def test_stop_only_in_1344_bar_spares_conservative():
    # 只有 13:44 那根觸停損：保守模型已在 13:44 開盤出場，不算停損；主要與樂觀算停損
    s = mk(10000, 10150, [10150, 10150, 10150, 10150, 10150, 10150, 10100])
    r = m.trade(s, m.day_row(s))
    assert r["why_保守"] == "時間" and r["exit_保守"] == 10150
    assert r["why_主要"] == "停損" and abs(r["exit_主要"] - 10129.7) < 1e-6
    assert r["why_樂觀"] == "停損"


def test_no_stop_variant():
    s = mk(10000, 10150, [10150, 10150, 10150, 10120, 10200, 10200, 10200])
    r = m.trade(s, m.day_row(s), stop_pct=None)
    assert r["stop"] is None and r["why_主要"] == "時間" and r["pts_樂觀"] == 50


def test_missing_tail_bar_skips_day():
    s = mk(10000, 10150, [10150] * 7)
    for k in ("hm", "o", "h", "l", "c", "v"):
        s[k] = s[k][:-1]                    # 少了 13:44
    assert m.day_row(s) is None
    s2 = mk(10000, 10150, [10150] * 7)
    keep = [i for i, h in enumerate(s2["hm"]) if h != "13:39"]
    for k in ("hm", "o", "h", "l", "c", "v"):
        s2[k] = np.asarray(s2[k])[keep]
    assert m.day_row(s2) is None            # 少了 13:39，不拿 13:40 代替


def test_seg_of():
    assert m.seg_of("2026-08-20") == m.SEGS[0] and m.seg_of("2026-08-21") == m.SEGS[1]
    assert m.seg_of("2026-12-24") == m.SEGS[1] and m.seg_of("2026-12-25") == m.SEGS[2]


def test_ols_known_slope():
    x = np.arange(20, dtype=float)
    y = 0.5 + 0.02 * x + np.where(np.arange(20) % 2, 0.001, -0.001)
    b, r, t, n = m.ols(x, y)
    assert abs(b - 0.02) < 1e-3 and r > 0.99 and t > 10 and n == 20


def _fake(n_days, ev_pts, seg_date="2026-09-01"):
    """造 n_days 天樣本外資料：一半 R=+2%、一半 R=−2%，尾盤順向 ev_pts 點。"""
    dds, trs = [], []
    for i in range(n_days):
        d = 1 if i % 2 else -1
        R = 2.0 * d
        entry = 40000.0
        dds.append(dict(date=seg_date, seg=m.seg_of(seg_date), R=R + 0.01 * i, last5=d * ev_pts / entry * 100 + 0.0001 * (i % 3)))
        trs.append(dict(date=seg_date, seg=m.seg_of(seg_date), entry=entry, **{f"pts_{k}": float(ev_pts) for k in m.EXITS}))
    return pd.DataFrame(dds), pd.DataFrame(trs)


def test_judge_pass_and_fail():
    dd, tr = _fake(20, 30)
    ok, lines = m.judge(dd, tr)
    assert ok and len(lines) == 5, lines
    dd, tr = _fake(20, 8)                   # 扣 10 點後為負 → 第 4 項未過
    ok, lines = m.judge(dd, tr)
    assert not ok and "未過" in lines[3]
    dd, tr = _fake(10, 30)                  # 筆數不足
    ok, lines = m.judge(dd, tr)
    assert not ok and "未過" in lines[1]
    dd, tr = _fake(20, -30)                 # 反向
    ok, lines = m.judge(dd, tr)
    assert not ok and "未過" in lines[0]


def test_judge_ignores_other_segments():
    dd, tr = _fake(20, 30, seg_date="2026-01-05")   # 全在探索段 → 樣本外 0 筆
    ok, lines = m.judge(dd, tr)
    assert not ok and "0 筆" in lines[1]


def test_build_and_report_smoke():
    days = []
    for i, dt in enumerate(pd.bdate_range("2026-09-01", periods=24).strftime("%Y-%m-%d")):
        up = i % 2 == 0
        lvl = 10200 if up else 9800
        tail = [lvl + (k * 5 if up else -k * 5) for k in range(7)]
        days.append(mk(10000, lvl, tail, date=dt))
    dd, tr, nostop, prof, missing = m.build(days)
    assert len(dd) == 24 and len(tr) == 24 and missing == 0
    assert (tr["pts_保守"] == 25).all() and (tr["pts_樂觀"] == 30).all()
    md = m.report(dd, tr, nostop, prof, missing, {}, local=False)
    assert "樣本外 08-21～12-24" in md and "結論：" in md


def test_limit_guard_no_trade():
    s = mk(10000, 10900, [10900] * 7)      # R=+9% → 接近漲停不做
    assert m.trade(s, m.day_row(s)) is None
    s = mk(10000, 10890, [10890] * 7)      # R=+8.9% 仍做
    assert m.trade(s, m.day_row(s)) is not None
    s = mk(10000, 9090, [9090] * 7)        # R=−9.1% → 接近跌停不做
    assert m.trade(s, m.day_row(s)) is None


def test_short_stop_and_entry_bar_stop():
    # 進空 9850，停損 9869.7；13:40 收 9880 → 停損
    s = mk(10000, 9850, [9850, 9850, 9880, 9800, 9800, 9800, 9800])
    r = m.trade(s, m.day_row(s))
    assert r["d"] == -1 and r["why_保守"] == "停損" and abs(r["exit_保守"] - 9850 * 1.002) < 1e-6
    # 進場那一根（13:39）就觸停損
    s = mk(10000, 10150, [10150, 10100, 10300, 10300, 10300, 10300, 10300])
    r = m.trade(s, m.day_row(s))
    assert r["why_主要"] == "停損" and abs(r["exit_主要"] - 10129.7) < 1e-6


def test_ols_robust_t_downweights_outlier_leverage():
    # 同一條線，只有 x 極端的那幾點雜訊很大 → 穩健 t 應明顯小於同質變異假設下的 t
    rng = np.random.default_rng(1)
    x = np.r_[rng.normal(0, 1, 200), [8.0, -8.0, 9.0, -9.0]]
    e = np.r_[rng.normal(0, 0.01, 200), [0.5, 0.5, -0.6, -0.4]]
    y = 0.02 * x + e
    b, r, t, n = m.ols(x, y)
    resid = y - np.polyval(np.polyfit(x, y, 1), x)
    t_plain = b / np.sqrt(resid.var(ddof=2) / ((x - x.mean()) ** 2).sum())
    assert n == 204 and np.isfinite(t) and abs(t) < abs(t_plain)
    X = np.c_[np.ones_like(x), x]                       # 用矩陣三明治公式獨立算 HC0
    xtx = np.linalg.inv(X.T @ X)
    V = xtx @ (X.T * resid ** 2) @ X @ xtx
    assert abs(t - b / np.sqrt(V[1, 1])) < 1e-9
    assert np.isnan(m.ols(np.r_[x, np.nan], np.r_[y, 0.0])[0])


def test_judge_slope_positive_but_weak_fails_first_item():
    rng = np.random.default_rng(2)
    R = rng.normal(0, 2, 60)
    noise = rng.normal(0, 0.2, 60)
    noise -= np.polyfit(R, noise, 1)[0] * R             # 讓樣本斜率剛好是 +0.001（正、但很弱）
    dd = pd.DataFrame(dict(date="2026-09-01", seg=m.SEGS[1], R=R, last5=0.001 * R + noise))
    b_, _, t_, _ = m.ols(dd.R.values, dd.last5.values)
    assert b_ > 0 and t_ < 2
    tr = pd.DataFrame(dict(date="2026-09-01", seg=m.SEGS[1], entry=40000.0, **{f"pts_{k}": [30.0] * 20 for k in m.EXITS}))
    ok, lines = m.judge(dd, tr)
    assert not ok and "未過" in lines[0] and all("未過" not in x for x in lines[1:])


def test_host_format_end_to_end():
    """照主機 data/backfill 的欄位造假檔，走完整條 run()：含夜盤列、結算日、缺尾盤的日子。"""
    import tempfile
    rows, tdays = [], []
    dates = list(pd.bdate_range("2026-08-24", periods=30).strftime("%Y-%m-%d"))
    for i, dt in enumerate(dates):
        tdays.append(dt)
        up = i % 2 == 0
        lvl = 40800.0 if up else 39200.0            # 前一日收在 40000 附近 → |R|≈2%
        closes = [lvl] * (N - 7) + [lvl + (k * 5 if up else -k * 5) for k in range(7)]
        closes[-1] = 40000.0 + (30 if up else -30)   # 收盤拉回 40000 附近，讓隔天的前收固定
        n = N - 20 if i == 10 else N                 # 第 11 天缺尾盤 20 根
        for k in range(n):
            ts = pd.Timestamp(f"{dt} 08:45") + pd.Timedelta(minutes=k)
            c = closes[k]
            o = closes[k - 1] if k else c
            rows.append(dict(ts=ts, trade_date=dt, session="day", contract="202612", open=o, high=max(o, c), low=min(o, c), close=c, volume=10.0))
        if n == N:                                   # 主機資料有 13:45:00 那根，不可被當成最後一根
            rows.append(dict(ts=pd.Timestamp(f"{dt} 13:45"), trade_date=dt, session="day", contract="202612", open=1.0, high=1.0, low=1.0, close=1.0, volume=1.0))
        rows.append(dict(ts=pd.Timestamp(f"{dt} 15:00"), trade_date=dt, session="night", contract="202612", open=1.0, high=1.0, low=1.0, close=1.0, volume=1.0))
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        pd.DataFrame(rows).to_parquet(td / "mtx_bars.parquet")
        pd.DataFrame({"date": tdays}).to_parquet(td / "trading_days.parquet")
        old_bf, old_out = m.BF, m.OUT
        m.BF, m.OUT = td, td / "out"
        try:
            md = m.run(local=False)
            tr = pd.read_csv(td / "out" / "trades.csv")
        finally:
            m.BF, m.OUT = old_bf, old_out
    assert "缺尾盤 K 棒 1 天" in md, md[:400]
    assert "'前一日缺 13:44': 1" in md, md[:400]                      # 缺尾盤那天的隔天，P 不可靠 → 不評估
    assert dates[11] not in set(tr.date) and dates[12] in set(tr.date)
    assert "結算日" in md and "結論：" in md
    assert (tr.seg == m.SEGS[1]).all() and set(tr.d) == {1, -1}
    assert not tr.date.isin(["2026-09-16", "2026-09-17"]).any()      # 結算日與結算次日排除
    assert (tr["pts_保守"] > 0).all()                                # 13:39 開→13:44 開 順向 +20 點


if __name__ == "__main__":
    n = 0
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            n += 1
    print(f"{n} 項測試通過")
