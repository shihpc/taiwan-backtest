"""開盤一小時當沖候選規則的歷史檢驗＋單日走勢拆解（只輸出統計，不下單）。

規格：docs/OPEN_HOUR_STUDY_SPEC.md（跑前核對 sha256）。

主機上（先用既有腳本把資料補到今天，再跑本檔）：
    python3 scripts/backfill_market_data.py fetch
    python3 scripts/open_hour_study.py --today 2026-12-21
本地（只有 data/all_bars.parquet，日盤到 2026-08-20，不能拆解單日）：
    python3 scripts/open_hour_study.py --local

輸出：output/open_hour_study/summary.md、trades.csv（逐筆損益，沒有原始行情）。
--today 會另外抓那天的大台（TX）tick 做走勢拆解（需要 FINMIND_TOKEN，與回補腳本相同讀法），
結果寫在 summary.md 最前面。summary.md／trades.csv 含價格，output/open_hour_study/ 已列入 .gitignore，不要推上公開 repo。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "OPEN_HOUR_STUDY_SPEC.md"
SPEC_SHA = "9c6ac0663a78822a0ae88e8cf24a4deaf2f49c5f7d9bde59015fe07bbe45d3f7"
BF = ROOT / "data" / "backfill"
OUT = ROOT / "output" / "open_hour_study"
ADD1 = ROOT / "docs" / "OPEN_HOUR_STUDY_SPEC_ADDENDUM_1.md"
ADD1_SHA = "a899762eae37c07ddf8ce19b6ac8b66d099748013a3976224fea69543373ac06"
COMBOS = (("A-far-close", "far", "收盤"), ("A-far-tp", "far", "tp0.8"),
          ("A-mid-close", "mid", "收盤"), ("A-mid-tp", "mid", "tp0.8"))
SEEN_END, OLDTEST_END = "2026-08-20", "2026-12-18"
COSTS = (5, 10)
THRESH = (1.0, 0.5)
EXITS = ("收盤", "1R")
RULES = ("A", "A-v", "A0", "B", "C")
MIN_BARS = 200


def check_spec():
    if hashlib.sha256(SPEC.read_bytes()).hexdigest() != SPEC_SHA:
        sys.exit("OPEN_HOUR_STUDY_SPEC.md 的 sha256 和寫定值不同，停止")
    if hashlib.sha256(ADD1.read_bytes()).hexdigest() != ADD1_SHA:
        sys.exit("OPEN_HOUR_STUDY_SPEC_ADDENDUM_1.md 的 sha256 和寫定值不同，停止")


def third_wed(y: int, m: int) -> pd.Timestamp:
    d = pd.Timestamp(y, m, 1)
    d += pd.Timedelta(days=(2 - d.weekday()) % 7)
    return d + pd.Timedelta(weeks=2)


def seg_of(d: str) -> str:
    if d <= SEEN_END:
        return "≤2026-08-20"
    return "08-21～12-18" if d <= OLDTEST_END else "12-19 以後"


# ---------------- 資料 ----------------
def load_days(bars: pd.DataFrame, tdays: list[str] | None) -> list[dict]:
    """bars 欄位：ts, date, open, high, low, close, volume，可選 contract。只留日盤 08:45～13:44。"""
    b = bars.copy()
    b["ts"] = pd.to_datetime(b["ts"])
    b["hm"] = b["ts"].dt.strftime("%H:%M")
    b = b[(b.hm >= "08:45") & (b.hm <= "13:44")]
    days = []
    for d, g in b.groupby("date", sort=True):
        if len(g) < MIN_BARS:
            continue
        g = g.sort_values("ts")
        days.append(dict(date=d, hm=g.hm.values, o=g.open.values.astype(float), h=g.high.values.astype(float),
                         l=g.low.values.astype(float), c=g.close.values.astype(float),
                         v=g.volume.values.astype(float),
                         contract=(str(g.contract.iloc[0]) if "contract" in g else None)))
    settle = set()
    for s in days:
        t = pd.Timestamp(s["date"])
        settle.add(third_wed(t.year, t.month).strftime("%Y-%m-%d"))
    tpos = {d: i for i, d in enumerate(tdays)} if tdays else None
    out = []
    for i, s in enumerate(days):
        s["skip"] = None
        if i == 0:
            continue
        p = days[i - 1]
        s["P"] = p["c"][-1]
        s["prev_date"] = p["date"]
        if s["date"] in settle:
            s["skip"] = "結算日"
        elif p["date"] in settle:
            s["skip"] = "結算次日"
        elif s["contract"] and p["contract"] and s["contract"] != p["contract"]:
            s["skip"] = "換約"
        elif tpos is not None and (s["date"] not in tpos or p["date"] not in tpos
                                   or tpos[s["date"]] - tpos[p["date"]] != 1):
            s["skip"] = "前一日缺資料"
        out.append(s)
    return out


def idx(s: dict, hm: str) -> int:
    """第一根 hm ≥ 指定時間的位置。"""
    return int(np.searchsorted(s["hm"], hm, side="left"))


# ---------------- 交易模擬 ----------------
def run_trade(s: dict, d: int, k: int, entry: float, stop: float, exit_kind: str, same_bar_from: int | None = None):
    """從第 k 根（含）起持有。d=+1 做多。回傳 (出場價, 原因)。
    same_bar_from：C 規則的進場那根，進場後同根碰到停損就當作停損（不看停利）。"""
    h, l, o, c = s["h"], s["l"], s["o"], s["c"]
    risk = abs(entry - stop)
    tgt = entry + d * risk if exit_kind == "1R" else (entry * (1 + d * 0.008) if exit_kind == "tp0.8" else None)
    n = len(c)
    if same_bar_from is not None:
        j = same_bar_from
        if (d > 0 and l[j] <= stop) or (d < 0 and h[j] >= stop):
            return stop, "停損"
        k = j + 1
    for j in range(k, n):
        if d > 0:
            if l[j] <= stop:
                return (min(o[j], stop), "停損")
            if tgt is not None and h[j] >= tgt:
                return (max(o[j], tgt), "停利")
        else:
            if h[j] >= stop:
                return (max(o[j], stop), "停損")
            if tgt is not None and l[j] <= tgt:
                return (min(o[j], tgt), "停利")
    return c[-1], "收盤"


def gap_ok(s: dict, T: float) -> bool:
    return abs(s["G"]) >= T


def retrace(s: dict, end: int) -> float:
    """08:45 到 end（不含）的最大回吐比例。"""
    O, P = s["o"][0], s["P"]
    if O == P:
        return np.inf
    if O > P:
        return (O - s["l"][:end].min()) / (O - P)
    return (s["h"][:end].max() - O) / (P - O)


def rule_breakout(s: dict, T: float | None, or_end: str, vol: bool, exit_kind: str, stop_kind: str = "far"):
    """A / A-v / A0 / B。T=None 為 A0（不看跳空，雙向）。"""
    e = idx(s, or_end)
    last = idx(s, "12:01")
    if e < 15 or e >= len(s["c"]) - 1:
        return None
    hi, lo = s["h"][:e].max(), s["l"][:e].min()
    if T is not None:
        if not gap_ok(s, T) or retrace(s, e) > 0.5:
            return None
        want = 1 if s["G"] > 0 else -1
    else:
        want = 0
    for j in range(e, min(last, len(s["c"]) - 1)):
        up, dn = s["c"][j] > hi, s["c"][j] < lo
        d = 1 if up else (-1 if dn else 0)
        if d == 0:
            continue
        if want and d != want:
            continue
        if vol:
            prev = s["v"][max(0, j - 30):j]
            if len(prev) == 0 or s["v"][j] < 1.5 * prev.mean():
                return None   # 規格：第一次突破不符量能就不做（一天最多一筆、看第一根）
        k = j + 1
        entry = s["o"][k]
        stop = (lo if d > 0 else hi) if stop_kind == "far" else (hi + lo) / 2   # 附錄 1：mid＝區間中點
        if (d > 0 and entry <= stop) or (d < 0 and entry >= stop):
            return None
        px, why = run_trade(s, d, k, entry, stop, exit_kind)
        return dict(d=d, t_in=s["hm"][k], entry=entry, stop=stop, exit=px, why=why)
    return None


def rule_dip(s: dict, T: float, exit_kind: str):
    """C：08:45～09:14 第一次回吐 30% 時限價順跳空方向進場，回吐 70% 停損。"""
    if not gap_ok(s, T):
        return None
    O, P = s["o"][0], s["P"]
    d = 1 if O > P else -1
    L = O - 0.3 * (O - P)
    S = O - 0.7 * (O - P)
    e = idx(s, "09:15")
    for j in range(0, min(e, len(s["c"]))):
        hit = s["l"][j] <= L if d > 0 else s["h"][j] >= L
        if not hit:
            continue
        entry = (min(s["o"][j], L) if d > 0 else max(s["o"][j], L)) if j > 0 else L
        px, why = run_trade(s, d, j + 1, entry, S, exit_kind, same_bar_from=j)
        return dict(d=d, t_in=s["hm"][j], entry=entry, stop=S, exit=px, why=why)
    return None


def simulate(days: list[dict]) -> pd.DataFrame:
    rows = []

    def add(s, name, T, ex, r):
        if r is None:
            return
        pts = r["d"] * (r["exit"] - r["entry"])
        rows.append(dict(date=s["date"], seg=seg_of(s["date"]), rule=name, T=T, exit_kind=ex,
                         gap_pct=round(s["G"], 3), dir=r["d"], t_in=r["t_in"], entry=r["entry"],
                         stop=r["stop"], exit=r["exit"], why=r["why"], pts=pts,
                         risk_pct=abs(r["entry"] - r["stop"]) / r["entry"] * 100,
                         **{f"ret{c}": (pts - c) / r["entry"] * 100 for c in COSTS}))

    for s in days:
        if s["skip"]:
            continue
        s["G"] = (s["o"][0] - s["P"]) / s["P"] * 100
        for ex in EXITS:
            add(s, "A0", None, ex, rule_breakout(s, None, "09:45", False, ex))
            for T in THRESH:
                add(s, "A", T, ex, rule_breakout(s, T, "09:45", False, ex))
                add(s, "A-v", T, ex, rule_breakout(s, T, "09:45", True, ex))
                add(s, "B", T, ex, rule_breakout(s, T, "09:15", False, ex))
                add(s, "C", T, ex, rule_dip(s, T, ex))
        for name, sk, ex in COMBOS:   # 附錄 1：A 規則 T=1.0% 的停損 × 出場組合（exit_kind 標「附錄1」，不混進主報表）
            add(s, name, 1.0, "附錄1", rule_breakout(s, 1.0, "09:45", False, ex, sk))
    return pd.DataFrame(rows)


# ---------------- 報表 ----------------
def stats(g: pd.DataFrame) -> dict:
    if g.empty:
        return dict(n=0)
    r5, r10 = g.ret5.values, g.ret10.values
    cum = np.cumsum(r5)
    mdd = float(np.max(np.maximum.accumulate(np.r_[0, cum]) - np.r_[0, cum]))
    return dict(n=len(g), win=float((r5 > 0).mean() * 100), ev5=float(r5.mean()), ev10=float(r10.mean()),
                tot5=float(r5.sum()), mdd=mdd, pts=float(g.pts.mean()))


def fmt(st: dict) -> str:
    if not st.get("n"):
        return "0 | – | – | – | – | – | –"
    return (f"{st['n']} | {st['win']:.1f}% | {st['ev5']:+.3f}% | {st['ev10']:+.3f}% | {st['tot5']:+.2f}% | "
            f"{st['mdd']:.2f}% | {st['pts']:+.1f}")


def report(tr: pd.DataFrame, n_days: int, span: str, skipped: dict, today_md: str) -> str:
    L = [f"# 開盤一小時當沖候選規則檢驗（規格 sha256 {SPEC_SHA[:12]}…）", ""]
    if today_md:
        L += [today_md, ""]
    L += [f"評估日數 {n_days}（{span}）；排除：" + "、".join(f"{k} {v}" for k, v in skipped.items()), "",
          "勝率、期望值以 5 點成本計；另列 10 點期望值。報酬為進場價百分比，最大回落為逐筆累計報酬。", "",
          "## 全期總表", "",
          "規則 | T | 出場 | 筆數 | 勝率 | 期望值(5點) | 期望值(10點) | 累計 | 最大回落 | 平均點數(未扣)",
          "---|---|---|---|---|---|---|---|---|---"]
    keys = [("A0", None)] + [(r, T) for T in THRESH for r in ("A", "A-v", "B", "C")]
    for r, T in keys:
        for ex in EXITS:
            g = tr[(tr.rule == r) & (tr.exit_kind == ex) & ((tr["T"].isna()) if T is None else (tr["T"] == T))]
            L.append(f"{r} | {'–' if T is None else T} | {ex} | " + fmt(stats(g)))
    L += ["", "## 分段（收盤出場）", "",
          "規則 | T | 段 | 筆數 | 勝率 | 期望值(5點) | 期望值(10點) | 累計 | 最大回落 | 平均點數",
          "---|---|---|---|---|---|---|---|---|---"]
    for r, T in keys:
        for seg in ("≤2026-08-20", "08-21～12-18", "12-19 以後"):
            g = tr[(tr.rule == r) & (tr.exit_kind == "收盤") & (tr.seg == seg)
                   & ((tr["T"].isna()) if T is None else (tr["T"] == T))]
            L.append(f"{r} | {'–' if T is None else T} | {seg} | " + fmt(stats(g)))
    years = sorted({d[:4] for d in tr.date}) if not tr.empty else []
    for ex in EXITS:
        L += ["", f"## 逐年（{ex}出場，期望值 5 點／10 點／筆數）", ""]
        L += ["規則 | T | " + " | ".join(years), "---|---" + "|---" * len(years)]
        for r, T in keys:
            cells = []
            for y in years:
                g = tr[(tr.rule == r) & (tr.exit_kind == ex) & (tr.date.str[:4] == y)
                       & ((tr["T"].isna()) if T is None else (tr["T"] == T))]
                st = stats(g)
                cells.append(f"{st['ev5']:+.3f}% / {st['ev10']:+.3f}% / {st['n']}" if st.get("n") else "– / 0")
            L.append(f"{r} | {'–' if T is None else T} | " + " | ".join(cells))
    L += ["", "## 判讀（規格第四節，主要設定 A、T=1.0%、收盤出場；其他規則同門檻另列）", ""]
    for r in ("A", "A-v", "B", "C"):
        g = tr[(tr.rule == r) & (tr["T"] == 1.0) & (tr.exit_kind == "收盤")]
        st = stats(g)
        yrs = sorted({d[:4] for d in g.date}) if not g.empty else []
        pos5 = sum(1 for y in yrs if stats(g[g.date.str[:4] == y]).get("ev5", -1) > 0)
        pos10 = sum(1 for y in yrs if stats(g[g.date.str[:4] == y]).get("ev10", -1) > 0)
        ok = st.get("n", 0) >= 30 and st.get("ev10", -1) > 0 and pos10 > len(yrs) / 2
        L.append(f"- {r}：筆數 {st.get('n', 0)}、10 點期望值 {st.get('ev10', float('nan')):+.3f}%、"
                 f"正報酬年度 {pos10}/{len(yrs)}（10 點）、{pos5}/{len(yrs)}（5 點）→ {'達門檻' if ok else '未達門檻'}")
    L += ["", "注意：「12-19 以後」目前只有 12/21，而 12/21 是這組假設的來源日，不算驗證；≤2026-08-20 這段以前的研究看過，"
          "這些規則雖是今天才定，「達門檻」只代表值得放進紙上執行器做影子紀錄，不是樣本外證明。"]
    L += ["", "## 附錄 1：A 規則（T=1.0%）停損 × 出場組合（只描述，主要結果仍是上面的 A）", "",
          "A-far＝區間另一端停損、A-mid＝區間中點停損；close＝收盤出場、tp＝停利 0.8%。≤2026-08-20 這段是挑參數用的資料，會高估。", "",
          "組合 | 段 | 筆數 | 勝率 | 期望值(5點) | 期望值(10點) | 累計 | 最大回落 | 平均點數 | 最差單筆(5點) | 停損距離中位數",
          "---|---|---|---|---|---|---|---|---|---|---"]
    for name, _, _ in COMBOS:
        for seg in ("全期", "≤2026-08-20", "08-21～12-18", "12-19 以後"):
            g = tr[(tr.rule == name) & (tr.exit_kind == "附錄1")]
            if seg != "全期":
                g = g[g.seg == seg]
            st = stats(g)
            extra = (f" | {g.ret5.min():+.2f}% | {g.risk_pct.median():.2f}%" if st.get("n") else " | – | –")
            L.append(f"{name} | {seg} | " + fmt(st) + extra)
    L += ["", "## 最近 15 筆（A、B、C，T=1.0%，收盤出場）", "",
          "日期 | 規則 | 跳空% | 方向 | 進場時間 | 進場 | 停損 | 出場 | 原因 | 點數",
          "---|---|---|---|---|---|---|---|---|---"]
    g = tr[(tr.rule.isin(["A", "B", "C"])) & (tr["T"] == 1.0) & (tr.exit_kind == "收盤")].tail(15)
    for _, x in g.iterrows():
        L.append(f"{x.date} | {x.rule} | {x.gap_pct:+.2f} | {'多' if x.dir > 0 else '空'} | {x.t_in} | "
                 f"{x.entry:.0f} | {x.stop:.0f} | {x.exit:.0f} | {x.why} | {x.pts:+.0f}")
    return "\n".join(L) + "\n"


# ---------------- 單日拆解（大台 tick） ----------------
def today_breakdown(date: str) -> str:
    sys.path.insert(0, str(ROOT / "scripts"))
    import datetime as dt
    import backfill_market_data as bfm  # noqa: E402  同 repo 的回補腳本（token 讀法、tick 轉 1 分 K）
    token = bfm.load_token()
    tdays = sorted(pd.to_datetime(pd.read_parquet(BF / "trading_days.parquet")["date"]).dt.strftime("%Y-%m-%d"))
    if date not in tdays:
        return f"## {date} 走勢拆解\n\n{date} 不在交易日清單（先跑回補腳本 fetch），略過。"
    i = tdays.index(date)
    prev = tdays[i - 1]
    fetch = sorted({prev, date} | {str(dt.date.fromisoformat(prev) + dt.timedelta(days=k)) for k in (1, 2, 3)
                                   if str(dt.date.fromisoformat(prev) + dt.timedelta(days=k)) < date})
    frames = []
    for d in fetch:
        rows = bfm.api_get(dict(dataset="TaiwanFuturesTick", data_id="TX", start_date=d), token)
        b = bfm.ticks_to_bars(rows, d, tdays)
        if not b.empty:
            frames.append(b)
    if not frames:
        return f"## {date} 大台走勢拆解\n\nFinMind 沒有回傳 {date} 的大台 tick（可能尚未發布），略過。"
    tx = bfm.pick_near(pd.concat(frames, ignore_index=True))
    tx["hm"] = pd.to_datetime(tx["ts"]).dt.strftime("%H:%M")
    day = tx[(tx.trade_date == date) & (tx.session == "day") & (tx.hm <= "13:44")].sort_values("ts")
    night = tx[(tx.trade_date == date) & (tx.session == "night")].sort_values("ts")
    pday = tx[(tx.trade_date == prev) & (tx.session == "day") & (tx.hm <= "13:44")].sort_values("ts")
    L = [f"## {date} 大台（TX 近月 {day.contract.iloc[0] if len(day) else '?'}）走勢拆解", ""]
    if day.empty or pday.empty:
        return "\n".join(L + ["日盤或前一日日盤資料不足，略過。"])
    P = float(pday.close.iloc[-1])
    O = float(day.open.iloc[0])
    L.append(f"- 前一交易日（{prev}）日盤 13:44 收 {P:.0f}")
    if len(night):
        nh, nl = night.high.max(), night.low.min()
        L.append(f"- 夜盤：開 {night.open.iloc[0]:.0f}、高 {nh:.0f}（{night.loc[night.high.idxmax(), 'hm']}）、"
                 f"低 {nl:.0f}（{night.loc[night.low.idxmin(), 'hm']}）、收 {night.close.iloc[-1]:.0f}"
                 f"（相對前日日盤收 {night.close.iloc[-1] - P:+.0f} 點，{(night.close.iloc[-1] / P - 1) * 100:+.2f}%）")
    L.append(f"- 日盤開 {O:.0f}：相對前日日盤收 {O - P:+.0f} 點（{(O / P - 1) * 100:+.2f}%）"
             + (f"，相對夜盤收 {O - night.close.iloc[-1]:+.0f} 點" if len(night) else ""))
    h60 = day[day.hm < "09:45"]
    h30 = day[day.hm < "09:15"]
    for name, g in (("前 30 分（08:45–09:14）", h30), ("前 60 分（08:45–09:44）", h60)):
        hi, lo = g.high.max(), g.low.min()
        rt = ((O - lo) / (O - P) if O > P else (hi - O) / (P - O)) if O != P else float("nan")
        L.append(f"- {name}：高 {hi:.0f}（{g.loc[g.high.idxmax(), 'hm']}）、低 {lo:.0f}（{g.loc[g.low.idxmin(), 'hm']}）、"
                 f"區間 {hi - lo:.0f} 點、最大回吐跳空 {rt * 100:.0f}%、量 {g.volume.sum():.0f} 口")
    rest = day[day.hm >= "09:45"]
    hi60, lo60 = h60.high.max(), h60.low.min()
    brk_up = rest[rest.close > hi60]
    brk_dn = rest[rest.close < lo60]
    if len(brk_up):
        L.append(f"- 第一次收盤突破 60 分高點：{brk_up.hm.iloc[0]}（收 {brk_up.close.iloc[0]:.0f}，量 {brk_up.volume.iloc[0]:.0f}，"
                 f"前 30 根平均 {day[day.ts < brk_up.ts.iloc[0]].volume.tail(30).mean():.0f}）")
    if len(brk_dn):
        L.append(f"- 第一次收盤跌破 60 分低點：{brk_dn.hm.iloc[0]}（收 {brk_dn.close.iloc[0]:.0f}）")
    L.append(f"- 全日：高 {day.high.max():.0f}（{day.loc[day.high.idxmax(), 'hm']}）、低 {day.low.min():.0f}"
             f"（{day.loc[day.low.idxmin(), 'hm']}）、收 {day.close.iloc[-1]:.0f}（{day.close.iloc[-1] - P:+.0f} 點）、"
             f"收盤位置 {(day.close.iloc[-1] - day.low.min()) / max(1, day.high.max() - day.low.min()) * 100:.0f}%（0＝最低，100＝最高）")
    L += ["", "5 分 K（08:45–10:14）", "", "時間 | 開 | 高 | 低 | 收 | 量 | 相對前收", "---|---|---|---|---|---|---"]
    g = day[day.hm < "10:15"].copy()
    g["bucket"] = pd.to_datetime(g.ts).dt.floor("5min").dt.strftime("%H:%M")
    for k, x in g.groupby("bucket"):
        L.append(f"{k} | {x.open.iloc[0]:.0f} | {x.high.max():.0f} | {x.low.min():.0f} | {x.close.iloc[-1]:.0f} | "
                 f"{x.volume.sum():.0f} | {x.close.iloc[-1] - P:+.0f}")
    L += ["", "其後每 30 分（標籤為區間起點，數字為該 30 分最後一根收盤）：" + "、".join(
        f"{k} {x.close.iloc[-1]:.0f}" for k, x in day[day.hm >= "10:15"].assign(
            b=lambda z: pd.to_datetime(z.ts).dt.floor("30min").dt.strftime("%H:%M")).groupby("b"))]
    # 背景：外資期貨未平倉、美股
    try:
        fi = pd.read_parquet(BF / "fut_inst.parquet")
        idcol = next((c for c in ("futures_id", "name", "data_id") if c in fi), None)
        if idcol:
            fi = fi[fi[idcol].astype(str) == "TX"]
        if "institutional_investors" in fi:
            fi = fi[fi.institutional_investors.astype(str).str.contains("外資|Foreign", regex=True)]
        cols = [c for c in fi.columns if c in ("date", "institutional_investors") or "open_interest_balance_volume" in c]
        L += ["", "背景（FinMind，回補腳本抓的資料）：", "", "外資大台期貨未平倉（最近 3 筆）：", "",
              fi.sort_values("date")[cols].tail(3).to_string(index=False)]
    except Exception as e:  # noqa: BLE001
        L.append(f"（外資期貨資料讀取失敗：{type(e).__name__}）")
    try:
        us = pd.read_parquet(BF / "us_daily.parquet")
        us = us.sort_values("date")
        for sym in ("TSM", "NVDA", "^SOX", "^GSPC"):
            u = us[us.stock_id == sym].tail(2)
            if len(u) == 2:
                L.append(f"- {sym} {u.date.iloc[-1]}：{(u.Close.iloc[-1] / u.Close.iloc[0] - 1) * 100:+.2f}%")
    except Exception as e:  # noqa: BLE001
        L.append(f"（美股資料讀取失敗：{type(e).__name__}）")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", action="store_true", help="用 data/all_bars.parquet（本地，日盤到 2026-08-20）")
    ap.add_argument("--today", default="", help="另外拆解這天的大台走勢（YYYY-MM-DD，需要 FINMIND_TOKEN）")
    a = ap.parse_args()
    check_spec()
    if a.local:
        b = pd.read_parquet(ROOT / "data" / "all_bars.parquet").reset_index()
        # 本地沒有交易日清單：用過濾前出現過的所有日期，讓不足 200 根被剔除的日子仍算「前一日缺資料」
        tdays = sorted(b["date"].astype(str).unique())
    else:
        b = pd.read_parquet(BF / "mtx_bars.parquet")
        b = b[b.session == "day"].rename(columns={"trade_date": "date"})
        b["date"] = pd.to_datetime(b["date"]).dt.strftime("%Y-%m-%d")
        tdays = sorted(pd.to_datetime(pd.read_parquet(BF / "trading_days.parquet")["date"]).dt.strftime("%Y-%m-%d"))
    days = load_days(b, tdays)
    skipped = pd.Series([s["skip"] for s in days if s["skip"]]).value_counts().to_dict() if days else {}
    tr = simulate(days)
    OUT.mkdir(parents=True, exist_ok=True)
    sub = OUT / ("local" if a.local else "")
    sub.mkdir(parents=True, exist_ok=True)
    tr.to_csv(sub / "trades.csv", index=False)
    span = f"{days[0]['date']} ～ {days[-1]['date']}"
    n_eval = sum(1 for s in days if not s["skip"])
    (sub / "summary.md").write_text(report(tr, n_eval, span, skipped, ""))   # 先寫回測，拆解失敗也不會丟
    today_md = ""
    if a.today:
        try:
            today_md = today_breakdown(a.today)
        except Exception as e:  # noqa: BLE001
            today_md = f"## {a.today} 大台走勢拆解\n\n抓取或整理失敗：{type(e).__name__}（回測結果不受影響）"
    md = report(tr, n_eval, span, skipped, today_md)
    (sub / "summary.md").write_text(md)
    print(md)


if __name__ == "__main__":
    main()
