#!/usr/bin/env python3
"""CP2 影子紀錄離線測試（合成逐筆、假 FinMind，不連網）。python3 paper/test_cp2_shadow.py"""
import datetime as dt
import hashlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import cp2_shadow as m  # noqa: E402

TPE = m.TPE


def tk(date, pairs, contract="202701", vol=1):
    return [dict(date=f"{date} {t}", contract_date=contract, price=p, volume=vol) for t, p in pairs]


def base(date, level, tail, contract="202701"):
    """一天的逐筆：08:45 開在 level、13:30 一筆，尾盤照 tail（(時間, 價) 清單）。"""
    return tk(date, [("08:45:00", level), ("13:30:00", level)] + list(tail), contract)


def prev_row(date="2026-12-24", close=10000.0, close_t="13:44:58", contract="202701", status="取 P 用"):
    return dict(date=date, contract=contract, close=str(close), close_t=close_t, status=status)


UP_TAIL = [("13:38:10", 10140), ("13:38:59", 10150), ("13:39:00", 10152), ("13:39:03", 10155), ("13:41:00", 10160),
           ("13:44:00", 10170), ("13:44:02", 10172), ("13:44:59", 10190)]


def ev(date, rows, prev=None):
    return m.evaluate(date, m.day_ticks(rows), prev if prev is not None else prev_row(), True)


def test_day_ticks_picks_main_contract_and_day_session():
    rows = (tk("2026-12-28", [("08:45:00", 100), ("13:44:59", 101)], "202701", vol=5)
            + tk("2026-12-28", [("08:45:00", 200), ("13:44:59", 201)], "202702", vol=1)
            + tk("2026-12-28", [("09:00:00", 1)], "202701/202702", vol=999)       # 價差單
            + tk("2026-12-28", [("13:45:00", 150), ("15:00:00", 160), ("04:59:00", 170)], "202701", vol=999))
    c, t, px = m.day_ticks(rows)
    assert c == "202701" and t == ["08:45:00", "13:44:59"] and px == [100.0, 101.0]
    assert m.day_ticks(tk("2026-12-28", [("15:00:00", 1)])) is None
    try:
        m.day_ticks([dict(date="2026-12-28", contract_date="202701", price=1, volume=1)])
        raise AssertionError("缺時間戳應該停下")
    except ValueError:
        pass


def test_same_second_keeps_source_order():
    rows = tk("2026-12-28", [("13:39:00", 1), ("13:39:00", 2), ("13:38:59", 9), ("13:39:00", 3)])
    _, t, px = m.day_ticks(rows)
    assert px == [9.0, 1.0, 2.0, 3.0]


def test_first_at_and_last_in_minute():
    t = ["13:38:10", "13:38:59", "13:39:00", "13:39:03", "13:40:00"]
    assert m.first_at(t, "13:39:00") == 2 and m.first_at(t, "13:39:02") == 3
    assert m.first_at(t, "13:39:04") is None          # 下一筆已經是 13:40，不算
    assert m.last_in_minute(t, "13:38") == 1 and m.last_in_minute(t, "13:39") == 3
    assert m.last_in_minute(t, "13:41") is None and m.last_in_minute(t, "13:37") is None
    assert m.first_at([], "13:39:00") is None and m.last_in_minute([], "13:38") is None


def test_long_trade_prices():
    day, tr = ev("2026-12-28", base("2026-12-28", 10100, UP_TAIL))
    assert day["status"] == "交易" and abs(day["R"] - 1.5) < 1e-9
    assert day["sig_px"] == 10150 and day["px_1339"] == 10152 and day["px_1344"] == 10170 and day["close"] == 10190
    assert tr["d"] == 1 and tr["P"] == 10000 and tr["entry"] == 10152 and tr["entry_t"] == "13:39:00"
    assert tr["exit"] == 10170 and tr["exit_t"] == "13:44:00" and tr["why"] == "時間" and tr["pts"] == 18
    assert tr["entry_dl"] == 10155 and tr["exit_dl"] == 10172 and tr["pts_dl"] == 17


def test_short_trade_and_signal_from_1338_only():
    tail = [("13:38:30", 9850), ("13:39:00", 9848), ("13:44:00", 9830), ("13:44:30", 9900)]
    day, tr = ev("2026-12-28", base("2026-12-28", 9900, tail))
    assert tr["d"] == -1 and tr["pts"] == 18 and tr["why"] == "時間"
    # 13:38 只有 +0.5%，13:39 之後才大漲 → 不做
    tail = [("13:38:30", 10050), ("13:39:00", 10300), ("13:44:00", 10400)]
    day, tr = ev("2026-12-28", base("2026-12-28", 10000, tail))
    assert tr is None and day["status"] == "無訊號"


def test_threshold_and_limit():
    def one(px):
        return ev("2026-12-28", base("2026-12-28", 10000, [("13:38:30", px), ("13:39:00", px), ("13:44:00", px)]))
    assert one(10099)[0]["status"] == "無訊號" and one(10100)[1] is not None and one(9900)[1] is not None
    assert one(10900)[0]["status"] == "排除：接近漲跌停" and one(9090)[0]["status"] == "排除：接近漲跌停"
    assert one(10890)[1] is not None


def test_stop_tick_level():
    # 進多 10152，停損 10131.696；13:41 成交 10125 → 以 10125 出場（比停損價差）
    tail = [("13:38:59", 10150), ("13:39:00", 10152), ("13:41:00", 10125), ("13:42:00", 10300), ("13:44:00", 10300)]
    _, tr = ev("2026-12-28", base("2026-12-28", 10100, tail))
    assert tr["why"] == "停損" and tr["exit"] == 10125 and tr["exit_t"] == "13:41:00" and tr["pts"] == -27
    # 空單停損
    tail = [("13:38:59", 9850), ("13:39:00", 9850), ("13:40:00", 9870), ("13:44:00", 9800)]
    _, tr = ev("2026-12-28", base("2026-12-28", 9900, tail))
    assert tr["d"] == -1 and tr["why"] == "停損" and tr["exit"] == 9870 and tr["pts"] == -20
    # 出場那一筆本身低於停損：算時間出場（已經是出場價）
    tail = [("13:38:59", 10150), ("13:39:00", 10152), ("13:44:00", 10100)]
    _, tr = ev("2026-12-28", base("2026-12-28", 10100, tail))
    assert tr["why"] == "時間" and tr["exit"] == 10100 and tr["pts"] == -52
    # 剛好碰到停損價不到（10132 > 10131.696）不出場
    tail = [("13:38:59", 10150), ("13:39:00", 10152), ("13:40:00", 10132), ("13:44:00", 10160)]
    _, tr = ev("2026-12-28", base("2026-12-28", 10100, tail))
    assert tr["why"] == "時間" and tr["pts"] == 8


def test_stop_exactly_at_price_and_float_edges():
    # 進多 10000，停損剛好 9980；成交 9980 就出場。進空 10000，停損 10020；成交 10020 就出場。
    tail = [("13:38:59", 10000), ("13:39:00", 10000), ("13:40:00", 9980), ("13:44:00", 10050)]
    _, tr = ev("2026-12-28", base("2026-12-28", 9990, tail), prev_row(close=9900.0))
    assert tr["d"] == 1 and tr["why"] == "停損" and tr["exit"] == 9980
    tail = [("13:38:59", 10000), ("13:39:00", 10000), ("13:40:00", 10020), ("13:44:00", 9950)]
    _, tr = ev("2026-12-28", base("2026-12-28", 10010, tail), prev_row(close=10110.0))
    assert tr["d"] == -1 and tr["why"] == "停損" and tr["exit"] == 10020
    tail = [("13:38:59", 10000), ("13:39:00", 10000), ("13:40:00", 10019), ("13:44:00", 9950)]
    _, tr = ev("2026-12-28", base("2026-12-28", 10010, tail), prev_row(close=10110.0))
    assert tr["why"] == "時間" and tr["pts"] == 50
    # 剛好 −9.00%（浮點算出來是 −8.999…）也要排除；剛好 ±1.00% 要做
    def one(px):
        return ev("2026-12-28", base("2026-12-28", 10000, [("13:38:30", px), ("13:39:00", px), ("13:44:00", px)]))
    assert one(9100)[0]["status"] == "排除：接近漲跌停" and one(9101)[1] is not None
    assert one(10100)[1] is not None and one(9900)[1] is not None and one(9901)[1] is None


def test_contract_by_volume_quantity_field_and_date_filter():
    rows = (tk("2026-12-28", [("09:00:00", 100)], "202701", vol=100)
            + tk("2026-12-28", [("09:00:00", 200), ("09:01:00", 201), ("09:02:00", 202)], "202702", vol=1))
    assert m.day_ticks(rows)[0] == "202701"                       # 看成交量，不是筆數
    q = [dict(date="2026-12-28 09:00:00", contract_date="202701", price=1, quantity=1),
         dict(date="2026-12-28 09:00:00", contract_date="202702", price=2, quantity=5)]
    assert m.day_ticks(q)[0] == "202702"                          # FinMind 有時叫 quantity
    mixed = tk("2026-12-28", [("09:00:00", 100)]) + tk("2026-12-29", [("09:00:00", 999)], vol=50)
    assert m.day_ticks(mixed, "2026-12-28")[2] == [100.0]         # 別的日期的成交不收
    assert m.day_ticks(mixed, "2026-12-27") is None


def test_delay_missing_leaves_blank():
    tail = [("13:38:59", 10150), ("13:39:00", 10152), ("13:44:00", 10170)]       # :02 之後那一分鐘沒有成交
    _, tr = ev("2026-12-28", base("2026-12-28", 10100, tail))
    assert tr["pts"] == 18 and tr["pts_dl"] == "" and tr["entry_dl"] == ""


def test_exclusions():
    ok = base("2026-12-28", 10100, UP_TAIL)
    assert ev("2026-12-28", ok, prev_row(close_t="13:43:59"))[0]["status"] == "排除：前一日缺 13:44"
    assert ev("2026-12-28", ok, prev_row(contract="202612"))[0]["status"] == "排除：換約"
    assert ev("2026-12-28", ok, prev_row(status="缺資料", close=""))[0]["status"] == "排除：前一日缺資料"
    assert m.evaluate("2026-12-28", m.day_ticks(ok), None, True)[0]["status"] == "排除：前一日缺資料"
    assert m.evaluate("2026-12-28", m.day_ticks(ok), prev_row(), False)[0]["status"] == "排除：前一日缺資料"
    # 2027-01-20 是第三個星期三
    assert m.is_settle("2027-01-20") and not m.is_settle("2027-01-13") and m.is_settle("2026-12-16")
    assert ev("2027-01-20", base("2027-01-20", 10100, UP_TAIL), prev_row(date="2027-01-19"))[0]["status"] == "排除：結算日"
    assert ev("2027-01-21", base("2027-01-21", 10100, UP_TAIL), prev_row(date="2027-01-20"))[0]["status"] == "排除：結算次日"
    for drop in ("13:38", "13:39", "13:44"):
        tail = [x for x in UP_TAIL if not x[0].startswith(drop)]
        d, tr = ev("2026-12-28", base("2026-12-28", 10100, tail))
        assert d["status"] == "排除：缺尾盤成交" and tr is None, drop


# ---------------- 假 FinMind ----------------
class Resp:
    def __init__(self, data):
        self._d = data

    def json(self):
        return {"status": 200, "data": self._d}


def getter_for(daily_dates, ticks, calls=None):
    def g(url, params=None, headers=None, timeout=None):
        assert "token" not in url and headers["Authorization"].startswith("Bearer ")
        if calls is not None:
            calls.append((params["dataset"], params.get("start_date")))
        if params["dataset"] == "TaiwanFuturesDaily":
            rows = [dict(date=d, trading_session="position") for d in daily_dates
                    if params["start_date"] <= d <= params["end_date"]]
            return Resp(rows + [dict(date="2026-12-26", trading_session="after_market")])   # 夜盤列不算交易日
        return Resp(ticks.get(params["start_date"], []))
    return g


def world():
    ticks = {
        "2026-12-24": base("2026-12-24", 10000, [("13:44:58", 10000)]),
        "2026-12-25": base("2026-12-25", 10100, UP_TAIL),                                   # 多 +18
        "2026-12-28": base("2026-12-28", 10190, [("13:38:30", 10200), ("13:39:00", 10200), ("13:44:00", 10200), ("13:44:59", 10200)]),  # 無訊號
        "2026-12-29": base("2026-12-29", 10050, [("13:38:30", 10050), ("13:39:00", 10049), ("13:39:05", 10048),
                                                 ("13:44:00", 10060), ("13:44:05", 10061), ("13:44:59", 10080)]),  # 空 −11
    }
    return ["2026-12-23", "2026-12-24", "2026-12-25", "2026-12-28", "2026-12-29"], ticks


def at(s):
    return dt.datetime.fromisoformat(s).replace(tzinfo=TPE)


def with_dir(fn):
    with tempfile.TemporaryDirectory() as td:
        old = os.environ.get("CP2_DIR")
        os.environ["CP2_DIR"] = td
        try:
            fn(Path(td))
        finally:
            if old is None:
                os.environ.pop("CP2_DIR")
            else:
                os.environ["CP2_DIR"] = old


def test_run_end_to_end_idempotent():
    def body(td):
        days, ticks = world()
        calls = []
        md = m.run(now=at("2026-12-29 23:20"), getter=getter_for(days, ticks, calls), token="x", cal=None)
        drows, lrows = m.read_csv(td / "cp2_days.csv"), m.read_csv(td / "cp2_ledger.csv")
        assert [r["date"] for r in drows] == ["2026-12-24", "2026-12-25", "2026-12-28", "2026-12-29"]
        assert [r["status"] for r in drows] == ["取 P 用", "交易", "無訊號", "交易"]
        assert [(r["date"], r["d"], float(r["pts"])) for r in lrows] == [("2026-12-25", "1", 18.0), ("2026-12-29", "-1", -11.0)]
        assert float(lrows[1]["P"]) == 10200 and float(lrows[1]["pts_dl"]) == -13.0
        assert "累積中" in md and "目前 2 筆" in md and (td / "cp2_summary.md").exists()
        assert ("TaiwanFuturesTick", "2026-12-23") not in calls            # 只抓取 P 那天與之後
        # 重跑：不重抓已記的日子、不增加列
        calls.clear()
        m.run(now=at("2026-12-30 09:00"), getter=getter_for(days, ticks, calls), token="x", cal=None)
        assert [c for c in calls if c[0] == "TaiwanFuturesTick"] == []
        assert len(m.read_csv(td / "cp2_days.csv")) == 4 and len(m.read_csv(td / "cp2_ledger.csv")) == 2
    with_dir(body)


def test_run_waits_for_close_and_for_ticks():
    def body(td):
        days, ticks = world()
        # 12/25 當天 13:50：日盤還沒過 15:00 → 只記取 P 那天
        m.run(now=at("2026-12-25 13:50"), getter=getter_for(days[:3], ticks), token="x", cal=None)
        assert [r["date"] for r in m.read_csv(td / "cp2_days.csv")] == ["2026-12-24"]
        # 12/28 的逐筆還沒發布 → 停在 12/28，12/29 也不先記
        late = {k: v for k, v in ticks.items() if k != "2026-12-28"}
        m.run(now=at("2026-12-29 23:20"), getter=getter_for(days, late), token="x", cal=None)
        assert [r["date"] for r in m.read_csv(td / "cp2_days.csv")] == ["2026-12-24", "2026-12-25"]
        # 之後補上 → 依序補齊
        m.run(now=at("2026-12-30 23:20"), getter=getter_for(days, ticks), token="x", cal=None)
        assert [r["status"] for r in m.read_csv(td / "cp2_days.csv")] == ["取 P 用", "交易", "無訊號", "交易"]
    with_dir(body)


def test_run_stale_day_marked_missing_and_next_day_excluded():
    def body(td):
        days, ticks = world()
        late = {k: v for k, v in ticks.items() if k != "2026-12-28"}
        m.run(now=at("2027-01-06 23:20"), getter=getter_for(days, late), token="x", cal=None)     # 12/28 已超過 7 天
        rows = m.read_csv(td / "cp2_days.csv")
        assert [r["status"] for r in rows] == ["取 P 用", "交易", "缺資料", "排除：前一日缺資料"]
        assert len(m.read_csv(td / "cp2_ledger.csv")) == 1
    with_dir(body)


def test_stale_boundary_and_partial_ticks():
    def body(td):
        days, ticks = world()
        late = {k: v for k, v in ticks.items() if k != "2026-12-28"}
        m.run(now=at("2027-01-04 23:20"), getter=getter_for(days, late), token="x", cal=None)   # 剛好 7 天：還不算過期
        assert [r["date"] for r in m.read_csv(td / "cp2_days.csv")] == ["2026-12-24", "2026-12-25"]
        m.run(now=at("2027-01-05 23:20"), getter=getter_for(days, late), token="x", cal=None)   # 第 8 天：記缺資料
        assert [r["status"] for r in m.read_csv(td / "cp2_days.csv")][2] == "缺資料"
    with_dir(body)

    def body2(td):
        days, ticks = world()
        part = dict(ticks)
        part["2026-12-28"] = tk("2026-12-28", [("08:45:00", 10190), ("11:00:00", 10200)])       # 只到上午
        m.run(now=at("2026-12-29 23:20"), getter=getter_for(days, part), token="x", cal=None)
        assert [r["date"] for r in m.read_csv(td / "cp2_days.csv")] == ["2026-12-24", "2026-12-25"]   # 停在 12/28
        m.run(now=at("2026-12-30 23:20"), getter=getter_for(days, ticks), token="x", cal=None)  # 補齊後照常
        assert [r["status"] for r in m.read_csv(td / "cp2_days.csv")] == ["取 P 用", "交易", "無訊號", "交易"]
    with_dir(body2)

    def body3(td):
        days, ticks = world()
        part = dict(ticks)
        part["2026-12-28"] = tk("2026-12-28", [("08:45:00", 10190), ("11:00:00", 10200)])
        m.run(now=at("2027-01-06 23:20"), getter=getter_for(days, part), token="x", cal=None)   # 超過 7 天仍只到上午 → 照實記
        assert [r["status"] for r in m.read_csv(td / "cp2_days.csv")] == ["取 P 用", "交易", "排除：缺尾盤成交", "排除：前一日缺 13:44"]
    with_dir(body3)


class Cal:
    def __init__(self, closed):
        self.closed = set(closed)

    def is_holiday(self, d):
        return d in self.closed


def test_gap_in_trading_day_list():
    assert m.missing_between("2026-12-25", "2026-12-28", None) == []                 # 只隔週末
    assert m.missing_between("2026-12-25", "2026-12-29", None) == ["2026-12-28"]
    assert m.missing_between("2026-12-25", "2026-12-29", Cal(["2026-12-28"])) == []  # 12/28 休市

    def body(td):
        days, ticks = world()
        gap = [d for d in days if d != "2026-12-28"]                 # 交易日清單漏了 12/28
        m.run(now=at("2026-12-29 23:20"), getter=getter_for(gap, ticks), token="x", cal=None)
        rows = m.read_csv(td / "cp2_days.csv")
        assert [(r["date"], r["status"]) for r in rows][-1] == ("2026-12-29", "排除：前一日缺資料")
        assert len(m.read_csv(td / "cp2_ledger.csv")) == 1           # 不拿 12/25 的收盤當 12/29 的 P
        m.run(now=at("2026-12-30 23:20"), getter=getter_for(days, ticks), token="x", cal=None)   # 12/28 後來才出現
        assert [r["date"] for r in m.read_csv(td / "cp2_days.csv")] == ["2026-12-24", "2026-12-25", "2026-12-29"]
    with_dir(body)

    def body2(td):
        days, ticks = world()
        gap = [d for d in days if d != "2026-12-28"]
        m.run(now=at("2026-12-29 23:20"), getter=getter_for(gap, ticks), token="x", cal=Cal(["2026-12-28"]))
        rows = m.read_csv(td / "cp2_days.csv")
        assert rows[-1]["status"] in ("交易", "無訊號") and float(rows[-1]["R"]) < 0   # 12/28 真的休市 → 用 12/25 收盤
    with_dir(body2)


def test_crash_between_ledger_and_days_no_loss_no_duplicate():
    def body(td):
        days, ticks = world()
        real = m.append_csv

        def boom(path, cols, row):
            if path.name == "cp2_days.csv" and row.get("date") == "2026-12-25":
                raise OSError("disk full")
            real(path, cols, row)
        m.append_csv = boom
        try:
            try:
                m.run(now=at("2026-12-29 23:20"), getter=getter_for(days, ticks), token="x", cal=None)
                raise AssertionError("應該中斷")
            except OSError:
                pass
        finally:
            m.append_csv = real
        assert len(m.read_csv(td / "cp2_ledger.csv")) == 1 and len(m.read_csv(td / "cp2_days.csv")) == 1
        m.run(now=at("2026-12-29 23:25"), getter=getter_for(days, ticks), token="x", cal=None)
        assert [r["date"] for r in m.read_csv(td / "cp2_ledger.csv")] == ["2026-12-25", "2026-12-29"]   # 不重複、不遺漏
        assert [r["status"] for r in m.read_csv(td / "cp2_days.csv")] == ["取 P 用", "交易", "無訊號", "交易"]
        # 反過來：當日紀錄說有交易、交易帳卻沒有 → 停下不寫
        (td / "cp2_ledger.csv").write_text(",".join(m.LEDGER_COLS) + "\n", encoding="utf-8")
        try:
            m.run(now=at("2026-12-30 23:20"), getter=getter_for(days, ticks), token="x", cal=None)
            raise AssertionError("應該停下")
        except SystemExit as e:
            assert "帳冊不一致" in str(e)
    with_dir(body)


def test_settlement_day_not_stalled_and_fetch_passes_date():
    def body(td):
        # 取 P＝01/18；01/19 正常；01/20 結算日近月只到 13:29 → 不能卡住，要直接記為結算日；01/21 結算次日
        ticks = {
            "2027-01-18": base("2027-01-18", 10000, [("13:44:58", 10000)]),
            "2027-01-19": base("2027-01-19", 10100, UP_TAIL) + tk("2027-01-18", [("13:38:59", 5000)], vol=9999),  # 夾了別天的成交
            "2027-01-20": tk("2027-01-20", [("08:45:00", 10190), ("13:29:59", 10200)]),
            "2027-01-21": base("2027-01-21", 10300, UP_TAIL, contract="202702"),
        }
        days = ["2027-01-18", "2027-01-19", "2027-01-20", "2027-01-21"]
        old = m.FWD_START
        m.FWD_START = "2027-01-19"
        try:
            m.run(now=at("2027-01-21 23:20"), getter=getter_for(days, ticks), token="x", cal=None)
        finally:
            m.FWD_START = old
        rows = m.read_csv(td / "cp2_days.csv")
        assert [r["status"] for r in rows] == ["取 P 用", "交易", "排除：結算日", "排除：結算次日"], rows
        assert float(rows[1]["sig_px"]) == 10150                       # 沒被 01/18 那筆 5000 污染
    with_dir(body)


def test_empty_file_gets_header_and_orphan_ledger_row_not_counted():
    def body(td):
        days, ticks = world()
        (td / "cp2_days.csv").write_text("", encoding="utf-8")          # 建檔時當掉留下的空檔
        m.run(now=at("2026-12-29 23:20"), getter=getter_for(days, ticks), token="x", cal=None)
        assert [r["status"] for r in m.read_csv(td / "cp2_days.csv")] == ["取 P 用", "交易", "無訊號", "交易"]
        # 交易帳多一筆、當日紀錄卻是無訊號 → 不算進累計，並在摘要提醒
        m.append_csv(td / "cp2_ledger.csv", m.LEDGER_COLS, dict(date="2026-12-28", d=1, pts=999, pts_dl=999, why="時間", R=1, entry=1, exit=1))
        md = m.report(at("2026-12-29 23:30"))
        assert "目前 2 筆" in md and "2026-12-28" in md and "沒有算進" in md and "+999" not in md
    with_dir(body)


def fake_trades(n, pts, pts_dl=None, start="2026-12-25"):
    d0 = dt.date.fromisoformat(start)
    return [dict(date=str(d0 + dt.timedelta(days=i)), pts=str(pts[i % len(pts)]),
                 pts_dl=str((pts_dl or pts)[i % len(pts_dl or pts)])) for i in range(n)]


def test_judge():
    v, lines = m.judge(fake_trades(29, [30]), "2027-03-01")
    assert v == "累積中" and "29 筆" in lines[0]
    assert m.judge(fake_trades(29, [30]), "2027-07-01")[0] == "不可判定"
    assert m.judge(fake_trades(30, [30, -5]), "2027-03-01")[0] == "通過"
    v, lines = m.judge(fake_trades(30, [20, -6]), "2027-03-01")          # 扣 5 點 +2、扣 10 點 −3 → 第 2 項未過
    assert v == "未通過" and "→ 過" in lines[0] and "未過" in lines[1]
    v, lines = m.judge(fake_trades(30, [100, -5, -5]), "2027-03-01")     # 平均正、勝率 33% → 第 3 項未過
    assert v == "未通過" and "未過" in lines[2] and "→ 過" in lines[1]
    v, lines = m.judge(fake_trades(30, [30], pts_dl=[2]), "2027-03-01")  # 延遲版扣 5 點為負 → 第 4 項未過
    assert v == "未通過" and "未過" in lines[3]
    v, lines = m.judge(fake_trades(30, [30], pts_dl=[""]), "2027-03-01")  # 沒有延遲價 → 第 4 項未過
    assert v == "未通過" and "沒有可用的延遲價" in lines[3]
    # 只看最早的 30 筆；前推起點之前的不算
    tr = fake_trades(30, [30]) + fake_trades(20, [-500], start="2027-03-01")
    assert m.judge(tr, "2027-06-01")[0] == "通過"
    old = fake_trades(40, [30], start="2026-10-01")
    assert m.judge([r for r in old if r["date"] < m.FWD_START], "2027-01-01")[0] == "累積中"


def test_judge_boundaries():
    assert m.judge(fake_trades(30, [5]), "2027-03-01")[0] == "未通過"                 # 扣 5 點剛好 0 → 不算 >0
    v, lines = m.judge(fake_trades(30, [30], pts_dl=[7]), "2027-03-01")              # 延遲版扣 5 點 +2 → 過（成本是 5 不是 10）
    assert v == "通過" and "+2.0" in lines[3]
    assert m.judge(fake_trades(30, [40, 0]), "2027-03-01")[0] == "通過"               # 勝率剛好 50% → 過
    # 期限：只算 2027-06-30（含）以前的交易
    tr = fake_trades(29, [30]) + [dict(date="2027-06-30", pts="30", pts_dl="30")]
    assert m.judge(tr, "2027-07-05")[0] == "通過"
    tr = fake_trades(29, [30]) + [dict(date="2027-07-01", pts="30", pts_dl="30")]
    assert m.judge(tr, "2027-07-05")[0] == "不可判定" and m.judge(tr, "2027-06-30")[0] == "累積中"
    # 同一天重複的列只算一次
    dup = fake_trades(29, [30]) + fake_trades(1, [30])
    assert m.judge(dup, "2027-03-01")[0] == "累積中"


def test_stats_drawdown():
    st = m.stats([15, -5, -5, 25, float("nan")], 5)
    assert st["n"] == 4 and st["tot"] == 10 and st["mdd"] == 20 and st["worst"] == -10 and st["win"] == 50


def test_no_order_code_and_spec_sha():
    src = (Path(__file__).parent / "cp2_shadow.py").read_text(encoding="utf-8")
    for w in ("place_order", "send_order", "fubon_neo", "shioaji", "sdk.login", "requests.post", "subprocess"):
        assert w not in src, w
    assert hashlib.sha256(m.SPEC.read_bytes()).hexdigest() == m.SPEC_SHA


if __name__ == "__main__":
    n = 0
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            n += 1
    print(f"{n} 項測試通過")
