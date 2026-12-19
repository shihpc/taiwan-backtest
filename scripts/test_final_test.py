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
    import pandas as pd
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
    u = us_df([("TSM", "2026-08-19", 100), ("TSM", "2026-08-20", 102), ("TSM", "2026-08-21", 90),
               ("^GSPC", "2026-08-19", 1), ("^GSPC", "2026-08-20", 1), ("^GSPC", "2026-08-21", 1)])
    t, cal = ft.us_table(u)
    a, ad, issue = ft.adr_for(t, cal, "2026-08-21")  # D 當天的美股收盤不能用
    assert ad == "2026-08-20" and abs(a - 2.0) < 1e-9 and issue is None
    # TSM 缺 8/20 → 不能退回用 8/19
    u2 = us_df([("TSM", "2026-08-18", 100), ("TSM", "2026-08-19", 101), ("^GSPC", "2026-08-18", 1),
                ("^GSPC", "2026-08-19", 1), ("^GSPC", "2026-08-20", 1)])
    t2, cal2 = ft.us_table(u2)
    a, ad, issue = ft.adr_for(t2, cal2, "2026-08-21")
    assert issue and a != a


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
    t = pd.DataFrame(dict(entry=[10000.0], gross_pts=[5.04]))  # 每筆 +0.00004%，四捨五入會變 0
    assert ft.verdict(ft.stats(t, 5), ft.stats(t, 10))["5 點成本每筆期望值 > 0"]


def test_entry_and_exit_tree():
    td = tdays(26)
    days, _ = ft.load_days(mk_bars(td), td)
    for d in days:
        d["or30r"] = 0.1  # 都不是大震盪日
    # 調整第 21~25 天開盤做出不同跳空
    def setopen(i, px):
        d = [x for x in days if x["date"] == td[i]][0]
        d["o"] = d["o"].copy(); d["o"][0] = px
    setopen(21, 10000)          # ADR -1.5%、跳空 0 → 占比 0 → 進場（做多）
    setopen(22, 9950)           # ADR -1.5%、跳空 -0.5% → 占比 0.333 → 不做
    setopen(23, 10000)          # ADR +2.5% → 進場（做空），ADR<4 且非大震盪 → 09:15 後取消停利
    setopen(24, 10000)          # ADR +4.5% → 進場，保留停利
    setopen(25, 10000)          # ADR +0.8% → 不做
    import pandas as pd
    cal_days = {21: -1.5, 22: -1.5, 23: 2.5, 24: 4.5, 25: 0.8}
    rows = []
    px = 100.0
    for i in range(18, 26):
        prev_us = (pd.Timestamp(td[i]) - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        rows.append(("TSM", prev_us, None)); rows.append(("^GSPC", prev_us, 1))
    us_rows = []
    for k, (sid, d, c) in enumerate(rows):
        us_rows.append((sid, d, c))
    # 依序給 TSM 收盤，讓每個 D 的前一美股日報酬等於設定值
    tsm = [r for r in us_rows if r[0] == "TSM"]
    closes = [100.0]
    for i in range(19, 26):
        closes.append(closes[-1] * (1 + cal_days.get(i, 0.0) / 100))
    fixed = [("TSM", tsm[j][1], closes[j]) for j in range(len(tsm))] + [r for r in us_rows if r[0] == "^GSPC"]
    t, cal = ft.us_table(us_df(fixed))
    tree = ft.evaluate(days, t, cal, td[21], td[25], "tree")
    assert list(tree.date) == [td[21], td[23], td[24]], list(tree.date)
    assert list(tree.side) == [1, -1, -1]
    assert list(tree.keep_target) == [False, False, True]
    simple = ft.evaluate(days, t, cal, td[21], td[25], "simple")
    assert list(simple.date) == [td[23], td[24]] and simple.keep_target.all()


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok", k)
