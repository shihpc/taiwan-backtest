"""回吐策略最終樣本外測試（照 docs/FINAL_TEST_SPEC.md 凍結規則；只讀本機資料、不連網、不下單）。

主機上跑：
    python3 scripts/final_test.py          # 正式最終測試：2026-08-21 起到資料最後一天
    python3 scripts/final_test.py --start 2023-08-14 --end 2026-08-20 --data <目錄> --out <目錄>
                                           # 只供重現研究數字對照，不算最終測試
讀：data/backfill/ 的 mtx_bars.parquet（日盤）、us_daily.parquet（TSM、^GSPC）、trading_days.parquet，
    以及 output/backfill/report.json（只拿來列異常）
寫：output/final_test/summary.md、trades.csv、trades_simple.csv（只有逐筆結果，沒有原始行情）
規格檔 sha256 不符就停下；正式結果已存在時不覆寫（要重跑請加 --overwrite）。

資料完整性處理（不改規則，只是不拿不對的資料去算）：
- 前一個有資料的日盤若不是「前一交易日」，前收無法照規格取得 → 該日不評估、列在 summary。
- 前 20 個交易日缺資料超過 2 天 → 大震盪日無法判定 → 該日不評估。缺 1~2 天時用其餘天數平均。
- ADR 日期必須是 D 前最後一個美股交易日（用下面寫死的 NYSE 休市表判斷，不依賴同一份資料），且前一筆 TSM 收盤是
  再前一個美股交易日；否則該日不評估（遇到臨時休市也會被列為不評估，寧可少算一天也不用跨日報酬）。
  TSM 收盤有缺值或同日重複就停下。
- 日盤少於 200 根（研究口徑）的日子不評估、也不當前收。
- 沒有 08:45 那根、或最後一根不是 13:44 的日子不評估，但前收照規格取 13:44（含）以前最後一根。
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
REPORT = ROOT / "output" / "backfill" / "report.json"
BIG_Q = 0.5629          # 大震盪日門檻（訓練段 70 分位，凍結）
STOP = 0.01
FINAL_START = "2026-08-21"
# NYSE 全日休市（含週六節日提前到週五、週日節日延到週一，以及 2025-01-09 卡特國葬）
NYSE_HOLIDAYS = {
    "2023-01-02", "2023-01-16", "2023-02-20", "2023-04-07", "2023-05-29", "2023-06-19", "2023-07-04", "2023-09-04",
    "2023-11-23", "2023-12-25",
    "2024-01-01", "2024-01-15", "2024-02-19", "2024-03-29", "2024-05-27", "2024-06-19", "2024-07-04", "2024-09-02",
    "2024-11-28", "2024-12-25",
    "2025-01-01", "2025-01-09", "2025-01-20", "2025-02-17", "2025-04-18", "2025-05-26", "2025-06-19", "2025-07-04",
    "2025-09-01", "2025-11-27", "2025-12-25",
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03", "2026-09-07",
    "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18", "2027-07-05", "2027-09-06",
    "2027-11-25", "2027-12-24",
}
CAL_END = "2027-12-31"
OPEN_END = "9999-12-31"


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def check_spec():
    if sha(SPEC) != SPEC_SHA:
        sys.exit("FINAL_TEST_SPEC.md 的 sha256 和凍結值不同，停止")


def ymd(s) -> pd.Series:
    return pd.to_datetime(pd.Series(s)).dt.strftime("%Y-%m-%d")


def load_days(bars: pd.DataFrame, tdays: list[str]) -> tuple[list[dict], dict]:
    """日盤 08:45~13:44（不含 13:45 定盤那根）。回傳可用的日子，以及不評估日與原因。"""
    b = bars[bars.session == "day"].copy()
    b["ts"] = pd.to_datetime(b["ts"])
    b["trade_date"] = ymd(b["trade_date"]).values
    b["hm"] = b["ts"].dt.strftime("%H:%M")
    b = b[(b.hm >= "08:45") & (b.hm <= "13:44")]
    skipped: dict[str, str] = {}
    good: dict[str, dict] = {}
    for d, g in b.groupby("trade_date", sort=True):
        g = g.sort_values("ts")
        if len(g) < 200:
            skipped[d] = f"日盤只有 {len(g)} 根（少於 200 根）"
            continue
        bad = []
        if g.hm.iloc[0] != "08:45":
            bad.append(f"沒有 08:45 那根（第一根 {g.hm.iloc[0]}）")
        if g.hm.iloc[-1] != "13:44":
            bad.append(f"最後一根是 {g.hm.iloc[-1]}，不是 13:44")
        good[d] = dict(date=d, hm=g.hm.values, o=g.open.values.astype(float), h=g.high.values.astype(float),
                       l=g.low.values.astype(float), c=g.close.values.astype(float),
                       contract=str(g["contract"].iloc[0]) if "contract" in g else "", own_issue="；".join(bad) or None,
                       short_end=g.hm.iloc[-1] < "13:30")
    if len(set(tdays)) != len(tdays):
        sys.exit("trading_days 有重複日期，停止")
    extra = sorted((set(good) | set(skipped)) - set(tdays))
    if extra:
        sys.exit(f"有 K 棒的日子不在 trading_days 裡：{extra[:5]}，停止（否則前收會接錯）")
    lo, hi = (min(good), max(good)) if good else ("", "")
    for d in tdays:
        if d not in good and d not in skipped and lo <= d <= hi:
            skipped[d] = "沒有日盤資料"
    days = []
    for i, d in enumerate(tdays):
        if d not in good:
            continue
        dd = good[d]
        dd["range_pct"] = (dd["h"].max() - dd["l"].min()) / dd["o"][0]
        prev = tdays[i - 1] if i > 0 else None
        ok = prev in good and not good[prev]["short_end"]
        dd["prev_close"] = good[prev]["c"][-1] if ok else np.nan
        dd["prev_contract"] = good[prev]["contract"] if prev in good else ""
        dd["prev_issue"] = None if ok else (
            f"前一交易日日盤只到 {good[prev]['hm'][-1]}，前收不可靠" if prev in good else
            ("前一交易日沒有可用日盤" if prev else "沒有前一交易日"))
        win = [good[x]["range_pct"] for x in tdays[max(0, i - 20):i] if x in good]
        n_missing = min(i, 20) - len(win)
        dd["avg_range20"] = float(np.mean(win)) if i >= 20 and n_missing <= 2 else np.nan
        dd["range_issue"] = None if dd["avg_range20"] == dd["avg_range20"] else (
            "前 20 個交易日不足" if i < 20 else f"前 20 個交易日缺 {n_missing} 天")
        m = dd["hm"] <= "09:14"
        dd["or30r"] = (dd["h"][m].max() - dd["l"][m].min()) / dd["o"][0] / dd["avg_range20"]
        days.append(dd)
    return days, skipped


def us_sessions(before: str, n: int = 2) -> list[str]:
    """D 之前最後 n 個美股交易日（新到舊），依平日扣掉 NYSE 休市表。"""
    if before < "2023-01-03" or before > CAL_END:
        sys.exit(f"{before} 超出寫死的 NYSE 休市表範圍（到 {CAL_END}），請先補休市表")
    out, x = [], pd.Timestamp(before)
    while len(out) < n:
        x -= pd.Timedelta(days=1)
        s = x.strftime("%Y-%m-%d")
        if x.weekday() < 5 and s not in NYSE_HOLIDAYS:
            out.append(s)
    return out


def us_table(us: pd.DataFrame) -> pd.DataFrame:
    """TSM 每個美股交易日的收盤對收盤報酬；附上前一筆日期，供檢查報酬沒有跨過缺日。"""
    u = us.copy()
    u["date"] = ymd(u["date"]).values
    t = u[u.stock_id == "TSM"].sort_values("date")
    if t.empty:
        sys.exit("us_daily 沒有 TSM，停止")
    if t.date.duplicated().any():
        sys.exit(f"TSM 有重複日期：{t.date[t.date.duplicated()].tolist()[:5]}，停止")
    if t.Close.isna().any() or (t.Close <= 0).any():
        sys.exit(f"TSM 有缺值或非正收盤：{t.date[t.Close.isna() | (t.Close <= 0)].tolist()[:5]}，停止")
    t = t[["date", "Close"]].reset_index(drop=True)
    t["prev_date"] = t.date.shift(1)
    t["ret"] = t.Close / t.Close.shift(1) * 100 - 100
    return t


def adr_for(t: pd.DataFrame, d: str) -> tuple[float, str | None, str | None]:
    """回傳 (ADR%, ADR 日期, 問題)。ADR＝D 前最後一個美股交易日的 TSM 收盤對收盤。"""
    last2 = us_sessions(d, 2)
    prev = t[t.date < d]
    if len(prev) < 2:
        return np.nan, None, "TSM 資料不足"
    r = prev.iloc[-1]
    if r.date != last2[0]:
        return np.nan, r.date, f"沒有 {last2[0]}（D 前最後美股交易日）的 TSM 收盤，最後一筆是 {r.date}"
    if r.prev_date != last2[1]:
        return np.nan, r.date, f"TSM {r.date} 的前一筆是 {r.prev_date}，缺 {last2[1]}，報酬會跨兩天"
    return float(r.ret), r.date, None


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


def evaluate(days, us_t, start, end, rule, skipped=None):
    """rule＝tree（凍結入場樹＋出場樹）或 simple（|ADR|≥2%、停損／回補前收／收盤）。"""
    rows = []
    for d in days:
        if not (start <= d["date"] <= end):
            continue
        a, adate, issue = adr_for(us_t, d["date"])
        issue = issue or d["prev_issue"] or d["range_issue"] or d["own_issue"]
        if issue:
            if skipped is not None:
                skipped[d["date"]] = issue + (f"［ADR {a:+.2f}%{'，|ADR|≥1% 可能本來會進場' if abs(a) >= 1 else ''}］" if a == a else "")
            continue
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
        rows.append(dict(date=d["date"], adr_date=adate, adr_pct=round(a, 3), gap_pct=round(gap, 3),
                         gap_ratio=round(gratio, 3), side=side, big_day=big, or30r=round(d["or30r"], 4),
                         keep_target=keep, contract=d["contract"], prev_contract=d["prev_contract"],
                         roll_day=bool(d["contract"] and d["prev_contract"] and d["contract"] != d["prev_contract"]),
                         entry=d["o"][0], prev_close=d["prev_close"], gross_pts=round(gross, 2), how=how, exit_hm=t))
    return pd.DataFrame(rows)


def stats(t: pd.DataFrame, cost: int) -> dict:
    """回傳未四捨五入的數字；判定用這些，顯示時才四捨五入。最大回撤從 0 起算。"""
    if t.empty:
        return dict(n=0)
    net = t.gross_pts - cost
    pct = net / t.entry * 100
    eq = pd.concat([pd.Series([0.0]), pct.cumsum()], ignore_index=True)
    w, ls = net[net > 0], net[net <= 0]
    return dict(n=int(len(t)), win_pct=float((net > 0).mean() * 100), ev_pct=float(pct.mean()), ev_pts=float(net.mean()),
                total_pct=float(pct.sum()), total_pts=float(net.sum()),
                payoff=float(w.mean() / -ls.mean()) if len(w) and len(ls) and ls.mean() < 0 else None,
                max_loss_pct=float(pct.min()), mdd_pct=float((eq.cummax() - eq).max()))


def verdict(s5, s10):
    if s5.get("n", 0) == 0:
        return {"有交易": False}
    return {"5 點成本每筆期望值 > 0": s5["ev_pct"] > 0, "10 點成本總損益 > 0": s10["total_pts"] > 0,
            "勝率 ≥ 50%（5 點成本）": s5["win_pct"] >= 50,
            "最大回撤 ≤ 8%（5 點成本，每筆 % 累加、從 0 起算）": s5["mdd_pct"] <= 8}


def fmt(cost, st):
    if st["n"] == 0:
        return f"- {cost} 點成本：沒有交易"
    pay = "—" if st["payoff"] is None else f"{st['payoff']:.2f}"
    return (f"- {cost} 點成本：{st['n']} 筆，勝率 {st['win_pct']:.1f}%，每筆 {st['ev_pct']:+.3f}%（{st['ev_pts']:+.1f} 點），"
            f"累計 {st['total_pct']:+.2f}%（{st['total_pts']:+.0f} 點），賺賠比 {pay}，單筆最大虧 {st['max_loss_pct']:.2f}%，"
            f"最大回撤 {st['mdd_pct']:.2f}%")


def anomalies(trade_dates: set, excluded: dict, p: Path) -> list[str]:
    """把補資料報告裡的異常列出來，並標出是否落在有交易或被排除的日子。"""
    if not p.exists():
        return [f"找不到 {p}，略過異常核對"]
    r = json.loads(p.read_text())

    def hit(d):
        d = str(d)[:10]
        if d in trade_dates:
            return "（有交易）"
        if d in excluded:
            return f"（該日不評估：{excluded[d]}）"
        return "（沒交易）"
    out = [f"報告產生時間：{r.get('generated_at')}"]
    if r.get("fatal"):
        out.append(f"補資料報告的致命錯誤：{r['fatal']}")
        return out
    out.append(f"高低顛倒或非正價 {r.get('bad_ohlc')} 根；重複時間 {r.get('dup_ts')} 根")
    for d in r.get("missing_day_session", []):
        out.append(f"缺日盤：{d}{hit(d)}")
    v = r.get("vs_all_bars")
    if v:
        out.append(f"日盤和舊 all_bars 重疊 {v.get('overlap_minutes')} 分鐘，收盤相同 {v.get('same_close')}、差 2 點內 {v.get('within_2pts')}")
    jumps = r.get("jump_1min_gt3pct", [])
    if len(jumps) >= 50:
        out.append("1 分鐘漲跌超過 3% 的清單被截在 50 筆，可能還有更多")
    for td, sess, ts in jumps:
        note = hit(td) if sess == "day" else "（夜盤，規則不用夜盤）"
        out.append(f"1 分鐘漲跌超過 3%：{td} {sess} {ts}{note}")
    for d in r.get("rolls_outside_settlement_window", []):
        out.append(f"不在結算日附近的換月：{d}{hit(d)}")
    for d, k in r.get("short_day_session", {}).items():
        out.append(f"日盤少於 280 根：{d} 只有 {k} 根{hit(d)}")
    w = r.get("ohlc_vs_daily", {})
    for sess in ("day", "night"):
        v = w.get(sess, {})
        if v and v.get("matched_rows", 0) < v.get("n", 0):
            out.append(f"{sess} 盤有 {v['n'] - v['matched_rows']} 天對不到官方日資料的合約")
        if v.get("max_diff"):
            note = "（規則只用日盤）" if sess == "night" else ""
            worst = [f"{x[0]}{hit(x[0]) if sess == 'day' else ''} 差 {x[-1]}" for x in v.get("worst", [])]
            out.append(f"{sess} 盤 OHLC 和官方日資料最大差 {v['max_diff']} 點：{worst}{note}")
    for sym, v in r.get("us", {}).items():
        for d in v.get("big_moves_gt25pct", []):
            out.append(f"{sym} 單日漲跌超過 25%：{d}" + ("（規則只用 TSM）" if sym != "TSM" else ""))
        if sym == "TSM":
            out.append(f"TSM：最後一天 {v.get('last')}，重複日 {v.get('dup_dates')}，壞價 {v.get('bad_close')}，"
                       f"超過 5 天空檔 {v.get('gaps_gt5days')}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=FINAL_START)
    ap.add_argument("--end", default=OPEN_END)
    ap.add_argument("--data", default=str(BF), help="補資料目錄（預設 data/backfill）")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--report", default=str(REPORT))
    ap.add_argument("--overwrite", action="store_true", help="正式結果已存在時仍覆寫")
    a = ap.parse_args()
    check_spec()
    bf, out_dir = Path(a.data), Path(a.out)
    official = (a.start == FINAL_START and a.end == OPEN_END and bf.resolve() == BF.resolve()
                and Path(a.report).resolve() == REPORT.resolve())
    if official and (out_dir / "summary.md").exists() and not a.overwrite:
        sys.exit(f"{out_dir / 'summary.md'} 已有正式結果，不覆寫；確定要重跑請加 --overwrite")
    files = {n: bf / n for n in ("mtx_bars.parquet", "us_daily.parquet", "trading_days.parquet")}
    for f in files.values():
        if not f.exists():
            sys.exit(f"找不到 {f}")
    bars = pd.read_parquet(files["mtx_bars.parquet"])
    us = pd.read_parquet(files["us_daily.parquet"])
    tdays = sorted(ymd(pd.read_parquet(files["trading_days.parquet"])["date"]).tolist())
    days, excluded = load_days(bars, tdays)
    if not days:
        sys.exit("沒有可用的日盤資料")
    us_t = us_table(us)
    res = {}
    for k in ("tree", "simple"):
        sk: dict = {}
        res[k] = evaluate(days, us_t, a.start, a.end, k, sk)
        if k == "tree":
            excluded.update(sk)
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = "" if official else f"_{a.start}_{a.end}"
    res["tree"].to_csv(out_dir / f"trades{tag}.csv", index=False)
    res["simple"].to_csv(out_dir / f"trades_simple{tag}.csv", index=False)
    last = days[-1]["date"]
    end = min(a.end, last)
    in_win = [d for d in tdays if a.start <= d <= end]
    ex_win = {d: v for d, v in excluded.items() if a.start <= d <= end}
    lines = [f"# 回吐策略{'最終樣本外測試' if official else '重現對照（不是最終測試）'}", "",
             f"期間：{a.start} ~ {end}；交易日 {len(in_win)} 天，其中不評估 {len(ex_win)} 天；規格 sha256 已核對",
             f"資料：K 棒最後一天 {last}；TSM 最後一天 {us_t.date.iloc[-1]}；美股日曆用程式內 NYSE 休市表",
             f"程式：final_test.py sha256 {sha(Path(__file__))[:16]}"]
    lines += [f"- {n} sha256 {sha(f)[:16]}" for n, f in files.items()]
    rp = Path(a.report)
    if rp.exists() and rp.stat().st_mtime < max(f.stat().st_mtime for f in files.values()):
        lines.append("- 注意：補資料報告比資料檔舊，異常清單可能不是這份資料的")
    lines.append("")
    for k, nm in (("tree", "凍結規則（入場樹＋出場樹）"), ("simple", "簡單規則對照")):
        s5, s10 = stats(res[k], 5), stats(res[k], 10)
        lines.append(f"## {nm}")
        lines += [fmt(5, s5), fmt(10, s10)]
        if k == "tree":
            for c, ok in verdict(s5, s10).items():
                lines.append(f"- {'通過' if ok else '未過'}：{c}")
        if not res[k].empty:
            lines.append(f"- 出場方式：{res[k].how.value_counts().to_dict()}")
            rd = res[k].loc[res[k].roll_day, "date"].tolist()
            lines.append(f"- 換月日交易（跳空含遠近月價差）：{rd if rd else '無'}")
        lines.append("")
    lines.append("## 不評估的日子")
    lines += [f"- {d}：{v}" for d, v in sorted(ex_win.items())] or ["- 無"]
    lines.append("")
    lines.append("## 資料異常（來自補資料報告）")
    tds = {str(x) for k in res for x in (res[k].date if not res[k].empty else [])}
    lines += [f"- {x}" for x in anomalies(tds, excluded, Path(a.report))]
    txt = "\n".join(lines) + "\n"
    (out_dir / f"summary{tag}.md").write_text(txt)
    print(txt)


if __name__ == "__main__":
    main()
