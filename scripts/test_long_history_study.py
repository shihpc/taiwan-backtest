"""fetch_mtx_kbar 與 long_history_study 的離線測試（合成資料、假的 FinMind，不連網）。
python3 scripts/test_long_history_study.py"""
import datetime as dt
import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_mtx_kbar as fk  # noqa: E402
import long_history_study as m  # noqa: E402

N, MINS, IX = m.N, m.MINS, m.IX
D = dt.date


# ---------------- 合成資料 ----------------
def weekdays(start: dt.date, n: int, skip_settle: bool = True) -> list[str]:
    """從 start 起 n 個平日；預設跳過結算日與結算次日，讓合成日都可交易。"""
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            tw = dt.date.fromisoformat(m.third_wed(d.year, d.month))
            if not (skip_settle and d in (tw, tw + dt.timedelta(days=1))):
                out.append(d.isoformat())
        d += dt.timedelta(days=1)
    return out


def day_df(date: str, closes=None, vols=None, contract="202401", opens=None, drop=()) -> pd.DataFrame:
    closes = [10000.0] * N if closes is None else list(closes)
    vols = [100.0] * N if vols is None else list(vols)
    o = [closes[0]] + closes[:-1] if opens is None else list(opens)
    df = pd.DataFrame(dict(date=date, hm=MINS, contract=contract, open=o, high=np.maximum(o, closes), low=np.minimum(o, closes),
                           close=closes, volume=vols))
    return df.drop(index=list(drop)) if drop else df


def flat_days(dates, px=10000.0, vol=100.0):
    return [day_df(d, [px] * N, [vol] * N) for d in dates]


def path(*segs):
    out = []
    for k, px in segs:
        out += [px] * k
    assert len(out) == N
    return out


def orb_case(closes, vols=None, opens=None):
    """20 個平靜日（09:14 前在 9990～10010 之間來回、量每分鐘 100）＋測試日。"""
    ds = weekdays(D(2024, 1, 22), 21)
    base = [10000.0] * N
    frames = [day_df(d, base) for d in ds[:20]] + [day_df(ds[20], closes, vols, opens=opens)]
    S = m.build_days(pd.concat(frames), ds)
    return m.orb_trades(S), S


def with_range(*segs):
    """測試日：前 30 根先畫出 9990～10010 的開盤區間，之後照 segs（從第 31 根起）。"""
    head = [10000.0] * 10 + [10010.0] * 10 + [9990.0] * 5 + [10000.0] * 5
    tail = []
    for k, px in segs:
        tail += [px] * k
    assert len(head) + len(tail) == N
    return head + tail


def trades_df(pcts, dates, entry=20000.0):
    return pd.DataFrame(dict(date=dates, y=[d[:4] for d in dates], d=1, entry=entry, pts=np.array(pcts, float) / 100 * entry))


def spread_dates(a: str, b: str, n: int) -> list[str]:
    s, e = dt.date.fromisoformat(a), dt.date.fromisoformat(b)
    step = (e - s).days / max(n - 1, 1)
    return [(s + dt.timedelta(days=int(i * step))).isoformat() for i in range(n)]


# ---------------- 抓資料 ----------------
def krow(d, minute, contract, c, v=10, o=None, h=None, l=None):
    o = c if o is None else o
    return dict(date=d, futures_id="MTX", contract_date=contract, minute=minute, open=o, high=h or max(o, c), low=l or min(o, c), close=c, volume=v)


def test_kbar_day_picks_near_month_and_filters():
    d = "2024-01-02"
    rows = [krow(d, "08:45:00", "202401", 17800, 150), krow(d, "08:46:00", "202401", 17805, 100),
            krow(d, "08:45:00", "202402", 17750, 12), krow(d, "08:45:00", "202401W1", 17801, 9999),
            krow(d, "08:45:00", "202401/202402", 50, 9999), krow(d, "15:00:00", "202401", 17900, 9999),
            krow(d, "13:45:00", "202401", 17820, 5), krow(d, "13:46:00", "202401", 17821, 5),
            krow("2024-01-03", "08:45:00", "202401", 1, 9999)]
    b = fk.kbar_day(rows, d)
    assert list(b.columns) == fk.COLS and list(b.hm) == ["08:45", "08:46", "13:45"] and set(b.contract) == {"202401"}
    assert list(b.close) == [17800, 17805, 17820] and (b.date == d).all()


def test_kbar_day_volume_tie_and_next_month_bigger():
    d = "2024-01-17"
    rows = [krow(d, "08:45:00", "202401", 100, 10), krow(d, "08:45:00", "202402", 101, 10)]
    assert set(fk.kbar_day(rows, d).contract) == {"202401"}          # 量相同取較近月
    rows[1]["volume"] = 11
    assert set(fk.kbar_day(rows, d).contract) == {"202402"}


def test_kbar_day_time_in_date_column_and_errors():
    d = "2024-01-02"
    rows = [dict(date=f"{d} 08:45:00", contract_date="202401", open=1, high=2, low=1, close=2, volume=3)]
    assert list(fk.kbar_day(rows, d).hm) == ["08:45"]
    assert fk.kbar_day([], d).empty
    for bad in ([dict(date=d, contract_date="202401", open=1, high=2, low=1, close=2, volume=3)],      # 沒有時間
                [dict(date=d, minute="08:45:00", contract_date="202401", open=1, close=2, volume=3)],  # 少欄位
                [krow(d, "08:45:00", "202401", 1), krow(d, "08:45:00", "202401", 2)]):                 # 同分鐘重複
        try:
            fk.kbar_day(bad, d)
            raise AssertionError("應該要停下")
        except ValueError:
            pass


class FakeResp:
    def __init__(self, data, status=200, msg=""):
        self._j = {"status": status, "data": data, "msg": msg}

    def json(self):
        return self._j


def full_day_rows(d, contract="202401", n=300):
    """一天 n 根：第一根高 110 低 90，其餘 100；每根量 2。"""
    return [krow(d, hm + ":00", contract, 100, 2, h=110 if i == 0 else None, l=90 if i == 0 else None) for i, hm in enumerate(MINS[:n])]


def make_getter(tdays, calls, empty=(), short=()):
    def getter(url, params=None, headers=None, timeout=None):
        assert headers["Authorization"].startswith("Bearer ") and "token" not in str(params).lower() and "x" * 20 not in str(params)
        calls.append((params["dataset"], params.get("start_date")))
        if params["dataset"] == "TaiwanFuturesDaily":
            s, e = params["start_date"], params["end_date"]
            return FakeResp([dict(date=d, futures_id="MTX", contract_date="202401", open=100, max=110, min=90, close=100,
                                  volume=600, trading_session=sess) for d in tdays if s <= d <= e for sess in ("position", "after_market")])
        d = params["start_date"]
        return FakeResp([] if d in empty else full_day_rows(d, n=100 if d in short else 300))
    return getter


def with_tmp(fn):
    saved = (fk.OUT, fk.CACHE, fk.DAILY, fk.FILE, fk.OKFILE)
    real_sleep = fk.bf.time.sleep
    with tempfile.TemporaryDirectory() as t:
        p = Path(t)
        fk.OUT, fk.CACHE, fk.DAILY, fk.FILE, fk.OKFILE = p, p / "kbar_cache", p / "d.parquet", p / "k.parquet", p / "ok.json"
        os.environ["FINMIND_TOKEN"] = "x" * 20
        fk.bf.time.sleep = lambda s: None
        try:
            fn(p)
        finally:
            fk.OUT, fk.CACHE, fk.DAILY, fk.FILE, fk.OKFILE = saved
            fk.bf.time.sleep = real_sleep


def expect_exit(fn, text=""):
    try:
        fn()
    except SystemExit as e:
        assert text in str(e), str(e)
        return str(e)
    raise AssertionError("應該要停下")


def kcalls(calls):
    return [c[1] for c in calls if c[0] == "TaiwanFuturesKBar"]


def test_norm_hm_formats():
    for raw in ("08:45:00", "8:45:00", "08:45", "084500", "84500", "2024-01-02 08:45:00", "2024-01-02T08:45:00", "084500.0"):
        assert fk.norm_hm(raw) == "08:45", raw
    assert fk.norm_hm("13:44:59") == "13:44"
    for bad in ("", "abc", "0845"):
        try:
            fk.norm_hm(bad)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_kbar_day_tolerates_value_formats_and_filters_other_products():
    d = "2024-01-02"
    rows = [dict(date=d, futures_id="MTX", contract_date=202401.0, minute="8:45:00", open="1", high="2", low="1", close="2", volume="3"),
            dict(date=d, futures_id="MTX", contract_date=202401.0, minute="084600", open=2, high=2, low=2, close=2, volume=1),
            dict(date=d, futures_id="TX", contract_date=202401.0, minute="08:45:00", open=9, high=9, low=9, close=9, volume=999),
            dict(date=d, futures_id="MTX", contract_date=202401.0, minute="08:47:00", open=None, high=2, low=2, close=2, volume=1)]
    b = fk.kbar_day(rows, d)
    assert list(b.hm) == ["08:45", "08:46"] and set(b.contract) == {"202401"} and list(b.close) == [2, 2] and b.volume.sum() == 4
    assert fk.kbar_day([dict(r, futures_id="TX") for r in rows], d).empty
    try:
        fk.kbar_day([dict(date=d, contract_date="202401", when="08:45", open=1, high=1, low=1, close=1, volume=1, minute=None)], d)
        raise AssertionError("應該要停下")
    except ValueError:
        pass
    try:
        fk.kbar_day([dict(foo=1, bar=2)], d)
        raise AssertionError("應該要停下")
    except ValueError as e:
        assert "bar" in str(e) and "foo" in str(e)                  # 印出實際欄位名


def test_fetch_caches_days_skips_recent_and_resumes():
    def run(p):
        tdays = ["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-25", "2024-01-30"]
        calls = []
        got = fk.fetch(getter=make_getter(tdays, calls), sleep=0, today=D(2024, 2, 1))
        assert got == tdays[:3]                                        # 1/25（剛好 7 天前）與 1/30 不抓
        assert kcalls(calls) == ["2024-01-02", "2024-01-04"] + tdays[:3]   # 先試抓最早與最近各一天，再逐日
        assert fk.progress(got) == (3, 3) and not list(fk.CACHE.glob("*.tmp"))
        calls.clear()
        (fk.CACHE / "2024-01-03.parquet").unlink()
        fk.fetch(getter=make_getter(tdays, calls), sleep=0, today=D(2024, 2, 1))
        assert kcalls(calls) == ["2024-01-02", "2024-01-04", "2024-01-03"]   # 只補缺的那天
        bars = fk.consolidate(got)
        assert len(bars) == 900 and set(bars.date) == set(got)
    with_tmp(run)


def test_fetch_probe_stops_fast():
    def run(p):
        tdays = weekdays(D(2024, 1, 2), 8)
        for kw, text in ((dict(empty=(tdays[0],)), "只整理出 0 根"), (dict(short=(tdays[-1],)), "只整理出 100 根")):
            calls = []
            expect_exit(lambda: fk.fetch(getter=make_getter(tdays, calls, **kw), sleep=0, today=D(2024, 3, 1)), text)
            assert len(kcalls(calls)) <= 2 and fk.progress(tdays) == (0, len(tdays))     # 還沒開始逐日抓就停

        def bad(url, params=None, headers=None, timeout=None):
            if params["dataset"] == "TaiwanFuturesKBar":
                return FakeResp([], status=400, msg="dataset not found")
            return make_getter(tdays, [])(url, params=params, headers=headers, timeout=timeout)
        pauses = []
        expect_exit(lambda: fk.fetch(getter=bad, sleep=0, today=D(2024, 3, 1), pause=pauses.append), "試抓")
        assert pauses == []                                            # 試抓失敗不會進入長時間等待
    with_tmp(run)


def test_fetch_does_not_cache_empty_days_and_stops_on_a_run_of_them():
    def run(p):
        tdays = weekdays(D(2024, 1, 2), 12)
        calls = []
        got = fk.fetch(getter=make_getter(tdays, calls, empty=(tdays[3],)), sleep=0, today=D(2024, 3, 1))
        assert fk.progress(got) == (11, 12) and not (fk.CACHE / f"{tdays[3]}.parquet").exists()
        calls.clear()
        fk.fetch(getter=make_getter(tdays, calls), sleep=0, today=D(2024, 3, 1))
        assert tdays[3] in kcalls(calls) and fk.progress(got) == (12, 12)                # 重跑會再試那一天
        for f in fk.CACHE.glob("*.parquet"):
            f.unlink()
        expect_exit(lambda: fk.fetch(getter=make_getter(tdays, [], empty=tuple(tdays[2:7])), sleep=0, today=D(2024, 3, 1)), "連續 5 個交易日")
        assert fk.progress(tdays) == (2, 12)
    with_tmp(run)


def test_consolidate_drops_broken_cache_file():
    def run(p):
        tdays = weekdays(D(2024, 1, 2), 3)
        fk.fetch(getter=make_getter(tdays, []), sleep=0, today=D(2024, 3, 1))
        (fk.CACHE / f"{tdays[1]}.parquet").write_bytes(b"")
        bars = fk.consolidate(tdays)
        assert set(bars.date) == {tdays[0], tdays[2]} and not (fk.CACHE / f"{tdays[1]}.parquet").exists()
    with_tmp(run)


def test_trading_days_use_regular_session_only():
    daily = pd.DataFrame([dict(date="2024-01-02", trading_session="position"), dict(date="2024-01-02", trading_session="after_market"),
                          dict(date="2024-01-06", trading_session="after_market"), dict(date="2024-01-03 00:00:00", trading_session="position")])
    assert fk.trading_days(daily) == ["2024-01-02", "2024-01-03"]
    assert fk.trading_days(daily.drop(columns="trading_session")) == ["2024-01-02", "2024-01-03", "2024-01-06"]
    assert fk.trading_days(pd.DataFrame()) == []


def test_fetch_waits_and_resumes_after_repeated_failures():
    def run(p):
        tdays, calls, pauses, state = ["2024-01-02", "2024-01-03", "2024-01-04"], [], [], dict(fail=0, seen=0)
        ok = make_getter(tdays, calls)

        def getter(url, params=None, headers=None, timeout=None):
            if params["dataset"] == "TaiwanFuturesKBar":
                state["seen"] += 1
                if state["seen"] > 2 and state["fail"] > 0:           # 前兩次是試抓，讓它過
                    state["fail"] -= 1
                    return FakeResp([], status=402, msg="Requests reach the upper limit")
            return ok(url, params=params, headers=headers, timeout=timeout)
        state["fail"] = 5
        fk.fetch(getter=getter, sleep=0, today=D(2024, 2, 1), pause=pauses.append)
        assert pauses == [600] and fk.progress(tdays) == (3, 3)          # 等一次就接著抓完
        (fk.CACHE / "2024-01-04.parquet").unlink()
        state.update(fail=10 ** 6, seen=0)
        pauses.clear()
        try:
            fk.fetch(getter=getter, sleep=0, today=D(2024, 2, 1), pause=pauses.append)
            raise AssertionError("應該要停下")
        except RuntimeError:
            pass
        assert pauses == list(fk.WAITS) == [600, 600, 900] and fk.progress(tdays) == (2, 3)   # 已抓的留著
    with_tmp(run)


def test_permission_error_is_not_retried():
    denied = lambda *a, **k: FakeResp([], status=400, msg="Your level is register. Please update your user level.")  # noqa: E731
    pauses = []
    try:
        fk.get_patient(dict(dataset="TaiwanFuturesKBar", start_date="2024-01-02"), "x", denied, pauses.append)
        raise AssertionError("應該要停下")
    except PermissionError:
        assert pauses == []


def vbars(dates, h=110.0, l=90.0, n=300):
    frames = []
    for d in dates:
        b = day_df(d, [100.0] * N, [2.0] * N)
        b.loc[b.index[0], ["high", "low"]] = [h, l]
        frames.append(b.iloc[:n])
    return pd.concat(frames, ignore_index=True)


def vdaily(dates, mx=110, mn=90, contract="202401"):
    return pd.DataFrame([dict(date=d, contract_date=contract, max=mx, min=mn, volume=600, trading_session="position") for d in dates] +
                        [dict(date=d, contract_date=contract, max=999, min=1, volume=50, trading_session="after_market") for d in dates])


def vold(bars, session="day"):
    return pd.DataFrame(dict(trade_date=bars.date, session=session, ts=pd.to_datetime(bars.date + " " + bars.hm), contract=bars.contract,
                             high=bars.high, low=bars.low, close=bars.close))


VD = weekdays(D(2011, 1, 3), 200)


def test_validate_passes_on_clean_data():
    bars = vbars(VD)
    ok, lines, info = fk.validate(bars, vdaily(VD), vold(bars))
    assert ok and all(x.startswith("✓") for x in lines) and len(lines) == 4
    assert info["hl_match"] == 1.0 and info["vol_ratio"] == 1.0 and info["old_match"] == 1.0
    assert (info["missing_days"], info["short_days"], info["first"]) == (0, 0, "2011-01-03")


def test_validate_missing_days_limit_is_one_percent():
    bars = vbars(VD)
    for drop, expect in ((2, True), (3, False)):                      # 200 天：缺 2 天（1%）可以，缺 3 天不行
        b = bars[~bars.date.isin(VD[50:50 + drop])]
        ok, lines, info = fk.validate(b, vdaily(VD), vold(b))
        assert ok is expect and info["missing_days"] == drop and lines[0].startswith("✓" if expect else "✗")
    b = bars[~bars.date.isin(VD[50:53])]
    assert fk.validate(b, vdaily(VD), vold(b), tdays=[d for d in VD if d not in VD[50:53]])[0]      # 不在應抓清單裡的不算缺
    assert fk.validate(pd.DataFrame(columns=fk.COLS), vdaily(VD))[0] is False


def test_validate_history_must_start_in_january_2011():
    late = weekdays(D(2011, 2, 1), 200)
    bars = vbars(late)
    ok, lines, _ = fk.validate(bars, vdaily(late), vold(bars))
    assert not ok and lines[1].startswith("✗") and lines[0].startswith("✓")
    edge = weekdays(D(2011, 1, 31), 200)
    bars = vbars(edge)
    assert fk.validate(bars, vdaily(edge), vold(bars))[0]


def test_validate_daily_high_low_and_contract():
    bars = vbars(VD)
    ok, lines, _ = fk.validate(vbars(VD, h=111.0), vdaily(VD), vold(bars))
    assert not ok and lines[2].startswith("✗")                        # 最高價對不上
    b2 = bars.copy()
    b2.loc[b2.date.isin(VD[:5]) & (b2.hm == "08:45"), "low"] = 89.0   # 5/200＝2.5% 對不上 → 97.5% < 98%
    assert not fk.validate(b2, vdaily(VD), vold(bars))[0]
    b3 = bars.copy()
    b3.loc[b3.date.isin(VD[:4]) & (b3.hm == "08:45"), "low"] = 89.0   # 4/200＝2% → 剛好 98%
    assert fk.validate(b3, vdaily(VD), vold(bars))[0]
    ok, lines, _ = fk.validate(bars, vdaily(VD, contract="202402"), vold(bars))
    assert not ok and "找得到同一個合約" in lines[2]
    d2 = vdaily(VD)
    d2.loc[d2.trading_session == "after_market", ["max", "min"]] = [110, 90]
    d2.loc[d2.trading_session == "position", ["max", "min"]] = [999, 1]
    assert not fk.validate(bars, d2, vold(bars))[0]                   # 只認一般交易時段的日資料
    short = fk.validate(vbars(VD, n=200), vdaily(VD), vold(vbars(VD, n=200)))[2]
    assert short["short_days"] == 200
    assert fk.validate(vbars(VD, n=280), vdaily(VD), vold(vbars(VD, n=280)))[2]["short_days"] == 0


def test_validate_requires_overlap_with_existing_tick_backfill():
    bars = vbars(VD)
    for old in (None, vold(bars, session="night"), vold(bars).assign(contract="209912"), vold(bars).iloc[:999]):
        ok, lines, _ = fk.validate(bars, vdaily(VD), old)
        assert not ok and lines[3].startswith("✗") and all(x.startswith("✓") for x in lines[:3])
    assert fk.validate(bars, vdaily(VD), vold(bars).iloc[:1000])[0]                      # 剛好 1,000 根重疊就可以
    o = vold(bars)
    o.loc[o.index[:1500], "high"] = 1.0                               # 1500/60000＝2.5% 對不上
    ok, lines, info = fk.validate(bars, vdaily(VD), o)
    assert not ok and info["old_match"] < fk.MATCH_MIN
    o = vold(bars)
    o.loc[o.index[:600], "high"] = 1.0
    o.loc[o.index[600:1200], "low"] = 1.0                             # 高或低任一不同都算不同；合計剛好 2% → 98%
    assert fk.validate(bars, vdaily(VD), o)[0]
    o = vold(bars)
    o["close"] = -1.0                                                 # 收盤不同不影響（逐筆回補的分鐘收盤不可靠）
    assert fk.validate(bars, vdaily(VD), o)[0]
    b2 = bars.copy()                                                  # 時間標籤整體錯一分鐘、價格有變化時會被抓到
    b2["high"] = b2["low"] = b2["close"] = b2.groupby("date").cumcount() + 100.0
    d2 = vdaily(VD, mx=399, mn=100)
    assert fk.validate(b2, d2, vold(b2))[0]
    sh = vold(b2)
    sh["ts"] = sh["ts"] + pd.Timedelta(minutes=1)
    ok, lines, info = fk.validate(b2, d2, sh)
    assert not ok and info["old_match"] == 0.0 and all(x.startswith("✓") for x in lines[:3])


def test_validate_counts_short_days_toward_the_limit():
    bars = vbars(VD)
    cut = lambda k: pd.concat([bars[~bars.date.isin(VD[:k])], bars[bars.date.isin(VD[:k]) & (bars.hm < "13:20")]])  # noqa: E731  k 天各少 25 分鐘
    for k, expect in ((2, True), (3, False)):
        b = cut(k)
        ok, lines, info = fk.validate(b, vdaily(VD), vold(b))
        assert ok is expect and info["short_days"] == k and info["missing_days"] == 0 and lines[0].startswith("✓" if expect else "✗")
    b = cut(1)
    b = b[b.date != VD[100]]
    assert fk.validate(b, vdaily(VD), vold(b))[0]                     # 缺 1 天＋短 1 天＝2 天（1%）可以
    b = b[b.date != VD[101]]
    assert not fk.validate(b, vdaily(VD), vold(b))[0]                 # 缺 2 天＋短 1 天不行


def test_fetch_resume_does_not_count_cached_days_between_empty_days():
    def run(p):
        tdays = weekdays(D(2024, 1, 2), 40)
        empty = tuple(tdays[i] for i in (3, 9, 15, 21, 27, 33))       # 6 個分散的空日
        for _ in range(3):                                            # 第一次與之後每次重跑都要能走完
            fk.fetch(getter=make_getter(tdays, [], empty=empty), sleep=0, today=D(2024, 4, 1))
        assert fk.progress(tdays) == (34, 40)
    with_tmp(run)


def test_fetch_stops_when_daily_list_has_a_hole():
    def run(p):
        tdays = weekdays(D(2024, 1, 2), 10) + weekdays(D(2024, 3, 1), 10)
        calls = []
        expect_exit(lambda: fk.fetch(getter=make_getter(tdays, calls), sleep=0, today=D(2024, 5, 1)), "斷了超過 20 天")
        assert kcalls(calls) == []
        assert fk.fetch(getter=make_getter(["2024-01-02", "2024-01-22"], []), sleep=0, today=D(2024, 5, 1)) == ["2024-01-02", "2024-01-22"]   # 剛好 20 天可以
        expect_exit(lambda: fk.fetch(getter=make_getter(["2024-01-02", "2024-01-23"], []), sleep=0, today=D(2024, 5, 1)), "斷了超過 20 天")
    with_tmp(run)


def test_probe_compares_recent_day_with_existing_backfill():
    def run(p):
        tdays = weekdays(D(2024, 1, 2), 6)
        good = pd.concat([fk.kbar_day(full_day_rows(d), d) for d in tdays])
        vold(good).to_parquet(fk.OUT / "mtx_bars.parquet")
        calls = []
        fk.fetch(getter=make_getter(tdays, calls), sleep=0, today=D(2024, 3, 1))
        assert fk.progress(tdays) == (6, 6)
        for f in fk.CACHE.glob("*.parquet"):
            f.unlink()
        bad = vold(good)
        bad["ts"] = bad["ts"] + pd.Timedelta(minutes=1)               # 既有資料和分 K 的時間標籤差一分鐘
        bad.loc[bad.index % 2 == 0, "high"] += 5
        bad.to_parquet(fk.OUT / "mtx_bars.parquet")
        calls.clear()
        expect_exit(lambda: fk.fetch(getter=make_getter(tdays, calls), sleep=0, today=D(2024, 3, 1)), "對不上")
        assert len(kcalls(calls)) <= 2 and fk.progress(tdays) == (0, 6)   # 兩次請求內就停，沒有開始逐日抓
    with_tmp(run)


def test_kbar_day_rows_all_on_other_dates():
    rows = [krow("2024-01-03", "08:45:00", "202401", 1), krow("2024/01/02", "08:46:00", "202401", 1)]
    assert fk.kbar_day(rows, "2024-01-02").empty


def test_main_writes_marker_only_when_validation_passes():
    def run(p):
        tdays = weekdays(D(2011, 1, 3), 6)
        argv, real_fetch, real_today = sys.argv, fk.fetch, fk.dt
        sys.argv = ["fetch_mtx_kbar.py"]
        try:
            fk.fetch = lambda: real_fetch(getter=make_getter(tdays, []), sleep=0, today=D(2011, 3, 1))
            fk.OKFILE.write_text("{}")
            fk.FILE.write_text("stale")
            expect_exit(fk.main, "校驗沒過")                           # 沒有既有回補資料可對 → 不過
            assert not fk.OKFILE.exists() and not fk.FILE.exists()     # 舊的標記與合併檔都拿掉了
            bars = fk.consolidate(tdays)
            vold(bars).to_parquet(fk.OUT / "mtx_bars.parquet")
            fk.main()
            assert fk.OKFILE.exists() and len(pd.read_parquet(fk.FILE)) == 1800
        finally:
            sys.argv, fk.fetch = argv, real_fetch
    with_tmp(run)


# ---------------- 日矩陣 ----------------
def test_frozen_constants():
    assert (m.N, len(MINS), MINS[0], MINS[-1], m.MIN_BARS) == (300, 300, "08:45", "13:44", 280)
    assert (m.OR_BARS, MINS[m.OR_LAST], m.RV_BARS, m.RV_DAYS, m.RV_THR) == (30, "11:00", 5, 20, 1.5)
    assert m.BAND_CHECKS == (29, 59, 89, 119, 149, 179, 209, 239, 269) and MINS[m.BAND_FLAT] == "13:39"
    assert (m.COST_MAIN, m.COST_STRESS, m.COST_PTS, m.MIN_TRADES, m.T_MIN, m.T_DIFF) == (0.0125, 0.025, 5.0, 300, 3.0, 2.0)
    assert (m.SEEN_START, m.SEEN_END) == ("2023-08-14", "2026-12-24") and m.PERIODS[0][1] == "2011-01-01" and m.PERIODS[-1][2] == "2023-08-13"
    assert [MINS[i] for i in (m.CP_SIG, m.CP_IN, m.CP_OUT)] == ["13:38", "13:39", "13:44"]


def test_build_days_flags_and_prev_close():
    # 2024-01-17 是結算日（第三個週三）
    ds = ["2024-01-12", "2024-01-15", "2024-01-16", "2024-01-17", "2024-01-18", "2024-01-19", "2024-01-23", "2024-01-24"]
    cons = ["202401"] * 4 + ["202402"] * 4
    frames = [day_df(d, [10000.0 + i] * (N - 1) + [10500.0 + i], contract=c) for i, (d, c) in enumerate(zip(ds, cons))]
    tdays = ds[:6] + ["2024-01-22"] + ds[6:]
    S = m.build_days(pd.concat(frames), tdays)
    assert S["why"] == ["第一天", "", "", "結算日", "結算次日", "", "前一日缺資料", ""]
    assert list(S["tradable"]) == [False, True, True, False, False, True, False, True]
    assert S["prevc"][1] == 10500 and S["prevc"][5] == 10504 and np.isnan(S["prevc"][3])
    con = [day_df("2024-02-05", contract="202402"), day_df("2024-02-06", contract="202403")]
    assert m.build_days(pd.concat(con))["why"] == ["第一天", "換約"]


def test_build_days_fills_missing_minutes_and_drops_short_days():
    closes = [10000.0 + i for i in range(N)]
    a = day_df("2024-02-05", closes, drop=(0, 50, 51))
    b = day_df("2024-02-06", drop=tuple(range(21)))            # 279 根 → 不要
    two = pd.concat([day_df("2024-02-07").iloc[:150], day_df("2024-02-07", contract="202403").iloc[150:]])
    S = m.build_days(pd.concat([a, b, two]))
    assert S["dates"] == ["2024-02-05"] and S["skipped"] == {"K 棒不足或合約不單一": 2}
    assert S["C"][0, 0] == 10001 and S["Op"][0, 0] == 10001 and S["Vol"][0, 0] == 0          # 第一根缺 → 往後補
    assert S["C"][0, 50] == 10049 and S["C"][0, 51] == 10049 and S["Op"][0, 51] == 10049 and S["H"][0, 51] == 10049
    assert S["Vol"][0, 50] == 0 and S["Vol"][0, 52] == 100 and S["C"][0, 52] == 10052


# ---------------- L1 ----------------
def test_orb_long_with_volume_and_time_exit():
    vols = [100.0] * N
    vols[36:41] = [300.0] * 5                                   # 突破那 5 分鐘量是平常的 3 倍
    closes = with_range((10, 10005), (200, 10030), (59, 10080), (1, 10060))      # 第 41 根（09:25）收 10030 突破
    T, S = orb_case(closes, vols)
    assert len(T) == 1
    r = T.iloc[0]
    assert r.d == 1 and r.tin == 41 and r.entry == 10030 and r.exit == 10080 and r.pts == 50 and r.why == "時間"
    assert abs(r.rv - 3.0) < 1e-9


def test_orb_volume_window_is_five_bars_ending_at_breakout():
    vols = [100.0] * N
    vols[40] = 600.0                                            # 只有突破那一根放量 → (600+400)/500＝2 倍
    T, _ = orb_case(with_range((10, 10005), (260, 10030)), vols)
    assert abs(T.iloc[0].rv - 2.0) < 1e-9
    vols = [100.0] * N
    vols[41] = 5000.0                                           # 突破「後」一根的量不算
    T, _ = orb_case(with_range((10, 10005), (260, 10030)), vols)
    assert abs(T.iloc[0].rv - 1.0) < 1e-9


def test_orb_stop_at_other_side_and_gap_through():
    closes = with_range((10, 10005), (20, 10030), (30, 9985), (210, 10100))      # 進場後跌破區間低點 9990
    T, _ = orb_case(closes)
    r = T.iloc[0]
    assert r.why == "停損" and r.exit == 9990 and r.pts == -40
    opens = [closes[0]] + closes[:-1]
    opens[60] = 9970.0                                          # 那一根開盤就跳到 9970 → 用開盤價
    closes2 = list(closes)
    T, _ = orb_case(closes2, opens=opens)
    assert T.iloc[0].exit == 9970 and T.iloc[0].pts == -60


def test_orb_short_side_first_breakout_only_and_window():
    T, _ = orb_case(with_range((10, 9995), (100, 9970), (160, 10050)))           # 先向下突破，之後再漲也不做第二次
    assert len(T) == 1 and T.iloc[0].d == -1 and T.iloc[0].entry == 9970 and T.iloc[0].why == "停損" and T.iloc[0].exit == 10010
    late = with_range((106, 10005), (164, 10030))               # 第一次突破在 11:01 → 不做
    assert MINS[30 + 106] == "11:01" and orb_case(late)[0].empty
    edge = with_range((105, 10005), (165, 10030))               # 11:00 那一根突破 → 做
    assert len(orb_case(edge)[0]) == 1
    assert orb_case(with_range((270, 10005)))[0].empty          # 沒突破
    touch = with_range((10, 10010), (260, 10005))               # 等於高點不算突破
    assert orb_case(touch)[0].empty


def test_orb_needs_20_prior_days_and_tradable():
    ds = weekdays(D(2024, 1, 22), 20)
    frames = flat_days(ds[:19]) + [day_df(ds[19], with_range((10, 10005), (260, 10030)))]
    assert m.orb_trades(m.build_days(pd.concat(frames), ds)).empty
    T, S = orb_case(with_range((10, 10005), (260, 10030)))
    assert len(T) == 1
    S["tradable"][-1] = False
    assert m.orb_trades(S).empty


def ref_orb(b: pd.DataFrame) -> list:
    """照規格另寫的逐筆迴圈版（不用被測程式的函式）。"""
    days = []
    for d, g in b.groupby("date"):
        g = g.set_index("hm")
        if len(g) < 280:
            continue
        o, h, l, c, v, last = [], [], [], [], [], None
        for hm in MINS:
            if hm in g.index:
                r = g.loc[hm]
                o.append(r.open); h.append(r.high); l.append(r.low); c.append(r.close); v.append(r.volume)
                last = r.close
            else:
                o.append(last); h.append(last); l.append(last); c.append(last); v.append(0.0)
        days.append((d, o, h, l, c, v))
    out = []
    for x in range(20, len(days)):
        d, o, h, l, c, v = days[x]
        t = dt.date.fromisoformat(d)
        pt = dt.date.fromisoformat(days[x - 1][0])
        if d == m.third_wed(t.year, t.month) or days[x - 1][0] == m.third_wed(pt.year, pt.month):
            continue
        hi, lo = max(h[:30]), min(l[:30])
        for j in range(30, 136):
            s = 1 if c[j] > hi else -1 if c[j] < lo else 0
            if not s:
                continue
            now = sum(v[j - 4:j + 1])
            hist = sorted(sum(days[y][5][j - 4:j + 1]) for y in range(x - 20, x))
            med = (hist[9] + hist[10]) / 2
            stop, px = (lo if s > 0 else hi), o[299]
            for k in range(j + 1, 299):
                if (s > 0 and l[k] <= stop) or (s < 0 and h[k] >= stop):
                    px = min(stop, o[k]) if s > 0 else max(stop, o[k])
                    break
            out.append((d, s, o[j + 1], px, s * (px - o[j + 1]), now / med))
            break
    return out


def random_days(seed: int, n: int = 90) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    frames, px = [], 15000.0
    for d in weekdays(D(2015, 3, 2), n, skip_settle=False):
        c = np.round(px * np.cumprod(1 + rng.normal(0, 0.0005 * (3 if rng.random() < 0.2 else 1), N)))
        o = np.r_[np.round(px * (1 + rng.normal(0, 0.004))), c[:-1]] + rng.integers(-2, 3, N)
        h, l = np.maximum(o, c) + rng.integers(0, 4, N), np.minimum(o, c) - rng.integers(0, 4, N)
        v = rng.integers(1, 400, N).astype(float) * (3 if rng.random() < 0.3 else 1)
        f = pd.DataFrame(dict(date=d, hm=MINS, contract="x", open=o, high=h, low=l, close=c, volume=v))
        keep = rng.random(N) > 0.03
        keep[0] = True
        frames.append(f[keep])
        px = float(c[-1])
    return pd.concat(frames, ignore_index=True)


def test_orb_matches_independent_loop_on_random_data():
    total = 0
    for seed in (1, 2, 3):
        b = random_days(seed)
        T = m.orb_trades(m.build_days(b))
        R = pd.DataFrame(ref_orb(b), columns=["date", "d", "entry", "exit", "pts", "rv"])
        assert len(T) == len(R) and len(T) > 20
        for col in ("date", "d", "entry", "exit", "pts"):
            assert (T[col].values == R[col].values).all(), col
        assert np.allclose(T.rv.values, R.rv.values)
        total += len(T)
    assert total > 100


def test_band_uses_day_session_checks_and_flat():
    # 14 個平靜日（整天在開盤價 +0.1%）後，測試日 09:05 起站上 10050 → 09:14 檢查點進場，13:40 開盤平倉
    ds = weekdays(D(2024, 1, 22), 15)
    calm = [day_df(d, [10010.0] * N, opens=[10000.0] + [10010.0] * (N - 1)) for d in ds[:14]]
    px = path((20, 10000), (274, 10050), (6, 10090))            # 13:39 那根收 10090 → 13:40 開盤 10090
    test = day_df(ds[14], px, opens=[10000.0] + px[:-1])
    T = m.band(m.build_days(pd.concat(calm + [test]), ds))
    assert len(T) == 1
    r = T.iloc[0]
    assert r.d == 1 and r.tin == 30 and r.entry == 10050 and r.tout == m.BAND_FLAT + 1 and r.exit == 10090 and r.pts == 40 and r.why == "收盤前"


# ---------------- 判定 ----------------
def good_trades(n_per=100, ev=0.08):
    """四個分段各 n_per 筆、已看過段 60 筆；每筆在 ev±0.3% 之間交錯。"""
    pcts, dates = [], []
    for _, a, b in m.PERIODS:
        dates += spread_dates(a, b, n_per)
        pcts += [ev + 0.3, ev - 0.3] * (n_per // 2)
    dates += spread_dates(m.SEEN_START, m.SEEN_END, 60)
    pcts += [ev + 0.3, ev - 0.3] * 30
    return pcts, dates


def test_judge_pass_and_insufficient():
    p, d = good_trades()
    v, lines = m.judge(trades_df(p, d))
    assert v == "通過" and len(lines) == 6 and all("未過" not in x for x in lines)
    p, d = good_trades(n_per=60)
    assert m.judge(trades_df(p, d))[0] == "筆數不足"


def test_judge_t_threshold_is_three():
    p, d = good_trades(ev=0.045)          # 扣 0.0125% 後每筆 +0.0325%、標準差 0.3%、400 筆 → t≈2.2
    assert only_fail(trades_df(p, d)) == ("未通過", [2])


def test_judge_stress_cost():
    p, d = good_trades(ev=0.02)           # 扣 0.0125% 為正、扣 0.025% 為負
    v, lines = m.judge(trades_df(p, d))
    assert "未過" in lines[2]


def test_judge_period_rule():
    p, d = good_trades(ev=0.12)
    T = trades_df(p, d)
    for bad, expect_fail in ((0, False), (3, True)):                  # 最早一段為負還可以；最近一段為負就不行
        name, a, b = m.PERIODS[bad]
        X = T.copy()
        k = (X.date >= a) & (X.date <= b)
        X.loc[k, "pts"] = X.loc[k, "pts"] - 0.14 / 100 * 20000
        v, lines = m.judge(X)
        assert ("未過" in lines[3]) == expect_fail
    X = T.copy()
    for i in (0, 1):                                                  # 兩段為負 → 不行
        _, a, b = m.PERIODS[i]
        k = (X.date >= a) & (X.date <= b)
        X.loc[k, "pts"] = X.loc[k, "pts"] - 0.14 / 100 * 20000
    assert "未過" in m.judge(X)[1][3]


def test_judge_seen_segment_must_be_positive_and_does_not_count_as_unseen():
    p, d = good_trades()
    T = trades_df(p, d)
    k = T.date >= m.SEEN_START
    X = T.copy()
    X.loc[k, "pts"] = -50.0
    v, lines = m.judge(X)
    assert v == "未通過" and "未過" in lines[4] and all("未過" not in x for x in lines[:4]) and "400 筆" in lines[0]
    assert m.judge(T[~k])[0] == "未通過"                               # 已看過段沒有交易 → 第 5 項不過
    late = trades_df([5.0] * 50, spread_dates("2026-12-25", "2027-06-30", 50))
    assert m.judge(pd.concat([T, late]))[1] == m.judge(T)[1]          # 2026-12-25 之後的交易不影響任何一項


def test_judge_concentration():
    # 800 筆：792 筆各 +0.0115%（扣成本 −0.001%）、8 筆各 +30%，平均分在四段；拿掉最賺的 8 筆後為負
    dates, pcts = [], []
    for _, a, b in m.PERIODS:
        dates += spread_dates(a, b, 200)
        pcts += [30.0 if i in (50, 150) else 0.0115 for i in range(200)]
    seen_d = spread_dates(m.SEEN_START, m.SEEN_END, 40)
    v, lines = m.judge(trades_df(pcts + [0.1] * 40, dates + seen_d))
    assert "拿掉最賺的 8 筆" in lines[5] and "未過" in lines[5] and "未過" not in lines[3] and "未過" not in lines[4]


def test_day_t_aggregates_same_day_and_stats():
    T = trades_df([0.3, 0.3, 0.1, 0.1, 0.5, 0.5], ["2015-01-05", "2015-01-05", "2015-01-06", "2015-01-06", "2015-01-07", "2015-01-07"])
    # 每日淨額（扣 0.1%）＝0.4、0.0、0.8 → 平均 0.4、標準差 0.4 → t＝√3
    assert abs(m.day_t(T, 0.1) - 3 ** 0.5) < 1e-9
    st = m.stats(trades_df([0.5, -0.3, -0.3, 0.9], ["2015-01-05"] * 4), 0.1)
    assert st["n"] == 4 and st["win"] == 50 and abs(st["ev"] - 0.1) < 1e-12 and abs(st["mdd"] - 0.8) < 1e-12
    assert abs(st["worst"] + 0.4) < 1e-12 and abs(st["payoff"] - 1.5) < 1e-9


def test_volume_lines_verdict():
    rng = np.random.default_rng(5)
    n = 400
    dates = spread_dates("2011-02-01", "2023-08-01", n)
    rv = np.where(np.arange(n) % 2 == 0, 2.0, 1.0)
    T = trades_df(np.where(rv >= 1.5, 0.15, 0.0) + rng.normal(0, 0.5, n), dates)
    T["rv"] = rv
    L, v = m.volume_lines(T)
    assert v.startswith("有用") and "量能條件有用" in "\n".join(L)
    T2 = trades_df(rng.normal(0.05, 0.5, n), dates)
    T2["rv"] = rv
    assert m.volume_lines(T2)[1].startswith("沒有顯示出用處")
    T3 = T.copy()
    T3["rv"] = [2.0] * 20 + [1.0] * (n - 20)
    assert m.volume_lines(T3)[1] == "無法比較"
    seen_only = T.assign(date=spread_dates(m.SEEN_START, m.SEEN_END, n))
    assert m.volume_lines(seen_only)[1] == "無法比較"                  # 已看過段不拿來比


def test_end_to_end_report_and_compact_version():
    b = random_days(7, n=120)
    S, orb, bd = m.compute(b)
    full, short = m.report(S, orb, bd), m.report(S, orb, bd, full=False)
    for txt in ("# 小台長期檢驗 LH1", "L1 帶量突破", "量能有沒有用", "L2 雜訊帶順勢", "## 結論"):
        assert txt in full and txt in short
    assert "| 年 |" in full and "| 年 |" not in short and "收盤前順勢的訊號逐年" in full and "收盤前順勢的訊號逐年" not in short
    assert full.split("## 結論")[1] == short.split("## 結論")[1]
    empty = m.compute(pd.DataFrame(columns=["date", "hm", "contract", "open", "high", "low", "close", "volume"]))
    assert "有效日 0 天" in m.report(*empty)


def test_report_l1_uses_only_high_volume_breakouts():
    # 未看過段 320 筆量大（每筆 +0.2%）＋ 400 筆量小（每筆 −0.5%）：L1 只能算到量大的那 320 筆
    dh, dl = spread_dates("2011-02-01", "2023-08-01", 320), spread_dates("2011-02-02", "2023-08-02", 400)
    orb = pd.concat([trades_df([0.2] * 320, dh).assign(rv=1.5), trades_df([-0.5] * 400, dl).assign(rv=1.49)], ignore_index=True)
    S = dict(n=0, dates=[], skipped={}, why=[], tradable=[], C=np.zeros((0, N)), Op=np.zeros((0, N)), prevc=np.zeros(0))
    empty = pd.DataFrame(columns=["date", "y", "d", "tin", "tout", "entry", "exit", "pts", "why"])
    txt = m.report(S, orb, empty)
    concl = txt.split("## 結論")[1]
    assert "L1 帶量突破：未通過｜320 筆｜勝率 100.0%" in concl and "+0.1875%" in concl      # 0.2 − 0.0125
    assert "量大（≥1.5）：320 筆" in txt and "量小（<1.5）：400 筆" in txt
    ctrl = txt.split("### 對照：所有突破")[1].split("## 二")[0]
    assert "720 筆" in ctrl and "判定：" not in ctrl and "通過" not in ctrl and "**" not in ctrl                   # 對照段不印通過與否


def only_fail(T):
    v, lines = m.judge(T)
    return v, [i + 1 for i, x in enumerate(lines) if "未過" in x]


def test_judge_overall_verdict_fails_when_any_single_criterion_fails():
    seen_d = spread_dates(m.SEEN_START, m.SEEN_END, 40)
    wig = lambda n: np.where(np.arange(n) % 2 == 0, 0.001, -0.001)  # noqa: E731  一點點變化，讓 t 算得出來
    # 只有第 3 項：每筆 +0.02%（扣 0.0125% 為正、扣 0.025% 為負）
    dates = sum((spread_dates(a, b, 100) for _, a, b in m.PERIODS), [])
    T = trades_df(list(0.02 + wig(400)) + [0.1] * 40, dates + seen_d)
    assert only_fail(T) == ("未通過", [3])
    # 只有第 4 項：前三段每筆 +0.3%，最近一段 −0.05%
    T = trades_df(list(np.r_[np.full(300, 0.3), np.full(100, -0.05)] + wig(400)) + [0.1] * 40, dates + seen_d)
    assert only_fail(T) == ("未通過", [4])
    # 只有第 5 項：已看過段為負
    T = trades_df(list(0.1 + wig(400)) + [-0.1] * 40, dates + seen_d)
    assert only_fail(T) == ("未通過", [5])
    # 只有第 6 項：300 筆擠在 3 天，每天 1 筆大賺、99 筆打平；拿掉最賺的 3 筆就只剩成本
    days3 = ["2015-03-02", "2018-03-01", "2021-03-01"]
    pcts, dd = [], []
    for d, x in zip(days3, (30.0, 30.3, 29.7)):
        pcts += [x] + [0.0] * 99
        dd += [d] * 100
    T = trades_df(pcts + [0.1] * 40, dd + seen_d)
    assert only_fail(T) == ("未通過", [6])
    # 只有第 2 項（t 不到 3）：見 test_judge_t_threshold_is_three


def test_judge_trim_count_rounds_up_and_has_floor_of_three():
    def k_line(n):
        dates = []
        for _, a, b in m.PERIODS:
            dates += spread_dates(a, b, n // 4)
        dates += spread_dates(m.SEEN_START, m.SEEN_END, 10)
        return m.judge(trades_df([0.1] * len(dates), dates))[1][5]
    assert "拿掉最賺的 4 筆" in k_line(304) and "拿掉最賺的 3 筆" in k_line(300) and "拿掉最賺的 5 筆" in k_line(404)
    # 下限 3：301 筆裡只有 3 筆大賺，其餘小賠 → 拿掉 3 筆後為負
    dates = spread_dates("2011-02-01", "2023-08-01", 301)
    T = trades_df([50.0 if i in (10, 150, 290) else 0.0 for i in range(301)], dates)
    assert "未過" in m.judge(T)[1][5] and "拿掉最賺的 4 筆" in m.judge(T)[1][5]
    T = trades_df([50.0 if i in (10, 150, 290) else 0.0 for i in range(300)], spread_dates("2011-02-01", "2023-08-01", 300))
    assert "拿掉最賺的 3 筆" in m.judge(T)[1][5] and "未過" in m.judge(T)[1][5]


def test_judge_min_trades_boundary():
    for n, expect in ((299, "筆數不足"), (300, "未通過")):
        T = trades_df([-0.1] * n, spread_dates("2011-02-01", "2023-08-01", n))
        assert m.judge(T)[0] == expect


def test_day_t_sums_trades_of_the_same_day():
    T = trades_df([0.6, 0.2, 0.1, 0.5], ["2015-01-05", "2015-01-05", "2015-01-06", "2015-01-07"])
    # 每日淨額（扣 0）＝0.8、0.1、0.5 → 平均 0.4667、標準差 0.3512
    s = np.array([0.8, 0.1, 0.5])
    assert abs(m.day_t(T, 0.0) - s.mean() / s.std(ddof=1) * 3 ** 0.5) < 1e-9
    assert np.isnan(m.day_t(T.iloc[:2], 0.0)) and np.isnan(m.day_t(T.iloc[:0], 0.0))


def test_welch_t_with_unequal_groups():
    a, b = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0, 6.0]), pd.Series([0.0, 1.0, 5.0])
    se = (a.var(ddof=1) / 6 + b.var(ddof=1) / 3) ** 0.5
    assert abs(m.welch_t(a, b) - (a.mean() - b.mean()) / se) < 1e-12 and np.isnan(m.welch_t(a.iloc[:1], b))


def test_orb_stop_checked_on_entry_bar_but_not_on_exit_bar():
    closes = with_range((10, 10005), (260, 10030))                 # 第 41 根突破 → 第 42 根（idx 41）開盤進場
    opens = [closes[0]] + closes[:-1]
    T, S = orb_case(closes, opens=opens)
    S["L"][-1, 41] = 9980.0                                        # 進場那一根就跌破 9990 → 停損
    r = m.orb_trades(S).iloc[0]
    assert r.why == "停損" and r.exit == 9990 and r.tin == 41
    T, S = orb_case(closes, opens=opens)
    S["L"][-1, 299] = 9000.0                                       # 13:44 那一根不檢查（已在它的開盤出場）
    r = m.orb_trades(S).iloc[0]
    assert r.why == "時間" and r.exit == 10030
    S["L"][-1, 298] = 9000.0                                       # 13:43 那一根要檢查
    assert m.orb_trades(S).iloc[0].why == "停損"


def test_build_days_min_bars_boundary_and_first_bar_open():
    a = day_df("2024-02-05", drop=tuple(range(1, 21)))             # 剛好 280 根 → 有效
    b = day_df("2024-02-06", [10000.0 + i for i in range(N)], opens=[9990.0] + [10000.0 + i for i in range(N - 1)])
    S = m.build_days(pd.concat([a, b]))
    assert S["dates"] == ["2024-02-05", "2024-02-06"] and S["Op"][1, 0] == 9990 and S["O"][1] == 9990 and S["C"][1, 0] == 10000


def test_main_guards_spec_hash_and_fetch_marker():
    real_sha, real_bf = m.SPEC_SHA, m.BF
    try:
        m.SPEC_SHA = "0" * 64
        try:
            m.check_spec()
            raise AssertionError("應該要停下")
        except SystemExit as e:
            assert "sha256" in str(e)
        m.SPEC_SHA = real_sha
        m.check_spec()
        with tempfile.TemporaryDirectory() as t:
            m.BF = Path(t)
            day_df("2024-02-05").to_parquet(m.BF / "mtx_kbar_day.parquet")       # 有合併檔但沒有校驗通過的標記 → 不跑
            try:
                m.load()
                raise AssertionError("應該要停下")
            except SystemExit as e:
                assert "校驗" in str(e)
    finally:
        m.SPEC_SHA, m.BF = real_sha, real_bf


def test_spec_hash_matches():
    import hashlib
    assert hashlib.sha256(m.SPEC.read_bytes()).hexdigest() == m.SPEC_SHA


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for f in fns:
        f()
    print(f"{len(fns)} 項測試通過")
