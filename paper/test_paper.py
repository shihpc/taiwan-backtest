#!/usr/bin/env python3
"""紙上執行器測試。用法: python3 test_paper.py <taiwan-backtest 路徑>"""
import csv
import datetime as dt
import sys
import tempfile
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import paper_runner as P  # noqa: E402

REPO = Path(sys.argv[1]) if len(sys.argv) > 1 else P.REPO_DEFAULT
TPE = P.TPE


def test_buckets():
    cases = [(-0.03, "空手"), (-0.02, "空0845"), (-0.015, "空0845"), (-0.01, "空手"),
             (-0.001, "空手"), (0.0, "多0845"), (0.01, "多0845"), (0.02, "空1000")]
    for r, a in cases:
        assert P.bucket_of(r)[1] == a, (r, P.bucket_of(r))
    assert P.is_settlement_day(dt.date(2026, 12, 16)) and not P.is_settlement_day(dt.date(2026, 12, 9))


def direct(g, plan):
    """以 1 分 K 直接算 v3-SL(對照組, 與執行器無共用程式)。"""
    a = plan["action"]
    if a == "空手":
        return None
    sgn = 1 if a.startswith("多") else -1
    seg = g if a.endswith("0845") else g[g.index.time >= dt.time(10, 0)]
    if seg.empty:
        return None
    e = float(seg.open.iloc[0])
    r = e * P.SL_PCT
    adverse = (seg.high - e) if sgn < 0 else (e - seg.low)
    if (adverse >= r).any():
        return ("stop", round(e - sgn * r, 1), e)
    return ("close", float(g.close.iloc[-1]), e)


def test_replay_vs_direct():
    bars = pd.read_parquet(REPO / "data/all_bars.parquet")
    sox = pd.read_parquet(REPO / "data/us_sox.parquet")[["date", "Close"]].to_dict("records")
    n = same = 0
    diffs = {}
    for day, g in bars.groupby("date"):
        g = g.between_time("08:45", "13:44")
        plan = P.make_plan(dt.date.fromisoformat(day), sox)
        sess = P.Session(plan)
        for s in P.ReplayBars(g):
            sess.on_snapshot(s)
        row = sess.finalize()
        d = direct(g, plan)
        got = (row["how"], row["exit_px"], row["entry_px"]) if row["how"] else None
        n += 1
        if got == d:
            same += 1
        else:
            key = f"{plan['action']}:{d[0] if d else None}->{got[0] if got else None}"
            diffs[key] = diffs.get(key, 0) + 1
    print(f"回放 {n} 天, 與直接計算相同 {same} 天, 差異 {diffs}")
    # 規格 §2 已知限制只會出現在 10:00 桶「停損被漏判」
    assert all(k.startswith("空1000:stop->close") for k in diffs), diffs
    return n, same, diffs


def snap(h, m, s, o, hi, lo, c, ref=40000.0):
    return P.Snap(dt.datetime(2026, 12, 18, h, m, s, tzinfo=TPE), o, hi, lo, c, ref)


def plan_of(action):
    return {"date": "2026-12-18", "sox_date": "2026-12-17", "sox_ret": 0.005,
            "bucket": "x", "action": action, "flags": []}


def test_restart_same_result():
    seq = [snap(8, 45, 5, 40000, 40000, 40000, 40000), snap(9, 0, 0, 40000, 40100, 39950, 40080),
           snap(11, 0, 0, 40000, 40150, 39950, 40120), snap(13, 44, 50, 40000, 40150, 39950, 40130)]
    a = P.Session(plan_of("多0845"))
    for s in seq:
        a.on_snapshot(s)
    b = P.Session(plan_of("多0845"))
    for s in seq[:2]:
        b.on_snapshot(s)
    b = P.Session.from_json(b.to_json())  # 模擬重啟
    for s in seq[2:]:
        b.on_snapshot(s)
    assert a.finalize() == b.finalize()
    assert a.how == "close" and a.exit_px == 40130


def test_stop_long_and_guards():
    s = P.Session(plan_of("多0845"))
    s.on_snapshot(snap(8, 45, 2, 40000, 40000, 40000, 40000))
    s.on_snapshot(snap(9, 30, 0, 40000, 40050, 39690, 39750))  # 低點 39690 <= 39700
    assert s.how == "stop" and s.exit_px == 39700.0
    st = P.Session(plan_of("多0845"))  # 資料過期不進場
    st.on_snapshot(snap(8, 45, 2, 40000, 40000, 40000, 40000),
                   now=dt.datetime(2026, 12, 18, 8, 47, 0, tzinfo=TPE))
    assert st.state == "FLAT" and "stale" in st.flags
    lim = P.Session(plan_of("空1000"))  # 接近跌停不進場
    lim.on_snapshot(snap(10, 0, 5, 40000, 40000, 36100, 36150, ref=40000))
    assert lim.state == "FLAT" and "limit" in lim.flags


def test_short_stop_and_snapshot_limit():
    s = P.Session(plan_of("空1000"))
    s.on_snapshot(snap(10, 0, 5, 40000, 40500, 39800, 40000))   # 進場, H0=40500
    s.on_snapshot(snap(10, 30, 0, 40000, 40500, 39800, 40250))  # 停損價 40300 未到
    assert s.state == "IN_POSITION"
    s.on_snapshot(snap(11, 0, 0, 40000, 40500, 39800, 40310))   # 收盤價觸及
    assert s.how == "stop" and s.exit_px == 40300.0
    m = P.Session(plan_of("空1000"))                              # 規格 §2 已知限制
    m.on_snapshot(snap(10, 0, 5, 40000, 40500, 39800, 40000))
    m.on_snapshot(snap(10, 30, 0, 40000, 40500, 39800, 40100))  # 盤中摸到 40350 但沒創新高
    assert m.state == "IN_POSITION"


def test_stale_sox_and_prev_weekday():
    assert P.prev_weekday(dt.date(2026, 12, 21)) == dt.date(2026, 12, 18)  # 週一 -> 週五
    sox = [{"date": "2026-12-10", "Close": 100.0}, {"date": "2026-12-11", "Close": 101.0}]
    plan = P.make_plan(dt.date(2026, 12, 18), sox)
    assert plan["sox_date"] < str(P.prev_weekday(dt.date(2026, 12, 18)))
    # cmd_plan: 過了 08:40 仍是舊費半 -> no_sox 空手
    import json
    with tempfile.TemporaryDirectory() as d:
        old = (P.OUT, P.fetch_sox, P._skip)
        P.OUT, P.fetch_sox, P._skip = Path(d), (lambda t: sox), (lambda t: None)
        try:
            P.cmd_plan(dt.date(2026, 12, 18), deadline=dt.datetime(2000, 1, 1, tzinfo=TPE))
            got = json.loads((Path(d) / "plans" / "2026-12-18.json").read_text())
        finally:
            P.OUT, P.fetch_sox, P._skip = old
        assert got["action"] == "空手" and "no_sox" in got["flags"] and got["stale_sox_date"] == "2026-12-11"


def test_stale_close_flag():
    s = P.Session(plan_of("多0845"))
    s.on_snapshot(snap(8, 45, 2, 40000, 40000, 40000, 40000))
    s.on_snapshot(snap(9, 10, 0, 40000, 40050, 39950, 40020))
    row = s.finalize()
    assert row["how"] == "close" and "stale_close" in row["flags"]


def test_reconcile_and_streak():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        base = dict(sox_date="2026-12-17", sox_ret="0.005", bucket="小漲0~1%", action="多0845",
                    entry_time="08:45", entry_px="40000.0", exit_px="40100.0", how="close",
                    pnl_sim="98.0", cum_pnl="98.0")
        led_rows, pap_rows = [], []
        for i in range(22):
            day = str(dt.date(2027, 1, 1) + dt.timedelta(days=i))
            led_rows.append(dict(base, date=day))
            pap_rows.append(dict(base, date=day, pnl_cost3="95.0", source="t", flags=""))
        pap_rows[1]["how"] = "stop"  # 第 2 天不一致 -> 歸零
        for path, rows, cols in ((d / "l.csv", led_rows, P.COLS[:11]), (d / "p.csv", pap_rows, P.COLS)):
            with open(path, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=cols)
                w.writeheader(); w.writerows(rows)
        streak = P.reconcile(d / "p.csv", d / "l.csv", d / "r.csv")
        assert streak == 20
        rec = list(csv.DictReader(open(d / "r.csv")))
        assert rec[1]["result"] == "不一致" and "停損判定" in rec[1]["reasons"]
        # 紙上漏一天 -> 不一致並歸零; 前推帳缺一天 -> 待比不中斷
        del pap_rows[10]
        led_rows.pop(15)
        for path, rows, cols in ((d / "l.csv", led_rows, P.COLS[:11]), (d / "p.csv", pap_rows, P.COLS)):
            with open(path, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=cols)
                w.writeheader(); w.writerows(rows)
        assert P.reconcile(d / "p.csv", d / "l.csv", d / "r.csv") == 10
        rec = {r["date"]: r for r in csv.DictReader(open(d / "r.csv"))}
        assert rec[str(dt.date(2027, 1, 11))]["reasons"] == "紙上缺資料"
        assert rec[str(dt.date(2027, 1, 16))]["result"] == "待比"


def test_no_order_code():
    src = Path(P.__file__).read_text()
    for w in ("place_order", "send_order", "fubon_neo", "shioaji", "sdk.login"):
        assert w not in src, w


def test_token_in_header_not_url():
    """token 只能出現在 Authorization 標頭；params 與網址都不得帶 token。"""
    import os
    import types
    calls = []

    class _R:
        def json(self):
            return {"status": 200, "data": []}

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append((url, dict(params or {}), dict(headers or {})))
        return _R()

    tok = "TESTTOKEN_abc.123"
    saved_mod, saved_tok = sys.modules.get("requests"), os.environ.get("FINMIND_TOKEN")
    sys.modules["requests"] = types.SimpleNamespace(get=fake_get)
    os.environ["FINMIND_TOKEN"] = tok
    try:
        P.fetch_sox(dt.date(2026, 12, 18))
        P.finmind_get(P.SNAP_API, {"data_id": "X"})
    finally:
        if saved_mod is None:
            sys.modules.pop("requests", None)
        else:
            sys.modules["requests"] = saved_mod
        if saved_tok is None:
            os.environ.pop("FINMIND_TOKEN", None)
        else:
            os.environ["FINMIND_TOKEN"] = saved_tok
    assert len(calls) == 2
    for url, params, headers in calls:
        assert headers.get("Authorization") == f"Bearer {tok}"
        assert "token" not in params and tok not in url and tok not in repr(params)
    src = Path(P.__file__).read_text()
    assert "token=tok" not in src


if __name__ == "__main__":
    test_buckets(); test_restart_same_result(); test_stop_long_and_guards()
    test_short_stop_and_snapshot_limit(); test_stale_sox_and_prev_weekday(); test_stale_close_flag()
    test_reconcile_and_streak(); test_no_order_code(); test_token_in_header_not_url()
    test_replay_vs_direct()
    print("全部通過")
