"""open_hour_study 的規則機制測試（合成 K 棒，不連網）。python3 scripts/test_open_hour_study.py"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import open_hour_study as m  # noqa: E402


def hms(n=300):
    out = []
    t = 8 * 60 + 45
    for i in range(n):
        out.append(f"{(t + i) // 60:02d}:{(t + i) % 60:02d}")
    return np.array(out[:n])


def day(path, P, vol=None):
    """path：每分鐘收盤價。開＝前一根收盤（第一根開＝path[0]），高低＝開收的極值。"""
    c = np.array(path, float)
    o = np.r_[c[0], c[:-1]]
    h, l = np.maximum(o, c), np.minimum(o, c)
    n = len(c)
    return dict(date="2026-01-05", hm=hms(n), o=o, h=h, l=l, c=c,
                v=np.array(vol if vol is not None else [100.0] * n), P=float(P), skip=None,
                G=(c[0] - P) / P * 100)


def flat_then(level_or, or_lo, or_hi, after, n=299):
    """前 60 根在 [or_lo, or_hi] 震盪，之後照 after 走。"""
    first = [level_or] + [or_lo if i % 2 else or_hi for i in range(59)]
    rest = list(after) + [after[-1]] * (n - 60 - len(after))
    return first + rest


def test_a_long_breakout_close_exit():
    # 前收 10000，開 10150（+1.5%），區間 10100–10200（回吐 33%），09:45 後突破走高
    path = flat_then(10150, 10100, 10200, [10210, 10250, 10300, 10400])
    s = day(path, 10000)
    r = m.rule_breakout(s, 1.0, "09:45", False, "收盤")
    assert r and r["d"] == 1 and r["stop"] == 10100, r
    assert r["t_in"] == "09:46" and r["entry"] == 10210, r   # 09:45 收 10210 突破 → 09:46 開（=前收 10210）
    assert r["exit"] == 10400 and r["why"] == "收盤"


def test_a_blocked_by_retrace():
    # 回吐 60% → 不做
    path = flat_then(10150, 10060, 10200, [10210, 10300])
    s = day(path, 10000)
    assert m.rule_breakout(s, 1.0, "09:45", False, "收盤") is None


def test_a_only_gap_direction_and_small_gap():
    path = flat_then(10150, 10100, 10200, [10090, 10000])   # 向上跳空卻跌破 → A 不做空
    s = day(path, 10000)
    assert m.rule_breakout(s, 1.0, "09:45", False, "收盤") is None
    r0 = m.rule_breakout(s, None, "09:45", False, "收盤")   # A0 雙向 → 做空
    assert r0 and r0["d"] == -1
    s2 = day(flat_then(10050, 10020, 10080, [10100, 10200]), 10000)   # 跳空 0.5% < 1%
    assert m.rule_breakout(s2, 1.0, "09:45", False, "收盤") is None


def test_stop_fill_gap_through():
    path = flat_then(10150, 10100, 10200, [10210, 10220, 10050, 10000])
    s = day(path, 10000)
    s["o"][62] = 10050   # 開盤直接越過停損 10100 → 以開盤價 10050 出場
    s["l"][62] = 10040
    r = m.rule_breakout(s, 1.0, "09:45", False, "收盤")
    assert r["why"] == "停損" and r["exit"] == 10050, r


def test_volume_filter_first_breakout_only():
    path = flat_then(10150, 10100, 10200, [10210, 10300])
    vol = [100.0] * 299
    s = day(path, 10000, vol)
    assert m.rule_breakout(s, 1.0, "09:45", True, "收盤") is None   # 量 1x → 不做
    vol[60] = 200.0
    s = day(path, 10000, vol)
    assert m.rule_breakout(s, 1.0, "09:45", True, "收盤")["d"] == 1


def test_1r_target():
    path = flat_then(10150, 10100, 10200, [10210, 10250, 10330, 10300])
    s = day(path, 10000)
    r = m.rule_breakout(s, 1.0, "09:45", False, "1R")   # 進 10210、停損 10100、停利 10320
    assert r["why"] == "停利" and r["exit"] == 10320, r


def test_addendum_mid_stop_and_tp():
    # 區間 10100–10200 → 中點 10150；進 10210；停利 0.8% ＝ 10291.68
    path = flat_then(10150, 10100, 10200, [10210, 10250, 10300, 10400])
    s = day(path, 10000)
    r = m.rule_breakout(s, 1.0, "09:45", False, "tp0.8", "mid")
    assert r["stop"] == 10150 and r["why"] == "停利" and abs(r["exit"] - 10210 * 1.008) < 1e-6, r
    path = flat_then(10150, 10100, 10200, [10210, 10220, 10140, 10400])   # 跌到 10140 → 中點停損
    s = day(path, 10000)
    r = m.rule_breakout(s, 1.0, "09:45", False, "收盤", "mid")
    assert r["why"] == "停損" and r["exit"] == 10150, r
    r = m.rule_breakout(s, 1.0, "09:45", False, "收盤")   # 現行停損 10100 沒碰到 → 收盤
    assert r["why"] == "收盤" and r["exit"] == 10400, r


def test_c_dip_entry_and_same_bar_stop():
    # 開 10200（+2%），第 3 根跌到 10140（回吐 30%＝10140）→ 進場，之後收高
    path = [10200, 10180, 10140, 10200, 10300] + [10300] * 295
    s = day(path, 10000)
    r = m.rule_dip(s, 1.0, "收盤")
    assert r["entry"] == 10140 and r["stop"] == 10060 and r["why"] == "收盤", r
    # 同一根就跌到回吐 70%（10060）→ 當作停損
    path = [10200, 10180, 10050, 10200] + [10300] * 296
    s = day(path, 10000)
    r = m.rule_dip(s, 1.0, "收盤")
    assert r["why"] == "停損" and r["exit"] == 10060, r


def test_load_days_skips():
    import pandas as pd
    rows = []
    for d, ctr in (("2026-01-20", "202601"), ("2026-01-21", "202601"), ("2026-01-22", "202602"),
                   ("2026-01-23", "202602"), ("2026-01-26", "202602")):
        for i, t in enumerate(hms(300)):
            rows.append(dict(ts=f"{d} {t}:00", date=d, open=1, high=1, low=1, close=1, volume=1, contract=ctr))
    b = pd.DataFrame(rows)
    td = ["2026-01-20", "2026-01-21", "2026-01-22", "2026-01-23", "2026-01-26"]
    days = m.load_days(b, td)
    sk = {s["date"]: s["skip"] for s in days}
    assert sk["2026-01-21"] == "結算日" and sk["2026-01-22"] == "結算次日", sk
    assert sk["2026-01-23"] is None and sk["2026-01-26"] is None
    days = m.load_days(b, ["2026-01-20", "2026-01-21", "2026-01-22", "2026-01-23", "2026-01-24", "2026-01-26"])
    assert {s["date"]: s["skip"] for s in days}["2026-01-26"] == "前一日缺資料"


if __name__ == "__main__":
    n = 0
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            n += 1
    print(f"{n} 項測試通過")
