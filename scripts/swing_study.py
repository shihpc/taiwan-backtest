"""盤中幾百點波段的徹底分析（日盤＋夜盤；只輸出統計，不連網、不下單）。

規格：docs/SWING_STUDY_SPEC.md（跑前核對 sha256）。主機上跑：
    python3 scripts/swing_study.py
讀：data/backfill/mtx_bars.parquet、trading_days.parquet、us_daily.parquet（只用 TSM 判斷 ADR 大漲大跌日）
寫：output/swing_study/summary.md 與幾份彙總 CSV（只有統計與逐筆損益，沒有原始行情）

名詞：
- 波段（leg）：價格從極值反向 r 才確認轉折（zigzag）。幅度＝轉折點到極值。
- 已走 X 再走 Y：在幅度 ≥ X 的波段中，幅度 ≥ X+Y 的比例；平均再走＝幅度−X 的平均。
- 策略：本段從轉折點起走滿 X 就以停止單順勢進場，從進場後極值反向 r 出場（移動停利），否則該盤最後一根收盤出場。
  每段最多進一次、同時一口；出場與轉折同門檻時常會直接反手。每筆扣 5 點，另報 10 點。
- 日盤 08:45～13:44（不含 13:45 定盤）；夜盤 15:00～05:00，歸屬次一交易日（期交所口徑）。
- 分段：訓練 ≤2025-06-30；驗證 2025-07-01～2026-08-20；測試 2026-08-21 起。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "SWING_STUDY_SPEC.md"
SPEC_SHA = "a9589e5cb01068a488a6f165257b0f06714cc253b65becb97266f984a9ce2924"
BF = ROOT / "data" / "backfill"
OUT = ROOT / "output" / "swing_study"
TRAIN_END, VAL_END, HALF = "2025-06-30", "2026-08-20", "2024-06-30"
COST = 5
DAY_BIG_Q = 0.5629            # 日盤大震盪日門檻（訓練段 70 分位，與 FINAL_TEST_SPEC 相同）
S1 = dict(X=0.5, r=0.5, vq=1.239)   # 附錄 H 凍結的日盤規則
GRID_X = (0.3, 0.5, 0.75, 1.0)
GRID_R = (0.2, 0.3, 0.4, 0.5)
LAST_ENTRY = {"day": "13:00", "night": "04:30"}
MIN_BARS = {"day": 200, "night": 500}


def check_spec():
    if hashlib.sha256(SPEC.read_bytes()).hexdigest() != SPEC_SHA:
        sys.exit("SWING_STUDY_SPEC.md 的 sha256 和寫定值不同，停止")


def seg_of(d: str) -> str:
    return "訓練" if d <= TRAIN_END else ("驗證" if d <= VAL_END else "測試")


def third_wed(y: int, m: int) -> pd.Timestamp:
    d = pd.Timestamp(y, m, 1)
    d += pd.Timedelta(days=(2 - d.weekday()) % 7)
    return d + pd.Timedelta(weeks=2)


def settle_week(d: str) -> bool:
    t = pd.Timestamp(d)
    w = third_wed(t.year, t.month)
    return w - pd.Timedelta(days=w.weekday()) <= t <= w + pd.Timedelta(days=4 - w.weekday())


# ---------------- 資料 ----------------
def load_sessions(bars: pd.DataFrame, tdays: list[str]) -> list[dict]:
    b = bars.copy()
    b["ts"] = pd.to_datetime(b["ts"])
    b["trade_date"] = pd.to_datetime(b["trade_date"]).dt.strftime("%Y-%m-%d")
    b["hm"] = b["ts"].dt.strftime("%H:%M")
    day = b[(b.session == "day") & (b.hm >= "08:45") & (b.hm <= "13:44")]
    night = b[(b.session == "night") & ((b.hm >= "15:00") | (b.hm <= "05:00"))]
    tset = set(tdays)
    out = []
    for name, df in (("day", day), ("night", night)):
        for d, g in df.groupby("trade_date", sort=True):
            if d not in tset or len(g) < MIN_BARS[name]:
                continue
            g = g.sort_values("ts")
            out.append(dict(date=d, sess=name, hm=g.hm.values, o=g.open.values.astype(float),
                            h=g.high.values.astype(float), l=g.low.values.astype(float),
                            c=g.close.values.astype(float), v=g.volume.values.astype(float)))
    return out


def add_regimes(sess: list[dict], tsm: pd.DataFrame | None):
    """事前可知的波動環境：前 30 分鐘振幅 ÷ 前 20 盤平均全盤振幅（日夜盤各自算）。"""
    for name in ("day", "night"):
        ss = [s for s in sess if s["sess"] == name]
        rng = []
        for i, s in enumerate(ss):
            s["rng_pct"] = (s["h"].max() - s["l"].min()) / s["o"][0] * 100
            m = slice(0, 30)
            s["or30_pct"] = (s["h"][m].max() - s["l"][m].min()) / s["o"][0] * 100
            s["or30r"] = s["or30_pct"] / np.mean(rng[-20:]) if len(rng) >= 20 else np.nan
            rng.append(s["rng_pct"])
        if name == "day":
            q = DAY_BIG_Q
        else:
            tr = [s["or30r"] for s in ss if s["date"] <= TRAIN_END and s["or30r"] == s["or30r"]]
            q = float(np.quantile(tr, 0.7)) if tr else np.nan
        for s in ss:
            s["big"] = bool(s["or30r"] >= q) if s["or30r"] == s["or30r"] else None
            s["settle"] = settle_week(s["date"])
            s["seg"] = seg_of(s["date"])
            s["adr2"] = None
            if tsm is not None and name == "day":
                prev = tsm[tsm.date < s["date"]]
                if len(prev):
                    s["adr2"] = bool(abs(prev.ret.iloc[-1]) >= 2)


# ---------------- 波段 ----------------
def legs(s: dict, r_abs: float) -> list[tuple]:
    """(起點 idx, 終點 idx, 起點價, 極值, 方向, 段內最大回檔)。同一根先判轉折、未轉折才更新極值（保守）。"""
    h, l, o = s["h"], s["l"], s["o"]
    out = []
    hi = lo = o[0]
    hi_t = lo_t = 0
    dirn = 0
    P = E = None
    Pt = Et = 0
    pull = 0.0
    for i in range(len(h)):
        if dirn == 0:
            if h[i] > hi:
                hi, hi_t = h[i], i
            if l[i] < lo:
                lo, lo_t = l[i], i
            if hi - lo >= r_abs:
                if hi_t >= lo_t:
                    dirn, P, Pt, E, Et = 1, lo, lo_t, hi, hi_t
                else:
                    dirn, P, Pt, E, Et = -1, hi, hi_t, lo, lo_t
                pull = 0.0
            continue
        if dirn == 1:
            if l[i] <= E - r_abs:
                out.append((Pt, Et, P, E, 1, pull))
                dirn, P, Pt, E, Et, pull = -1, E, Et, l[i], i, 0.0
            else:
                if h[i] > E:
                    E, Et = h[i], i
                pull = max(pull, E - l[i])
        else:
            if h[i] >= E + r_abs:
                out.append((Pt, Et, P, E, -1, pull))
                dirn, P, Pt, E, Et, pull = 1, E, Et, h[i], i, 0.0
            else:
                if l[i] < E:
                    E, Et = l[i], i
                pull = max(pull, h[i] - E)
    if dirn != 0:
        out.append((Pt, Et, P, E, dirn, pull))
    return out


def legs_table(sess, r_pct=None, r_pts=None) -> pd.DataFrame:
    rows = []
    for s in sess:
        p0 = s["o"][0]
        r_abs = r_pts if r_pts is not None else r_pct / 100 * p0
        for a, b, P, E, d, pull in legs(s, r_abs):
            rows.append(dict(date=s["date"], sess=s["sess"], seg=s["seg"], big=s["big"], settle=s["settle"],
                             adr2=s["adr2"], start=s["hm"][a], mins=b - a, amp=abs(E - P), amp_pct=abs(E - P) / p0 * 100,
                             pull=pull, pull_pct=pull / p0 * 100, dir=d))
    return pd.DataFrame(rows)


# ---------------- 策略 ----------------
def sim(s: dict, X_pct: float, r_pct: float) -> list[dict]:
    """線上偵測：只用到當根為止的價格。X 必須 ≥ r，否則會用到轉折確認前看不到的價位。"""
    assert X_pct >= r_pct
    hm, o, h, l, c, v = s["hm"], s["o"], s["h"], s["l"], s["c"], s["v"]
    p0 = o[0]
    Xa, ra = X_pct / 100 * p0, r_pct / 100 * p0
    last_entry = LAST_ENTRY[s["sess"]]
    cumv = np.cumsum(v)
    trades = []
    hi = lo = o[0]
    hi_t = lo_t = 0
    dirn = 0
    P = E = None
    entered = False
    pos = None
    for i in range(len(hm)):
        if pos:
            sd, ext = pos["side"], pos["ext"]
            stop = ext - sd * ra
            if (sd == 1 and l[i] <= stop) or (sd == -1 and h[i] >= stop):
                pos.update(xp=min(stop, o[i]) if sd == 1 else max(stop, o[i]), xi=i, how="移動停利")
                trades.append(pos)
                pos = None
            else:
                pos["ext"] = max(ext, h[i]) if sd == 1 else min(ext, l[i])
        if dirn == 0:
            if h[i] > hi:
                hi, hi_t = h[i], i
            if l[i] < lo:
                lo, lo_t = l[i], i
            if hi - lo >= ra:
                dirn, P, E = (1, lo, hi) if hi_t >= lo_t else (-1, hi, lo)
                entered = False
        elif dirn == 1:
            if l[i] <= E - ra:
                dirn, P, E, entered = -1, E, l[i], False
            else:
                E = max(E, h[i])
        else:
            if h[i] >= E + ra:
                dirn, P, E, entered = 1, E, h[i], False
            else:
                E = min(E, l[i])
        in_window = hm[i] <= last_entry if s["sess"] == "day" else (hm[i] >= "15:00" or hm[i] <= last_entry)
        if dirn != 0 and not entered and pos is None and in_window and i + 1 < len(hm):
            if (E - P if dirn == 1 else P - E) >= Xa:
                trig = P + dirn * Xa
                ep = max(trig, o[i]) if dirn == 1 else min(trig, o[i])
                v5 = v[max(0, i - 4):i + 1].mean()
                vd = cumv[i] / (i + 1)
                # 規格 H 的量比含進場當分鐘（停止單成交時整分鐘的量其實還不知道）；v5p 是不含當分鐘的版本，只作描述
                v5p = v[max(0, i - 5):i].mean() / (cumv[i - 1] / i) if i > 0 and cumv[i - 1] > 0 else np.nan
                pos = dict(date=s["date"], sess=s["sess"], seg=s["seg"], side=dirn, ep=ep, ext=E, i=i, hm=hm[i],
                           v5r=v5 / vd if vd > 0 else np.nan, v5p=v5p)
                entered = True
    if pos:
        pos.update(xp=c[-1], xi=len(hm) - 1, how="收盤")
        trades.append(pos)
    for t in trades:
        t["pts"] = t["side"] * (t["xp"] - t["ep"]) - COST
        t["pct"] = t["pts"] / t["ep"] * 100
        t["xhm"] = hm[t["xi"]]
    return trades


def run(sess, X_pct, r_pct) -> pd.DataFrame:
    rows = [t for s in sess for t in sim(s, X_pct, r_pct)]
    return pd.DataFrame(rows)


def st(T: pd.DataFrame) -> dict:
    if T is None or len(T) == 0:
        return dict(n=0, win=np.nan, ev=np.nan, tot=np.nan, mdd=np.nan, tot10=np.nan)
    eq = np.r_[0.0, T.pct.cumsum().values]
    pct10 = (T.pts - 5) / T.ep * 100
    return dict(n=int(len(T)), win=float((T.pct > 0).mean() * 100), ev=float(T.pct.mean()), tot=float(T.pct.sum()),
                mdd=float((np.maximum.accumulate(eq) - eq).max()), tot10=float(pct10.sum()))


def passes(s: dict) -> bool:
    return s["n"] >= 30 and s["ev"] > 0 and s["tot10"] > 0 and s["mdd"] <= 8


def variants(T: pd.DataFrame) -> dict:
    T = T.sort_values(["date", "sess", "i"])
    out = {"不限筆數、可反手": T}
    for k in (1, 2, 3):
        out[f"每盤最多 {k} 筆"] = T.groupby(["date", "sess"]).head(k)
    keep, prev = [], None
    for idx, r in T.iterrows():
        rev = prev is not None and (prev.date, prev.sess) == (r.date, r.sess) and prev.xi == r.i and prev.side != r.side
        if not rev:
            keep.append(idx)
            prev = r          # 只拿真的有做的那筆比對；前一筆沒做，下一筆就不算反手
    out["不反手"] = T.loc[keep]
    for n in (1, 2):
        keep = []
        for _, g in T.groupby(["date", "sess"]):
            cl = 0
            for idx, r in g.iterrows():
                if cl >= n:
                    break
                keep.append(idx)
                cl = cl + 1 if r.pct < 0 else 0
        out[f"連 {n} 筆虧損就停該盤"] = T.loc[keep]
    out["只做多"] = T[T.side == 1]
    out["只做空"] = T[T.side == -1]
    return out


# ---------------- 輸出 ----------------
def md(df: pd.DataFrame, nd=3) -> str:
    df = df.copy()
    for c in df.columns:
        if df[c].dtype.kind == "f":
            df[c] = df[c].round(nd)
    cols = [str(c) for c in df.columns]
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join("" if (isinstance(x, float) and x != x) else str(x) for x in r.values) + " |")
    return "\n".join(lines)


def freq_table(L: pd.DataFrame, sess_df: pd.DataFrame, col: str, ths, unit: str) -> pd.DataFrame:
    rows = []
    for (sess, grp), n_s in sess_df.groupby(["sess", "grp"]).size().items():
        Lg = L[(L.sess == sess) & (L.grp == grp)]
        for th in ths:
            a = Lg[Lg[col] >= th]
            rows.append({"盤": sess, "期間": grp, "門檻": f"≥{th}{unit}", "盤數": n_s,
                         "有此波段的盤%": a.date.nunique() / n_s * 100, "每盤段數": len(a) / n_s,
                         "持續分鐘中位": a.mins.median(), "段內回檔中位%": a.pull_pct.median(),
                         "上漲段": int((a.dir == 1).sum()), "下跌段": int((a.dir == -1).sum()),
                         "上漲平均幅度%": a[a.dir == 1].amp_pct.mean(), "下跌平均幅度%": a[a.dir == -1].amp_pct.mean()})
    return pd.DataFrame(rows)


def cont_table(L: pd.DataFrame, by: list[str], Xs=(0.3, 0.5, 0.75, 1.0)) -> pd.DataFrame:
    rows = []
    for key, g in L.groupby(by, dropna=False):
        key = key if isinstance(key, tuple) else (key,)
        for X in Xs:
            a = g[g.amp_pct >= X]
            if len(a) < 20:
                continue
            ex = a.amp_pct - X
            rows.append({**dict(zip(by, key)), "已走X%": X, "段數": len(a), "再走0.25%機率": (ex >= 0.25).mean() * 100,
                         "再走0.5%機率": (ex >= 0.5).mean() * 100, "平均再走%": ex.mean(), "中位再走%": ex.median()})
    return pd.DataFrame(rows)


def select_night(G: pd.DataFrame, opts=("關", "含當分鐘")):
    """附錄 I：夜盤訓練段筆數 ≥100、前後兩半每筆期望值都 > 0 的組合中，取訓練段期望值最高的一組；
    回傳 (選到的列, 該組各段結果, {段: 是否過門檻})，沒有候選回傳 None。"""
    Gn = G[(G.盤 == "night") & (G.期間 == "訓練") & G.量能濾網.isin(opts)]
    cand = Gn[(Gn.n >= 100) & (Gn.前半ev > 0) & (Gn.後半ev > 0)]
    if cand.empty:
        return None
    best = cand.sort_values(["ev", "X", "r"], ascending=[False, True, True], kind="stable").iloc[0]
    sel = G[(G.盤 == "night") & (G.X == best.X) & (G.r == best.r) & (G.量能濾網 == best.量能濾網)]
    ok = {seg: passes(sel[sel.期間 == seg].iloc[0].to_dict()) for seg in ("驗證", "測試") if (sel.期間 == seg).any()}
    return best, sel, ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(BF))
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    check_spec()
    bf, out = Path(a.data), Path(a.out)
    bars = pd.read_parquet(bf / "mtx_bars.parquet")
    tdays = sorted(pd.to_datetime(pd.read_parquet(bf / "trading_days.parquet")["date"]).dt.strftime("%Y-%m-%d"))
    tsm = None
    if (bf / "us_daily.parquet").exists():
        u = pd.read_parquet(bf / "us_daily.parquet")
        u = u[u.stock_id == "TSM"].copy()
        u["date"] = pd.to_datetime(u["date"]).dt.strftime("%Y-%m-%d")
        u = u.drop_duplicates("date").sort_values("date")
        u["ret"] = u.Close / u.Close.shift(1) * 100 - 100
        tsm = u.dropna(subset=["ret"])
    sess = load_sessions(bars, tdays)
    if not sess:
        sys.exit("沒有可用的盤")
    add_regimes(sess, tsm)
    out.mkdir(parents=True, exist_ok=True)
    S = pd.DataFrame([{k: s[k] for k in ("date", "sess", "seg", "big", "settle", "adr2", "rng_pct", "or30_pct")} | {
        "price": s["o"][0], "bars": len(s["hm"]), "last_hm": s["hm"][-1]} for s in sess])
    S["grp"] = S.seg + "／" + S.date.str[:4]
    lines = ["# 盤中波段徹底分析", "",
             "描述統計不作判定；判定只有規格寫死的兩項（日盤 S1、夜盤自動選出的組合）。", "",
             f"資料：{S.date.min()} ～ {S.date.max()}；日盤 {int((S.sess == 'day').sum())} 盤、夜盤 {int((S.sess == 'night').sum())} 盤。",
             f"日盤最後一根不是 13:44 的盤（例如結算日只取到到期合約 13:29）：{int(((S.sess == 'day') & (S.last_hm != '13:44')).sum())} 盤，仍納入描述統計。", ""]
    lines += ["## 0. 各期間的價位與振幅", "",
              md(S.groupby(["sess", "grp"]).agg(盤數=("date", "size"), 平均價位=("price", "mean"), 全盤振幅中位_pct=("rng_pct", "median"),
                                              前30分振幅中位_pct=("or30_pct", "median")).reset_index(), 2), ""]
    # 1. 頻率
    L25 = legs_table(sess, r_pct=0.25)
    L25["grp"] = L25.seg + "／" + L25.date.str[:4]
    L100 = legs_table(sess, r_pts=100.0)
    L100["grp"] = L100.seg + "／" + L100.date.str[:4]
    f1 = freq_table(L25, S, "amp_pct", (0.5, 0.75, 1.25), "%")
    f2 = freq_table(L100, S, "amp", (200, 300, 500), "點")
    f1.to_csv(out / "freq_pct.csv", index=False)
    f2.to_csv(out / "freq_pts.csv", index=False)
    lines += ["## 1. 波段頻率（反向 0.25% 算轉折）", "", md(f1, 2), "",
              "## 1b. 波段頻率（以點數計，反向 100 點算轉折）", "", md(f2, 2), ""]
    # 2. 起點時段
    for sess_name in ("day", "night"):
        Lg = L25[(L25.sess == sess_name) & (L25.amp_pct >= 0.75)].copy()
        if Lg.empty:
            continue
        Lg["hour"] = Lg.start.str[:2]
        ct = pd.crosstab(Lg.seg, Lg.hour, normalize="index") * 100
        lines += [f"## 2. {sess_name} ≥0.75% 波段的起點時段（各期間占比 %）", "", md(ct.reset_index(), 1), ""]
    # 3. 延續機率
    for r in (0.25, 0.4):
        L = L25 if r == 0.25 else legs_table(sess, r_pct=0.4)
        ct = cont_table(L, ["sess", "seg"])
        ct.to_csv(out / f"cont_r{r}.csv", index=False)
        lines += [f"## 3. 已走 X 再走 Y（反向 {r}% 算轉折）", "",
                  f"用 {r}% 移動停利時，每筆扣成本前約賺「平均再走 − {r}%」；隨機漫步下平均再走約等於 {r}%。", "", md(ct, 3), ""]
    L5 = L25.copy()
    L5["方向"] = np.where(L5.dir == 1, "上漲", "下跌")
    L5["大震盪"] = L5.big.map({True: "大震盪", False: "平靜"})
    L5["結算週"] = L5.settle.map({True: "結算週", False: "非結算週"})
    L5["ADR±2%日"] = L5.adr2.map({True: "是", False: "否"})
    L5["時段"] = L5.start.str[:2]
    for by in (["方向"], ["大震盪"], ["結算週"], ["ADR±2%日"], ["時段"]):
        ct = cont_table(L5, ["sess", "seg"] + by, Xs=(0.5,))
        lines += [f"## 3b. 已走 0.5% 再走多少：依{by[0]}分組（反向 0.25%）", "", md(ct, 3), ""]
    # 4. 策略網格（日夜盤、各段）
    grid_rows, cache = [], {}
    for sess_name in ("day", "night"):
        ss = [s for s in sess if s["sess"] == sess_name]
        if not ss:
            continue
        for X in GRID_X:
            for r in GRID_R:
                if r > X:
                    continue
                T = run(ss, X, r)
                if T.empty:
                    continue
                cache[(sess_name, X, r)] = T
                tr = T[T.seg == "訓練"]
                qs = {"含當分鐘": tr.v5r.quantile(0.75), "不含當分鐘": tr.v5p.quantile(0.75)} if len(tr) else {}
                for vf in ("關", "含當分鐘", "不含當分鐘"):
                    if vf != "關" and vf not in qs:
                        continue
                    q = qs.get(vf, np.nan)
                    TT = T if vf == "關" else T[T[{"含當分鐘": "v5r", "不含當分鐘": "v5p"}[vf]] >= q]
                    for seg in ("訓練", "驗證", "測試"):
                        Ts = TT[TT.seg == seg]
                        s5 = st(Ts)
                        h1 = st(Ts[Ts.date <= HALF]) if seg == "訓練" else {}
                        h2 = st(Ts[Ts.date > HALF]) if seg == "訓練" else {}
                        grid_rows.append(dict(盤=sess_name, X=X, r=r, 量能濾網=vf, 量比門檻=q, 期間=seg, **s5,
                                              前半ev=h1.get("ev"), 後半ev=h2.get("ev")))
    G = pd.DataFrame(grid_rows)
    G.to_csv(out / "grid.csv", index=False)
    lines += ["## 4. 策略網格（各段都列出；只作描述）", "",
              "ev＝扣 5 點後每筆 %、tot＝累計 %、tot10＝扣 10 點累計 %、mdd＝最大回撤 %。",
              "注意：量能濾網「含當分鐘」是規格 H 的寫法，會用到進場那一整分鐘的量（成交當下還不知道），結果偏樂觀；「不含當分鐘」才是實際做得到的版本。",
              "停止單實際會有滑價，5 點成本可能偏少，請以 tot10 為參考。同一分鐘內高低點先後不明，程式一律先判出場、轉折。", "",
              md(G[G.期間 != "訓練"].drop(columns=["前半ev", "後半ev"]), 3), "",
              "訓練段（含前後半）：", "", md(G[G.期間 == "訓練"], 3), ""]
    # 5. 判定一：日盤 S1
    lines += ["## 5. 判定一：日盤 S1（附錄 H；驗證段已未通過，測試段只報）", ""]
    Td = cache.get(("day", S1["X"], S1["r"]))
    if Td is not None:
        T1 = Td[Td.v5r >= S1["vq"]]
        qp = Td[Td.seg == "訓練"].v5p.quantile(0.75)
        T1p = Td[Td.v5p >= qp]
        rows = []
        for seg in ("訓練", "驗證", "測試"):
            Ts = T1[T1.seg == seg]
            for nm, TT in variants(Ts).items():
                rows.append(dict(期間=seg, 變體=nm, **st(TT)))
            rows.append(dict(期間=seg, 變體=f"量比改為不含當分鐘（≥{qp:.3f}，只作描述）", **st(T1p[T1p.seg == seg])))
            rows.append(dict(期間=seg, 變體="不加量能濾網（只作描述）", **st(Td[Td.seg == seg])))
        V = pd.DataFrame(rows)
        V.to_csv(out / "s1_variants.csv", index=False)
        T1.drop(columns=["ext"]).to_csv(out / "s1_trades.csv", index=False)
        lines += [md(V, 3), ""]
        tst = st(T1[T1.seg == "測試"])
        lines.append(f"- S1 測試段：{'達到' if passes(tst) else '未達'}四項門檻（判定維持「未通過」，因為驗證段已未過）")
        lines.append("")
    # 6. 判定二：夜盤自動選組合
    lines += ["## 6. 判定二：夜盤（附錄 I 的選法）", ""]
    if not (G.盤 == "night").any():
        lines.append("- 沒有夜盤資料")
    else:
        for opts, label in ((("關", "含當分鐘"), "判定（照規格）"), (("關", "不含當分鐘"), "描述（量比改為不含當分鐘）")):
            res = select_night(G, opts)
            lines.append(f"### {label}")
            if res is None:
                lines.append("- 夜盤無候選：訓練段沒有任何組合筆數 ≥100 且前後兩半都為正。" + ("判定：夜盤未通過。" if opts[1] == "含當分鐘" else ""))
                continue
            best, sel, ok = res
            lines += [f"- 選到：X={best.X}%、r={best.r}%、量能濾網={best.量能濾網}", "", md(sel, 3), ""]
            verdict = "通過" if ok.get("驗證") and ok.get("測試") else "未通過"
            lines.append(f"- 驗證段：{'過' if ok.get('驗證') else '未過'}；測試段：{'過' if ok.get('測試') else '未過'}。"
                         + (f"判定：夜盤{verdict}" + ("（但量比含當分鐘，結果偏樂觀）" if best.量能濾網 == "含當分鐘" else "") + "。"
                            if opts[1] == "含當分鐘" else f"若照這個版本：{verdict}（只作描述）。"))
            T = cache[("night", best.X, best.r)]
            if best.量能濾網 != "關":
                T = T[T[{"含當分鐘": "v5r", "不含當分鐘": "v5p"}[best.量能濾網]] >= float(best.量比門檻)]
            rows = [dict(期間=seg, 變體=nm, **st(TT)) for seg in ("訓練", "驗證", "測試")
                    for nm, TT in variants(T[T.seg == seg]).items()]
            lines += ["", md(pd.DataFrame(rows), 3), ""]
    lines.append("")
    txt = "\n".join(lines) + "\n"
    (out / "summary.md").write_text(txt)
    print(txt)


if __name__ == "__main__":
    main()
