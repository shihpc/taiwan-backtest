"""us_hours_study 規則機制測試（合成夜盤 K 棒，不連網）。python3 scripts/test_us_hours_study.py"""
import datetime as dt
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import us_hours_study as m  # noqa: E402

N = m.N_MIN
D = dt.date


# ---------------- 合成資料 ----------------
def night(day: dt.date, closes=None, pre=10000.0, contract="202607", drop=(), first_open=None, vol=10.0) -> pd.DataFrame:
    """day 那晚的夜盤：15:00 到美股開盤前每分鐘一根（價格 pre），接著 390 根照 closes（預設全是 pre），
    再補到隔日 05:00（含 05:00 那一根）。drop＝要拿掉的分鐘格位置（模擬沒成交）。"""
    closes = [pre] * N if closes is None else list(closes)
    assert len(closes) == N
    u0 = m.us_open_tpe(day)
    start = dt.datetime(day.year, day.month, day.day, 15, 0)
    end = dt.datetime(day.year, day.month, day.day, 5, 0) + dt.timedelta(days=1)
    rows, t, prev = [], start, pre
    while t <= end:
        k = int((t - u0).total_seconds() // 60)
        if 0 <= k < N:
            c = closes[k]
            o = first_open if (k == 0 and first_open is not None) else prev
            if k not in drop:
                rows.append((t, o, max(o, c), min(o, c), c, vol))
            prev = c
        else:
            c = pre if k < 0 else closes[-1]
            rows.append((t, c, c, c, c, vol))
            prev = c
        t += dt.timedelta(minutes=1)
    b = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
    nxt = day + dt.timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += dt.timedelta(days=1)
    b["trade_date"], b["contract"], b["session"] = nxt.isoformat(), contract, "night"
    return b


def mat(paths, prevc, opens=None, tradable=None, dates=None) -> dict:
    """直接組引擎要的矩陣：paths＝每夜 390 個收盤；開盤＝前一根收盤（第一根＝opens 或第一個收盤）。量都相同。"""
    C = np.array(paths, float)
    n = len(C)
    opens = C[:, 0].copy() if opens is None else np.array(opens, float)
    Op = np.c_[opens, C[:, :-1]]
    H, L = np.maximum(Op, C), np.minimum(Op, C)
    tp = (H + L + C) / 3
    V = np.cumsum(tp, axis=1) / np.arange(1, N + 1)
    prevc = np.array(prevc, float)
    ok = ~np.isnan(prevc) if tradable is None else np.array(tradable, bool)
    dates = dates or [(D(2026, 1, 5) + dt.timedelta(days=i)).isoformat() for i in range(n)]
    return dict(n=n, C=C, Op=Op, H=H, L=L, V=V, Vol=np.ones_like(C), O=Op[:, 0].copy(), prevc=prevc, tradable=ok,
                trade_date=dates, usdate=dates, dst=[False] * n, why=[""] * n)


def calm(n=14, O=10000.0, move=0.001):
    """n 個平靜夜：整晚都在 O×(1＋move) → 每一分鐘的雜訊幅度都是 move。"""
    return [[O * (1 + move)] * N for _ in range(n)], [O] * n, [O] * n


def with_calm(path, prevc=10000.0, O=10000.0, n=14, move=0.001):
    p, pc, op = calm(n, move=move)
    return mat(p + [path], pc + [prevc], opens=op + [O])


def steps(*segs):
    """steps((20, 10000), (80, 10050), (290, 10100)) → 390 個收盤。"""
    out = []
    for k, px in segs:
        out += [px] * k
    assert len(out) == N
    return out


def trades_df(pts, years, entry=20000.0):
    n = len(pts)
    us = [f"{years[i]}-{1 + (i % 12):02d}-{1 + (i % 23):02d}#{i}" for i in range(n)]   # 每筆各自一夜
    return pd.DataFrame(dict(usdate=us, y=[str(y) for y in years], pts=np.array(pts, float), entry=entry, d=1, dst=True))


# ---------------- 行事曆與時間 ----------------
def test_us_open_in_taipei_follows_dst():
    assert m.us_open_tpe(D(2026, 7, 1)) == dt.datetime(2026, 7, 1, 21, 30)
    assert m.us_open_tpe(D(2026, 12, 1)) == dt.datetime(2026, 12, 1, 22, 30)
    assert m.us_open_tpe(D(2026, 3, 6)).hour == 22 and m.us_open_tpe(D(2026, 3, 9)).hour == 21     # 3/8 進夏令
    assert m.us_open_tpe(D(2026, 10, 30)).hour == 21 and m.us_open_tpe(D(2026, 11, 2)).hour == 22   # 11/1 回冬令


def test_nyse_holidays_known_dates():
    closed = [D(2026, 1, 1), D(2026, 1, 19), D(2026, 2, 16), D(2026, 4, 3), D(2026, 5, 25), D(2026, 6, 19),
              D(2026, 7, 3), D(2026, 9, 7), D(2026, 11, 26), D(2026, 12, 25), D(2025, 4, 18), D(2024, 3, 29),
              D(2025, 1, 9), D(2027, 1, 1), D(2027, 6, 18), D(2027, 7, 5), D(2023, 12, 25), D(2024, 6, 19),
              D(2026, 7, 4), D(2026, 7, 5)]
    for d in closed:
        assert m.nyse_closed(d), d
    opened = [D(2027, 12, 31), D(2026, 12, 24), D(2026, 11, 27), D(2026, 7, 2), D(2026, 12, 28), D(2025, 7, 3), D(2027, 7, 2)]
    for d in opened:
        assert not m.nyse_closed(d), d


def test_early_close_days():
    for d in (D(2026, 11, 27), D(2026, 12, 24), D(2025, 7, 3), D(2024, 7, 3), D(2023, 7, 3), D(2025, 11, 28)):
        assert m.nyse_early_close(d), d
    for d in (D(2026, 7, 2), D(2026, 7, 3), D(2027, 7, 2), D(2026, 12, 23), D(2026, 11, 25), D(2027, 12, 24)):
        assert not m.nyse_early_close(d), d      # 2027-12-24 是聖誕補假（休市），不算提早收盤


def test_prev_nyse_day_skips_weekend_and_holiday():
    assert m.prev_nyse_day(D(2026, 12, 28)) == D(2026, 12, 24)     # 週一 ← 週四（12/25 休市）
    assert m.prev_nyse_day(D(2026, 6, 22)) == D(2026, 6, 18)       # 6/19 休市
    assert m.prev_nyse_day(D(2026, 7, 8)) == D(2026, 7, 7)


# ---------------- 分鐘格 ----------------
def test_grid_alignment_summer_and_winter():
    for day, hh in ((D(2026, 7, 1), 21), (D(2026, 12, 1), 22)):
        closes = [10000 + i for i in range(N)]
        ss, skipped = m.build_sessions(night(day, closes, pre=9990.0))
        assert len(ss) == 1 and not skipped
        s = ss[0]
        assert s["usdate"] == day.isoformat() and s["dst"] == (hh == 21) and s["bars"] == N
        assert s["c"][0] == 10000 and s["c"][-1] == 10389 and s["o"][0] == 9990 and s["o"][1] == 10000
        assert len(s["c"]) == N


def test_missing_minutes_are_forward_filled_with_zero_volume():
    closes = [10000 + i for i in range(N)]
    s = m.build_sessions(night(D(2026, 7, 1), closes, drop=(0, 1, 50)))[0][0]
    # 第 0、1 根沒成交 → 沿用開盤前最後一根（10000）；第 50 根沿用第 49 根
    assert s["c"][0] == 10000 and s["c"][1] == 10000 and s["o"][0] == 10000 and s["v"][0] == 0 and s["v"][1] == 0
    assert s["c"][50] == 10049 and s["o"][50] == 10049 and s["h"][50] == 10049 and s["v"][50] == 0
    assert s["c"][51] == 10051 and s["v"][51] == 10 and s["bars"] == N - 3


def test_sessions_skipped_for_each_reason():
    hol = night(D(2026, 6, 19))                                   # 美股休市
    early = night(D(2026, 11, 27))                                # 提早收盤
    late_start = night(D(2026, 7, 1), drop=tuple(range(0, 6)))    # 第一根成交在第 7 根
    ends_early = night(D(2026, 7, 2), drop=tuple(range(380, N)))  # 最後一根成交在第 380 根
    thin = night(D(2026, 7, 6), drop=tuple(range(10, 110)))       # 只剩 290 根
    b = night(D(2026, 7, 7))
    no_pre = b[b.ts >= m.us_open_tpe(D(2026, 7, 7))]              # 美股開盤前當晚沒成交
    two = pd.concat([night(D(2026, 7, 8)), night(D(2026, 7, 8), contract="202608")])
    good = night(D(2026, 7, 9), drop=tuple(range(1, 6)))          # 第一根有成交、之後缺 5 根 → 仍有效
    ss, skipped = m.build_sessions(pd.concat([hol, early, late_start, ends_early, thin, no_pre, two, good]))
    assert [s["usdate"] for s in ss] == ["2026-07-09"]
    assert skipped == {"美股休市": 1, "美股提早收盤": 1, "美股時段資料不足": 4, "盤別或合約不單一": 1}


def test_first_trade_on_sixth_bar_is_still_valid():
    ss, skipped = m.build_sessions(night(D(2026, 7, 1), drop=tuple(range(0, 5))))
    assert len(ss) == 1 and not skipped


def test_tradable_flags_and_prev_close():
    days = [D(2026, 7, 6), D(2026, 7, 7), D(2026, 7, 9), D(2026, 7, 10), D(2026, 7, 13), D(2026, 7, 14)]
    bars = []
    for i, d in enumerate(days):
        con = "202607" if i < 5 else "202608"
        bars.append(night(d, [10000 + 10 * i] * N, contract=con))
    ss, _ = m.build_sessions(pd.concat(bars))
    S = m.to_matrix(ss)
    assert S["why"] == ["第一夜", "", "前一美股日缺資料", "", "", "換約"]       # 7/8 缺；7/13（週一）接 7/10（週五）
    assert list(S["tradable"]) == [False, True, False, True, True, False]
    assert S["prevc"][1] == 10000 and S["prevc"][3] == 10020 and S["prevc"][4] == 10030 and np.isnan(S["prevc"][5])


def test_prev_close_is_last_slot_of_previous_night():
    a = night(D(2026, 7, 6), [10000 + k for k in range(N)])
    ss, _ = m.build_sessions(pd.concat([a, night(D(2026, 7, 7))]))
    assert m.to_matrix(ss)["prevc"][1] == 10389


def test_vwap_is_volume_weighted_typical_price_from_us_open():
    s = dict(trade_date="2026-07-07", usdate="2026-07-06", dst=True, contract="x",
             o=np.full(N, 100.0), h=np.full(N, 100.0), l=np.full(N, 100.0), c=np.full(N, 100.0), v=np.zeros(N))
    s["h"][0], s["l"][0], s["c"][0], s["v"][0] = 106.0, 100.0, 103.0, 1.0      # 典型價 103、量 1
    s["h"][2], s["l"][2], s["c"][2], s["v"][2] = 112.0, 109.0, 112.0, 3.0      # 典型價 111、量 3
    V = m.to_matrix([s])["V"][0]
    assert V[0] == 103 and V[1] == 103 and abs(V[2] - (103 + 3 * 111) / 4) < 1e-9 and abs(V[-1] - 109) < 1e-9
    z = dict(s, v=np.zeros(N))
    assert (m.to_matrix([z])["V"][0] == z["c"]).all()          # 整晚沒量 → 用收盤價


def test_night_after_us_holiday_uses_last_us_session():
    ss, skipped = m.build_sessions(pd.concat([night(D(2026, 6, 18)), night(D(2026, 6, 19)), night(D(2026, 6, 22))]))
    S = m.to_matrix(ss)
    assert skipped == {"美股休市": 1} and S["usdate"] == ["2026-06-18", "2026-06-22"] and S["tradable"][1]


# ---------------- N1 ----------------
def test_n1_long_breakout_held_to_flat():
    S = with_calm(steps((20, 10000), (80, 10050), (290, 10100)))
    T = m.band_trades(S)
    assert len(T) == 1
    r = T.iloc[0]
    assert r.d == 1 and r.tin == 30 and r.entry == 10050 and r.tout == m.FLAT + 1 and r.exit == 10100
    assert r.pts == 50 and r.why == "收盤前"


def test_n1_reversal_counts_as_two_trades():
    S = with_calm(steps((20, 10000), (80, 10050), (290, 9900)))
    T = m.band_trades(S)
    assert list(T.d) == [1, -1] and list(T.why) == ["訊號", "收盤前"]
    assert T.iloc[0].exit == 9900 and T.iloc[0].tout == 120 and T.iloc[0].pts == -150
    assert T.iloc[1].entry == 9900 and T.iloc[1].tin == 120 and T.iloc[1].pts == 0


def test_n1_back_inside_band_goes_flat():
    S = with_calm(steps((20, 10000), (80, 10050), (290, 10005)))
    T = m.band_trades(S)
    assert len(T) == 1 and T.iloc[0].why == "訊號" and T.iloc[0].exit == 10005 and T.iloc[0].pts == -45


def test_n1_needs_vwap_confirmation():
    # 一開盤衝到 10200 再回到 10020：高於上緣（10010）但低於均價 → 不做
    S = with_calm(steps((25, 10200), (365, 10020)))
    assert m.band_trades(S).empty


def test_n1_short_side_and_band_uses_gap_reference():
    # 前收 10100、開盤 10000：下緣＝10000×(1−0.1%)＝9990，上緣＝10100×1.001＝10110.1
    S = with_calm(steps((20, 10000), (370, 10105)), prevc=10100.0)
    assert m.band_trades(S).empty                                   # 10105 還在上緣之下
    S = with_calm(steps((20, 10000), (370, 9950)), prevc=10100.0)
    T = m.band_trades(S)
    assert len(T) == 1 and T.iloc[0].d == -1 and T.iloc[0].entry == 9950 and T.iloc[0].pts == 0


def test_n1_no_trade_without_14_prior_nights_or_when_not_tradable():
    p, pc, op = calm(13)
    path = steps((20, 10000), (370, 10100))
    assert m.band_trades(mat(p + [path], pc + [10000.0], opens=op + [10000.0])).empty
    S = with_calm(path)
    S["tradable"][-1] = False
    assert m.band_trades(S).empty
    assert len(m.band_trades(with_calm(path))) == 1


def test_n1_band_uses_exactly_the_14_previous_nights():
    # 前 14 夜裡最早那一夜雜訊 1%、其餘 0.1% → σ＝(1%＋13×0.1%)/14≈0.164%，上緣≈10016.4。
    # 當夜收 10012：在帶內、不做。若把當夜算進去（或少看最早那一夜），帶子會變窄而誤進場。
    p, pc, op = calm(14)
    p[0] = [10000 * 1.01] * N
    path = steps((20, 10000), (370, 10012))
    assert m.band_trades(mat(p + [path], pc + [10000.0], opens=op + [10000.0])).empty
    T = m.band_trades(mat(p + [steps((20, 10000), (370, 10017))], pc + [10000.0], opens=op + [10000.0]))
    assert len(T) == 1 and T.iloc[0].entry == 10017


def test_n1_noise_is_absolute_move():
    # 前 14 夜都是 −0.1%：雜訊幅度仍是 0.1%（取絕對值），10005 在帶內不做
    assert m.band_trades(with_calm(steps((20, 10000), (370, 10005)), move=-0.001)).empty
    assert len(m.band_trades(with_calm(steps((20, 10000), (370, 10050)), move=-0.001))) == 1


def test_n1_short_needs_vwap_confirmation():
    # 一開盤殺到 9800 再回到 9980：低於下緣（9990）但高於均價 → 不做
    assert m.band_trades(with_calm(steps((25, 9800), (365, 9980)))).empty


def test_n1_entry_is_next_bar_open_not_signal_close():
    # 檢查那一根（第 30 根）收 10050，下一根開盤跳到 10060 → 成交價是 10060
    S = with_calm(steps((20, 10000), (370, 10050)))
    S["Op"][-1, 30] = 10060.0
    T = m.band_trades(S)
    assert T.iloc[0].entry == 10060 and T.iloc[0].tin == 30
    S["Op"][-1, m.FLAT + 1] = 10040.0          # 平倉那一根開盤
    assert m.band_trades(S).iloc[0].exit == 10040


def test_frozen_constants():
    assert (m.N_MIN, m.MIN_BARS, m.LOOKBACK, m.FLAT) == (390, 300, 14, 384)
    assert m.CHECKS == (29, 59, 89, 119, 149, 179, 209, 239, 269, 299, 329, 359)
    assert (m.N2_SIG, m.N2_IN, m.N2_OUT, m.N2_THR) == (359, 360, 389, 1.0)
    assert (m.JUDGE_END, m.COSTS, m.MIN_TRADES, m.T_MIN, m.YEAR_MIN_TRADES) == ("2026-12-24", (5, 10), 100, 2.0, 20)


# ---------------- N2 ----------------
def n2_mat(sig_px, in_px, out_open, out_close, prevc=10000.0):
    path = [10000.0] * N
    path[m.N2_SIG] = sig_px
    path[m.N2_IN:m.N2_OUT - 1] = [in_px] * (m.N2_OUT - 1 - m.N2_IN)
    path[m.N2_OUT - 1] = out_open            # 第 389 根收盤＝第 390 根開盤
    path[m.N2_OUT] = out_close
    return mat([path], [prevc])


def test_n2_direction_entry_and_exit():
    S = n2_mat(10150, 10160, 10190, 10200)
    days = m.close_days(S)
    assert abs(days.r_pre.iloc[0] - 1.5) < 1e-9 and days.entry.iloc[0] == 10150 and days.exit.iloc[0] == 10190
    t = m.close_trades(days)
    assert t.d.iloc[0] == 1 and t.pts.iloc[0] == 40 and t.pts_alt.iloc[0] == 50
    S = n2_mat(9900, 9890, 9850, 9870)
    t = m.close_trades(m.close_days(S))
    assert t.d.iloc[0] == -1 and t.pts.iloc[0] == 50 and t.pts_alt.iloc[0] == 30


def test_n2_threshold_and_zero_signal():
    a = m.close_days(n2_mat(10100, 10100, 10100, 10100))      # 剛好 +1.0%
    b = m.close_days(n2_mat(10099, 10100, 10100, 10100))      # +0.99%
    z = m.close_days(n2_mat(10000, 10010, 10020, 10030))      # 0%
    assert len(m.close_trades(a, 1.0)) == 1 and len(m.close_trades(b, 1.0)) == 0 and len(m.close_trades(b, 0.0)) == 1
    assert len(m.close_trades(z, 0.0)) == 0


def test_n2_skips_non_tradable_nights():
    S = n2_mat(10150, 10160, 10190, 10200, prevc=float("nan"))
    assert m.close_days(S).empty and m.close_trades(m.close_days(S)).empty


def test_n2_profile_buckets_cover_last_30_minutes():
    path = [10000.0] * N
    for j in range(6):
        for k in range(5):
            path[m.N2_IN + 5 * j + k] = 10000.0 + 10 * (j + 1)
    d = m.close_days(mat([path], [9900.0]))
    # 每段第一根開盤＝前一段的價位，段內收在新價位 → 每段 +10 點
    assert all(abs(d[f"m{j}"].iloc[0] - (10 / (10000 + 10 * j)) * 100) < 1e-9 for j in range(6))


# ---------------- 判定 ----------------
def test_judge_pass():
    pts = [40, 40, -20] * 40
    v, lines = m.judge(trades_df(pts, [2024] * 40 + [2025] * 40 + [2026] * 40))
    assert v == "通過" and len(lines) == 5 and all("未過" not in x for x in lines)


def test_judge_insufficient_trades():
    v, lines = m.judge(trades_df([50] * 99, [2026] * 99))
    assert v == "筆數不足" and len(lines) == 1


def test_judge_fails_on_10pt_cost():
    pts = [9, 8, 7] * 40                      # 扣 5 點 +3、扣 10 點 −2
    v, lines = m.judge(trades_df(pts, [2024] * 40 + [2025] * 40 + [2026] * 40))
    assert v == "未通過" and "未過" in lines[2] and "未過" not in lines[1]


def test_judge_fails_when_2026_negative_or_two_years_negative():
    ok = [40, 40, -20] * 14                   # 42 筆、每筆 +20
    bad = [-40, -40, 20] * 14                 # 42 筆、每筆 −20
    big = [100, 100, -20] * 14
    v, lines = m.judge(trades_df(big + big + bad, [2024] * 42 + [2025] * 42 + [2026] * 42))
    assert v == "未通過" and "未過" in lines[3]
    v, lines = m.judge(trades_df(bad + bad + [x * 5 for x in big], [2023] * 42 + [2024] * 42 + [2026] * 42))
    assert v == "未通過" and "未過" in lines[3]
    v, lines = m.judge(trades_df(bad + ok + big, [2024] * 42 + [2025] * 42 + [2026] * 42))
    assert "未過" not in lines[3]              # 只有一年為負、2026 為正 → 第 4 項過


def test_judge_small_years_are_ignored_in_year_rule():
    pts = [-50] * 10 + [40, 40, -20] * 40
    v, lines = m.judge(trades_df(pts, [2023] * 10 + [2025] * 60 + [2026] * 60))
    assert "未過" not in lines[3]


def test_judge_fails_when_profit_is_three_trades():
    pts = [4] * 117 + [2000] * 3              # 拿掉最賺 3 筆後每筆 −1
    v, lines = m.judge(trades_df(pts, [2024] * 40 + [2025] * 40 + [2026] * 40))
    assert v == "未通過" and "未過" in lines[4]


def test_judge_year_rule_boundaries():
    ok = [40, 40, -20, 40] * 5                  # 20 筆、每筆 +25
    bad19, bad20 = [-40] * 19, [-40] * 20
    big = [100, 100, -20] * 20
    # 兩個負的年份：一個 19 筆（不算）、一個 20 筆（算）→ 只有一年為負 → 過；兩個都 20 筆 → 未過
    v, lines = m.judge(trades_df(bad19 + bad20 + ok + big, [2023] * 19 + [2024] * 20 + [2025] * 20 + [2026] * 60))
    assert "未過" not in lines[3]
    v, lines = m.judge(trades_df(bad20 + bad20 + ok + big, [2023] * 20 + [2024] * 20 + [2025] * 20 + [2026] * 60))
    assert "未過" in lines[3]
    # 只有一個年份達 20 筆 → 未過；2026 不到 20 筆 → 未過
    v, lines = m.judge(trades_df(big + big, [2026] * 120))
    assert "未過" in lines[3]
    v, lines = m.judge(trades_df(big + big + [50] * 19, [2024] * 60 + [2025] * 60 + [2026] * 19))
    assert "未過" in lines[3]


def test_judge_concentration_rule_alone_decides_and_uses_one_percent():
    # 1000 筆：990 筆各 +4 點（扣 5 點 −1）、10 筆各 +705 點，平均分在三年。
    # 扣 5 點每筆 +6、t 約 2.7、扣 10 點 +1、三年皆正 → 前四項都過；拿掉最賺的 1%（10 筆）後每筆 −1 → 只有第 5 項未過。
    pts, years = [], []
    for i in range(1000):
        pts.append(705 if i % 100 == 50 else 4)
        years.append(2024 + i % 3)
    v, lines = m.judge(trades_df(pts, years))
    assert v == "未通過" and "拿掉最賺的 10 筆" in lines[4] and "未過" in lines[4]
    assert all("未過" not in x for x in lines[:4])


def test_forward_trades_do_not_affect_verdict():
    base = trades_df([40, 40, -20] * 40, [2024] * 40 + [2025] * 40 + [2026] * 40)
    fwd = trades_df([-5000] * 30, [2027] * 30)
    fwd["usdate"] = [f"2026-12-{25 + i % 6:02d}#{i}" for i in range(30)]      # 12/25～12/30：都在判定截止日之後
    fwd["y"] = "2026"
    edge = base.iloc[:1].assign(usdate="2026-12-24")                          # 截止日當天算判定樣本
    L1, b1 = m.section("X", pd.concat([base, edge]))
    L2, b2 = m.section("X", pd.concat([base, edge, fwd]))
    assert b1 == b2 and b1.startswith("通過｜121 筆") and any("前推" in x for x in L2) and not any("前推" in x for x in L1)
    jt, ft = m.split(pd.concat([base, edge, fwd]))
    assert len(jt) == 121 and len(ft) == 30


def test_thin_fill_flags():
    S = with_calm(steps((20, 10000), (370, 10050)))
    assert not m.band_trades(S).thin.iloc[0]
    S["Vol"][-1, 30] = 0                       # 進場那一分鐘沒成交
    assert m.band_trades(S).thin.iloc[0]
    S2 = n2_mat(10150, 10160, 10190, 10200)
    assert not m.close_trades(m.close_days(S2)).thin.iloc[0]
    S2["Vol"][0, m.N2_OUT] = 0
    assert m.close_trades(m.close_days(S2)).thin.iloc[0]


def test_judge_fails_on_low_t():
    rng = np.random.default_rng(7)
    pts = list(rng.normal(0, 300, 300))
    pts = [p - np.mean(pts) + 12 for p in pts]            # 平均 +12（扣 5 點 +7），標準差約 300 → t 約 0.4
    v, lines = m.judge(trades_df(pts, [2024] * 100 + [2025] * 100 + [2026] * 100))
    assert v == "未通過" and "未過" in lines[1]


def test_night_t_aggregates_same_night():
    t = pd.DataFrame(dict(usdate=["a", "a", "b", "b", "c", "c"], pts=[15, 15, 5, 5, 25, 25.0]))
    # 每夜淨額（扣 5）＝20、0、40 → 平均 20、標準差 20 → t＝√3
    assert abs(m.night_t(t, 5) - 3 ** 0.5) < 1e-9


def test_stats_drawdown_and_payoff():
    t = pd.DataFrame(dict(pts=[25, -15, -15, 45.0], entry=20000.0))
    st = m.stats(t, 5)
    assert st["n"] == 4 and st["win"] == 50 and st["ev"] == 5 and st["tot"] == 20 and st["mdd"] == 40 and st["worst"] == -20
    assert abs(st["payoff"] - 1.5) < 1e-9


# ---------------- 整體 ----------------
def test_end_to_end_report_runs_and_separates_forward_nights():
    rng = np.random.default_rng(3)
    bars, d, px = [], D(2026, 11, 2), 20000.0
    while d <= D(2027, 1, 15):
        if d.weekday() < 5:
            path = px * np.cumprod(1 + rng.normal(0, 0.0006, N))
            bars.append(night(d, list(path), pre=px, contract="202612" if d < D(2026, 12, 16) else "202701"))
            px = float(path[-1])
        d += dt.timedelta(days=1)
    md, n1, n2 = m.run(pd.concat(bars))
    assert "# 夜盤美股時段研究 US1" in md and "N2a" in md and "N2b" in md and "## 三、結論" in md
    assert "美股休市" in md and "美股提早收盤" in md and "換約" in md
    assert (n2.usdate > m.JUDGE_END).any() and (n2.usdate <= m.JUDGE_END).any()
    assert "前推" in md
    assert set(n1.columns) >= {"usdate", "d", "entry", "exit", "pts", "why"}
    short = m.run(pd.concat(bars), full=False)[0]
    assert "| 年 |" in md and "| 年 |" not in short and "前推（" not in short and "15:35" not in short
    assert short.split("## 三、結論")[1] == md.split("## 三、結論")[1] and len(short) < len(md)


# ---------------- 照規格另寫的逐筆迴圈版（不共用被測程式的任何函式），和被測程式逐筆比對 ----------------
REF_CLOSED = {D(2026, 9, 7), D(2026, 11, 26), D(2026, 12, 25), D(2027, 1, 1), D(2027, 1, 18)}
REF_EARLY = {D(2026, 11, 27), D(2026, 12, 24)}


def ref_closed(d):
    return d.weekday() >= 5 or d in REF_CLOSED


def ref_engine(b: pd.DataFrame):
    nights = []
    for td, g in b.groupby("trade_date"):
        rows = sorted((pd.Timestamp(t).to_pydatetime(), o, h, l, c, v)
                      for t, o, h, l, c, v in zip(g.ts, g.open, g.high, g.low, g.close, g.volume))
        starts = {t.date() if t.hour >= 15 else t.date() - dt.timedelta(days=1) for t, *_ in rows}
        if len(starts) != 1 or g.contract.nunique() != 1:
            continue
        day = starts.pop()
        if ref_closed(day) or day in REF_EARLY:
            continue
        u0 = dt.datetime(day.year, day.month, day.day, 21 if day < D(2026, 11, 1) else 22, 30)   # 2026-11-01 回冬令
        grid, pre = {}, None
        for t, o, h, l, c, v in rows:
            if t < u0:
                pre = c
                continue
            k = int((t - u0).total_seconds()) // 60
            if k < 390:
                grid[k] = (o, h, l, c, v)
        if pre is None or len(grid) < 300 or min(grid) >= 6 or max(grid) <= 379:
            continue
        s, last = dict(day=day, con=g.contract.iloc[0], o=[], h=[], l=[], c=[], v=[]), pre
        for k in range(390):
            o, h, l, c, v = grid.get(k, (last, last, last, last, 0.0))
            for key, val in zip("ohlcv", (o, h, l, c, v)):
                s[key].append(val)
            last = c
        nights.append(s)
    n1, n2 = [], []
    for x in range(1, len(nights)):
        s, p = nights[x], nights[x - 1]
        prev = s["day"] - dt.timedelta(days=1)
        while ref_closed(prev):
            prev -= dt.timedelta(days=1)
        if p["day"] != prev or p["con"] != s["con"]:
            continue
        P, us = p["c"][389], s["day"].isoformat()
        R = s["c"][359] / P - 1
        if R != 0:
            d = 1 if R > 0 else -1
            n2.append((us, d, s["o"][360], s["o"][389], d * (s["o"][389] - s["o"][360])))
        if x < 14:
            continue
        O, pos, ep, ei, pv, vv, vwap = s["o"][0], 0, None, None, 0.0, 0.0, []
        for i in range(390):
            pv += (s["h"][i] + s["l"][i] + s["c"][i]) / 3 * s["v"][i]
            vv += s["v"][i]
            vwap.append(pv / vv if vv > 0 else s["c"][i])
        for minute in range(30, 361, 30):
            i = minute - 1
            sig = sum(abs(nights[y]["c"][i] / nights[y]["o"][0] - 1) for y in range(x - 14, x)) / 14
            c = s["c"][i]
            want = 1 if (c > max(O, P) * (1 + sig) and c > vwap[i]) else -1 if (c < min(O, P) * (1 - sig) and c < vwap[i]) else 0
            if want != pos:
                px = s["o"][i + 1]
                if pos:
                    n1.append((us, pos, ei, i + 1, ep, px, pos * (px - ep)))
                pos, ep, ei = want, px, i + 1
        if pos:
            n1.append((us, pos, ei, 385, ep, s["o"][385], pos * (s["o"][385] - ep)))
    return [s["day"].isoformat() for s in nights], n1, n2


def random_bars(seed: int) -> pd.DataFrame:
    """2026-08-03～2027-01-20 的夜盤：隨機走勢、開盤不等於前收、隨機缺分鐘、偶爾整段缺、每月換約、少數台灣休市日。"""
    rng = np.random.default_rng(seed)
    frames, d, px = [], D(2026, 8, 3), 20000.0
    while d <= D(2027, 1, 20):
        if d.weekday() < 5 and rng.random() > 0.03:
            ts = pd.date_range(dt.datetime(d.year, d.month, d.day, 15, 0), periods=841, freq="1min")
            c = np.round(px * np.cumprod(1 + rng.normal(rng.normal(0, 0.00003), 0.0006 * (3 if rng.random() < 0.15 else 1), 841)))
            o = np.r_[px, c[:-1]] + rng.integers(-3, 4, 841)
            h, l = np.maximum(o, c) + rng.integers(0, 4, 841), np.minimum(o, c) - rng.integers(0, 4, 841)
            keep = rng.random(841) > 0.05
            r = rng.random()
            if r < 0.03:
                keep[rng.integers(300, 841):] = False
            elif r < 0.06:
                keep[:rng.integers(300, 600)] = False
            f = pd.DataFrame(dict(ts=ts, open=o, high=h, low=l, close=c, volume=rng.integers(1, 200, 841).astype(float)))[keep]
            nxt = d + dt.timedelta(days=1)
            while nxt.weekday() >= 5:
                nxt += dt.timedelta(days=1)
            f["trade_date"], f["session"] = nxt.isoformat(), "night"
            f["contract"] = f"{nxt.year}{nxt.month:02d}" if nxt.day <= 16 else f"{nxt.year + nxt.month // 12}{nxt.month % 12 + 1:02d}"
            frames.append(f)
            px = float(c[-1]) * (1 + rng.normal(0, 0.006))
        d += dt.timedelta(days=1)
    return pd.concat(frames, ignore_index=True)


def test_matches_independent_loop_implementation_on_random_data():
    total1 = total2 = 0
    for seed in (11, 12, 13):
        b = random_bars(seed)
        ref_nights, r1, r2 = ref_engine(b)
        ss, _ = m.build_sessions(b)
        S = m.to_matrix(ss)
        assert S["usdate"] == ref_nights
        t1, t2 = m.band_trades(S), m.close_trades(m.close_days(S))
        a1 = pd.DataFrame(r1, columns=["usdate", "d", "tin", "tout", "entry", "exit", "pts"])
        a2 = pd.DataFrame(r2, columns=["usdate", "d", "entry", "exit", "pts"])
        assert len(a1) == len(t1) and len(a2) == len(t2)
        for col in a1.columns:
            assert (a1[col].values == t1[col].values).all(), col
        for col in a2.columns:
            assert (a2[col].values == t2[col].values).all(), col
        total1, total2 = total1 + len(t1), total2 + len(t2)
    assert total1 > 100 and total2 > 150        # 真的有比到東西


def test_empty_input_does_not_crash():
    b = night(D(2026, 6, 19))            # 只有一個美股休市夜 → 沒有有效夜
    md, n1, n2 = m.run(b)
    assert "有效夜 0 個" in md and n1.empty and n2.empty and md.count("筆數不足｜0 筆") == 3


def test_conclusion_lines_carry_verdict_and_key_numbers():
    L, brief = m.section("X", trades_df([40, 40, -20] * 40, [2024] * 40 + [2025] * 40 + [2026] * 40))
    assert brief.startswith("通過｜120 筆｜勝率 66.7%｜扣 5 點每筆 +15.0｜扣 10 點每筆 +10.0｜每夜 t ")
    assert "**X：通過**" in "\n".join(L)


def test_spec_hash_matches():
    import hashlib
    assert hashlib.sha256(m.SPEC.read_bytes()).hexdigest() == m.SPEC_SHA


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for f in fns:
        f()
    print(f"{len(fns)} 項測試通過")
