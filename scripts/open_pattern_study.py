"""開盤樣態研究：08:45–09:00、09:00–10:00 的描述統計＋兩條凍結規則（只輸出統計，不下單）。

規格：docs/OPEN_PATTERN_SPEC.md（跑前核對 sha256）。

主機（資料先用回補腳本補到今天）：
    python3 scripts/open_pattern_study.py
本地（data/all_bars.parquet，只有日盤到 2026-08-20，沒有夜盤表）：
    python3 scripts/open_pattern_study.py --local

輸出：output/open_pattern_study/summary.md、trades.csv（含價格，已列入 .gitignore，不推公開 repo）。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import open_hour_study as ohs  # noqa: E402  共用讀檔與排除日（結算日、換約、缺資料）

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "OPEN_PATTERN_SPEC.md"
SPEC_SHA = "5b1e0ea2607f5c27300fea48d3bf65e2c9fd630e4f100fd43f6d7ee82b229986"
BF = ROOT / "data" / "backfill"
OUT = ROOT / "output" / "open_pattern_study"
SEEN_END, QUASI_END = "2026-08-20", "2026-12-21"
COSTS = (5, 10)
GAP_T = 1.0
TP = {"P1": 0.5, "P2": None}


def check_spec():
    if hashlib.sha256(SPEC.read_bytes()).hexdigest() != SPEC_SHA:
        sys.exit("OPEN_PATTERN_SPEC.md 的 sha256 和寫定值不同，停止")


def seg_of(d: str) -> str:
    if d <= SEEN_END:
        return "≤2026-08-20"
    return "08-21～12-21" if d <= QUASI_END else "12-22 以後"


# ---------------- 描述 ----------------
def describe_day(s: dict) -> dict | None:
    hm = list(s["hm"])
    if "09:00" not in hm or "10:00" not in hm:
        return None
    i9, i10 = hm.index("09:00"), hm.index("10:00")
    o, h, l, c = s["o"], s["h"], s["l"], s["c"]
    O, P = o[0], s["P"]
    c9, c10, cl = c[i9 - 1], c[i10 - 1], c[-1]
    g = (O / P - 1) * 100
    gs = np.sign(g) if g != 0 else 1.0
    r1 = (c9 / O - 1) * 100
    return dict(date=s["date"], y=s["date"][:4], seg=seg_of(s["date"]), gap=g, gs=gs,
                r1=r1, r2=(c10 / c9 - 1) * 100, r3=(cl / c10 - 1) * 100, roc=(cl / O - 1) * 100,
                r9c=(cl / c9 - 1) * 100,
                rng1=(h[:i9].max() - l[:i9].min()) / O * 100, rng2=(h[i9:i10].max() - l[i9:i10].min()) / O * 100,
                rngd=(h.max() - l.min()) / O * 100,
                ext9=bool(h[:i9].max() >= h.max() or l[:i9].min() <= l.min()),
                ext10=bool(h[:i10].max() >= h.max() or l[:i10].min() <= l.min()))


def gap_cls(g: float) -> str:
    a = abs(g)
    return "<0.3%" if a < 0.3 else ("0.3～1%" if a < 1.0 else "≥1%")


def first_cls(r1g: float) -> str:
    return "續強" if r1g > 0.1 else ("回吐" if r1g < -0.1 else "持平")


def describe(dd: pd.DataFrame, night: pd.DataFrame | None) -> list[str]:
    L = ["## 一、描述（只描述，不是規則）", ""]
    # 分段只看 2026 年起（標籤加「2026 起」以免和規則表的全期分段混淆）
    groups = [(y, g) for y, g in dd.groupby("y")] + [(f"2026 起 {s}", g) for s, g in dd[dd.y >= "2026"].groupby("seg")]
    L += ["漲跌幅為絕對值中位數。", "",
          "期間 | 日數 | 跳空 | 第一段漲跌 | 第二段漲跌 | 10:00→收盤漲跌 | 第一段振幅 | 第二段振幅 | 全日振幅 | 09:00 前出全日高或低 | 10:00 前出全日高或低",
          "---|---|---|---|---|---|---|---|---|---|---"]
    for name, g in groups:
        L.append(f"{name} | {len(g)} | {g.gap.abs().median():.2f}% | {g.r1.abs().median():.2f}% | {g.r2.abs().median():.2f}% | "
                 f"{g.r3.abs().median():.2f}% | {g.rng1.median():.2f}% | {g.rng2.median():.2f}% | "
                 f"{g.rngd.median():.2f}% | {g.ext9.mean() * 100:.0f}% | {g.ext10.mean() * 100:.0f}%")
    L += ["", "相關係數 | " + " | ".join(n for n, _ in groups), "---|" + "---|" * len(groups)]
    for lab, a, b in (("跳空→第一段", "gap", "r1"), ("第一段→第二段", "r1", "r2"), ("第二段→10:00 到收盤", "r2", "r3"),
                      ("跳空→開盤到收盤", "gap", "roc"), ("第一段→09:00 到收盤", "r1", "r9c")):
        L.append(lab + " | " + " | ".join(f"{g[a].corr(g[b]):+.2f}" if len(g) > 5 else "–" for _, g in groups))
    d2 = dd.assign(r1g=dd.r1 * dd.gs, r2g=dd.r2 * dd.gs, r9g=dd.r9c * dd.gs)
    d2["gc"] = d2.gap.map(gap_cls)
    d2["fc"] = d2.r1g.map(first_cls)
    L += ["", "分格（第二段、09:00→收盤都以跳空方向計；格內：平均／正報酬比例／日數）", ""]
    for name, g in [(y, g) for y, g in d2.groupby("y")] + [(f"2026 起 {s}", g) for s, g in d2[d2.y >= "2026"].groupby("seg")]:
        L += [f"### {name}", "", "跳空 | 第一段 | 第二段 | 09:00→收盤", "---|---|---|---"]
        for (gc, fc), x in g.groupby(["gc", "fc"]):
            L.append(f"{gc} | {fc} | {x.r2g.mean():+.2f}% / {(x.r2g > 0).mean() * 100:.0f}% / {len(x)} | "
                     f"{x.r9g.mean():+.2f}% / {(x.r9g > 0).mean() * 100:.0f}% / {len(x)}")
        L.append("")
    if night is not None and len(night):
        n = dd.merge(night, on="date", how="inner")
        n = n.copy()
        n["nb"] = pd.cut(n.night_ret, [-99, -1, -0.3, 0.3, 1, 99], labels=["≤−1%", "−1～−0.3%", "±0.3%", "0.3～1%", "≥1%"])
        L += [f"### 夜盤（{n.date.min()}～{n.date.max()}，夜盤收相對前日日盤收）", "",
              "夜盤報酬 | 日數 | 開盤相對夜盤收 | 第一段 | 09:00→收盤 | 09:00→收盤 與夜盤同向比例",
              "---|---|---|---|---|---"]
        for k, x in n.groupby("nb", observed=True):
            same = (np.sign(x.r9c) == np.sign(x.night_ret)).mean() * 100
            L.append(f"{k} | {len(x)} | {x.open_vs_night.mean():+.2f}% | {x.r1.mean():+.2f}% | {x.r9c.mean():+.2f}% | {same:.0f}%")
        L.append("")
    return L


def night_table(bars: pd.DataFrame, P_by_date: dict) -> pd.DataFrame:
    nb = bars[bars.session == "night"].copy()
    if nb.empty:
        return pd.DataFrame()
    nb = nb.sort_values("ts")
    last = nb.groupby("date").close.last()
    rows = []
    for d, nc in last.items():
        if d in P_by_date:
            P, O = P_by_date[d]
            rows.append(dict(date=d, night_ret=(nc / P - 1) * 100, open_vs_night=(O / nc - 1) * 100))
    return pd.DataFrame(rows)


# ---------------- 規則 ----------------
def sim(s: dict, d: int, k: int, entry: float, stop: float, tp: float | None):
    h, l, o, c = s["h"], s["l"], s["o"], s["c"]
    tgt = entry * (1 + d * tp / 100) if tp else None
    for j in range(k, len(c)):
        if d > 0:
            if l[j] <= stop:
                return min(o[j], stop), "停損"
            if tgt is not None and h[j] >= tgt:
                return max(o[j], tgt), "停利"
        else:
            if h[j] >= stop:
                return max(o[j], stop), "停損"
            if tgt is not None and l[j] <= tgt:
                return min(o[j], tgt), "停利"
    return c[-1], "收盤"


def rule_orb15(s: dict, tp: float | None):
    hm = list(s["hm"])
    if "09:00" not in hm:
        return None
    i9 = hm.index("09:00")
    i12 = int(np.searchsorted(s["hm"], "12:01", side="left"))
    O, P = s["o"][0], s["P"]
    g = (O / P - 1) * 100
    if abs(g) < GAP_T:
        return None
    gs = 1 if g > 0 else -1
    hi1, lo1 = s["h"][:i9].max(), s["l"][:i9].min()
    c = s["c"]
    for j in range(i9, min(i12, len(c) - 1)):
        d = 1 if c[j] > hi1 else (-1 if c[j] < lo1 else 0)
        if d == 0:
            continue
        if d != gs:
            return None          # 第一次突破方向和跳空相反 → 當天不做
        k = j + 1
        entry = s["o"][k]
        stop = lo1 if d > 0 else hi1
        if d * (entry - stop) <= 0:   # 進場價已越過停損（下一根開盤反向大跳）→ 不做
            return None
        px, why = sim(s, d, k, entry, stop, tp)
        return dict(d=d, t_in=s["hm"][k], entry=entry, stop=stop, exit=px, why=why, gap=g)
    return None


def stats(g: pd.DataFrame) -> str:
    if g.empty:
        return "0 | – | – | – | – | – | –"
    r5 = g.ret5.values
    cum = np.cumsum(r5)
    mdd = float(np.max(np.maximum.accumulate(np.r_[0, cum]) - np.r_[0, cum]))
    return (f"{len(g)} | {(r5 > 0).mean() * 100:.1f}% | {r5.mean():+.3f}% | {g.ret10.mean():+.3f}% | "
            f"{r5.sum():+.2f}% | {mdd:.2f}% | {r5.min():+.2f}%")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", action="store_true")
    a = ap.parse_args()
    check_spec()
    night = None
    if a.local:
        b = pd.read_parquet(ROOT / "data" / "all_bars.parquet").reset_index()
        tdays = sorted(b["date"].astype(str).unique())
        bars_all = None
    else:
        bars_all = pd.read_parquet(BF / "mtx_bars.parquet").rename(columns={"trade_date": "date"})
        bars_all["date"] = pd.to_datetime(bars_all["date"]).dt.strftime("%Y-%m-%d")
        b = bars_all[bars_all.session == "day"]
        tdays = sorted(pd.to_datetime(pd.read_parquet(BF / "trading_days.parquet")["date"]).dt.strftime("%Y-%m-%d"))
    days = [s for s in ohs.load_days(b, tdays) if not s["skip"] and "P" in s]
    dd = pd.DataFrame([x for x in (describe_day(s) for s in days) if x])
    if bars_all is not None:
        night = night_table(bars_all, {s["date"]: (s["P"], s["o"][0]) for s in days})
    rows = []
    for s in days:
        for name, tp in TP.items():
            r = rule_orb15(s, tp)
            if r:
                pts = r["d"] * (r["exit"] - r["entry"])
                rows.append(dict(date=s["date"], y=s["date"][:4], seg=seg_of(s["date"]), rule=name, **r, pts=pts,
                                 **{f"ret{c}": (pts - c) / r["entry"] * 100 for c in COSTS}))
    tr = pd.DataFrame(rows)
    L = [f"# 開盤樣態研究（規格 sha256 {SPEC_SHA[:12]}…）", "",
         f"評估日數 {len(dd)}（{dd.date.min()} ～ {dd.date.max()}）。", ""]
    L += describe(dd, night)
    L += ["## 二、凍結規則（跳空 ≥1%、順跳空方向突破 08:45–08:59 區間；P1 停利 0.5%，P2 抱到收盤）", "",
          "P1／P2 是在 2024-01～2026-08 掃描後挑的，那段會高估；08-21～12-21 是準樣本外；12-22 以後才是真正樣本外。", "",
          "規則 | 期間 | 筆數 | 勝率 | 期望值(5點) | 期望值(10點) | 累計 | 最大回落 | 最差單筆(5點)",
          "---|---|---|---|---|---|---|---|---"]
    if not tr.empty:
        for name in TP:
            g0 = tr[tr.rule == name]
            for lab, g in [(y, g0[g0.y == y]) for y in sorted(g0.y.unique())] + \
                          [(s, g0[g0.seg == s]) for s in ("≤2026-08-20", "08-21～12-21", "12-22 以後")]:
                L.append(f"{name} | {lab} | " + stats(g))
        L += ["", "最近 10 筆（P1）", "", "日期 | 跳空% | 方向 | 進場時間 | 進場 | 停損 | 出場 | 原因 | 點數", "---|---|---|---|---|---|---|---|---"]
        for _, x in tr[tr.rule == "P1"].tail(10).iterrows():
            L.append(f"{x.date} | {x.gap:+.2f} | {'多' if x.d > 0 else '空'} | {x.t_in} | {x.entry:.0f} | {x.stop:.0f} | "
                     f"{x.exit:.0f} | {x.why} | {x.pts:+.0f}")
    sub = OUT / ("local" if a.local else "")
    sub.mkdir(parents=True, exist_ok=True)
    tr.to_csv(sub / "trades.csv", index=False)
    md = "\n".join(L) + "\n"
    (sub / "summary.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
