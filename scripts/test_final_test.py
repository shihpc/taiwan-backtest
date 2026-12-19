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


def test_entry_tree():
    import pandas as pd
    base = [(10000, 10010, 9990, 10000)] * 300
    days = []
    for i in range(25):
        dd = day(base, 10000)
        dd["date"] = f"2026-08-{i+1:02d}" if i < 31 else None
        days.append(dd)
    for i, dd in enumerate(days):
        dd["avg_range20"] = 0.002 if i >= 20 else np.nan
        dd["or30r"] = 1.0
    # ADR：第 21 天 −1.5%、跳空占比 0（進場）；第 22 天 +2.5%（進場）；第 23 天 +0.8%（不做）
    adr = pd.Series([-1.5, 2.5, 0.8], index=pd.to_datetime(["2026-08-20", "2026-08-21", "2026-08-22"]))
    t = ft.evaluate(days, adr, "2026-08-21", "2026-08-25", "tree")
    assert list(t.date) == ["2026-08-21", "2026-08-22"], list(t.date)
    assert list(t.side) == [1, -1]
    s = ft.evaluate(days, adr, "2026-08-21", "2026-08-25", "simple")
    assert list(s.date) == ["2026-08-22"]


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok", k)
