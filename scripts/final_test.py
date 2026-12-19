"""回吐策略最終樣本外測試（照 docs/FINAL_TEST_SPEC.md 凍結規則；只讀本機資料、不連網、不下單）。

主機上跑：
    python3 scripts/final_test.py                  # 正式最終測試：2026-08-21 起到資料最後一天
    python3 scripts/final_test.py --start 2023-08-14 --end 2026-08-20   # 只供重現研究數字對照，不是最終測試
讀：data/backfill/mtx_bars.parquet（日盤）、us_daily.parquet（TSM）、trading_days.parquet、output/backfill/report.json
寫：output/final_test/summary.md、trades.csv（只有逐筆結果，沒有原始行情）
規格檔 sha256 不符就停下，避免規則被改過還照跑。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "FINAL_TEST_SPEC.md"
SPEC_SHA = "5a4b350c07bb0ce4a8d3c8c7fea3ef6a288d32c57a119a8d75be45954a7c8381"
BF = ROOT / "data" / "backfill"
OUT = ROOT / "output" / "final_test"
BIG_Q = 0.5629          # 大震盪日門檻（訓練段 70 分位，凍結）
STOP = 0.01
COSTS = (5, 10)
FINAL_START = "2026-08-21"


def check_spec():
    h = hashlib.sha256(SPEC.read_bytes()).hexdigest()
    if h != SPEC_SHA:
        sys.exit("FINAL_TEST_SPEC.md 的 sha256 和凍結值不同，停止")


def load_days(bars: pd.DataFrame) -> list[dict]:
    """日盤 08:45~13:44（不含 13:45 定盤那根），K 棒 <200 根的日子排除，與研究口徑一致。"""
    b = bars[bars.session == "day"].copy()
    b["ts"] = pd.to_datetime(b["ts"])
    b["hm"] = b["ts"].dt.strftime("%H:%M")
    b = b[(b.hm >= "08:45") & (b.hm <= "13:44")]
    days = []
    for d, g in b.groupby("trade_date", sort=True):
        if len(g) < 200:
            continue
        g = g.sort_values("ts")
        days.append(dict(date=str(d), hm=g.hm.values, o=g.open.values.astype(float), h=g.high.values.astype(float),
                         l=g.low.values.astype(float), c=g.close.values.astype(float)))
    rngs = []
    for i, dd in enumerate(days):
        dd["prev_close"] = days[i - 1]["c"][-1] if i > 0 else np.nan
        dd["range_pct"] = (dd["h"].max() - dd["l"].min()) / dd["o"][0]
        rngs.append(dd["range_pct"])
        dd["avg_range20"] = float(np.mean(rngs[i - 20:i])) if i >= 20 else np.nan
        m = dd["hm"] <= "09:14"
        dd["or30r"] = (dd["h"][m].max() - dd["l"][m].min()) / dd["o"][0] / dd["avg_range20"] if i >= 20 else np.nan
    return days


def adr_series(us: pd.DataFrame) -> pd.Series:
    t = us[us.stock_id == "TSM"].copy()
    t["date"] = pd.to_datetime(t["date"])
    t = t.sort_values("date").set_index("date")["Close"].astype(float)
    return t.pct_change() * 100


def run_unit(d, side, phase2_keep_target):
    """與研究 tree_bt.run_unit 同一套成交模型：每根先判停損，再判回補；09:15 起依葉節點決定是否保留停利。"""
    hm, o, h, l, c = d["hm"], d["o"], d["h"], d["l"], d["c"]
    ep = o[0]
    pc = d["prev_close"]
    st = ep * (1 - side * STOP)
    full = pc if side * (pc - ep) > 0 else None
    for i in range(len(hm)):
        if side == 1 and l[i] <= st:
            return side * ((min(st, o[i]) if i > 0 else st) - ep), "停損", hm[i]
        if side == -1 and h[i] >= st:
            return side * ((max(st, o[i]) if i > 0 else st) - ep), "停損", hm[i]
        tg = full if (hm[i] < "09:15" or phase2_keep_target) else None
        if tg is not None and ((side == 1 and h[i] >= tg + 1) or (side == -1 and l[i] <= tg - 1)):
            return side * (tg - ep), "回補", hm[i]
    return side * (c[-1] - ep), "收盤", hm[-1]


def evaluate(days, adr, start, end, rule):
    rows = []
    for d in days:
        if not (start <= d["date"] <= end):
            continue
        if not (d["prev_close"] == d["prev_close"]):
            continue
        if not (d["avg_range20"] == d["avg_range20"]):
            continue
        prev = adr[adr.index < pd.Timestamp(d["date"])].dropna()
        if prev.empty:
            continue
        a = float(prev.iloc[-1])
        gap = (d["o"][0] / d["prev_close"] - 1) * 100
        gratio = gap * np.sign(a) / abs(a) if a != 0 else np.nan
        if rule == "tree":
            enter = abs(a) >= 2 or (1 <= abs(a) < 2 and gratio < 0.2)
        else:
            enter = abs(a) >= 2
        if not enter:
            continue
        side = -int(np.sign(a))
        big = bool(d["or30r"] >= BIG_Q)
        keep = True if rule == "simple" else (abs(a) >= 4 or big)
        gross, how, t = run_unit(d, side, keep)
        rows.append(dict(date=d["date"], adr_pct=round(a, 3), gap_pct=round(gap, 3), side=side, big_day=big,
                         keep_target=keep, entry=d["o"][0], gross_pts=gross, how=how, exit_hm=t))
    return pd.DataFrame(rows)


def stats(t: pd.DataFrame, cost: int) -> dict:
    if t.empty:
        return dict(n=0)
    net = t.gross_pts - cost
    pct = net / t.entry * 100
    eq = pct.cumsum()
    w, ls = net[net > 0], net[net <= 0]
    f = lambda x, k: round(float(x), k)
    return dict(n=int(len(t)), win_pct=f((net > 0).mean() * 100, 1), ev_pct=f(pct.mean(), 3), ev_pts=f(net.mean(), 1),
                total_pct=f(pct.sum(), 2), total_pts=f(net.sum(), 0),
                payoff=f(w.mean() / -ls.mean(), 2) if len(w) and len(ls) else None,
                max_loss_pct=f(pct.min(), 2), mdd_pct=f((eq.cummax() - eq).max(), 2))


def verdict(s5, s10):
    checks = {"5 點成本每筆期望值 > 0": s5.get("ev_pct", -1) > 0, "10 點成本總損益 > 0": s10.get("total_pts", -1) > 0,
              "勝率 ≥ 50%": s5.get("win_pct", 0) >= 50, "最大回撤 ≤ 8%": s5.get("mdd_pct", 99) <= 8}
    return checks


def anomalies(trade_dates: set, p: Path) -> list[str]:
    """把補資料報告裡的異常列出來，並標出哪些落在有交易的日子（會影響結果的才要處理）。"""
    if not p.exists():
        return [f"找不到 {p}，略過異常核對"]
    r = json.loads(p.read_text())
    hit = lambda d: "（有交易）" if str(d)[:10] in trade_dates else "（沒交易，不影響）"
    out = []
    for td, sess, ts in r.get("jump_1min_gt3pct", []):
        note = hit(td) if sess == "day" else "（夜盤，規則不用夜盤）"
        out.append(f"1 分鐘漲跌超過 3%：{td} {sess} {ts}{note}")
    for d in r.get("rolls_outside_settlement_window", []):
        out.append(f"不在結算日附近的換月：{d}{hit(d)}")
    rolls = [x["date"] for x in r.get("rolls", [])]
    tr = sorted(d for d in rolls if d in trade_dates)
    out.append(f"有交易的換月日（開盤跳空含遠近月價差）：{tr if tr else '無'}")
    for d, k in r.get("short_day_session", {}).items():
        out.append(f"日盤少於 280 根：{d} 只有 {k} 根{hit(d)}")
    w = r.get("ohlc_vs_daily", {})
    for sess in ("day", "night"):
        v = w.get(sess, {})
        if v.get("max_diff"):
            note = "（規則只用日盤）" if sess == "night" else ""
            out.append(f"{sess} 盤 OHLC 和官方日資料最大差 {v['max_diff']} 點：{v.get('worst')}{note}")
    for sym, v in r.get("us", {}).items():
        for d in v.get("big_moves_gt25pct", []):
            out.append(f"{sym} 單日漲跌超過 25%：{d}" + ("（規則只用 TSM）" if sym != "TSM" else ""))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=FINAL_START)
    ap.add_argument("--end", default="9999-12-31")
    ap.add_argument("--data", default=str(BF), help="補資料目錄（預設 data/backfill）")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--report", default=str(ROOT / "output" / "backfill" / "report.json"))
    a = ap.parse_args()
    check_spec()
    bf, out_dir = Path(a.data), Path(a.out)
    bars = pd.read_parquet(bf / "mtx_bars.parquet")
    us = pd.read_parquet(bf / "us_daily.parquet")
    days = load_days(bars)
    adr = adr_series(us)
    official = a.start == FINAL_START and a.end == "9999-12-31"
    out_dir.mkdir(parents=True, exist_ok=True)
    res = {k: evaluate(days, adr, a.start, a.end, k) for k in ("tree", "simple")}
    tag = "" if official else f"_{a.start}_{a.end}"
    res["tree"].to_csv(out_dir / f"trades{tag}.csv", index=False)
    res["simple"].to_csv(out_dir / f"trades_simple{tag}.csv", index=False)
    lines = [f"# 回吐策略{'最終樣本外測試' if official else '重現對照（不是最終測試）'}", "",
             f"期間：{a.start} ~ {min(a.end, days[-1]['date'])}；規格 sha256 已核對", ""]
    for k, nm in (("tree", "凍結規則（入場樹＋出場樹）"), ("simple", "簡單規則對照")):
        s5, s10 = stats(res[k], 5), stats(res[k], 10)
        lines.append(f"## {nm}")
        for cost, st in ((5, s5), (10, s10)):
            if st["n"] == 0:
                lines.append(f"- {cost} 點成本：沒有交易")
                continue
            lines.append(f"- {cost} 點成本：{st['n']} 筆，勝率 {st['win_pct']}%，每筆 {st['ev_pct']}%（{st['ev_pts']} 點），"
                         f"累計 {st['total_pct']}%（{st['total_pts']:.0f} 點），賺賠比 {st['payoff']}，單筆最大虧 {st['max_loss_pct']}%，最大回撤 {st['mdd_pct']}%")
        if k == "tree":
            for c, ok in verdict(s5, s10).items():
                lines.append(f"- {'通過' if ok else '未過'}：{c}")
        if not res[k].empty:
            lines.append(f"- 出場方式：{res[k].how.value_counts().to_dict()}")
        lines.append("")
    lines.append("## 資料異常（來自補資料報告）")
    lines += [f"- {x}" for x in anomalies({str(x) for k in res for x in (res[k].date if not res[k].empty else [])}, Path(a.report))]
    txt = "\n".join(lines) + "\n"
    (out_dir / f"summary{tag}.md").write_text(txt)
    print(txt)


if __name__ == "__main__":
    main()
