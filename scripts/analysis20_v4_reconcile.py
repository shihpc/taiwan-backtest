#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
v4 研究 §1.3 對帳（先對帳、後搜尋）。執行：python3 scripts/analysis20_v4_reconcile.py（repo 根）
  C1 output/v18_bracket_modern.csv (tp==0 & sl==0.0075) vs BASE ideal 成本 2
  C2 audit/out/trades_modern.csv pnl_sl_gap0           vs BASE gap 成本 2 滑價 0
  C3 output/v18_bracket_hist.csv  (tp==0 & sl==0.0075) vs BASE ideal 成本 0
  C4 audit/out/trades_hist.csv    pnl_sl_gap0           vs BASE gap 成本 0
現代段只比訓練段列（date <= 2025-06-30）：既有檔讀入後立即切掉驗證段列，不進比較、不輸出。
輸出 output/v20_reconcile.csv：只含 check／date／match／diff（不輸出任何彙總損益、勝率、MDD）。
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import v4_engine as E  # noqa: E402

TOL = 1e-6


def ref_v18(path, train_only):
    df = pd.read_csv(E.ROOT / path, usecols=["date", "tp", "sl", "pnl"],
                     dtype={"date": str})
    if train_only:
        df = df[df.date <= E.TRAIN_END]          # 立即切掉驗證段列
        assert df.date.max() <= E.TRAIN_END
    df = df[(df.tp == 0) & (df.sl == 0.0075)]
    return dict(zip(df.date, df.pnl))


def ref_trades(path, train_only):
    df = pd.read_csv(E.ROOT / path, usecols=["date", "status", "pnl_sl_gap0"],
                     dtype={"date": str})
    if train_only:
        df = df[df.date <= E.TRAIN_END]          # 立即切掉驗證段列
        assert df.date.max() <= E.TRAIN_END
    df = df[df.status == "active"]
    return dict(zip(df.date, df.pnl_sl_gap0))


def mine(days, cost, model):
    _, tr = E.run_variant(days, E.BASE_CFG, cost=cost, slip=0.0, fill_model=model)
    return dict(zip(tr.date, tr.pnl))


def compare(tag, ref, new):
    rows = []
    for dt in sorted(set(ref) | set(new)):
        if dt in ref and dt in new:
            diff = float(new[dt] - ref[dt])
            rows.append((tag, dt, abs(diff) < TOL, diff))
        else:
            rows.append((tag, dt, False, np.nan))   # 日期集合不同
    return rows


def main():
    E.check_fingerprints()
    mod = E.load_days("modern_train")
    assert max(d["date"] for d in mod) <= E.TRAIN_END
    hist = E.load_days("hist")
    rows = []
    rows += compare("C1", ref_v18("output/v18_bracket_modern.csv", True),
                    mine(mod, 2.0, "ideal"))
    rows += compare("C2", ref_trades("audit/out/trades_modern.csv", True),
                    mine(mod, 2.0, "gap"))
    rows += compare("C3", ref_v18("output/v18_bracket_hist.csv", False),
                    mine(hist, 0.0, "ideal"))
    rows += compare("C4", ref_trades("audit/out/trades_hist.csv", False),
                    mine(hist, 0.0, "gap"))
    out = pd.DataFrame(rows, columns=["check", "date", "match", "diff"])
    out.to_csv(E.ROOT / "output/v20_reconcile.csv", index=False)
    ok = True
    for c, g in out.groupby("check"):
        bad = int((~g.match).sum())
        print(f"{c}: 比對日數 {len(g)}，不一致 {bad} -> {'一致' if bad == 0 else '不一致'}")
        ok &= bad == 0
    print("對帳：", "全部一致" if ok else "有不一致，中止")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
