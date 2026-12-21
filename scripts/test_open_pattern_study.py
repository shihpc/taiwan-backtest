"""open_pattern_study 規則機制測試（合成 K 棒）。python3 scripts/test_open_pattern_study.py"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import open_pattern_study as m  # noqa: E402
from test_open_hour_study import day  # noqa: E402  共用合成日


def first15(level, lo, hi, after, n=299):
    p = [level] + [lo if i % 2 else hi for i in range(14)]
    return p + list(after) + [after[-1]] * (n - 15 - len(after))


def test_p1_long_tp():
    # 前收 10000，開 10150（+1.5%）；第一段 10120–10180；09:00 收 10190 突破 → 09:01 進 10190；停損 10120；停利 10240.95
    s = day(first15(10150, 10120, 10180, [10190, 10200, 10260, 10300]), 10000)
    r = m.rule_orb15(s, 0.5)
    assert r and r["d"] == 1 and r["t_in"] == "09:01" and r["entry"] == 10190 and r["stop"] == 10120, r
    assert r["why"] == "停利" and abs(r["exit"] - 10190 * 1.005) < 1e-6, r
    r2 = m.rule_orb15(s, None)
    assert r2["why"] == "收盤" and r2["exit"] == 10300


def test_first_break_against_gap_skips_day():
    s = day(first15(10150, 10120, 10180, [10110, 10300]), 10000)
    assert m.rule_orb15(s, 0.5) is None


def test_small_gap_skipped():
    s = day(first15(10050, 10020, 10080, [10090, 10300]), 10000)
    assert m.rule_orb15(s, 0.5) is None


def test_short_stop():
    s = day(first15(9850, 9820, 9880, [9810, 9800, 9890, 9700]), 10000)   # 向下跳空，跌破後反彈過 9880 → 停損
    r = m.rule_orb15(s, None)
    assert r["d"] == -1 and r["why"] == "停損" and r["exit"] == 9880, r


def test_describe_day():
    s = day(first15(10150, 10120, 10180, [10190, 10300]), 10000)
    x = m.describe_day(s)
    assert abs(x["gap"] - 1.5) < 1e-9 and x["seg"] == "≤2026-08-20" and x["ext10"]


if __name__ == "__main__":
    n = 0
    for k, f in list(globals().items()):
        if k.startswith("test_"):
            f()
            n += 1
    print(f"{n} 項測試通過")
