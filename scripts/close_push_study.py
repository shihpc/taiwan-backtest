"""收盤前順勢研究 CP1：當日漲跌 ≥1% 時，13:39 順向進場、13:44 出場（只輸出統計，不下單）。

規格：docs/CLOSE_PUSH_SPEC.md（跑前核對 sha256）。

主機（資料先用回補腳本補到今天）：
    python3 scripts/close_push_study.py
本地（data/all_bars.parquet，只有日盤到 2026-08-20＝探索段）：
    python3 scripts/close_push_study.py --local

輸出：output/close_push_study/summary.md、trades.csv（含價格，已列入 .gitignore，不推公開 repo）。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import open_hour_study as ohs  # noqa: E402  共用讀檔與排除日（結算日、結算次日、換約、缺資料）

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "CLOSE_PUSH_SPEC.md"
SPEC_SHA = "5e6c16746432e35c684f526f24c4790c534009e01afb21e5bfcf1fa5c377b884"
BF = ROOT / "data" / "backfill"
OUT = ROOT / "output" / "close_push_study"
SEEN_END, OOS_END = "2026-08-20", "2026-12-24"
SEGS = ("探索段 ≤2026-08-20", "樣本外 08-21～12-24", "前推 12-25 以後")
COSTS = (5, 10)
SIG_HM, IN_HM, OUT_HM = "13:38", "13:39", "13:44"
THR = 1.0          # |R| 門檻（%）
STOP_PCT = 0.2     # 保護停損（進場價的 %）
LIMIT_R = 9.0      # |R| 到這裡視為接近漲跌停，不做
EXITS = ("保守", "主要", "樂觀")
PROFILE_HM = [f"13:{m:02d}" for m in range(30, 45)]


def check_spec():
    if hashlib.sha256(SPEC.read_bytes()).hexdigest() != SPEC_SHA:
        sys.exit("CLOSE_PUSH_SPEC.md 的 sha256 和寫定值不同，停止")


def seg_of(d: str) -> str:
    if d <= SEEN_END:
        return SEGS[0]
    return SEGS[1] if d <= OOS_END else SEGS[2]


def pos(s: dict, hm: str) -> int | None:
    """hm 那根的位置；當天沒有這一根就回 None（不拿鄰近的 K 棒代替）。"""
    i = int(np.searchsorted(s["hm"], hm, side="left"))
    return i if i < len(s["hm"]) and s["hm"][i] == hm else None


def day_row(s: dict) -> dict | None:
    """一天的訊號與尾盤價格；缺 13:38、13:39 或 13:44 任何一根就回 None。"""
    i_sig, i_in, i_out = pos(s, SIG_HM), pos(s, IN_HM), pos(s, OUT_HM)
    if i_sig is None or i_in is None or i_out is None:
        return None
    P = s["P"]
    R = (s["c"][i_sig] / P - 1) * 100
    entry = s["o"][i_in]
    return dict(date=s["date"], y=s["date"][:4], seg=seg_of(s["date"]), P=P, R=R, entry=entry,
                x_open=s["o"][i_out], x_close=s["c"][i_out],
                last5=(s["c"][i_out] / entry - 1) * 100, i_in=i_in, i_out=i_out)


def trade(s: dict, row: dict, stop_pct: float | None = STOP_PCT) -> dict | None:
    """|R|≥THR 才有交易。回傳三種出場模型的出場價與原因。"""
    if abs(row["R"]) < THR or abs(row["R"]) >= LIMIT_R:
        return None
    d = 1 if row["R"] > 0 else -1
    entry, i_in, i_out = row["entry"], row["i_in"], row["i_out"]
    stop = entry * (1 - d * stop_pct / 100) if stop_pct else None
    hit = None  # (位置, 成交價)
    if stop is not None:
        for j in range(i_in, i_out + 1):
            o, h, l = s["o"][j], s["h"][j], s["l"][j]
            if (d > 0 and l <= stop) or (d < 0 and h >= stop):
                px = min(stop, o) if d > 0 else max(stop, o)   # 開盤就越過 → 用開盤價
                hit = (j, px)
                break
    res = dict(d=d, entry=entry, stop=stop)
    plain = dict(保守=row["x_open"], 主要=(row["x_open"] + row["x_close"]) / 2, 樂觀=row["x_close"])
    for name in EXITS:
        # 保守模型在 13:44 開盤就出場，所以 13:44 那根的停損不算
        stopped = hit is not None and (hit[0] < i_out or name != "保守")
        res[f"exit_{name}"] = hit[1] if stopped else plain[name]
        res[f"why_{name}"] = "停損" if stopped else "時間"
        res[f"pts_{name}"] = d * (res[f"exit_{name}"] - entry)
    return res


def ols(x: np.ndarray, y: np.ndarray) -> tuple[float, float, float, int]:
    """y = a + b x 的斜率 b、相關係數、b 的 t 值（White 異質變異穩健標準誤）、樣本數。"""
    x, y = np.asarray(x, float), np.asarray(y, float)
    n = len(x)
    if n < 5 or np.std(x) == 0 or not (np.isfinite(x).all() and np.isfinite(y).all()):
        return float("nan"), float("nan"), float("nan"), n
    b, a = np.polyfit(x, y, 1)
    resid = y - (a + b * x)
    dx = x - x.mean()
    se = np.sqrt((dx ** 2 * resid ** 2).sum()) / (dx ** 2).sum()
    r = float(np.corrcoef(x, y)[0, 1])
    return float(b), r, float(b / se) if se > 0 else float("nan"), n


def stats(pts: pd.Series, entry: pd.Series, cost: float) -> dict:
    net = pts - cost
    if len(net) == 0:
        return dict(n=0)
    cum = net.cumsum()
    dd = (np.maximum.accumulate(np.r_[0.0, cum.values]) - np.r_[0.0, cum.values]).max()
    return dict(n=len(net), win=(net > 0).mean() * 100, ev=net.mean(), evpct=(net / entry * 100).mean(),
                tot=net.sum(), worst=net.min(), mdd=dd)


def fmt(st: dict) -> str:
    if not st.get("n"):
        return "0 筆"
    return (f"{st['n']} 筆｜勝率 {st['win']:.1f}%｜每筆 {st['ev']:+.1f} 點（{st['evpct']:+.3f}%）｜累計 {st['tot']:+.0f} 點"
            f"｜最差 {st['worst']:+.0f}｜最大回落 {st['mdd']:.0f} 點")


def judge(dd: pd.DataFrame, tr: pd.DataFrame) -> tuple[bool, list[str]]:
    """樣本外五項判定（規格第五節）。"""
    seg = SEGS[1]
    d, t = dd[dd.seg == seg], tr[tr.seg == seg]
    b, _, tval, n = ols(d.R.values, d.last5.values) if len(d) else (float("nan"),) * 3 + (0,)
    c1 = bool(np.isfinite(b) and b > 0 and np.isfinite(tval) and tval >= 2)
    c2 = len(t) >= 15
    ev3 = (t["pts_保守"] - 5).mean() if len(t) else float("nan")
    ev4 = (t["pts_主要"] - 10).mean() if len(t) else float("nan")
    win5 = ((t["pts_主要"] - 5) > 0).mean() * 100 if len(t) else float("nan")
    c3, c4, c5 = bool(ev3 > 0), bool(ev4 > 0), bool(win5 >= 55)
    lines = [f"1. 回歸斜率 >0 且穩健 t≥2：斜率 {b:.4f}、t {tval:.2f}、{n} 天 → {'過' if c1 else '未過'}",
             f"2. 交易筆數 ≥15：{len(t)} 筆 → {'過' if c2 else '未過'}",
             f"3. 保守出場扣 5 點每筆 >0：{ev3:+.1f} 點 → {'過' if c3 else '未過'}",
             f"4. 主要出場扣 10 點每筆 >0：{ev4:+.1f} 點 → {'過' if c4 else '未過'}",
             f"5. 主要出場扣 5 點勝率 ≥55%：{win5:.1f}% → {'過' if c5 else '未過'}"]
    return bool(c1 and c2 and c3 and c4 and c5), lines


def build(days: list[dict]) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, int]:
    drows, trows, nrows, prof, missing = [], [], [], [], 0
    for s in days:
        row = day_row(s)
        if row is None:
            missing += 1
            continue
        drows.append({k: v for k, v in row.items() if k not in ("i_in", "i_out")})
        r = trade(s, row)
        if r:
            trows.append(dict(date=row["date"], y=row["y"], seg=row["seg"], R=row["R"], **r))
            r0 = trade(s, row, stop_pct=None)
            nrows.append(dict(date=row["date"], y=row["y"], seg=row["seg"], entry=r0["entry"], pts=r0["pts_主要"]))
            d = r["d"]
            pr = dict(seg=row["seg"])
            for hm in PROFILE_HM:
                j = pos(s, hm)
                pr[hm] = d * (s["c"][j] / s["o"][j] - 1) * 100 if j is not None else np.nan
            prof.append(pr)
    return pd.DataFrame(drows), pd.DataFrame(trows), pd.DataFrame(nrows), pd.DataFrame(prof), missing


def report(dd: pd.DataFrame, tr: pd.DataFrame, nostop: pd.DataFrame, prof: pd.DataFrame,
           missing: int, skipped: dict, local: bool) -> str:
    L = [f"# 收盤前順勢研究 CP1（規格 sha256 {SPEC_SHA[:12]}…）", "",
         f"資料：{'本地 all_bars（只到 2026-08-20）' if local else '主機 data/backfill'}；"
         f"有效日 {len(dd)} 天（{dd.date.min()}～{dd.date.max()}）；缺尾盤 K 棒 {missing} 天；"
         f"排除日 {skipped}。", "",
         f"規則：前收→13:38 漲跌 {THR:.1f}%≤|R|<{LIMIT_R:.0f}% → 13:39 開盤順向進場；保護停損 {STOP_PCT}%；13:44 出場。", ""]
    L += ["## 一、描述：13:39 開→13:44 收 對 R 的回歸（所有有效日）", "", "| 分段 | 天數 | 斜率 | 相關 | 穩健 t |", "|---|---:|---:|---:|---:|"]
    for seg in SEGS:
        d = dd[dd.seg == seg]
        if len(d):
            b, r, t, n = ols(d.R.values, d.last5.values)
            L.append(f"| {seg} | {n} | {b:.4f} | {r:.3f} | {t:.2f} |")
    L += ["", "## 二、|R|≥1% 的日子：每一根「開→收」順 R 方向的平均（%）", "",
          "| 分段 | 筆數 | " + " | ".join(h[3:] for h in PROFILE_HM) + " |", "|---|---:|" + "---:|" * len(PROFILE_HM)]
    for seg in SEGS:
        p = prof[prof.seg == seg] if len(prof) else prof
        if len(p):
            L.append(f"| {seg} | {len(p)} | " + " | ".join(f"{p[h].mean():+.3f}" for h in PROFILE_HM) + " |")
    L += ["", "## 三、交易結果", ""]
    for seg in SEGS:
        t = tr[tr.seg == seg] if len(tr) else tr
        if not len(t):
            L += [f"### {seg}：0 筆", ""]
            continue
        L += [f"### {seg}", ""]
        for name in EXITS:
            for c in COSTS:
                L.append(f"- {name}出場、扣 {c} 點：{fmt(stats(t[f'pts_{name}'], t.entry, c))}")
        ns = nostop[nostop.seg == seg]
        L.append(f"- 不設停損（主要出場、扣 5 點）：{fmt(stats(ns.pts, ns.entry, 5))}")
        L.append(f"- 停損出場（主要模型）：{(t['why_主要'] == '停損').sum()} 筆；多 {(t.d > 0).sum()} 筆、空 {(t.d < 0).sum()} 筆")
        L += ["", "| 年 | 筆數 | 勝率（主要、扣 5） | 每筆點數 | 累計 |", "|---|---:|---:|---:|---:|"]
        for y, g in t.groupby("y"):
            st = stats(g["pts_主要"], g.entry, 5)
            L.append(f"| {y} | {st['n']} | {st['win']:.1f}% | {st['ev']:+.1f} | {st['tot']:+.0f} |")
        L.append("")
    ok, lines = judge(dd, tr if len(tr) else pd.DataFrame(columns=["seg", "pts_保守", "pts_主要"]))
    L += ["## 四、樣本外判定（2026-08-21～2026-12-24）", ""]
    if local:
        L += ["本地資料沒有這一段，無法判定；請在主機執行。", ""]
    else:
        L += lines + ["", f"**結論：{'通過' if ok else '未通過'}**"
                      + ("（只代表值得做影子紀錄與 tick 等級成交模擬，不代表可以下單）" if ok else "（照規格結案，不調參重跑）"), ""]
    L += ["模擬研究，未含實際滑價與排隊；不是投資建議。"]
    return "\n".join(L) + "\n"


def load(local: bool) -> tuple[pd.DataFrame, list[str]]:
    """回傳日盤 K 棒（欄位 ts, date, open, high, low, close, volume，可含 contract）與交易日清單。"""
    if local:
        b = pd.read_parquet(ROOT / "data" / "all_bars.parquet").reset_index()
        return b, sorted(b["date"].astype(str).unique())
    b = pd.read_parquet(BF / "mtx_bars.parquet")
    b = b[b.session == "day"].rename(columns={"trade_date": "date"}).copy()
    b["date"] = pd.to_datetime(b["date"]).dt.strftime("%Y-%m-%d")
    tdays = sorted(pd.to_datetime(pd.read_parquet(BF / "trading_days.parquet")["date"]).dt.strftime("%Y-%m-%d"))
    return b, tdays


def last_hm_by_date(b: pd.DataFrame) -> dict:
    """每個交易日日盤（≤13:44）最後一根 K 棒的時間。"""
    hm = pd.to_datetime(b["ts"]).dt.strftime("%H:%M")
    k = (hm >= "08:45") & (hm <= OUT_HM)
    return hm[k].groupby(b.loc[k, "date"].astype(str)).max().to_dict()


def run(local: bool) -> str:
    b, tdays = load(local)
    allday = ohs.load_days(b, tdays)
    last = last_hm_by_date(b)
    for s in allday:
        # P 必須是前一交易日 13:44 那根收盤；前一日提早結束就不評估（不拿較早的 K 棒代替）
        if not s["skip"] and "P" in s and last.get(s["prev_date"]) != OUT_HM:
            s["skip"] = "前一日缺 13:44"
    skipped = pd.Series([s["skip"] for s in allday if s["skip"]], dtype=object).value_counts().to_dict()
    days = [s for s in allday if not s["skip"] and "P" in s]
    dd, tr, nostop, prof, missing = build(days)
    md = report(dd, tr, nostop, prof, missing, skipped, local)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.md").write_text(md, encoding="utf-8")
    if len(tr):
        tr.to_csv(OUT / "trades.csv", index=False)
    return md


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", action="store_true")
    a = ap.parse_args()
    check_spec()
    print(run(a.local))


if __name__ == "__main__":
    main()
