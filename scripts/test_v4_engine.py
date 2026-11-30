#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v4_engine 離線單元測試（合成 K 棒；免 token 免網路）。
執行：python3 scripts/test_v4_engine.py（repo 根；pytest 亦可）
最後一項（訓練段實資料 parity）需要 data/all_bars.parquet，僅讀訓練段。"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import v4_engine as E  # noqa: E402

EPS = 1e-9


def bars(rows):
    """rows: list of (open, high, low, close) -> op, hi, lo, cl"""
    a = np.array(rows, float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3]


def mkday(rows, start_min=525, prev_close=None, prev2_close=None, s=0.005,
          closes_hist=None, ranges_hist=None):
    op, hi, lo, cl = bars(rows)
    return dict(era="modern_train", date="2024-01-02", s=s, status="ok",
                op=op, hi=hi, lo=lo, cl=cl, close=float(cl[-1]),
                t=np.arange(start_min, start_min + len(rows)),
                prev_close=prev_close, prev2_close=prev2_close,
                closes_hist=closes_hist or [], ranges_hist=ranges_hist or [])


# ---------------------------------------------------------------- 訊號
def test_signal_matches_engine():
    grid = [-0.03, -0.02, -0.0200001, -0.015, -0.01, -0.0100001, -0.005, 0.0,
            -1e-12, 0.005, 0.01, 0.0099999, 0.015, 0.02, 0.0199999, 0.05]
    for s in grid:
        _, d1, a1 = E.signal_bucket(s)
        _, d2, a2 = E.signal(s)
        assert (d1, a1) == (d2, a2), s


def test_signal_thresholds_and_overrides():
    assert E.signal(-0.009, t1=0.0075)[1] == -1        # t1 0.75%：-0.9% 進入跌桶
    assert E.signal(-0.009)[1] is None
    assert E.signal(0.021, t2=0.0225)[1] == 1          # t2 2.25%：+2.1% 仍做多
    assert E.signal(-0.03, overrides=E.F4B_ACTIONS["大跌short0845"])[1:] == (-1, "open")
    assert E.signal(0.005, overrides=E.F4B_ACTIONS["longflat"])[1] is None
    assert E.signal(0.015, overrides=E.F4B_ACTIONS["小漲flat"])[1] == 1


# ---------------------------------------------------------------- 基本停損（engine 同式）
def test_stop_boundary_long():
    # entry 10000, R=75 -> 觸價 9925
    op, hi, lo, cl = bars([(10000, 10010, 9990, 10000), (10000, 10001, 9925, 9930),
                           (9930, 9940, 9920, 9930)])
    pnl, how, ex, xi = E.sim_ext(op, hi, lo, cl, 9930.0, 0, 10000.0, 1, 0.0075, cost=2)
    assert (how, ex, xi) == ("stop", 9925.0, 1) and abs(pnl - (-77)) < EPS
    op, hi, lo, cl = bars([(10000, 10010, 9990, 10000), (10000, 10001, 9926, 9930)])
    pnl, how, ex, xi = E.sim_ext(op, hi, lo, cl, 9930.0, 0, 10000.0, 1, 0.0075, cost=2)
    assert how == "close" and abs(pnl - (-72)) < EPS


def test_stop_rounding_and_gap_short():
    # 空 entry 10001, R=75.0075 -> 觸價 10076.0075，成交取整 ceil=10077
    op, hi, lo, cl = bars([(10001, 10010, 9990, 10000), (10000, 10076.5, 9990, 10050)])
    pnl, how, ex, _ = E.sim_ext(op, hi, lo, cl, 10050, 0, 10001.0, -1, 0.0075, cost=2)
    assert how == "stop" and ex == 10077.0 and abs(pnl - (-78)) < EPS
    # 次根開盤跳空穿越 -> 以開盤成交
    op, hi, lo, cl = bars([(10001, 10010, 9990, 10000), (10100, 10120, 10090, 10110)])
    pnl, how, ex, _ = E.sim_ext(op, hi, lo, cl, 10110, 0, 10001.0, -1, 0.0075, cost=2)
    assert how == "stop_gap" and ex == 10100.0 and abs(pnl - (-101)) < EPS


def test_gap_not_applied_on_entry_bar():
    # 進場根 open 本身不算跳空穿越（engine j>entry_i）
    op, hi, lo, cl = bars([(10000, 10010, 9990, 10000)])
    pnl, how, _, _ = E.sim_ext(op, hi, lo, cl, 10000, 0, 10000.0, 1, 0.0075, cost=0)
    assert how == "close" and pnl == 0


def test_same_bar_stop_first_conservative():
    # 同根同時觸及停損與 1R 有利波幅：先停損
    op, hi, lo, cl = bars([(10000, 10080, 9920, 10000), (10000, 10100, 9990, 10090)])
    for kw in [dict(trail=(1.0, 0.5)), dict(be=1.0), dict()]:
        pnl, how, ex, xi = E.sim_ext(op, hi, lo, cl, 10090, 0, 10000.0, 1, 0.0075,
                                     cost=2, **kw)
        assert how == "stop" and xi == 0, kw


# ---------------------------------------------------------------- F1b 移動停利
def test_trailing_activation_next_bar():
    # bar0 MFE 達 1R(75)；同根回落到 10030 不出場（同根不生效）
    # bar1 停損位 10075-37.5=10037.5；low 10037 觸價 -> floor 10037
    op, hi, lo, cl = bars([(10000, 10075, 10030, 10040), (10040, 10050, 10037, 10045),
                           (10045, 10060, 10040, 10050)])
    pnl, how, ex, xi = E.sim_ext(op, hi, lo, cl, 10050, 0, 10000.0, 1, 0.0075, cost=2,
                                 trail=(1.0, 0.5))
    assert (how, ex, xi) == ("trail", 10037.0, 1) and abs(pnl - 35) < EPS


def test_trailing_below_activation_inactive():
    # MFE 74 < 1R：不啟動，收盤平
    op, hi, lo, cl = bars([(10000, 10074, 10030, 10040), (10040, 10050, 10001, 10045)])
    pnl, how, _, _ = E.sim_ext(op, hi, lo, cl, 10045, 0, 10000.0, 1, 0.0075, cost=2,
                               trail=(1.0, 0.5))
    assert how == "close" and abs(pnl - 43) < EPS


def test_trailing_only_moves_favorably_and_updates():
    # 空單：bar0 MFE=75 啟動 level=10000-75+75=10000(t=1R)；bar1 新低 9900 -> level 9975
    # bar2 反彈 high 9980 >= 9975 觸價 -> ceil 9975
    op, hi, lo, cl = bars([(10000, 10005, 9925, 9950), (9950, 9960, 9900, 9920),
                           (9920, 9980, 9915, 9970), (9970, 9990, 9960, 9980)])
    pnl, how, ex, xi = E.sim_ext(op, hi, lo, cl, 9980, 0, 10000.0, -1, 0.0075, cost=2,
                                 trail=(1.0, 1.0))
    assert (how, ex, xi) == ("trail", 9975.0, 2) and abs(pnl - 23) < EPS


def test_trailing_gap_fill():
    op, hi, lo, cl = bars([(10000, 10075, 10030, 10040), (10020, 10030, 10010, 10025)])
    pnl, how, ex, xi = E.sim_ext(op, hi, lo, cl, 10025, 0, 10000.0, 1, 0.0075, cost=2,
                                 trail=(1.0, 0.5))
    assert (how, ex, xi) == ("trail_gap", 10020.0, 1)


# ---------------------------------------------------------------- F1c 保本
def test_breakeven():
    op, hi, lo, cl = bars([(10000, 10075, 10010, 10040), (10040, 10050, 10002, 10045),
                           (10045, 10050, 10040, 10050)])
    pnl, how, ex, xi = E.sim_ext(op, hi, lo, cl, 10050, 0, 10000.0, 1, 0.0075, cost=2,
                                 be=1.0)
    assert (how, ex, xi) == ("be", 10002.0, 1) and abs(pnl - 0) < EPS   # pnl==0 不算勝
    # 低點 10003 未觸保本
    op, hi, lo, cl = bars([(10000, 10075, 10010, 10040), (10040, 10050, 10003, 10045)])
    _, how, _, _ = E.sim_ext(op, hi, lo, cl, 10045, 0, 10000.0, 1, 0.0075, cost=2, be=1.0)
    assert how == "close"


# ---------------------------------------------------------------- F1d 時間停損
def test_time_stop():
    # m=2：自 bar index 1 起檢查；bar1 收盤淨損益 (9990-10000)-2<0 且 MFE 5 < 37.5
    # -> bar2 open 9985 出場
    op, hi, lo, cl = bars([(10000, 10005, 9990, 9995), (9995, 10000, 9985, 9990),
                           (9985, 9990, 9970, 9980), (9980, 9985, 9960, 9970)])
    pnl, how, ex, xi = E.sim_ext(op, hi, lo, cl, 9970, 0, 10000.0, 1, 0.0075, cost=2,
                                 tstop=2)
    assert (how, ex, xi) == ("time", 9985.0, 2) and abs(pnl - (-17)) < EPS


def test_time_stop_not_before_m_and_mfe_guard():
    # bar0 收盤負但 m=2 不檢查；bar1 收盤 10001 淨 -1<0 但 MFE=40>=0.5R -> 不出場
    op, hi, lo, cl = bars([(10000, 10005, 9990, 9995), (9995, 10040, 9990, 10001),
                           (10001, 10010, 9995, 10000)])
    _, how, _, _ = E.sim_ext(op, hi, lo, cl, 10000, 0, 10000.0, 1, 0.0075, cost=2,
                             tstop=2)
    assert how == "close"
    # 收盤淨損益用扣成本口徑：收盤 10001（毛 +1、淨 -1）仍觸發
    op, hi, lo, cl = bars([(10000, 10005, 9990, 9995), (9995, 10005, 9990, 10001),
                           (10003, 10010, 9995, 10000)])
    _, how, ex, xi = E.sim_ext(op, hi, lo, cl, 10000, 0, 10000.0, 1, 0.0075, cost=2,
                               tstop=2)
    assert (how, ex, xi) == ("time", 10003.0, 2)


# ---------------------------------------------------------------- 進場時點（F2）
def _flatday(n=300, px=10000.0):
    return [(px, px + 5, px - 5, px)] * n


def test_delay_entry():
    rows = _flatday()
    rows[5] = (10010, 10015, 10005, 10010)            # 08:50 那根 open 10010
    day = mkday(rows)
    cfg = dict(E.BASE_CFG, entry=("delay", 5))
    (ei, e, d, sl), _ = E.day_decision(day, cfg, {})
    assert (ei, e, d) == (5, 10010.0, 1)


def test_confirm_entry():
    rows = _flatday()
    rows[0] = (10000, 10005, 9995, 10000)
    rows[4] = (10000, 10010, 9995, 10008)              # 第 5 根（收盤於 08:50）
    rows[5] = (10009, 10012, 10000, 10010)
    day = mkday(rows, s=0.005)                         # 做多
    cfg = dict(E.BASE_CFG, entry=("confirm", 5))
    (ei, e, d, _), _ = E.day_decision(day, cfg, {})
    assert (ei, e) == (5, 10009.0)
    rows[4] = (10000, 10010, 9995, 10000)              # 收盤 == open：不確認 -> 空手
    day = mkday(rows, s=0.005)
    dec, _ = E.day_decision(day, cfg, {})
    assert dec is None


def test_gap_entry():
    rows = _flatday()
    rows[0] = (10100, 10105, 10095, 10100)
    rows[15] = (10090, 10095, 10085, 10090)            # 09:00
    cfg = dict(E.BASE_CFG, entry=("gap", 0.005))
    day = mkday(rows, s=0.005, prev_close=10000.0)     # g=+1% 與多同向
    (ei, e, _, _), _ = E.day_decision(day, cfg, {})
    assert (ei, e) == (15, 10090.0)
    day = mkday(rows, s=-0.015, prev_close=10000.0)    # 空單、跳空向上 -> 不延後
    (ei, _, d, _), _ = E.day_decision(day, cfg, {})
    assert (ei, d) == (0, -1)
    cfg = dict(E.BASE_CFG, entry=("gap", 0.0101))      # |g| < G -> 不延後
    day = mkday(rows, s=0.005, prev_close=10000.0)
    (ei, _, _, _), _ = E.day_decision(day, cfg, {})
    assert ei == 0


def test_1000_bucket_untouched_by_entry_variants():
    rows = _flatday()
    rows[75] = (10020, 10025, 10015, 10020)            # 10:00
    day = mkday(rows, s=0.03)
    for e in [("delay", 30), ("confirm", 30), ("gap", 0.005)]:
        (ei, px, d, _), _ = E.day_decision(day, dict(E.BASE_CFG, entry=e), {})
        assert (ei, px, d) == (75, 10020.0, -1)


# ---------------------------------------------------------------- 過濾（F3）與波動度停損（F1a）
def test_filters():
    rows = _flatday()
    day = mkday(rows, s=0.005, closes_hist=[100] * 19 + [90], prev_close=90,
                prev2_close=95)                       # 收盤在 MA20 之下 -> 空頭，做多被濾
    assert E.day_decision(day, dict(E.BASE_CFG, filt=("trend", 20)), {})[0] is None
    assert E.day_decision(day, dict(E.BASE_CFG, filt=("trend", 60)), {})[0] is not None  # 暖機不足
    assert E.day_decision(day, dict(E.BASE_CFG, filt=("prevdir", "same")), {})[0] is None
    assert E.day_decision(day, dict(E.BASE_CFG, filt=("prevdir", "opp")), {})[0] is not None
    day = mkday(rows, s=0.005, ranges_hist=[0.02] * 20)
    c = {"P80": 0.02, "P20": 0.001}
    assert E.day_decision(day, dict(E.BASE_CFG, filt=("volhi", "P80")), c)[0] is None
    assert E.day_decision(day, dict(E.BASE_CFG, filt=("vollo", "P20")), c)[0] is not None


def test_vol_stop():
    rows = _flatday()
    day = mkday(rows, ranges_hist=[0.01] * 20)
    _, _, _, sl = E.day_decision(day, dict(E.BASE_CFG, vol=(20, 0.5)), {})[0]
    assert abs(sl - 0.005) < EPS
    _, _, _, sl = E.day_decision(day, dict(E.BASE_CFG, vol=(20, 2.0)), {})[0]
    assert abs(sl - 0.015) < EPS                       # clip 上限
    day = mkday(rows, ranges_hist=[0.01] * 19)          # 暖機不足 -> 0.75%
    _, _, _, sl = E.day_decision(day, dict(E.BASE_CFG, vol=(20, 0.5)), {})[0]
    assert sl == 0.0075


def test_slippage_both_sides():
    op, hi, lo, cl = bars([(10000, 10010, 9990, 10000), (10000, 10010, 9990, 10005)])
    day = mkday([(10000, 10010, 9990, 10000), (10000, 10010, 9990, 10005)])
    r0 = E.run_trade(day, 0, 10000.0, 1, 0.0075, 2.0, 0.0)
    r1 = E.run_trade(day, 0, 10000.0, 1, 0.0075, 2.0, 1.0)
    assert abs(r0["pnl"] - r1["pnl"] - 2.0) < EPS       # 收盤出場：兩邊各 1
    day = mkday([(10000, 10010, 9990, 10000), (10000, 10010, 9900, 9905)])
    r0 = E.run_trade(day, 0, 10000.0, 1, 0.0075, 2.0, 0.0)
    r1 = E.run_trade(day, 0, 10000.0, 1, 0.0075, 2.0, 1.0)
    assert r0["how"] == "stop" and abs(r0["pnl"] - r1["pnl"] - 2.0) < EPS


# ---------------------------------------------------------------- parity：sim_ext(無擴充) == engine
def test_sim_ext_parity_random():
    rng = np.random.default_rng(1)
    for _ in range(3000):
        n = int(rng.integers(5, 60))
        c = 10000 + np.cumsum(rng.normal(0, 15, n))
        o = np.r_[10000, c[:-1]] + rng.normal(0, 10, n)
        h = np.maximum(o, c) + rng.exponential(8, n)
        lo_ = np.minimum(o, c) - rng.exponential(8, n)
        ei = int(rng.integers(0, n))
        e = float(round(o[ei]))
        d = int(rng.choice([1, -1]))
        slip = float(rng.choice([0, 1, 2]))
        a = E.simulate_day_full(o, h, lo_, float(c[-1]), ei, e, d, 0.0075, cost=2,
                                slip=slip, fill_model="gap")
        b = E.sim_ext(o, h, lo_, c, float(c[-1]), ei, e, d, 0.0075, cost=2, slip=slip)
        assert a == b, (a, b)


def test_sim_ext_parity_train_data():
    days = E.load_days("modern_train")
    assert max(x["date"] for x in days) <= E.TRAIN_END
    k = 0
    for day in days:
        if day["status"] != "ok":
            continue
        for ei in (0, 75):
            for d in (1, -1):
                e = float(day["op"][ei])
                a = E.simulate_day_full(day["op"], day["hi"], day["lo"], day["close"],
                                        ei, e, d, 0.0075, cost=2, fill_model="gap")
                b = E.sim_ext(day["op"], day["hi"], day["lo"], day["cl"], day["close"],
                              ei, e, d, 0.0075, cost=2)
                assert a == b, (day["date"], a, b)
                k += 1
    assert k > 1000


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as ex:  # noqa: BLE001
                fails += 1
                print("FAIL", name, repr(ex))
    print("全部通過" if not fails else f"{fails} 項失敗")
    sys.exit(1 if fails else 0)
