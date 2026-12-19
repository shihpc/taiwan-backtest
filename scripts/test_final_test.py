"""final_test.py 的離線測試（不需要網路、不需要真資料）。執行：python3 scripts/test_final_test.py"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import final_test as ft  # noqa: E402


def day(prices, prev_close, start="08:45"):
    """用 (o,h,l,c) 清單造一天的分 K，時間從 08:45 起每分鐘一根。"""
    h0, m0 = map(int, start.split(":"))
    hm = [f"{(h0*60+m0+i)//60:02d}:{(h0*60+m0+i)%60:02d}" for i in range(len(prices))]
    a = np.array(prices, dtype=float)
    return dict(date="2026-09-01", hm=np.array(hm), o=a[:, 0], h=a[:, 1], l=a[:, 2], c=a[:, 3], prev_close=prev_close)


def test_spec_hash():
    ft.check_spec()


def test_target_before_0915():
    # 做多，前收 10100，第 3 根 high 10101 回補
    d = day([(10000, 10010, 9990, 10005), (10005, 10050, 10000, 10040), (10040, 10101, 10030, 10090)] + [(10090, 10095, 10080, 10090)] * 40, 10100)
    g, how, t = ft.run_unit(d, 1, False)
    assert how == "回補" and g == 100 and t == "08:47", (g, how, t)


def test_target_needs_one_point_through():
    d = day([(10000, 10100, 9990, 10050)] * 3, 10100)
    g, how, _ = ft.run_unit(d, 1, True)
    assert how == "收盤" and g == 50


def test_phase2_cancel_target():
    # 09:15 前沒碰到，09:15 後才碰到前收：不保留停利 → 收盤；保留 → 回補
    bars = [(10000, 10020, 9990, 10010)] * 30 + [(10010, 10150, 10000, 10030)] * 5
    d = day(bars, 10100)
    assert ft.run_unit(d, 1, False)[1] == "收盤"
    assert ft.run_unit(d, 1, True)[1] == "回補"


def test_stop_and_gap_through():
    # 做空，停損 10100；第 2 根開盤就跳到 10150 → 以 10150 出
    d = day([(10000, 10050, 9990, 10040), (10150, 10160, 10140, 10150)], 9900)
    g, how, _ = ft.run_unit(d, -1, True)
    assert how == "停損" and g == -150, g
    # 同一根同時碰停損與停利 → 算停損
    d = day([(10000, 10100, 9898, 10000)], 9900)
    g, how, _ = ft.run_unit(d, -1, True)
    assert how == "停損" and g == -100


def test_no_gap_to_fill():
    # 做多但開盤已在前收之上 → 沒有停利，只有停損與收盤
    d = day([(10000, 10200, 9995, 10150)] * 3, 9950)
    assert ft.run_unit(d, 1, True)[1] == "收盤"


def mk_bars(dates, price=10000.0, n=301, skip=None):
    """造 backfill 格式的日盤（08:45~13:45，含 13:45 定盤）。skip={日期: 根數} 讓某天變少。"""
    import pandas as pd
    rows = []
    for d in dates:
        k = (skip or {}).get(d, n)
        for i in range(k):
            ts = pd.Timestamp(d + " 08:45") + pd.Timedelta(minutes=i)
            px = price + (5000 if ts.strftime("%H:%M") == "13:45" else 0)
            rows.append(dict(ts=ts, trade_date=d, session="day", contract="202609", open=px, high=px + 10, low=px - 10,
                             close=px, volume=1.0))
    return pd.DataFrame(rows)


def tdays(n=30):
    import pandas as pd
    return [x.strftime("%Y-%m-%d") for x in pd.bdate_range("2026-07-01", periods=n)]


def test_load_days_excludes_1345_and_short_days():
    td = tdays()
    days, sk = ft.load_days(mk_bars(td, skip={td[22]: 150}), td)
    d0 = days[0]
    assert d0["hm"][-1] == "13:44" and len(d0["hm"]) == 300 and d0["c"][-1] == 10000  # 13:45 那根被排除
    assert td[22] in sk and "少於 200" in sk[td[22]]
    nxt = [d for d in days if d["date"] == td[23]][0]
    assert nxt["prev_close"] != nxt["prev_close"] and nxt["prev_issue"]  # 前一交易日缺 → 不接更早的收盤
    assert days[1]["prev_close"] == 10000
    assert all(d["avg_range20"] != d["avg_range20"] for d in days if td.index(d["date"]) < 20)


def test_range_window_excludes_today():
    td = tdays(22)
    b = mk_bars(td)
    b.loc[b.trade_date == td[20], "high"] += 1000  # 第 20 天自己很大，不應進到自己的 20 日平均
    days, _ = ft.load_days(b, td)
    d20 = [d for d in days if d["date"] == td[20]][0]
    assert abs(d20["avg_range20"] - 20 / 10000) < 1e-12
    d21 = [d for d in days if d["date"] == td[21]][0]
    assert d21["avg_range20"] > d20["avg_range20"]


def us_df(rows):
    import pandas as pd
    return pd.DataFrame(rows, columns=["stock_id", "date", "Close"])


def test_adr_strictly_before_and_calendar():
    # 2026-09-08（週二）前最後美股交易日是 9/4（9/7 勞動節休市），再前一天是 9/3
    u = us_df([("TSM", "2026-09-03", 100), ("TSM", "2026-09-04", 102), ("TSM", "2026-09-08", 90)])
    t = ft.us_table(u)
    a, ad, issue = ft.adr_for(t, "2026-09-08")  # D 當天的美股收盤不能用
    assert ad == "2026-09-04" and abs(a - 2.0) < 1e-9 and issue is None, (a, ad, issue)
    # 資料源整批缺 9/4（TSM 和任何同源日曆都缺）→ 不能退回用 9/3
    t2 = ft.us_table(us_df([("TSM", "2026-09-02", 100), ("TSM", "2026-09-03", 101)]))
    a, ad, issue = ft.adr_for(t2, "2026-09-08")
    assert issue and "2026-09-04" in issue
    # 中間缺 9/3 → 9/4 的報酬會跨兩天，不評估
    t3 = ft.us_table(us_df([("TSM", "2026-09-02", 100), ("TSM", "2026-09-04", 101)]))
    a, ad, issue = ft.adr_for(t3, "2026-09-08")
    assert issue and "2026-09-03" in issue


def test_us_table_rejects_dup_and_nan():
    for rows in ([("TSM", "2026-08-19", 100), ("TSM", "2026-08-19", 101)], [("TSM", "2026-08-19", float("nan"))]):
        try:
            ft.us_table(us_df(rows))
        except SystemExit:
            continue
        raise AssertionError("應該停下")


def test_mdd_from_zero_and_verdict_unrounded():
    import pandas as pd
    t = pd.DataFrame(dict(entry=[10000.0] * 3, gross_pts=[-97.5, -97.5, 30.0]))  # 扣 5 點後 -1.025%,-1.025%,+0.25%
    s = ft.stats(t, 5)
    assert abs(s["mdd_pct"] - 2.05) < 1e-9, s["mdd_pct"]
    t = pd.DataFrame(dict(entry=[10000.0], gross_pts=[5.04]))  # 每筆 +0.0004%，四捨五入到 3 位會變 0
    assert ft.verdict(ft.stats(t, 5), ft.stats(t, 10))["5 點成本每筆期望值 > 0"]


def test_window_missing_days():
    td = tdays(30)
    # 缺 1 天：照樣算（用其餘 19 天）；缺 3 天：不評估
    d1, sk1 = ft.load_days(mk_bars([d for d in td if d != td[10]]), td)
    x = [d for d in d1 if d["date"] == td[25]][0]
    assert x["avg_range20"] == x["avg_range20"] and x["range_issue"] is None
    d3, _ = ft.load_days(mk_bars([d for d in td if d not in (td[10], td[11], td[12])]), td)
    x = [d for d in d3 if d["date"] == td[25]][0]
    assert x["avg_range20"] != x["avg_range20"] and "缺 3 天" in x["range_issue"]
    x = [d for d in d3 if d["date"] == td[29]][0]  # 視窗 td[9..28] 仍缺 3 天
    assert x["range_issue"]


def test_missing_0845_and_partial_day():
    td = tdays(23)
    b = mk_bars(td)
    b = b[~((b.trade_date == td[21]) & (b.ts.dt.strftime("%H:%M") == "08:45"))]   # 缺 08:45
    b = b[~((b.trade_date == td[22]) & (b.ts.dt.strftime("%H:%M") >= "13:00"))]   # 只到 12:59
    days, _ = ft.load_days(b, td)
    d21 = [d for d in days if d["date"] == td[21]][0]
    d22 = [d for d in days if d["date"] == td[22]][0]
    assert d21["own_issue"] and "08:45" in d21["own_issue"]
    assert d22["prev_close"] == 10000 and d22["prev_issue"] is None  # 缺 08:45 的那天仍可當前收
    assert d22["own_issue"] and "13:44" in d22["own_issue"]


def test_dates_must_be_in_trading_days():
    td = tdays(5)
    try:
        ft.load_days(mk_bars(td), td[:2] + td[3:])
    except SystemExit:
        return
    raise AssertionError("K 棒日期不在交易日曆時應該停下")


def build_case(td, adr_by_idx, opens, contracts=None):
    """依 td 造一組 K 棒與 TSM：第 i 天的 ADR＝adr_by_idx[i]，開盤＝opens[i]（其他天 10000）。"""
    import pandas as pd
    b = mk_bars(td)
    for i, px in opens.items():
        m = (b.trade_date == td[i]) & (b.ts.dt.strftime("%H:%M") == "08:45")
        b.loc[m, "open"] = px
        b.loc[m, "high"] = max(px, 10010)
        b.loc[m, "low"] = min(px, 9990)
    for i, c in (contracts or {}).items():
        b.loc[b.trade_date == td[i], "contract"] = c
    # 每個台股日 D 的前一個美股交易日報酬
    closes, rows, px = {}, [], 100.0
    need = sorted({ft.us_sessions(d, 2)[k] for d in td for k in (0, 1)})
    first = need[0]
    closes[first] = px
    rev = {ft.us_sessions(td[i], 1)[0]: v for i, v in adr_by_idx.items()}
    for d in need[1:]:
        px = px * (1 + rev.get(d, 0.0) / 100)
        closes[d] = px
    us = us_df([("TSM", d, c) for d, c in closes.items()])
    return b, us


def test_entry_and_exit_tree():
    td = tdays(26)
    b, us = build_case(td, {21: -1.5, 22: -1.5, 23: 2.5, 24: 4.5, 25: 0.8},
                       {21: 10000, 22: 9950, 23: 10000, 24: 10000, 25: 10000}, contracts={24: "202610", 25: "202610"})
    days, _ = ft.load_days(b, td)
    for d in days:
        d["or30r"] = 0.1  # 都不是大震盪日
    t = ft.us_table(us)
    tree = ft.evaluate(days, t, td[21], td[25], "tree")
    # 21：ADR -1.5、跳空 0 → 占比 0 → 進場；22：跳空 -0.5% → 占比 0.333 → 不做；23、24 進場；25：|ADR|<1 不做
    assert list(tree.date) == [td[21], td[23], td[24]], list(tree.date)
    assert list(tree.side) == [1, -1, -1]
    assert list(tree.keep_target) == [False, False, True]   # 只有 |ADR|≥4 保留停利
    assert list(tree.roll_day) == [False, False, True]
    simple = ft.evaluate(days, t, td[21], td[25], "simple")
    assert list(simple.date) == [td[23], td[24]] and simple.keep_target.all()
    for d in days:
        d["or30r"] = 1.0  # 大震盪日 → 都保留停利
    assert ft.evaluate(days, t, td[21], td[25], "tree").keep_target.all()


def test_main_smoke(tmp=None):
    """用暫存目錄跑 main：對照模式要標「不是最終測試」，異常要標出是否有交易。"""
    import json, subprocess, tempfile
    import pandas as pd
    td = tdays(26)
    b, us = build_case(td, {23: 2.5}, {23: 10000})
    with tempfile.TemporaryDirectory() as tmpd:
        tmpd = Path(tmpd)
        b.to_parquet(tmpd / "mtx_bars.parquet")
        us.to_parquet(tmpd / "us_daily.parquet")
        pd.DataFrame({"date": td}).to_parquet(tmpd / "trading_days.parquet")
        rp = tmpd / "report.json"
        rp.write_text(json.dumps({"generated_at": "x", "bad_ohlc": 0, "dup_ts": 0, "missing_day_session": [td[3]],
                                  "jump_1min_gt3pct": [[td[23], "day", td[23] + " 09:00:00"]],
                                  "rolls_outside_settlement_window": [], "short_day_session": {},
                                  "us": {"TSM": {"last": td[-1], "dup_dates": 0, "bad_close": 0, "gaps_gt5days": []}}}))
        script = str(Path(ft.__file__))
        r = subprocess.run([sys.executable, script, "--start", td[21], "--end", td[25], "--data", str(tmpd),
                            "--out", str(tmpd / "o"), "--report", str(rp)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert "不是最終測試" in r.stdout and f"{td[23]} day {td[23]} 09:00:00（有交易）" in r.stdout, r.stdout
        assert (tmpd / "o" / f"summary_{td[21]}_{td[25]}.md").exists()


def test_holiday_table_matches_rules():
    """休市表與規則算出的 NYSE 休市日一致（2025-01-09 國葬另列）。"""
    import datetime as dtm
    from dateutil.easter import easter

    def nth(y, m, wd, n):
        d = dtm.date(y, m, 1)
        d += dtm.timedelta(days=(wd - d.weekday()) % 7)
        return d + dtm.timedelta(weeks=n - 1)

    def last(y, m, wd):
        d = dtm.date(y, m + 1, 1) - dtm.timedelta(days=1)
        return d - dtm.timedelta(days=(d.weekday() - wd) % 7)

    def obs(d, newyear=False):
        if d.weekday() == 5:
            return None if newyear else d - dtm.timedelta(days=1)
        return d + dtm.timedelta(days=1) if d.weekday() == 6 else d
    want = {"2025-01-09"}
    for y in range(2023, 2028):
        ds = [obs(dtm.date(y, 1, 1), True), nth(y, 1, 0, 3), nth(y, 2, 0, 3), easter(y) - dtm.timedelta(days=2),
              last(y, 5, 0), obs(dtm.date(y, 6, 19)), obs(dtm.date(y, 7, 4)), nth(y, 9, 0, 1), nth(y, 11, 3, 4),
              obs(dtm.date(y, 12, 25))]
        want |= {d.isoformat() for d in ds if d}
    assert want == ft.NYSE_HOLIDAYS, (want ^ ft.NYSE_HOLIDAYS)


def test_issue_days_not_traded():
    td = tdays(24)
    b, us = build_case(td, {21: 3.0, 22: 3.0, 23: 3.0}, {21: 10000, 22: 10000, 23: 10000})
    b = b[~((b.trade_date == td[21]) & (b.ts.dt.strftime("%H:%M") == "08:45"))]   # 21 缺 08:45
    b = b[~((b.trade_date == td[22]) & (b.ts.dt.strftime("%H:%M") >= "12:30"))]   # 22 只到 12:29（仍有 225 根）
    days, _ = ft.load_days(b, td)
    sk = {}
    tr = ft.evaluate(days, ft.us_table(us), td[21], td[23], "tree", sk)
    assert tr.empty, list(tr.date)            # 21、22 自身有問題；23 的前一天只到 12:29，前收不可靠
    assert set(sk) == {td[21], td[22], td[23]} and "前收不可靠" in sk[td[23]]


def test_calendar_bounds():
    for d in ("2022-12-30", "2028-01-03"):
        try:
            ft.us_sessions(d)
        except SystemExit:
            continue
        raise AssertionError(d)


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok", k)
