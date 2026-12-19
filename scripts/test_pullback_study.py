"""pullback_study.py 的離線測試。執行：python3 scripts/test_pullback_study.py"""
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pullback_study as ps  # noqa: E402


def sess_from(prices, sess="day", start="08:45", date="2026-09-01"):
    p = np.array(prices, dtype=float)
    o = np.r_[p[0], p[:-1]]
    t0 = pd.Timestamp(f"{date} {start}")
    hm = np.array([(t0 + pd.Timedelta(minutes=i)).strftime("%H:%M") for i in range(len(p))])
    return dict(date=date, sess=sess, seg="測試", half=1, k0="X", k1="X", hm=hm, off=np.array([ps.to_off(x, sess) for x in hm]),
                o=o, h=np.maximum(o, p), l=np.minimum(o, p), c=p, atr20=400.0, dir_多數=1, dir_嚴格=1)


def up_path():
    # 30 分鐘從 10000 漲到 10300（R=300），回到 10150（50%），再漲到 10400
    return (list(np.linspace(10000, 10300, 30)) + list(np.linspace(10300, 10150, 31))[1:]
            + list(np.linspace(10150, 10400, 51))[1:] + [10400] * 30)


def test_spec_hash():
    ps.check_spec()
    ps.set_version("v2")
    try:
        ps.check_spec()
    finally:
        ps.set_version("v1")


def test_v2_units_scale_with_price():
    ps.set_version("v2")
    try:
        f, fix, buf = ps.units(44000.0)
        assert abs(f - 198) < 1e-9 and abs(fix - 118.8) < 1e-9 and abs(buf - 8.8) < 1e-9
        f2, _, _ = ps.units(20000.0)
        assert abs(f2 - 90) < 1e-9
        # 價位 20,000 時，間距 150 點（> 0.45% = 90 點）也算達標；v1 的 200 點則不達標
        s = sess_from([x * 0.5 + 5000 for x in up_path()])
        s["floor"], s["fix"], s["buf"] = ps.units(float(s["o"][0]))
        assert ps.entry(s, 30, 0.5, True, "a25")["ent"] is not None
        x = ps.exit_sim(s, 1, ps.entry(s, 30, 0.5, True, "a25")["ent"], ps.STOPS[1], "收盤")
        assert abs(x["risk"] - s["fix"]) < 1e-9 and ps.STOPS[1] == "固定0.27%"
    finally:
        ps.set_version("v1")
    assert ps.STOPS[1] == "固定120" and ps.units(44000.0) == (200.0, 120.0, 10.0)


def test_offsets():
    assert ps.to_off("08:45", "day") == 0 and ps.to_off("12:00", "day") == 195
    assert ps.to_off("15:00", "night") == 0 and ps.to_off("03:00", "night") == 720 and ps.to_off("00:00", "night") == 540


def test_window_direction():
    d, R, j, Et = ps.window(sess_from(up_path()), 30)
    assert d == 1 and abs(R - 300) < 1e-6 and j == 29 and Et == 29
    dn = [20000 - (x - 10000) for x in up_path()]
    d2, R2, _, _ = ps.window(sess_from(dn), 30)
    assert d2 == -1 and abs(R2 - 300) < 1e-6


def test_entry_signal_a_long_and_short():
    r = ps.entry(sess_from(up_path()), 30, 0.5, True, "a25")
    e = r["ent"]
    assert r["d"] == 1 and e["stop_entry"] and abs(e["Q"] - 10150) < 1e-6
    assert abs(e["ep"] - (10150 + 0.25 * 300)) < 1e-6, e
    dn = [20000 - (x - 10000) for x in up_path()]
    r2 = ps.entry(sess_from(dn), 30, 0.5, True, "a25")
    assert r2["d"] == -1 and abs(-r2["ent"]["ep"] - (19850 - 75)) < 1e-6   # 空單進場價（取負號還原）：30000−x 的路徑


def test_no_entry_when_pullback_too_shallow_or_gap_small():
    shallow = list(np.linspace(10000, 10300, 30)) + list(np.linspace(10300, 10200, 20))[1:] + [10400] * 20
    assert ps.entry(sess_from(shallow), 30, 0.5, True, "a25")["ent"] is None
    small = [x * 0.5 + 5000 for x in up_path()]           # R=150 < 200
    assert ps.entry(sess_from(small), 30, 0.5, True, "a25")["ent"] is None


def test_invalid_when_back_to_origin():
    p = list(np.linspace(10000, 10300, 30)) + list(np.linspace(10300, 9990, 40))[1:] + list(np.linspace(9990, 10300, 40))
    assert ps.entry(sess_from(p), 30, 0.5, True, "a25")["ent"] is None


def test_no_entry_after_cutoff():
    p = list(np.linspace(10000, 10300, 30)) + [10300] * 170 + list(np.linspace(10300, 10150, 20))[1:] + list(np.linspace(10150, 10300, 30))
    s = sess_from(p)
    assert s["hm"][200] > "12:00"
    assert ps.entry(s, 30, 0.5, True, "a25")["ent"] is None


def test_signal_b_and_c_enter_after_qualification():
    # 回撤中做出一個 5 分 K 擺盪高點再跌，之後突破
    p = (list(np.linspace(10000, 10300, 30)) + list(np.linspace(10300, 10180, 15))[1:] + list(np.linspace(10180, 10230, 10))[1:]
         + list(np.linspace(10230, 10140, 15))[1:] + list(np.linspace(10140, 10400, 60))[1:] + [10400] * 30)
    s = sess_from(p)
    rb = ps.entry(s, 30, 0.5, True, "b")["ent"]
    assert rb is not None and rb["ep"] > 10140 and rb["ep"] < 10300, rb
    rc = ps.entry(s, 30, 0.5, True, "c")["ent"]
    assert rc is not None and not rc["stop_entry"] and s["off"][rc["i"]] % 5 == 0, rc


def test_signal_b_pivot_above_frozen_E_is_invalid():
    # ext=否：E 凍結在 10300；價格先衝到 10360（擺盪高點在 E 之上）再回到 10140，之後再上漲越過 E → 失效、不進場
    p = (list(np.linspace(10000, 10300, 30)) + list(np.linspace(10300, 10360, 10))[1:] + list(np.linspace(10360, 10330, 6))[1:]
         + list(np.linspace(10330, 10140, 25))[1:] + list(np.linspace(10140, 10290, 10))[1:] + [10400] + [10450] * 20)
    s = sess_from(p)
    assert ps.entry(s, 30, 0.5, False, "b")["ent"] is None
    assert ps.entry(s, 30, 0.5, False, "a15")["ent"] is not None   # a 的進場價在 E 之下，照常進場


def test_contract_mismatch_abstains():
    a, b = dict(k0="202612", k1="202612"), dict(k0="202701", k1="202701")
    assert not ps.same_k(a, b) and ps.same_k(a, dict(k0="202612", k1="202612"))


def test_exit_structural_stop_and_tree_target():
    s = sess_from(up_path()[:-30] + list(np.linspace(10400, 10600, 40)))
    r = ps.entry(s, 30, 0.5, True, "a25")
    x = ps.exit_sim(s, r["d"], r["ent"], "結構", "決策樹")
    assert x["how"] == "目標" and abs(x["pts"] - (10300 + 0.618 * 300 - 10225 - ps.COST)) < 1e-6, x
    x2 = ps.exit_sim(s, r["d"], r["ent"], "結構", "回原極點")
    assert x2["how"] == "目標" and abs(x2["pts"] - (10300 - 10225 - ps.COST)) < 1e-6
    # 進場後跌破 Q：結構停損在 Q-10
    p = list(np.linspace(10000, 10300, 30)) + list(np.linspace(10300, 10150, 31))[1:] + list(np.linspace(10150, 10240, 10))[1:] \
        + list(np.linspace(10240, 10100, 20))[1:] + [10100] * 10
    s2 = sess_from(p)
    r2 = ps.entry(s2, 30, 0.5, True, "a25")
    x3 = ps.exit_sim(s2, r2["d"], r2["ent"], "結構", "收盤")
    assert x3["how"] == "停損" and abs(x3["pts"] - (10140 - 10225 - ps.COST)) < 1e-6, x3


def test_stats_and_pass():
    x = ps.st(np.array([20.0] * 20 + [-5.0] * 15))
    assert x["n"] == 35 and x["pf"] > 2 and ps.passes(x) == "通過"
    assert ps.passes(ps.st(np.array([10.0] * 5))) == "筆數不足，無法判定"


def test_main_smoke():
    rng = np.random.default_rng(1)
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2024-01-01", "2026-10-30")][::4]
    rows, px = [], 20000.0
    for d in days:
        for sess, start, n in (("night", "15:00", 840), ("day", "08:45", 300)):
            base = pd.Timestamp(d + " " + start) - (pd.Timedelta(days=1) if sess == "night" else pd.Timedelta(0))
            drift = rng.choice([-1, 1]) * 8
            for i in range(n):
                o = px
                px = px + (drift if i < 30 else 0) + rng.normal(0, 12)
                rows.append(dict(ts=base + pd.Timedelta(minutes=i), trade_date=d, session=sess, contract="X",
                                 open=o, high=max(o, px) + 2, low=min(o, px) - 2, close=px, volume=1.0))
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        pd.DataFrame(rows).to_parquet(tmp / "mtx_bars.parquet")
        pd.DataFrame({"date": days}).to_parquet(tmp / "trading_days.parquet")
        us = pd.concat([pd.DataFrame(dict(stock_id=s, date=days, Close=100 + rng.normal(0, 2, len(days)).cumsum()))
                        for s in ("TSM", "^SOX", "^IXIC")])
        us.to_parquet(tmp / "us_daily.parquet")
        r = subprocess.run([sys.executable, str(Path(ps.__file__)), "--data", str(tmp), "--out", str(tmp / "o")],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-3000:]
        txt = (tmp / "o" / "summary.md").read_text()
        assert "## 4. 選參數與判定" in txt and "### 日盤" in txt and "### 夜盤" in txt, txt[-2000:]
        g = pd.read_csv(tmp / "o" / "train_grid.csv")
        assert set(g.sess) <= {"day", "night"} and len(g)
        r2 = subprocess.run([sys.executable, str(Path(ps.__file__)), "--version", "v2", "--data", str(tmp), "--out", str(tmp / "o2")],
                            capture_output=True, text=True)
        assert r2.returncode == 0, r2.stderr[-3000:]
        t2 = (tmp / "o2" / "summary.md").read_text()
        assert "（v2）" in t2 and "0.45%" in t2 and "### 日盤" in t2, t2[:500]
        g2 = pd.read_csv(tmp / "o2" / "train_grid.csv")
        assert "固定0.27%" in set(g2.stop) and "固定120" not in set(g2.stop)


if __name__ == "__main__":
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            print("ok", k)
