"""long_history_study2 的離線測試（合成資料，不連網）。規則本身的測試在 test_close_push_study.py、test_open_hour_study.py。
python3 scripts/test_long_history_study2.py"""
import datetime as dt
import hashlib
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import close_push_study as cps  # noqa: E402
import long_history_study as lh  # noqa: E402
import long_history_study2 as m  # noqa: E402
import open_hour_study as ohs  # noqa: E402
from test_long_history_study import MINS, N, day_df, spread_dates, weekdays  # noqa: E402

D = dt.date


def kdays(dates, closes_by_date=None, base=10000.0):
    frames = []
    for d in dates:
        c = (closes_by_date or {}).get(d, [base] * N)
        frames.append(day_df(d, c))
    return pd.concat(frames, ignore_index=True)


def seg(*parts):
    out = []
    for k, px in parts:
        out += [px] * k
    assert len(out) == N, len(out)
    return out


def trades_df(pcts, dates, entry=20000.0, x=0.0):
    return pd.DataFrame(dict(date=dates, y=[d[:4] for d in dates], d=1, entry=entry, exit=entry,
                             pts=np.array(pcts, float) / 100 * entry, why="時間", x=x))


def four_periods(n_per, pcts_fn):
    dates, pcts = [], []
    for i, (_, a, b) in enumerate(m.PERIODS):
        dates += spread_dates(a, b, n_per)
        pcts += list(pcts_fn(i, n_per))
    return trades_df(pcts, dates)


WIG = lambda n: np.where(np.arange(n) % 2 == 0, 0.001, -0.001)  # noqa: E731


def only_fail(T, mn=100):
    v, lines = m.judge(T, mn)
    return v, [i + 1 for i, x in enumerate(lines) if "未過" in x]


# ---------------- 常數與規格 ----------------
def test_frozen_constants_and_spec_hash():
    assert m.UNSEEN == ("2011-01-01", "2023-08-13") and m.SEEN_START == "2023-08-14" and m.DISCOVERY_END == "2026-08-20"
    assert (m.COST_MAIN, m.COST_STRESS, m.COST_PTS, m.T_MIN, m.WIN_MIN, m.GAP_T) == (0.0125, 0.025, (5.0, 10.0), 2.5, 50.0, 1.0)
    assert [(k, n) for k, _, n in m.RULES] == [("CP2", 300), ("A", 100), ("A-mid-tp", 100)]
    assert (cps.THR, cps.STOP_PCT, cps.LIMIT_R, cps.SIG_HM, cps.IN_HM, cps.OUT_HM) == (1.0, 0.2, 9.0, "13:38", "13:39", "13:44")
    assert ohs.MIN_BARS == 200 and m.NIGHT_START == "2017-05-15"
    assert hashlib.sha256(m.SPEC.read_bytes()).hexdigest() == m.SPEC_SHA
    real = m.SPEC_SHA
    try:
        m.SPEC_SHA = "0" * 64
        try:
            m.check_spec()
            raise AssertionError("應該要停下")
        except SystemExit as e:
            assert "sha256" in str(e)
    finally:
        m.SPEC_SHA = real
    m.check_spec()


# ---------------- 資料轉換 ----------------
def test_to_bars_keeps_day_session_only_and_adds_ts():
    k = day_df("2024-02-05")
    extra = k.iloc[[0]].assign(hm="13:45")
    b = m.to_bars(pd.concat([k, extra, k.iloc[[0]].assign(hm="08:44")]))
    assert len(b) == N and list(b.columns) == ["ts", "date", "open", "high", "low", "close", "volume", "contract"]
    assert str(b.ts.iloc[0]) == "2024-02-05 08:45:00" and str(b.ts.iloc[-1]) == "2024-02-05 13:44:00"
    assert "contract" not in m.to_bars(k.drop(columns="contract")).columns


# ---------------- CP2 ----------------
def cp_case(test_closes, prev_closes=None, opens=None):
    ds = weekdays(D(2024, 1, 22), 3)
    frames = [day_df(ds[0]), day_df(ds[1], prev_closes or [10000.0] * N), day_df(ds[2], test_closes, opens=opens)]
    k = pd.concat(frames, ignore_index=True)
    return m.cp2_trades(m.days_for_cp(m.to_bars(k), ds)), ds


def test_cp2_long_exits_at_1344_open():
    # 13:38 收 10150（R＝+1.5%）→ 13:39 開盤 10150 進場；13:43 收 10170 → 13:44 開盤 10170 出場；13:44 收盤再漲不算
    closes = seg((293, 10000), (1, 10150), (5, 10170), (1, 10300))
    T, ds = cp_case(closes)
    assert len(T) == 1
    r = T.iloc[0]
    assert r.date == ds[2] and r.d == 1 and r.entry == 10150 and r.exit == 10170 and r.pts == 20 and r.why == "時間" and abs(r.x - 1.5) < 1e-9


def test_cp2_short_and_stop():
    closes = seg((293, 10000), (1, 9850), (2, 9850), (4, 9900))       # 放空 9850，停損 9850×1.002＝9869.7；13:41 那根高點 9900
    T, _ = cp_case(closes)
    r = T.iloc[0]
    assert r.d == -1 and r.entry == 9850 and r.why == "停損" and abs(r.exit - 9869.7) < 1e-9 and abs(r.pts + 19.7) < 1e-9


def test_cp2_thresholds_and_missing_bars():
    assert cp_case(seg((293, 10000), (1, 10099), (6, 10099)))[0].empty             # 0.99% 不做
    assert len(cp_case(seg((293, 10000), (1, 10100), (6, 10100)))[0]) == 1         # 剛好 1.0% 做
    assert cp_case(seg((293, 10000), (1, 10900), (6, 10900)))[0].empty             # 9% 不做
    ds = weekdays(D(2024, 1, 22), 3)
    good = seg((293, 10000), (1, 10150), (6, 10170))
    for drop_hm in ("13:38", "13:39", "13:44"):
        t = day_df(ds[2], good)
        t = t[t.hm != drop_hm]
        k = pd.concat([day_df(ds[0]), day_df(ds[1]), t], ignore_index=True)
        assert m.cp2_trades(m.days_for_cp(m.to_bars(k), ds)).empty, drop_hm
    prev = day_df(ds[1])
    k = pd.concat([day_df(ds[0]), prev[prev.hm != "13:44"], day_df(ds[2], good)], ignore_index=True)
    dc = m.days_for_cp(m.to_bars(k), ds)
    assert m.cp2_trades(dc).empty and dc[-1]["skip"] == "前一日缺 13:44"           # P 不拿較早的 K 棒代替
    da = m.days_for_a(m.to_bars(k), ds)
    assert da[-1]["skip"] is None                                                  # 規則 A 沒有這條限制（和原研究相同）


# ---------------- 規則 A ----------------
def a_case(test_closes, opens=None):
    ds = weekdays(D(2024, 1, 22), 3)
    k = pd.concat([day_df(ds[0]), day_df(ds[1]), day_df(ds[2], test_closes, opens=opens)], ignore_index=True)
    days = m.days_for_a(m.to_bars(k), ds)
    return m.a_trades(days, "far", "收盤"), m.a_trades(days, "mid", "tp0.8"), days


def gap_day(*tail, o=10150.0):
    """前收 10000，開盤 o（預設跳空 +1.5%）；前 60 根在 10140～10160 之間；tail 從第 61 根起。"""
    head = [o] * 20 + [10160.0] * 20 + [10140.0] * 20
    rest = []
    for k, px in tail:
        rest += [px] * k
    closes = head + rest
    assert len(closes) == N
    return closes, [o] + closes[:-1]


def test_a_gap_breakout_far_stop_close_exit_and_mid_tp():
    closes, opens = gap_day((5, 10150), (100, 10170), (135, 10200))      # 09:50 那根收 10170 突破 10160 → 下一根開盤 10170 進場
    A, AM, days = a_case(closes, opens)
    r = A.iloc[0]
    assert len(A) == 1 and r.d == 1 and r.entry == 10170 and r.exit == 10200 and r.pts == 30 and r.why == "收盤" and abs(r.x - 1.5) < 1e-9
    assert AM.iloc[0].why == "收盤" and AM.iloc[0].pts == 30
    closes, opens = gap_day((5, 10150), (100, 10170), (135, 10260))      # 停利 10170×1.008＝10251.36
    A, AM, _ = a_case(closes, opens)
    assert A.iloc[0].exit == 10260 and AM.iloc[0].why == "停利" and abs(AM.iloc[0].exit - 10251.36) < 1e-9
    closes, opens = gap_day((5, 10150), (100, 10170), (135, 10145))      # 跌回 10145：中線 10150 停損、遠端 10140 沒碰到
    A, AM, _ = a_case(closes, opens)
    assert A.iloc[0].why == "收盤" and A.iloc[0].exit == 10145 and AM.iloc[0].why == "停損" and AM.iloc[0].exit == 10150


def test_a_conditions():
    closes, opens = gap_day((5, 10150), (100, 10170), (135, 10200), o=10090.0)
    assert a_case([c - 60 for c in closes], [o - 60 for o in opens])[0].empty      # 跳空 +0.9% 不做
    closes, opens = gap_day((240, 10150))
    assert a_case(closes, opens)[0].empty                                          # 沒突破
    closes, opens = gap_day((5, 10150), (235, 10130))
    assert a_case(closes, opens)[0].empty                                          # 向上跳空只做向上突破
    closes, opens = gap_day((5, 10150), (100, 10170), (135, 10200))
    closes[30] = 10060.0                                                           # 08:45～09:44 回吐超過一半（最低 10060，回吐 60%）
    opens[31] = 10060.0
    assert a_case(closes, opens)[0].empty


def test_wrappers_match_original_studies_on_random_data():
    rng = np.random.default_rng(11)
    frames, px, ds = [], 15000.0, weekdays(D(2015, 3, 2), 150, skip_settle=False)
    for d in ds:
        o0 = np.round(px * (1 + rng.normal(0, 0.012)))
        c = np.round(o0 * np.cumprod(1 + rng.normal(0.00002 * rng.choice([-1, 1]), 0.0006, N)))
        o = np.r_[o0, c[:-1]]
        f = pd.DataFrame(dict(date=d, hm=MINS, contract="x", open=o, high=np.maximum(o, c) + rng.integers(0, 3, N),
                              low=np.minimum(o, c) - rng.integers(0, 3, N), close=c, volume=rng.integers(1, 300, N).astype(float)))
        frames.append(f[rng.random(N) > 0.01])
        px = float(c[-1])
    k = pd.concat(frames, ignore_index=True)
    res = m.compute(k, ds)
    bars = m.to_bars(k)
    sim = ohs.simulate(ohs.load_days(bars, ds))
    A = sim[(sim.rule == "A") & (sim["T"] == 1.0) & (sim.exit_kind == "收盤")]
    AM = sim[sim.rule == "A-mid-tp"]
    allday, last = ohs.load_days(bars, ds), cps.last_hm_by_date(bars)
    for s in allday:
        if not s["skip"] and "P" in s and last.get(s["prev_date"]) != cps.OUT_HM:
            s["skip"] = "前一日缺 13:44"
    _, tr, *_ = cps.build([s for s in allday if not s["skip"] and "P" in s])
    assert len(A) > 10 and len(tr) > 10
    assert list(A.date) == list(res["A"].date) and np.allclose(A.pts.values, res["A"].pts.values)
    assert list(AM.date) == list(res["A-mid-tp"].date) and np.allclose(AM.pts.values, res["A-mid-tp"].pts.values)
    assert list(tr.date) == list(res["CP2"].date) and np.allclose(tr["pts_保守"].values, res["CP2"].pts.values)
    assert res["n_days"] == 150 and res["span"] == (ds[0], ds[-1]) and sum(res["skipped"].values()) > 0


# ---------------- 判定 ----------------
def test_judge_pass_and_min_trades():
    T = four_periods(100, lambda i, n: 0.08 + 0.3 * np.where(np.arange(n) % 5 == 0, -1, 0.4))
    v, lines = m.judge(T, 300)
    assert v == "通過" and len(lines) == 6 and all("未過" not in x for x in lines)
    assert m.judge(T, 401)[0] == "筆數不足" and m.judge(T, 400)[0] == "通過"
    seen = trades_df([5.0] * 500, spread_dates(m.SEEN_START, "2026-12-18", 500))
    assert m.judge(seen, 100)[0] == "筆數不足"                                  # 已看過段不算筆數
    assert m.judge(pd.concat([T, trades_df([-9.0] * 500, spread_dates(m.SEEN_START, "2026-12-18", 500))]), 300)[1] == lines


def test_judge_single_failures():
    assert only_fail(four_periods(100, lambda i, n: 0.02 + WIG(n))) == ("未通過", [3])             # 壓力成本
    assert only_fail(four_periods(100, lambda i, n: (0.3 if i < 3 else -0.05) + WIG(n))) == ("未通過", [4])   # 最近一段為負
    assert only_fail(four_periods(100, lambda i, n: (-0.05 if i in (0, 1) else 0.4) + WIG(n))) == ("未通過", [4])  # 兩段為負
    assert "未過" not in "".join(m.judge(four_periods(100, lambda i, n: (-0.05 if i == 0 else 0.4) + WIG(n)), 100)[1])  # 最早一段為負可以
    # 勝率 40%（每 5 筆 2 賺 3 賠），但賺的大
    low_win = four_periods(100, lambda i, n: np.where(np.arange(n) % 5 < 2, 0.5, -0.1) + WIG(n) * 0.1)
    assert only_fail(low_win) == ("未通過", [5])
    # t 不到 2.5：每筆 +0.03%、標準差 0.3% → t≈1.2
    noisy = four_periods(100, lambda i, n: 0.0425 + np.where(np.arange(n) % 2 == 0, 0.3, -0.3) + np.where(np.arange(n) % 4 < 2, 0.02, -0.02))
    v, fails = only_fail(noisy)
    assert v == "未通過" and 2 in fails and 3 not in fails
    # 拿掉最賺的幾筆就沒了：396 筆每筆扣成本 −0.0005%、4 筆大賺（各段 1 筆），勝率用小賺湊到 50% 以上
    conc = four_periods(100, lambda i, n: np.r_[[40.0], np.where(np.arange(n - 1) % 2 == 0, 0.0135, 0.0105)])
    v, fails = only_fail(conc)
    assert v == "未通過" and 6 in fails and 3 not in fails and 4 not in fails and 5 not in fails
    # 只有第 6 項不過：1,000 筆裡 10 筆各 +40%（t 約 3.2），其餘一半 +0.0135%、一半 +0.0105%（扣成本後平均略負）；拿掉最賺的 10 筆就沒了
    def conc_fn(i, n):
        x = np.where(np.arange(n) % 2 == 0, 0.0135, 0.0105)
        x[[10, 100, 200][: 3 if i < 2 else 2]] = 40.0
        return x
    assert only_fail(four_periods(250, conc_fn)) == ("未通過", [6])


def test_judge_boundaries():
    # 勝率剛好 50% 可以
    half = four_periods(100, lambda i, n: np.where(np.arange(n) % 2 == 0, 0.4, -0.1) + WIG(n) * 0.0)
    v, lines = m.judge(half, 100)
    assert "50.0%" in lines[4] and "未過" not in lines[4]
    # t 值門檻 2.5：建一組 t 略高於與略低於 2.5 的
    def with_t(target):
        x = np.where(np.arange(400) % 2 == 0, 1.0, -1.0)
        mu = target * x.std(ddof=1) / 20
        return four_periods(100, lambda i, n: (mu + x[:n]) * 0.1 + 0.0125)
    assert "未過" not in m.judge(with_t(2.6), 100)[1][1] and "未過" in m.judge(with_t(2.4), 100)[1][1]
    # 拿掉筆數＝max(3, ceil(1%))
    assert "拿掉最賺的 4 筆" in m.judge(four_periods(76, lambda i, n: 0.1 + WIG(n)), 100)[1][5]
    assert "拿掉最賺的 3 筆" in m.judge(four_periods(75, lambda i, n: 0.1 + WIG(n)), 100)[1][5]
    assert abs(m.t_stat(pd.Series([1.0, 2.0, 3.0])) - 2 / 1 * 3 ** 0.5) < 1e-12 and np.isnan(m.t_stat(pd.Series([1.0])))


# ---------------- 量的口徑與報表 ----------------
def test_volume_check():
    ds = ["2015-03-02", "2015-03-03", "2016-03-02", "2016-03-03"]
    k = pd.concat([day_df(d, vols=[2.0] * N) for d in ds], ignore_index=True)
    daily = pd.DataFrame([dict(date=d, contract_date="202401", volume=300, trading_session="position") for d in ds] +
                         [dict(date=d, contract_date="202401", volume=7, trading_session="after_market") for d in ds])
    txt = m.volume_check(k, daily)
    assert "2.00～2.00" in txt and "每年都是 2 倍" in txt and "4 天" in txt
    daily.loc[(daily.date.str.startswith("2016")) & (daily.trading_session == "position"), "volume"] = 600
    txt = m.volume_check(k, daily)
    assert "1.00～2.00" in txt and "2016 年 1.00" in txt and "不是每年都是 2 倍" in txt
    assert "略過" in m.volume_check(k, None) and "略過" in m.volume_check(k, daily.assign(contract_date="209912"))


def test_report_sections_and_conclusion_lines():
    good = four_periods(100, lambda i, n: 0.08 + 0.3 * np.where(np.arange(n) % 5 == 0, -1, 0.4))
    bad = four_periods(20, lambda i, n: -0.1 + WIG(n))
    res = {"CP2": good.assign(x=np.where(np.arange(len(good)) < 3, 6.6, 1.2)), "A": bad, "A-mid-tp": good, "n_days": 3000,
           "skipped": {"結算日": 150}, "span": ("2011-01-03", "2026-12-18")}
    full, short = m.report(res, "量的口徑：測試"), m.report(res, "量的口徑：測試", full=False)
    concl = full.split("## 結論")[1]
    lines = [x for x in concl.splitlines() if x.startswith("- ")]
    assert lines[0].startswith("- CP2：通過｜400 筆") and lines[1].startswith("- A：筆數不足｜80 筆") and lines[2].startswith("- A-mid-tp：通過｜400 筆")
    assert "扣固定 5 點每筆" in lines[0] and "量的口徑：測試" in full
    assert "|R|≥6.5% 的筆數：3" in full and "夜盤上線前" in full and "| 年 |" in full and "| 年 |" not in short
    assert full.split("## 結論")[1] == short.split("## 結論")[1]
    empty = {"CP2": good.iloc[:0], "A": good.iloc[:0], "A-mid-tp": good.iloc[:0], "n_days": 0, "skipped": {}, "span": ("", "")}
    assert m.report(empty).count("筆數不足｜0 筆") == 3


def test_compute_on_empty_and_main_requires_fetch_marker():
    res = m.compute(pd.DataFrame(columns=["date", "hm", "contract", "open", "high", "low", "close", "volume"]))
    assert res["n_days"] == 0 and all(res[k].empty for k in ("CP2", "A", "A-mid-tp"))
    real = lh.BF
    try:
        with tempfile.TemporaryDirectory() as t:
            lh.BF = Path(t)
            day_df("2024-02-05").to_parquet(lh.BF / "mtx_kbar_day.parquet")
            try:
                m.main()
                raise AssertionError("應該要停下")
            except SystemExit as e:
                assert "校驗" in str(e)
    finally:
        lh.BF = real


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for f in fns:
        f()
    print(f"{len(fns)} 項測試通過")
