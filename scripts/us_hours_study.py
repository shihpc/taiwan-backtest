"""夜盤美股時段研究 US1：把兩條文獻上的日內順勢規則原樣搬到小台夜盤的美股現貨時段（只輸出統計，不下單）。

規格：docs/US_HOURS_STUDY_SPEC.md（跑前核對 sha256）。

主機（資料先用回補腳本補到今天；本地沒有夜盤資料，無法在本地跑）：
    python3 scripts/us_hours_study.py

輸出：output/us_hours_study/summary.md、n1_trades.csv、n2_trades.csv（含價格，已列入 .gitignore，不推公開 repo）。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "US_HOURS_STUDY_SPEC.md"
SPEC_SHA = "d62dec308a12867df633b06f78f49b1ac86c16803bc4e97e5819d0098a4fbeba"
BF = ROOT / "data" / "backfill"
OUT = ROOT / "output" / "us_hours_study"
NY, TPE = ZoneInfo("America/New_York"), ZoneInfo("Asia/Taipei")

JUDGE_END = "2026-12-24"      # 美股日期 ≤ 這天＝判定樣本；之後＝前推（只列出、不判定）
N_MIN = 390                   # 美股現貨時段 09:30～16:00（紐約）＝390 分鐘
MIN_BARS = 300                # 這 390 分鐘裡至少要有幾根有成交的 1 分 K
COSTS = (5, 10)               # 每筆來回成本（點）
# N1 雜訊帶順勢
LOOKBACK = 14                 # 雜訊帶用前 14 個有效夜
CHECKS = tuple(range(29, 360, 30))   # 每 30 分鐘在該根收盤檢查一次（開盤後第 30、60、…、360 分鐘）
FLAT = 384                    # 第 385 根收盤後、下一根開盤平倉（美股收盤前 5 分鐘）
# N2 收盤前半小時順勢
N2_SIG, N2_IN, N2_OUT = 359, 360, 389   # 訊號＝第 360 根收盤（15:30）；進場＝下一根開盤；出場＝最後一根（15:59）開盤
N2_THR = 1.0                  # 第二個版本的門檻：|前收→15:30 漲跌| ≥ 1%
# 判定
MIN_TRADES = 100
T_MIN = 2.0
YEAR_MIN_TRADES = 20
SPECIAL_CLOSED = {dt.date(2025, 1, 9)}   # 2025-01-09 美國國殤日休市


def check_spec():
    if hashlib.sha256(SPEC.read_bytes()).hexdigest() != SPEC_SHA:
        sys.exit("US_HOURS_STUDY_SPEC.md 的 sha256 和寫定值不同，停止")


# ---------------- 美股行事曆（規則算出，不連網） ----------------
def _nth_weekday(y: int, m: int, wd: int, n: int) -> dt.date:
    d = dt.date(y, m, 1)
    return d + dt.timedelta(days=(wd - d.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(y: int, m: int, wd: int) -> dt.date:
    d = dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)
    return d - dt.timedelta(days=(d.weekday() - wd) % 7)


def _easter(y: int) -> dt.date:
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    return dt.date(y, (h + l - 7 * m + 114) // 31, (h + l - 7 * m + 114) % 31 + 1)


def _observed(d: dt.date, sat_to_fri: bool = True) -> dt.date | None:
    if d.weekday() == 5:
        return d - dt.timedelta(days=1) if sat_to_fri else None
    if d.weekday() == 6:
        return d + dt.timedelta(days=1)
    return d


def nyse_holidays(y: int) -> set[dt.date]:
    hs = {
        _observed(dt.date(y, 1, 1), sat_to_fri=False),      # 元旦落在週六時不補假
        _nth_weekday(y, 1, 0, 3), _nth_weekday(y, 2, 0, 3),  # 金恩日、總統日
        _easter(y) - dt.timedelta(days=2),                   # 耶穌受難日
        _last_weekday(y, 5, 0),                              # 陣亡將士紀念日
        _observed(dt.date(y, 6, 19)), _observed(dt.date(y, 7, 4)),
        _nth_weekday(y, 9, 0, 1), _nth_weekday(y, 11, 3, 4),  # 勞動節、感恩節
        _observed(dt.date(y, 12, 25)),
    }
    return {h for h in hs if h is not None} | {d for d in SPECIAL_CLOSED if d.year == y}


def nyse_closed(d: dt.date) -> bool:
    return d.weekday() >= 5 or d in nyse_holidays(d.year)


def nyse_early_close(d: dt.date) -> bool:
    """13:00 提早收盤的日子：感恩節次日、12/24、7/3（7/4 落在週二到週五時）。"""
    if nyse_closed(d):
        return False
    if d == _nth_weekday(d.year, 11, 3, 4) + dt.timedelta(days=1):
        return True
    if (d.month, d.day) == (12, 24):
        return True
    return (d.month, d.day) == (7, 3) and dt.date(d.year, 7, 4).weekday() in (1, 2, 3, 4)


def prev_nyse_day(d: dt.date) -> dt.date:
    d -= dt.timedelta(days=1)
    while nyse_closed(d):
        d -= dt.timedelta(days=1)
    return d


def us_open_tpe(d: dt.date) -> dt.datetime:
    """美股日期 d 的 09:30（紐約）換成台北時間（不帶時區）。夏令 21:30、冬令 22:30。"""
    return dt.datetime(d.year, d.month, d.day, 9, 30, tzinfo=NY).astimezone(TPE).replace(tzinfo=None)


# ---------------- 夜盤 → 美股時段的分鐘格 ----------------
def build_sessions(b: pd.DataFrame) -> tuple[list[dict], dict]:
    """b：夜盤 1 分 K（欄位 ts, trade_date, contract, open, high, low, close, volume；ts 為台北時間）。
    回傳（有效夜清單，略過原因計數）。每一夜的陣列長度 390，第 i 格＝美股開盤後第 i 分鐘那根。"""
    b = b.copy()
    b["ts"] = pd.to_datetime(b["ts"])
    b["trade_date"] = pd.to_datetime(b["trade_date"]).dt.strftime("%Y-%m-%d")
    out, skipped = [], {}

    def skip(why):
        skipped[why] = skipped.get(why, 0) + 1

    for td, g in b.groupby("trade_date", sort=True):
        g = g.sort_values("ts")
        starts = (g["ts"] - pd.Timedelta(hours=6)).dt.date.unique()
        cons = g["contract"].astype(str).unique() if "contract" in g else np.array(["?"])
        if len(starts) != 1 or len(cons) != 1:
            skip("盤別或合約不單一")
            continue
        D = starts[0]
        if nyse_closed(D):
            skip("美股休市")
            continue
        if nyse_early_close(D):
            skip("美股提早收盤")
            continue
        U0 = us_open_tpe(D)
        k = ((g["ts"] - U0).dt.total_seconds() // 60).astype(int).values
        before = g[k < 0]
        m = (k >= 0) & (k < N_MIN)
        kk = k[m]
        if before.empty or m.sum() < MIN_BARS or kk.min() > 5 or kk.max() < N_MIN - 10:
            skip("美股時段資料不足")
            continue
        gg = g[m]
        c = np.full(N_MIN, np.nan)
        c[kk] = gg["close"].values.astype(float)
        seed = float(before["close"].iloc[-1])
        # 沒成交的分鐘：收盤沿用前一根；開高低＝該價；量＝0
        cf = pd.Series(np.r_[seed, c]).ffill().values
        c, prev = cf[1:], cf[:-1]
        o, h, l, v = prev.copy(), c.copy(), c.copy(), np.zeros(N_MIN)
        o[kk] = gg["open"].values.astype(float)
        h[kk] = gg["high"].values.astype(float)
        l[kk] = gg["low"].values.astype(float)
        v[kk] = gg["volume"].values.astype(float)
        out.append(dict(trade_date=td, usdate=D.isoformat(), dst=(U0.hour == 21), contract=str(cons[0]),
                        o=o, h=h, l=l, c=c, v=v, bars=int(m.sum())))
    return out, skipped


def to_matrix(sessions: list[dict]) -> dict:
    """疊成（夜 × 390）矩陣，並算前一個美股收盤價 prevc 與「可交易」旗標。"""
    n = len(sessions)
    st = lambda key: np.vstack([s[key] for s in sessions]) if n else np.zeros((0, N_MIN))  # noqa: E731
    C, Op, H, L, Vol = st("c"), st("o"), st("h"), st("l"), st("v")
    tp = (H + L + C) / 3
    cv, cpv = np.cumsum(Vol, axis=1), np.cumsum(tp * Vol, axis=1)
    V = np.where(cv > 0, cpv / np.where(cv > 0, cv, 1), C)       # 美股開盤起算的成交量加權均價
    prevc, ok, why = np.full(n, np.nan), np.zeros(n, bool), [""] * n
    for i, s in enumerate(sessions):
        if i == 0:
            why[i] = "第一夜"
            continue
        p = sessions[i - 1]
        if p["usdate"] != prev_nyse_day(dt.date.fromisoformat(s["usdate"])).isoformat():
            why[i] = "前一美股日缺資料"
        elif p["contract"] != s["contract"]:
            why[i] = "換約"
        else:
            prevc[i], ok[i] = p["c"][-1], True
    return dict(n=n, C=C, Op=Op, H=H, L=L, Vol=Vol, V=V, O=Op[:, 0].copy() if n else np.zeros(0),
                prevc=prevc, tradable=ok, why=why,
                trade_date=[s["trade_date"] for s in sessions], usdate=[s["usdate"] for s in sessions],
                dst=[s["dst"] for s in sessions])


# ---------------- N1：雜訊帶順勢 ----------------
def band_trades(S: dict, lookback: int = LOOKBACK, checks=CHECKS, flat: int = FLAT) -> pd.DataFrame:
    """每個檢查點（該根收盤）：收盤 > 上緣且 > 均價 → 多；< 下緣且 < 均價 → 空；否則空手。
    部位改變時在下一根開盤成交；最後在 flat 的下一根開盤平倉。"""
    C, Op, V, O, prevc = S["C"], S["Op"], S["V"], S["O"], S["prevc"]
    cols = ["trade_date", "usdate", "y", "dst", "tin", "tout", "d", "entry", "exit", "pts", "why", "thin"]
    Vol = S["Vol"]
    if S["n"] == 0:
        return pd.DataFrame(columns=cols)
    mv = np.abs(C / O[:, None] - 1)
    sig = pd.DataFrame(mv).rolling(lookback).mean().shift(1).values     # 前 lookback 夜、同一分鐘的平均位移
    rows = []
    for x in range(S["n"]):
        if not S["tradable"][x] or np.isnan(sig[x, checks[0]]):
            continue
        hi, lo = max(O[x], prevc[x]), min(O[x], prevc[x])
        pos, ep, ei = 0, None, None

        def close(i_out, px, why):
            rows.append((S["trade_date"][x], S["usdate"][x], S["usdate"][x][:4], S["dst"][x], ei, i_out, pos, ep, px,
                         pos * (px - ep), why, bool(Vol[x, ei] == 0 or Vol[x, i_out] == 0)))

        for i in checks:
            c = C[x, i]
            ub, lb = hi * (1 + sig[x, i]), lo * (1 - sig[x, i])
            want = 1 if (c > ub and c > V[x, i]) else (-1 if (c < lb and c < V[x, i]) else 0)
            if want != pos:
                px = Op[x, i + 1]
                if pos:
                    close(i + 1, px, "訊號")
                pos, ep, ei = want, px, i + 1
        if pos:
            close(flat + 1, Op[x, flat + 1], "收盤前")
    return pd.DataFrame(rows, columns=cols)


# ---------------- N2：收盤前半小時順勢 ----------------
def close_days(S: dict) -> pd.DataFrame:
    """每個可交易夜一列：r_pre＝前一美股收盤→15:30（%）；last30＝15:30 後進場到最後一根開盤（%）。"""
    C, Op, prevc = S["C"], S["Op"], S["prevc"]
    rows = []
    for x in range(S["n"]):
        if not S["tradable"][x]:
            continue
        r = (C[x, N2_SIG] / prevc[x] - 1) * 100
        entry, ex, alt = Op[x, N2_IN], Op[x, N2_OUT], C[x, N2_OUT]
        row = dict(trade_date=S["trade_date"][x], usdate=S["usdate"][x], y=S["usdate"][x][:4], dst=S["dst"][x],
                   r_pre=r, entry=entry, exit=ex, exit_alt=alt, last30=(ex / entry - 1) * 100,
                   thin=bool(S["Vol"][x, N2_IN] == 0 or S["Vol"][x, N2_OUT] == 0))
        for j in range(6):                      # 最後 30 分鐘每 5 分鐘一段的「開→收」（%）
            a = N2_IN + 5 * j
            row[f"m{j}"] = (C[x, a + 4] / Op[x, a] - 1) * 100
        rows.append(row)
    return pd.DataFrame(rows)


def close_trades(days: pd.DataFrame, thr: float = 0.0) -> pd.DataFrame:
    cols = ["trade_date", "usdate", "y", "dst", "r_pre", "d", "entry", "exit", "pts", "pts_alt", "thin"]
    if days.empty:
        return pd.DataFrame(columns=cols)
    t = days[(days.r_pre != 0) & (days.r_pre.abs() >= thr - 1e-9)].copy()
    t["d"] = np.sign(t.r_pre).astype(int)
    t["pts"] = t.d * (t.exit - t.entry)
    t["pts_alt"] = t.d * (t.exit_alt - t.entry)
    return t[cols].reset_index(drop=True)


# ---------------- 統計與判定 ----------------
def ols(x, y) -> tuple[float, float, float, int]:
    """y = a + b x 的斜率、相關係數、斜率的 t 值（White 異質變異穩健標準誤）、樣本數。"""
    x, y = np.asarray(x, float), np.asarray(y, float)
    n = len(x)
    if n < 5 or np.std(x) == 0 or not (np.isfinite(x).all() and np.isfinite(y).all()):
        return float("nan"), float("nan"), float("nan"), n
    b, a = np.polyfit(x, y, 1)
    resid = y - (a + b * x)
    dx = x - x.mean()
    se = np.sqrt((dx ** 2 * resid ** 2).sum()) / (dx ** 2).sum()
    return float(b), float(np.corrcoef(x, y)[0, 1]), float(b / se) if se > 0 else float("nan"), n


def night_t(t: pd.DataFrame, cost: float) -> float:
    """把同一夜的交易加總後，對「每夜損益」做 t 檢定（同一夜的幾筆不是獨立的）。"""
    if t.empty:
        return float("nan")
    s = (t.pts - cost).groupby(t.usdate).sum()
    sd = s.std(ddof=1)
    return float(s.mean() / sd * math.sqrt(len(s))) if len(s) > 1 and sd > 0 else float("nan")


def stats(t: pd.DataFrame, cost: float, col: str = "pts") -> dict:
    if t.empty:
        return dict(n=0)
    net = t[col] - cost
    cum = net.cumsum().values
    dd = (np.maximum.accumulate(np.r_[0.0, cum]) - np.r_[0.0, cum]).max()
    w, l = net[net > 0], net[net <= 0]
    return dict(n=len(net), win=(net > 0).mean() * 100, ev=net.mean(), evpct=(net / t.entry * 100).mean(),
                tot=net.sum(), worst=net.min(), mdd=dd,
                payoff=(w.mean() / -l.mean()) if len(w) and len(l) and l.mean() < 0 else float("nan"))


def fmt(st: dict) -> str:
    if not st.get("n"):
        return "0 筆"
    return (f"{st['n']} 筆｜勝率 {st['win']:.1f}%｜每筆 {st['ev']:+.1f} 點（{st['evpct']:+.3f}%）｜賺賠比 {st['payoff']:.2f}"
            f"｜累計 {st['tot']:+.0f} 點｜最差 {st['worst']:+.0f}｜最大回落 {st['mdd']:.0f} 點")


def judge(t: pd.DataFrame) -> tuple[str, list[str]]:
    """規格第六節的五項。回傳（'通過'／'未通過'／'筆數不足'，逐項說明）。t 只能是判定樣本。"""
    n = len(t)
    if n < MIN_TRADES:
        return "筆數不足", [f"1. 交易筆數 ≥{MIN_TRADES}：{n} 筆 → 未達，不判定"]
    net5, net10 = t.pts - 5, t.pts - 10
    tv = night_t(t, 5)
    c2 = bool(net5.mean() > 0 and np.isfinite(tv) and tv >= T_MIN)
    c3 = bool(net10.mean() > 0)
    yr = net5.groupby(t.y).agg(["size", "mean"])
    big = yr[yr["size"] >= YEAR_MIN_TRADES]
    npos = int((big["mean"] > 0).sum())
    last_ok = bool("2026" in big.index and big.loc["2026", "mean"] > 0)
    c4 = bool(len(big) >= 2 and npos >= len(big) - 1 and last_ok)
    k = max(3, math.ceil(0.01 * n))
    trimmed = float(net5.sort_values().iloc[:-k].mean())
    c5 = bool(trimmed > 0)
    ytxt = "、".join(f"{y} {r['mean']:+.1f}（{int(r['size'])} 筆）" for y, r in yr.iterrows())
    lines = [f"1. 交易筆數 ≥{MIN_TRADES}：{n} 筆 → 過",
             f"2. 扣 5 點每筆 >0 且每夜損益 t≥{T_MIN:.0f}：每筆 {net5.mean():+.1f} 點、t {tv:.2f} → {'過' if c2 else '未過'}",
             f"3. 扣 10 點每筆 >0：{net10.mean():+.1f} 點 → {'過' if c3 else '未過'}",
             f"4. 逐年（≥{YEAR_MIN_TRADES} 筆的年份）扣 5 點至多一年為負、且 2026 為正：{ytxt} → {'過' if c4 else '未過'}",
             f"5. 拿掉最賺的 {k} 筆後扣 5 點每筆仍 >0：{trimmed:+.1f} 點 → {'過' if c5 else '未過'}"]
    return ("通過" if (c2 and c3 and c4 and c5) else "未通過"), lines


def split(t: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    if t.empty:
        return t, t
    return t[t.usdate <= JUDGE_END], t[t.usdate > JUDGE_END]


def year_table(t: pd.DataFrame, col: str = "pts") -> list[str]:
    L = ["| 年 | 筆數 | 勝率（扣 5） | 每筆點數（扣 5） | 累計 | 每筆點數（扣 10） |", "|---|---:|---:|---:|---:|---:|"]
    for y, g in t.groupby("y"):
        s5, s10 = stats(g, 5, col), stats(g, 10, col)
        L.append(f"| {y} | {s5['n']} | {s5['win']:.1f}% | {s5['ev']:+.1f} | {s5['tot']:+.0f} | {s10['ev']:+.1f} |")
    return L


def section(title: str, t: pd.DataFrame, extra=None, full: bool = True) -> tuple[list[str], str]:
    """一條規則的報表段落；回傳（文字列，結論那一行：判定＋幾個主要數字）。"""
    jt, ft = split(t)
    L = [f"### {title}", ""]
    if jt.empty:
        return L + ["判定樣本 0 筆。", ""], "筆數不足｜0 筆"
    for c in COSTS:
        L.append(f"- 扣 {c} 點：{fmt(stats(jt, c))}")
    lg, sh = jt[jt.d > 0], jt[jt.d < 0]
    L.append(f"- 多單 {len(lg)} 筆、扣 5 點每筆 {(lg.pts - 5).mean() if len(lg) else float('nan'):+.1f}；"
             f"空單 {len(sh)} 筆、扣 5 點每筆 {(sh.pts - 5).mean() if len(sh) else float('nan'):+.1f}")
    for name, flag in (("夏令（台北 21:30 開）", True), ("冬令（台北 22:30 開）", False)):
        g = jt[jt.dst == flag]
        L.append(f"- {name}：{len(g)} 筆、扣 5 點每筆 {(g.pts - 5).mean() if len(g) else float('nan'):+.1f}")
    if extra and full:
        L += extra(jt)
    L += ([""] + year_table(jt) if full else []) + [""]
    verdict, lines = judge(jt)
    L += ["判定（美股日期 ≤ " + JUDGE_END + "）：", ""] + lines + ["", f"**{title}：{verdict}**", ""]
    if len(ft) and full:
        L += [f"前推（{JUDGE_END} 之後，只列出不判定）：扣 5 點 {fmt(stats(ft, 5))}", ""]
    s5, s10 = stats(jt, 5), stats(jt, 10)
    brief = (f"{verdict}｜{s5['n']} 筆｜勝率 {s5['win']:.1f}%｜扣 5 點每筆 {s5['ev']:+.1f}｜扣 10 點每筆 {s10['ev']:+.1f}"
             f"｜每夜 t {night_t(jt, 5):.2f}｜最大回落 {s5['mdd']:.0f} 點")
    return L, brief


def n1_extra(jt: pd.DataFrame) -> list[str]:
    L = [f"- 有交易的夜數 {jt.usdate.nunique()}；因訊號反轉或消失出場 {(jt.why == '訊號').sum()} 筆、抱到收盤前 {(jt.why == '收盤前').sum()} 筆"]
    by = (jt.pts - 5).groupby(jt.tin).agg(["size", "mean"])
    L.append("- 依進場時點（美股開盤後第幾分鐘｜筆數｜扣 5 點每筆）：" +
             "；".join(f"{int(i)}｜{int(r['size'])}｜{r['mean']:+.1f}" for i, r in by.iterrows()))
    L.append(thin_line(jt))
    return L


def thin_line(jt: pd.DataFrame) -> str:
    return f"- 進場或出場那一分鐘沒有成交、用前一筆價格算的有 {int(jt.thin.sum())} 筆（這種成交價偏樂觀）"


def n2_extra(jt: pd.DataFrame) -> list[str]:
    return [f"- 改在最後一根收盤價出場（對照，不列入判定）：扣 5 點 {fmt(stats(jt, 5, 'pts_alt'))}", thin_line(jt)]


def report(S: dict, skipped: dict, n1: pd.DataFrame, days: pd.DataFrame, n2a: pd.DataFrame, n2b: pd.DataFrame,
           full: bool = True) -> str:
    """full=False 是印在螢幕上的精簡版（少了逐年表、分段表、對照行與前推行）；完整版寫進 summary.md。"""
    whys = pd.Series([w for w in S["why"] if w], dtype=object).value_counts().to_dict()
    us = S["usdate"]
    L = [f"# 夜盤美股時段研究 US1（規格 sha256 {SPEC_SHA[:12]}…）", "",
         f"資料：主機 data/backfill 小台夜盤 1 分 K。有效夜 {S['n']} 個"
         + (f"（美股日期 {us[0]}～{us[-1]}；夏令 {sum(S['dst'])} 夜、冬令 {S['n'] - sum(S['dst'])} 夜）" if S["n"] else "")
         + f"；整夜略過 {skipped}；不交易但留作雜訊帶樣本 {whys}。", "",
         "兩條規則都取自文獻、沒有在台指期資料上調過參數；夜盤資料在這次之前沒被這兩條規則看過。", "",
         "## 一、N1 雜訊帶順勢（美股開盤後每 30 分鐘檢查，收盤前 5 分鐘平倉）", ""]
    s1, v1 = section("N1", n1, n1_extra, full)
    L += s1
    L += ["## 二、N2 收盤前半小時順勢（15:30 紐約時間順當日方向進場，15:59 出場）", ""]
    jd = days[days.usdate <= JUDGE_END] if len(days) else days
    if len(jd):
        b, r, tv, n = ols(jd.r_pre.values, jd.last30.values)
        L += [f"描述：所有可交易夜（{n} 夜）最後半小時漲跌對「前收→15:30 漲跌」的回歸斜率 {b:.4f}、相關 {r:.3f}、穩健 t {tv:.2f}。", ""]
    if len(jd) and full:
        L += ["最後 30 分鐘每 5 分鐘一段、順訊號方向的平均漲跌（%）：", "",
              "| 樣本 | 夜數 | 15:30 | 15:35 | 15:40 | 15:45 | 15:50 | 15:55 |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for name, g in (("全部", jd[jd.r_pre != 0]), (f"|漲跌|≥{N2_THR:.0f}%", jd[jd.r_pre.abs() >= N2_THR - 1e-9])):
            if len(g):
                d = np.sign(g.r_pre.values)
                L.append(f"| {name} | {len(g)} | " + " | ".join(f"{(g[f'm{j}'].values * d).mean():+.3f}" for j in range(6)) + " |")
        L.append("")
    s2a, v2a = section("N2a（每個可交易夜都做）", n2a, n2_extra, full)
    s2b, v2b = section(f"N2b（|前收→15:30 漲跌| ≥ {N2_THR:.0f}% 才做）", n2b, n2_extra, full)
    L += s2a + s2b
    L += ["## 三、結論", "", f"- N1：{v1}", f"- N2a：{v2a}", f"- N2b：{v2b}", "",
          "通過只代表值得做逐筆成交等級的影子紀錄（只記錄不下單）；三條一起測，單獨一條碰巧通過的機會不小，不能直接當成可以下單。"
          "未通過或筆數不足就結案，不調參重跑。", "",
          "模擬研究，未含實際滑價與排隊；夜盤流動性比日盤差，實際成本可能高於 5 點；不是投資建議。"]
    return "\n".join(L) + "\n"


def compute(bars: pd.DataFrame) -> tuple:
    sessions, skipped = build_sessions(bars)
    S = to_matrix(sessions)
    n1 = band_trades(S)
    days = close_days(S)
    return S, skipped, n1, days, close_trades(days, 0.0), close_trades(days, N2_THR)


def run(bars: pd.DataFrame, full: bool = True) -> tuple[str, pd.DataFrame, pd.DataFrame]:
    """回傳（報表文字、N1 交易、N2a 交易；N2b 是 N2a 裡 |r_pre|≥門檻的那些列）。"""
    parts = compute(bars)
    return report(*parts, full), parts[2], parts[4]


def load_bars() -> pd.DataFrame:
    b = pd.read_parquet(BF / "mtx_bars.parquet")
    return b[b.session == "night"].copy()


def main():
    check_spec()
    parts = compute(load_bars())
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.md").write_text(report(*parts), encoding="utf-8")
    parts[2].to_csv(OUT / "n1_trades.csv", index=False)
    parts[4].to_csv(OUT / "n2_trades.csv", index=False)
    print(report(*parts, full=False))
    print(f"完整報表：{OUT / 'summary.md'}")


if __name__ == "__main__":
    main()
