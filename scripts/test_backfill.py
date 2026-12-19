"""backfill_market_data 離線測試（不連網）：python3 scripts/test_backfill.py"""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import backfill_market_data as bf  # noqa: E402

TD = ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]


def tick(ts, price, vol=1, contract="202612"):
    return dict(date=ts, contract_date=contract, price=price, volume=vol)


def test_sessions_and_attribution():
    rows = [tick("2026-12-17 08:45:05", 100), tick("2026-12-17 08:45:40", 102), tick("2026-12-17 13:44:59", 101),
            tick("2026-12-17 15:00:10", 103), tick("2026-12-17 23:59:00", 104), tick("2026-12-18 04:59:00", 105),
            tick("2026-12-17 14:00:00", 999),  # 盤後時段外，應丟掉
            tick("2026-12-17 08:46:00", 50, 1, "202612/202701")]  # 價差單，應丟掉
    b = bf.ticks_to_bars(rows, "2026-12-17", TD)
    day = b[b.session == "day"]; night = b[b.session == "night"]
    assert set(day.trade_date) == {"2026-12-17"}, day
    assert set(night.trade_date) == {"2026-12-18"}, night  # 12/17 15:00 起的夜盤歸 12/18
    assert len(night) == 3 and night.close.iloc[-1] == 105
    first = day.iloc[0]
    assert (first.open, first.high, first.low, first.close) == (100, 102, 100, 102)
    assert 999 not in b.close.values and 50 not in b.close.values


def test_friday_night_goes_to_monday():
    rows = [tick("2026-12-18 15:01:00", 100), tick("2026-12-19 02:00:00", 101)]
    b = bf.ticks_to_bars(rows, "2026-12-18", TD)
    assert set(b.trade_date) == {"2026-12-21"}


def test_near_month_by_volume():
    rows = [tick("2026-12-17 09:00:00", 100, 5, "202612"), tick("2026-12-17 09:00:30", 200, 50, "202701")]
    b = bf.pick_near(bf.ticks_to_bars(rows, "2026-12-17", TD))
    assert set(b.contract) == {"202701"} and b.close.iloc[0] == 200


def test_validate_flags_and_daily_match():
    rows = [tick(f"2026-12-17 {h:02d}:{m:02d}:00", 100 + m % 3) for h in range(8, 14) for m in range(60)
            if "08:45" <= f"{h:02d}:{m:02d}" <= "13:44"]
    rows += [tick("2026-12-17 15:00:00", 100), tick("2026-12-18 04:59:00", 200)]  # 夜盤
    b = bf.ticks_to_bars(rows, "2026-12-17", TD)
    d = b[b.session == "day"]
    daily = pd.DataFrame([dict(date="2026-12-17", futures_id="MTX", contract_date="202612", trading_session="position",
                               open=d.open.iloc[0], max=d.high.max(), min=d.low.min(), close=d.close.iloc[-1]),
                          dict(date="2026-12-18", futures_id="MTX", contract_date="202612", trading_session="after_market",
                               open=100, max=200, min=100, close=200)])
    rep = bf.validate(b, daily, TD)
    assert rep["ohlc_vs_daily"]["day"]["exact"] == 1
    assert rep["ohlc_vs_daily"]["night"]["exact"] == 1
    assert rep["night_attribution_check"]["verdict"].endswith("次一交易日")
    assert len(rep["jump_1min_gt3pct"]) == 1  # 夜盤 100->200 在同一 session 相鄰兩根，應被標出


def test_jump_flag():
    rows = [tick("2026-12-17 09:00:00", 100), tick("2026-12-17 09:01:00", 110)]
    rep = bf.validate(bf.ticks_to_bars(rows, "2026-12-17", TD), None, TD)
    assert len(rep["jump_1min_gt3pct"]) == 1
    assert "2026-12-15" in rep["missing_day_session"]


def test_token_in_header_not_url():
    seen = {}

    class R:
        def json(self):
            return {"status": 200, "data": [{"x": 1}]}

    def getter(url, params=None, headers=None, timeout=None):
        seen.update(url=url, params=params, headers=headers)
        return R()

    out = bf.api_get({"dataset": "X"}, "SECRET123", getter=getter)
    assert out == [{"x": 1}]
    assert "SECRET123" not in seen["url"] and "SECRET123" not in str(seen["params"])
    assert seen["headers"]["Authorization"] == "Bearer SECRET123"


def test_no_order_code():
    src = (Path(__file__).parent / "backfill_market_data.py").read_text().lower()
    for bad in ("place_order", "fubon", "shioaji", "send_order"):
        assert bad not in src


def test_night_split_across_fetches_keeps_one_contract():
    # 同一晚被兩次抓取切成兩半，且兩半各自的量最大合約不同：合併後只能留一個合約
    a = bf.ticks_to_bars([tick("2026-12-17 23:00:00", 100, 10, "202612"), tick("2026-12-17 23:01:00", 300, 1, "202701")], "2026-12-17", TD)
    b = bf.ticks_to_bars([tick("2026-12-18 01:00:00", 101, 2, "202612"), tick("2026-12-18 01:01:00", 301, 5, "202701")], "2026-12-18", TD)
    m = bf.pick_near(pd.concat([a, b], ignore_index=True))
    n = m[m.session == "night"]
    assert set(n.contract) == {"202612"} and set(n.trade_date) == {"2026-12-18"} and len(n) == 2


def test_0500_tick_kept_and_missing_timestamp_raises():
    b = bf.ticks_to_bars([tick("2026-12-18 05:00:00", 105)], "2026-12-18", TD)
    assert len(b) == 1 and b.session.iloc[0] == "night" and b.trade_date.iloc[0] == "2026-12-18"
    try:
        bf.ticks_to_bars([dict(date="2026-12-17", time="150000", contract_date="202612", price=1, volume=1)], "2026-12-17", TD)
    except ValueError:
        pass
    else:
        raise AssertionError("缺時間戳應停下")


def test_norm_time_fractional():
    assert bf.norm_time("08:45:00.123") == "08:45:00"
    assert bf.norm_time("2026-12-17 08:45:00") == "08:45:00"
    assert bf.norm_time("84500") == "08:45:00"


def test_fetch_dates_adds_saturday():
    d = bf.fetch_dates(["2026-12-17", "2026-12-18", "2026-12-21"])
    assert "2026-12-19" in d and "2026-12-20" not in d


def test_conflicting_duplicates_raise():
    a = bf.ticks_to_bars([tick("2026-12-17 09:00:00", 100)], "2026-12-17", TD)
    b = a.copy(); b["close"] = 999
    try:
        bf.pick_near(pd.concat([a, b]))
    except ValueError:
        pass
    else:
        raise AssertionError("矛盾的重複列應停下")
    assert len(bf.pick_near(pd.concat([a, a]))) == 1


def test_roll_window():
    days = ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19"]
    rows = [tick("2026-11-16 09:00:00", 100, 1, "202611"), tick("2026-11-17 09:00:00", 100, 1, "202612"),
            tick("2026-11-18 09:00:00", 100, 1, "202612"), tick("2026-11-19 09:00:00", 100, 1, "202612")]
    b = pd.concat([bf.ticks_to_bars([r], r["date"][:10], days) for r in rows], ignore_index=True)
    rep = bf.validate(bf.pick_near(b), None, days)
    assert len(rep["rolls"]) == 1 and rep["rolls_outside_settlement_window"] == []  # 11/18 結算前一天換月屬正常


def test_fetch_end_to_end(tmp=None):
    import os, tempfile
    tmp = Path(tempfile.mkdtemp())
    bf.OUT, bf.CACHE, bf.REPORT = tmp / "bf", tmp / "bf" / "tick_cache", tmp / "rep"
    os.environ["FINMIND_TOKEN"] = "T"
    calls = []

    class R:
        def __init__(self, data): self.data = data
        def json(self): return {"status": 200, "data": self.data}

    def getter(url, params=None, headers=None, timeout=None):
        calls.append(params["dataset"])
        if params["dataset"] == "TaiwanFuturesDaily":
            return R([dict(date=d, futures_id="MTX", contract_date="202612", trading_session="position",
                           open=100, max=101, min=100, close=101) for d in TD if params["start_date"] <= d <= params["end_date"]])
        if params["dataset"] == "TaiwanFuturesTick":
            d = params["start_date"]
            if d not in TD:
                return R([])  # 週六只會有凌晨夜盤，這裡模擬沒有
            return R([tick(f"{d} 08:45:00", 100), tick(f"{d} 13:44:00", 101)])
        return R([])

    bf.START = __import__("datetime").date(2026, 12, 1)
    bf.fetch(getter=getter)
    bars = pd.read_parquet(bf.OUT / "mtx_bars.parquet")
    tdays = pd.read_parquet(bf.OUT / "trading_days.parquet")["date"].tolist()
    assert tdays and set(bars.trade_date) == set(tdays) and (bars.session == "day").all()
    bf.run_validate()
    assert (bf.REPORT / "report.md").exists()
    assert "TaiwanFuturesTick" in calls and "TaiwanOptionInstitutionalInvestors" in calls


if __name__ == "__main__":
    fns = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for f in fns:
        f()
        print("ok", f.__name__)
    print(f"{len(fns)} 項全過")
