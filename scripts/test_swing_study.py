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
    assert t["side"] == 1 and t["ep"] == 10050 and t["how"] == "移動停利"
    assert abs(t["xp"] - (10120 - 50)) < 3, t["xp"]  # 從進場後高點反向 0.5% 出場
    assert t["pts"] == t["side"] * (t["xp"] - t["ep"]) - ss.COST


def test_night_entry_window():
    # 夜盤 04:31 之後才走出 0.5%，不能進場
    n = 9 * 60 + 4 * 60 + 31  # 15:00 到隔天 04:31 的分鐘數
    path = [10000.0] * n + list(np.linspace(10000, 10100, 25))
    s = sess_from(path, sess="night", start="15:00", date="2026-09-01")
    assert s["hm"][n] == "04:31", s["hm"][n]
    assert ss.sim(s, 0.5, 0.5) == []


def test_short_gap_fill_and_reverse():
    # 空單：從 10000 跌到 9880；第 30 根開盤直接跳到 9900（停止單 9950 用開盤價 9900 成交）
    path = [10000.0] * 29 + list(np.linspace(9900, 9880, 20)) + list(np.linspace(9880, 9960, 40)) + [9960] * 5
    s = sess_from(path)
    s["o"][29] = 9900.0
    s["h"][29] = 9900.0
    T = ss.sim(s, 0.5, 0.5)
    t = T[0]
    assert t["side"] == -1 and t["ep"] == 9900.0, t
    # 從最低 9880 反彈 0.5%（50 點）出場；同一根確認向上一段並反手做多
    assert t["how"] == "移動停利" and abs(t["xp"] - 9930) < 3
    assert len(T) >= 2 and T[1]["side"] == 1 and T[1]["i"] == t["xi"]


def test_x_greater_than_r_and_day_window():
    # X=1.0%、r=0.5%：要走滿 100 點才進場
    path = list(np.linspace(10000, 10150, 151)) + [10150] * 10
    t = ss.sim(sess_from(path), 1.0, 0.5)[0]
    assert t["ep"] == 10100 and t["how"] == "收盤"
    # 日盤 13:01 之後才走出來，不能進場
    late = [10000.0] * 256 + list(np.linspace(10000, 10100, 30))
    s = sess_from(late)
    assert s["hm"][256] == "13:01"
    assert ss.sim(s, 0.5, 0.5) == []


def test_night_after_midnight_ok():
    n = 10 * 60  # 01:00
    path = [10000.0] * n + list(np.linspace(10000, 10100, 25)) + [10100] * 10
    s = sess_from(path, sess="night", start="15:00")
    T = ss.sim(s, 0.5, 0.5)
    assert len(T) == 1 and T[0]["hm"].startswith("01:"), T


def test_select_night():
    base = dict(盤="night", 量比門檻=np.nan, win=50.0, tot=1.0, mdd=2.0)
    rows = []
    def add(X, r, vf, tr_ev, h1, h2, n, val_ok=True, test_ok=True):
        rows.append(dict(base, X=X, r=r, 量能濾網=vf, 期間="訓練", n=n, ev=tr_ev, tot10=1.0, 前半ev=h1, 後半ev=h2))
        for seg, ok in (("驗證", val_ok), ("測試", test_ok)):
            rows.append(dict(base, X=X, r=r, 量能濾網=vf, 期間=seg, n=50, ev=0.02 if ok else -0.01, tot10=1.0 if ok else -1.0,
                             前半ev=np.nan, 後半ev=np.nan))
    add(0.5, 0.3, "關", 0.05, 0.01, 0.02, 150, val_ok=False)
    add(0.5, 0.5, "含當分鐘", 0.08, 0.02, -0.01, 150)            # 後半為負，不能選
    add(0.75, 0.5, "含當分鐘", 0.04, 0.01, 0.03, 120)
    add(1.0, 0.5, "關", 0.20, 0.10, 0.10, 80)                    # 筆數不夠
    add(0.3, 0.3, "不含當分鐘", 0.30, 0.1, 0.1, 500)             # 照規格不在選項裡
    G = pd.DataFrame(rows)
    best, sel, ok = ss.select_night(G)
    assert (best.X, best.r, best.量能濾網) == (0.5, 0.3, "關") and ok == {"驗證": False, "測試": True}
    best2, _, _ = ss.select_night(G, ("關", "不含當分鐘"))
    assert (best2.X, best2.r) == (0.3, 0.3)
    assert ss.select_night(G[G.X == 1.0]) is None


def test_settle_week():
    assert ss.settle_week("2026-12-14") and ss.settle_week("2026-12-18") and ss.settle_week("2026-12-16")
    assert not ss.settle_week("2026-12-21") and not ss.settle_week("2026-12-11")


def test_variants():
    T = pd.DataFrame(dict(date=["d1"] * 4 + ["d2"], sess="day", i=[1, 5, 9, 20, 1], xi=[5, 9, 15, 30, 9],
                          side=[1, -1, 1, 1, -1], pct=[-0.1, -0.1, 0.2, 0.1, 0.3], pts=[-1, -1, 2, 1, 3], ep=1.0))
    v = ss.variants(T)
    assert len(v["每盤最多 1 筆"]) == 2 and len(v["每盤最多 2 筆"]) == 3
    assert len(v["不反手"]) == 4          # 第 2 筆是第 1 筆出場那分鐘反向進場；第 2 筆沒做，第 3 筆就不算反手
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
