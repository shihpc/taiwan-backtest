"""swing_study.py 的離線測試。執行：python3 scripts/test_swing_study.py"""
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import swing_study as ss  # noqa: E402


def sess_from(prices, sess="day", start="08:45", date="2026-09-01"):
    """用收盤價序列造一盤，每根 OHLC 由前後收盤組成。"""
    p = np.array(prices, dtype=float)
    o = np.r_[p[0], p[:-1]]
    t0 = pd.Timestamp(f"{date} {start}")
    hm = np.array([(t0 + pd.Timedelta(minutes=i)).strftime("%H:%M") for i in range(len(p))])
    return dict(date=date, sess=sess, seg="測試", hm=hm, o=o, h=np.maximum(o, p), l=np.minimum(o, p), c=p,
                v=np.ones(len(p)))


def test_spec_hash():
    ss.check_spec()


def test_legs_simple():
    up = list(np.linspace(10000, 10100, 50)) + list(np.linspace(10100, 10040, 20))
    L = ss.legs(sess_from(up), 50.0)
    a, b, P, E, d, pull = L[0]
    assert d == 1 and P == 10000 and E == 10100, L[0]
    assert L[-1][4] == -1  # 之後的下跌段


def test_sim_needs_x_ge_r():
    try:
        ss.sim(sess_from([10000] * 10), 0.3, 0.5)
    except AssertionError:
        return
    raise AssertionError("X<r 應該拒絕")


def test_sim_entry_and_trailing_exit():
    # 0.5% = 50 點：從 10000 漲到 10120，回落到 10060（自 10120 反向 60 > 50）
    path = list(np.linspace(10000, 10120, 61)) + list(np.linspace(10120, 10060, 31)) + [10060] * 10
    T = ss.sim(sess_from(path), 0.5, 0.5)
    t = T[0]
    assert t["side"] == 1 and t["ep"] >= 10050 and t["how"] == "移動停利"
    assert abs(t["xp"] - (10120 - 50)) < 3, t["xp"]  # 從進場後高點反向 0.5% 出場
    assert t["pts"] == t["side"] * (t["xp"] - t["ep"]) - ss.COST


def test_night_entry_window():
    # 夜盤 04:31 之後才走出 0.5%，不能進場
    n = 9 * 60 + 4 * 60 + 31  # 15:00 到隔天 04:31 的分鐘數
    path = [10000.0] * n + list(np.linspace(10000, 10100, 25))
    s = sess_from(path, sess="night", start="15:00", date="2026-09-01")
    assert s["hm"][n] == "04:31", s["hm"][n]
    assert ss.sim(s, 0.5, 0.5) == []


def test_settle_week():
    assert ss.settle_week("2026-12-14") and ss.settle_week("2026-12-18") and ss.settle_week("2026-12-16")
    assert not ss.settle_week("2026-12-21") and not ss.settle_week("2026-12-11")


def test_variants():
    T = pd.DataFrame(dict(date=["d1"] * 4 + ["d2"], sess="day", i=[1, 5, 9, 20, 1], xi=[5, 9, 15, 30, 9],
                          side=[1, -1, 1, 1, -1], pct=[-0.1, -0.1, 0.2, 0.1, 0.3], pts=[-1, -1, 2, 1, 3], ep=1.0))
    v = ss.variants(T)
    assert len(v["每盤最多 1 筆"]) == 2 and len(v["每盤最多 2 筆"]) == 3
    assert len(v["不反手"]) == 3          # 第 2、3 筆都是上一筆出場那分鐘反向進場
    assert len(v["連 1 筆虧損就停該盤"]) == 2 and len(v["連 2 筆虧損就停該盤"]) == 3
    assert len(v["只做多"]) == 3 and len(v["只做空"]) == 2


def test_main_smoke():
    rng = np.random.default_rng(0)
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-05-01", "2026-10-30")][::7]
    rows = []
    px = 20000.0
    for d in days:
        for sess, start, n in (("night", "15:00", 840), ("day", "08:45", 301)):
            base = pd.Timestamp(d + " " + start) - (pd.Timedelta(days=1) if sess == "night" else pd.Timedelta(0))
            for i in range(n):
                o = px
                px = px * (1 + rng.normal(0, 0.0012))
                rows.append(dict(ts=base + pd.Timedelta(minutes=i), trade_date=d, session=sess, contract="X",
                                 open=o, high=max(o, px) + 2, low=min(o, px) - 2, close=px, volume=float(rng.integers(1, 50))))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        pd.DataFrame(rows).to_parquet(tmp / "mtx_bars.parquet")
        pd.DataFrame({"date": days}).to_parquet(tmp / "trading_days.parquet")
        us = pd.DataFrame(dict(stock_id="TSM", date=days, Close=100 + rng.normal(0, 3, len(days)).cumsum()))
        us.to_parquet(tmp / "us_daily.parquet")
        r = subprocess.run([sys.executable, str(Path(ss.__file__)), "--data", str(tmp), "--out", str(tmp / "o")],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-2000:]
        txt = (tmp / "o" / "summary.md").read_text()
        assert "判定二" in txt and ("判定：夜盤" in txt or "夜盤無候選" in txt), txt[-1500:]
        assert "night" in txt and "測試" in txt
        g = pd.read_csv(tmp / "o" / "grid.csv")
        assert set(g.盤) == {"day", "night"} and (g.r <= g.X).all()


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok", k)
