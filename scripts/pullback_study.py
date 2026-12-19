"""早盤間距＋回撤再進場研究（日盤＋夜盤；只輸出統計，不連網、不下單）。

規格：docs/PULLBACK_STUDY_SPEC.md（v1，點數口徑）與 docs/PULLBACK_STUDY_V2_SPEC.md（v2，價位比例口徑），跑前核對 sha256。主機上跑：
    python3 scripts/pullback_study.py                 # v1
    python3 scripts/pullback_study.py --version v2    # v2，寫到 output/pullback_study_v2/
讀：data/backfill/mtx_bars.parquet、trading_days.parquet、us_daily.parquet
寫：output/pullback_study/（v1）或 output/pullback_study_v2/（v2）的 summary.md、funnel.csv、train_grid.csv（只有訓練段）、selected.csv
    （只有統計，沒有原始行情）

程式一律把空方向的價格取負號，當成多方向處理（H=-low、L=-high），所以判斷都寫成做多。
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
BF = ROOT / "data" / "backfill"
# 兩版只差三個點數參數的單位：v1 用小台點；v2 用該盤開盤價的百分比（200／120／10 點以約 44,000 換算）
VERSIONS = {
    "v1": dict(spec="PULLBACK_STUDY_SPEC.md", sha="3a1d39e10a1e649ec10079394680f5d8548764253bbb528e72acd5de422e3ebb",
               out="pullback_study", unit="pts", floor=200.0, fix=120.0, buf=10.0, fix_label="固定120"),
    "v2": dict(spec="PULLBACK_STUDY_V2_SPEC.md", sha="baf06501052723a2fef651e9dc3c52c3f368826d8af0f4df8f2d31d32f5c736f",
               out="pullback_study_v2", unit="pct", floor=0.45, fix=0.27, buf=0.02, fix_label="固定0.27%"),
}
CFG = VERSIONS["v1"]

COST, COST2 = 5, 10
MIN_PTS = 200          # v1 的間距下限；實際用的是每盤的 s["floor"]
W_GRID = (30, 60)
F_GRID = (0.382, 0.5, 0.618)
EXT_GRID = (True, False)
SIG_GRID = ("a15", "a25", "b", "c")
K_GRID = (0.0, 0.35, 0.5)
STOPS = ("結構", CFG["fix_label"], "比例0.4R")
EXITS = ("回原極點", "收盤", "決策樹")
FILTERS = ("多數", "嚴格", "不過濾")
LAST_ENTRY = {"day": "12:00", "night": "03:00"}
BUF = 10
MIN_BARS = {"day": 200, "night": 500}
DAY_THETA = {"^SOX": 0.5, "^IXIC": 0.3, "TSM": 0.5}
TW_THETA = 0.2


def set_version(v: str):
    global CFG, STOPS
    CFG = VERSIONS[v]
    STOPS = ("結構", CFG["fix_label"], "比例0.4R")


def check_spec():
    spec = ROOT / "docs" / CFG["spec"]
    if hashlib.sha256(spec.read_bytes()).hexdigest() != CFG["sha"]:
        sys.exit(f"{CFG['spec']} 的 sha256 和寫定值不同，停止")


def units(p0: float) -> tuple[float, float, float]:
    """回傳這一盤的 (間距下限, 固定停損, 結構停損緩衝)，單位都是小台點；p0＝該盤第一根開盤價（盤前就知道）。"""
    if CFG["unit"] == "pts":
        return CFG["floor"], CFG["fix"], CFG["buf"]
    return tuple(p0 * CFG[k] / 100 for k in ("floor", "fix", "buf"))


def to_off(hm: str, sess: str) -> int:
    m = int(hm[:2]) * 60 + int(hm[3:5])
    if sess == "day":
        return m - (8 * 60 + 45)
    return m - 900 if m >= 900 else m + 24 * 60 - 900


# ---------------- 資料 ----------------
def load_sessions(bars: pd.DataFrame, tdays: list[str]) -> list[dict]:
    b = bars.copy()
    b["ts"] = pd.to_datetime(b["ts"])
    b["trade_date"] = pd.to_datetime(b["trade_date"]).dt.strftime("%Y-%m-%d")
    b["hm"] = b["ts"].dt.strftime("%H:%M")
    day = b[(b.session == "day") & (b.hm >= "08:45") & (b.hm <= "13:44")]
    night = b[(b.session == "night") & ((b.hm >= "15:00") | (b.hm <= "04:59"))]   # 不含 05:00 收盤那根
    tset = set(tdays)
    out = []
    for name, df in (("day", day), ("night", night)):
        for d, g in df.groupby("trade_date", sort=True):
            if d not in tset or len(g) < MIN_BARS[name]:
                continue
            g = g.sort_values("ts")
            hm = g.hm.values
            out.append(dict(date=d, sess=name, hm=hm, off=np.array([to_off(x, name) for x in hm]),
                            k0=str(g.contract.iloc[0]) if "contract" in g else "", k1=str(g.contract.iloc[-1]) if "contract" in g else "",
                            o=g.open.values.astype(float), h=g.high.values.astype(float),
                            l=g.low.values.astype(float), c=g.close.values.astype(float)))
    return out


def us_returns(us: pd.DataFrame | None) -> dict:
    out = {}
    if us is None:
        return out
    u = us.copy()
    u["date"] = pd.to_datetime(u["date"]).dt.strftime("%Y-%m-%d")
    for sym, g in u.groupby("stock_id"):
        g = g.drop_duplicates("date").sort_values("date")
        r = (g.Close / g.Close.shift(1) * 100 - 100).values
        out[sym] = (g.date.values[1:], r[1:])
    return out


def last_ret(US: dict, sym: str, before: str):
    if sym not in US:
        return np.nan
    dates, r = US[sym]
    k = np.searchsorted(dates, before) - 1   # 嚴格早於 before 的最後一個美股交易日
    return float(r[k]) if k >= 0 else np.nan


def same_k(a: dict, b: dict) -> bool:
    """兩盤用的是同一個合約月份才比較收盤（換月、結算日跨合約時棄權）。"""
    return a["k1"] == b["k1"]


def vote(x: float, th: float) -> int:
    if x != x:
        return 0
    return 1 if x >= th else (-1 if x <= -th else 0)


def add_context(sess: list[dict], tdays: list[str], US: dict):
    """ATR20、方向票、切段。全部只用盤開始前就知道的資料。"""
    days = sorted({s["date"] for s in sess if s["sess"] == "day"})
    n = len(days)
    tr_end, va_end = days[int(n * 0.6) - 1], days[int(n * 0.8) - 1]
    half = days[int(n * 0.3) - 1]
    dmap = {s["date"]: s for s in sess if s["sess"] == "day"}
    nmap = {s["date"]: s for s in sess if s["sess"] == "night"}
    tidx = {d: i for i, d in enumerate(tdays)}

    def prev(d, k=1):
        i = tidx.get(d)
        return tdays[i - k] if i is not None and i - k >= 0 else None

    for name in ("day", "night"):
        ss = [s for s in sess if s["sess"] == name]
        rng = []
        for s in ss:
            s["floor"], s["fix"], s["buf"] = units(float(s["o"][0]))
            s["atr20"] = float(np.mean(rng[-20:])) if len(rng) >= 20 else np.nan
            rng.append(s["h"].max() - s["l"].min())
            s["seg"] = "訓練" if s["date"] <= tr_end else ("驗證" if s["date"] <= va_end else "測試")
            s["half"] = 1 if s["date"] <= half else 2
            d = s["date"]
            votes = []
            if name == "day":
                for sym, th in DAY_THETA.items():
                    votes.append(vote(last_ret(US, sym, d), th))
                p, nt = dmap.get(prev(d)), nmap.get(d)
                votes.append(vote((nt["c"][-1] / p["c"][-1] - 1) * 100, TW_THETA) if (p and nt and same_k(p, nt)) else 0)
            else:
                c_day = dmap.get(prev(d))
                cc = dmap.get(prev(d, 2))
                votes.append(vote((c_day["c"][-1] / cc["c"][-1] - 1) * 100, TW_THETA) if (c_day and cc and same_k(cc, c_day)) else 0)
                votes.append(vote((c_day["c"][-1] / c_day["o"][0] - 1) * 100, TW_THETA) if c_day else 0)
                votes.append(vote(last_ret(US, "^SOX", prev(d)), DAY_THETA["^SOX"]) if prev(d) else 0)
            up, dn = votes.count(1), votes.count(-1)
            s["votes"] = votes
            s["dir_多數"] = 1 if (up > dn and up >= 2) else (-1 if (dn > up and dn >= 2) else 0)
            s["dir_嚴格"] = 1 if (up >= 3 and dn == 0) else (-1 if (dn >= 3 and up == 0) else 0)
    return dict(train_end=tr_end, val_end=va_end, half=half)


# ---------------- 進場 ----------------
def norm(s: dict, d: int):
    if d == 1:
        return s["o"], s["h"], s["l"], s["c"]
    return -s["o"], -s["l"], -s["h"], -s["c"]


def window(s: dict, W: int):
    """回傳 (方向, R, 窗口最後一根 index, 極點 E 的 index)；不足以判斷回傳 None。"""
    idx = np.nonzero(s["off"] < W)[0]
    if len(idx) < 5:
        return None
    j = int(idx[-1])
    h, l = s["h"][: j + 1], s["l"][: j + 1]
    hi_t, lo_t = int(np.argmax(h)), int(np.argmin(l))
    d = 1 if hi_t >= lo_t else -1
    R = float(h.max() - l.min())
    return d, R, j, (hi_t if d == 1 else lo_t)


def blocks(off: np.ndarray):
    b = off // 5
    last = np.r_[b[1:] != b[:-1], True]       # 這根是不是該 5 分 K 的最後一根
    return b, last


def entry(s: dict, W: int, f: float, ext: bool, sig: str):
    """回傳 dict(方向、R、進場資訊) 或 None（窗口不足）。entry 欄位為 None 代表沒進場。"""
    w = window(s, W)
    if w is None:
        return None
    d, R0, j, Et = w
    res = dict(d=d, R0=R0, ent=None)
    if R0 < s.get("floor", MIN_PTS):
        return res
    O, H, L, C = norm(s, d)
    n = len(O)
    P = float(L[: j + 1].min())
    E = float(H[: j + 1].max())
    R = E - P
    cut = to_off(LAST_ENTRY[s["sess"]], s["sess"])
    Q = float(L[Et + 1: j + 1].min()) if Et < j else np.inf
    if Q <= P:
        return res
    qual = E - Q >= f * R
    g = {"a15": 0.15, "a25": 0.25}.get(sig)
    _, blast = blocks(s["off"])
    bh, bc = [], []                     # 已走完的 5 分 K（標準化後）
    cur_h, cur_c, cur_first = -np.inf, None, 0
    piv = None
    pending = False
    E_t = Et
    for i in range(n):
        if i > j:
            if s["off"][i] > cut and not pending:
                return res
            # ---- 先用前面 K 棒的狀態判斷進場 ----
            if pending:
                res["ent"] = dict(i=i, ep=float(O[i]), E=E, P=P, R=R, Q=Q, stop_entry=False)
                return res
            if qual and L[i] >= Q:
                trig = None
                if g is not None:
                    trig = Q + g * R
                elif sig == "b" and piv is not None:
                    trig = piv + 1
                if trig is not None and trig > E:
                    trig = None                 # 進場價高於 E：碰到時已越過 E，依規格失效（下面會判）
                if trig is not None and H[i] >= trig:
                    res["ent"] = dict(i=i, ep=float(max(trig, O[i])), E=E, P=P, R=R, Q=Q, stop_entry=True)
                    return res
            # ---- 用這根更新狀態 ----
            new_ext = False
            if H[i] > E:
                if qual:
                    return res              # 回撤達標後越過 E 而沒進場
                if ext:                     # 新極點：回撤從下一根重新算，這根的低點先後不明不計
                    E, E_t, R, Q, piv, new_ext = float(H[i]), i, float(H[i]) - P, np.inf, None, True
            if not new_ext:
                Q = min(Q, float(L[i]))
            if Q <= P:
                return res
            if not qual and E - Q >= f * R:
                qual = True
        # ---- 5 分 K（窗口內也要累積，訊號 b、c 用得到）----
        if cur_c is None:
            cur_first = i
        cur_h = max(cur_h, float(H[i]))
        cur_c = float(C[i])
        if blast[i]:
            bh.append((cur_h, cur_first))
            bc.append(cur_c)
            k = len(bh) - 1
            if k >= 2:
                hk, fk = bh[k - 1]
                if hk > bh[k - 2][0] and hk > bh[k][0] and fk > E_t:
                    piv = hk
            if sig == "c" and i >= j and qual and k >= 6:
                ma_now = np.mean(bc[-6:])
                ma_prev = np.mean(bc[-7:-1])
                if bc[-1] > ma_now and bc[-2] <= ma_prev and i + 1 < n and s["off"][i + 1] <= cut:
                    pending = True
            cur_h, cur_c = -np.inf, None
    return res


# ---------------- 出場 ----------------
def exit_sim(s: dict, d: int, ent: dict, stop_kind: str, exit_kind: str) -> dict:
    O, H, L, C = norm(s, d)
    n = len(O)
    i0, ep, E, R, Q = ent["i"], ent["ep"], ent["E"], ent["R"], ent["Q"]
    buf, fix = s.get("buf", BUF), s.get("fix", 120.0)
    stop = {STOPS[0]: Q - buf, STOPS[1]: ep - fix, STOPS[2]: ep - 0.4 * R}[stop_kind]
    if stop >= ep:
        stop = ep - buf
    risk = ep - stop
    tgt = {"回原極點": max(E, ep + 0.25 * R), "收盤": np.inf, "決策樹": max(E + 0.618 * R, ep + 0.25 * R)}[exit_kind]
    mfe, mae = ep, ep
    reachE, mae_beforeE = False, ep
    off0 = s["off"][i0]
    for k in range(i0, n):
        first = k == i0
        # 停損
        if not first and O[k] <= stop:
            xp, how = float(O[k]), "停損"
            break
        if L[k] <= stop:
            xp, how = float(stop), "停損"
            break
        # 目標
        if not (first and ent["stop_entry"]) and H[k] >= tgt:
            xp, how = float(max(tgt, O[k]) if not first else tgt), "目標"
            break
        mfe, mae = max(mfe, float(H[k])), min(mae, float(L[k]))
        if not reachE:
            mae_beforeE = min(mae_beforeE, float(L[k]))
            reachE = mfe >= E
        if exit_kind == "決策樹":
            if mfe >= E:
                stop = max(stop, ep)
            if mfe > E:
                stop = max(stop, mfe - 0.382 * R)
            if s["off"][k] - off0 >= 60 and mfe - ep < 0.25 * R:
                xp, how = float(C[k]), "時間"
                break
    else:
        xp, how = float(C[-1]), "收盤"
    return dict(pts=xp - ep - COST, how=how, risk=risk, mfe=mfe - ep, mae=ep - mae, hold=int(s["off"][min(k, n - 1)] - off0))


def path_stats(s: dict, d: int, ent: dict) -> dict:
    """不管停損：進場後到收盤是否回到 E、回到 E 之前最深跌破 Q 幾點（停損位置分析用）。"""
    O, H, L, C = norm(s, d)
    lo = np.inf
    for k in range(ent["i"], len(O)):
        lo = min(lo, float(L[k]))
        if H[k] >= ent["E"]:
            return dict(reachE=True, below_Q=max(0.0, ent["Q"] - lo), dip=ent["ep"] - lo)
    return dict(reachE=False, below_Q=max(0.0, ent["Q"] - lo), dip=ent["ep"] - lo)


# ---------------- 統計 ----------------
def st(p: np.ndarray) -> dict:
    p = np.asarray(p, dtype=float)
    if len(p) == 0:
        return dict(n=0, win=np.nan, ev=np.nan, tot=np.nan, pf=np.nan, mdd=np.nan, tot10=np.nan, top3=np.nan)
    eq = np.r_[0.0, np.cumsum(p)]
    gain, loss = p[p > 0].sum(), -p[p < 0].sum()
    tot = p.sum()
    top3 = np.sort(p)[-3:].clip(min=0).sum() / tot * 100 if tot > 0 else np.nan
    return dict(n=int(len(p)), win=float((p > 0).mean() * 100), ev=float(p.mean()), tot=float(tot),
                pf=float(gain / loss) if loss > 0 else np.inf, mdd=float((np.maximum.accumulate(eq) - eq).max()),
                tot10=float((p - (COST2 - COST)).sum()), top3=float(top3))


def passes(x: dict) -> str:
    if x["n"] < 30:
        return "筆數不足，無法判定"
    ok = x["ev"] > 0 and x["tot10"] > 0 and x["pf"] >= 1.2 and (x["top3"] == x["top3"] and x["top3"] < 50)
    return "通過" if ok else "未通過"


def md(df: pd.DataFrame, nd=2) -> str:
    df = df.copy()
    for c in df.columns:
        if df[c].dtype.kind == "f":
            df[c] = df[c].round(nd)
    cols = [str(c) for c in df.columns]
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join("" if (isinstance(x, float) and x != x) else str(x) for x in r.values) + " |")
    return "\n".join(lines)


# ---------------- 主程式 ----------------
def build_trades(sess: list[dict]) -> pd.DataFrame:
    rows = []
    for s in sess:
        if s["atr20"] != s["atr20"]:
            continue
        for W, f, ext, sig in itertools.product(W_GRID, F_GRID, EXT_GRID, SIG_GRID):
            r = entry(s, W, f, ext, sig)
            if r is None or r["ent"] is None:
                continue
            ent = r["ent"]
            ps = path_stats(s, r["d"], ent)
            base = dict(date=s["date"], sess=s["sess"], seg=s["seg"], half=s["half"], W=W, f=f, ext=ext, sig=sig,
                        d=r["d"], R0=r["R0"], R=ent["R"], atr20=s["atr20"], floor=s["floor"], dir_多數=s["dir_多數"], dir_嚴格=s["dir_嚴格"],
                        hm=s["hm"][ent["i"]], **ps)
            for sk, xk in itertools.product(STOPS, EXITS):
                rows.append(dict(base, stop=sk, exit=xk, **exit_sim(s, r["d"], ent, sk, xk)))
    return pd.DataFrame(rows)


def apply_filter(T: pd.DataFrame, filt: str, k: float) -> pd.DataFrame:
    m = T.R0 >= np.maximum(T.floor, k * T.atr20)
    if filt != "不過濾":
        m &= T[f"dir_{filt}"] == T.d
    return T[m]


def funnel(sess: list[dict]) -> pd.DataFrame:
    rows = []
    keys = sorted({(s["sess"], s["seg"]) for s in sess if s["atr20"] == s["atr20"]})
    for name, seg in keys:
        ss = [s for s in sess if s["sess"] == name and s["seg"] == seg and s["atr20"] == s["atr20"]]
        for W in W_GRID:
            for k in K_GRID:
                gap = agree = pulled = 0
                for s in ss:
                    w = window(s, W)
                    if w is None:
                        continue
                    d, R, j, Et = w
                    if R < max(s["floor"], k * s["atr20"]):
                        continue
                    gap += 1
                    if s["dir_多數"] != d:
                        continue
                    agree += 1
                    O, H, L, C = norm(s, d)
                    E, P = H[: j + 1].max(), L[: j + 1].min()
                    lo = L[Et + 1:].min() if Et + 1 < len(L) else np.inf
                    pulled += int(E - lo >= 0.5 * (E - P))
                rows.append({"盤": name, "期間": seg, "盤數": len(ss), "W": W, "k": k, "間距達標": gap, "且方向一致": agree,
                             "且當盤曾回撤50%": pulled, "間距達標%": gap / len(ss) * 100 if ss else np.nan})
    return pd.DataFrame(rows)


def grid_train(T: pd.DataFrame) -> pd.DataFrame:
    rows = []
    keys = ["sess", "W", "f", "ext", "sig", "stop", "exit"]
    Tt = T[T.seg == "訓練"]
    for filt in FILTERS:
        for k in K_GRID:
            A = apply_filter(Tt, filt, k)
            for key, g in A.groupby(keys, sort=False):
                x = st(g.pts.values)
                h1, h2 = st(g[g.half == 1].pts.values), st(g[g.half == 2].pts.values)
                rows.append(dict(zip(keys, key), filt=filt, k=k, **x, ev_h1=h1["ev"], ev_h2=h2["ev"]))
    G = pd.DataFrame(rows)
    if G.empty:
        return G
    order = {"W": W_GRID, "f": F_GRID, "ext": EXT_GRID, "sig": SIG_GRID, "k": K_GRID, "stop": STOPS, "exit": EXITS}
    for c, vals in order.items():
        G[f"_{c}"] = G[c].map({v: i for i, v in enumerate(vals)})
    return G


def select(G: pd.DataFrame, sess: str):
    c = G[(G.sess == sess) & (G.filt == "多數") & (G.n >= 30) & (G.ev > 0) & (G.ev_h1 > 0) & (G.ev_h2 > 0) & (G.pf >= 1.2)]
    if c.empty:
        return None
    c = c.sort_values(["ev", "_W", "_f", "_ext", "_sig", "_k", "_stop", "_exit"],
                      ascending=[False, True, True, True, True, True, True, True], kind="stable")
    return c.iloc[0]


def subset(T, row, **over):
    p = dict(sess=row.sess, W=row.W, f=row.f, ext=row.ext, sig=row.sig, stop=row.stop, exit=row.exit, k=row.k)
    p.update(over)
    A = apply_filter(T, "多數", p.pop("k"))
    for c, v in p.items():
        A = A[A[c] == v]
    return A


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(BF))
    ap.add_argument("--version", choices=sorted(VERSIONS), default="v1")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    set_version(a.version)
    check_spec()
    bf = Path(a.data)
    out = Path(a.out) if a.out else ROOT / "output" / CFG["out"]
    bars = pd.read_parquet(bf / "mtx_bars.parquet")
    tdays = sorted(pd.to_datetime(pd.read_parquet(bf / "trading_days.parquet")["date"]).dt.strftime("%Y-%m-%d"))
    us = pd.read_parquet(bf / "us_daily.parquet") if (bf / "us_daily.parquet").exists() else None
    sess = load_sessions(bars, tdays)
    if not sess:
        sys.exit("沒有可用的盤")
    cut = add_context(sess, tdays, us_returns(us))
    out.mkdir(parents=True, exist_ok=True)
    unit_txt = ("間距下限 200 點、固定停損 120 點、結構停損緩衝 10 點" if CFG["unit"] == "pts" else
                f"間距下限＝該盤開盤價 × {CFG['floor']}%、固定停損 × {CFG['fix']}%、結構停損緩衝 × {CFG['buf']}%")
    lines = [f"# 早盤間距＋回撤再進場研究（{a.version}）", "", f"規格：docs/{CFG['spec']}；{unit_txt}。",
             f"資料：{min(s['date'] for s in sess)} ～ {max(s['date'] for s in sess)}；"
             f"日盤 {sum(s['sess'] == 'day' for s in sess)} 盤、夜盤 {sum(s['sess'] == 'night' for s in sess)} 盤。",
             f"切段：訓練 ≤ {cut['train_end']}（前半 ≤ {cut['half']}）；驗證 ≤ {cut['val_end']}；之後為保留段。",
             "損益單位：小台點（1 點 = 50 元），已扣每筆 5 點成本；tot10 為扣 10 點。", ""]
    S = pd.DataFrame([dict(盤=s["sess"], 期間=s["seg"], 開盤價=s["o"][0], 全盤振幅=s["h"].max() - s["l"].min(),
                           方向多數=s["dir_多數"]) for s in sess])
    lines += ["## 0. 各期間價位、振幅與方向票", "",
              md(S.groupby(["盤", "期間"]).agg(盤數=("開盤價", "size"), 平均價位=("開盤價", "mean"), 振幅中位點=("全盤振幅", "median"),
                                           推斷多=("方向多數", lambda x: int((x == 1).sum())), 推斷空=("方向多數", lambda x: int((x == -1).sum())),
                                           無方向=("方向多數", lambda x: int((x == 0).sum()))).reset_index(), 1), ""]
    F = funnel(sess)
    F.to_csv(out / "funnel.csv", index=False)
    lines += ["## 1. 頻率漏斗（方向＝多數同向；回撤只看當盤是否曾達 50%，不含進場條件）", "", md(F, 2), ""]
    T = build_trades(sess)
    if T.empty:
        (out / "summary.md").write_text("\n".join(lines + ["沒有任何進場。"]), encoding="utf-8")
        print("沒有任何進場")
        return
    G = grid_train(T)
    if G.empty:
        (out / "summary.md").write_text("\n".join(lines + ["訓練段沒有任何進場。"]), encoding="utf-8")
        print("訓練段沒有任何進場")
        return
    G.drop(columns=[c for c in G.columns if c.startswith("_")]).to_csv(out / "train_grid.csv", index=False)
    # 2. 訓練段：各維度平均（只作描述）
    Gm = G[G.filt == "多數"]
    lines += ["## 2. 訓練段各選項平均表現（方向＝多數；每列是該選項下所有組合的平均，只作描述）", ""]
    for c in ("W", "f", "ext", "sig", "k", "stop", "exit"):
        t = Gm[Gm.n >= 10].groupby(["sess", c]).agg(組合數=("n", "size"), 平均筆數=("n", "mean"), 平均每筆=("ev", "mean"),
                                                   每筆為正的組合比例=("ev", lambda x: (x > 0).mean() * 100)).reset_index()
        lines += [f"### {c}", "", md(t, 2), ""]
    lines += ["### 方向過濾對照（同組合平均）", "",
              md(G[G.n >= 10].groupby(["sess", "filt"]).agg(平均筆數=("n", "mean"), 平均每筆=("ev", "mean")).reset_index(), 2), ""]
    # 3. 停損分析（訓練段；固定照原文的 W=30、f=0.5，ext=是、k=0、方向多數，每個訊號分開，一天最多一次進場）
    Tt = apply_filter(T[(T.seg == "訓練") & (T.W == 30) & (T.f == 0.5) & T.ext], "多數", 0.0)
    buf_txt = "10 點" if CFG["unit"] == "pts" else f"開盤價 × {CFG['buf']}%"
    if not Tt.empty:
        sa = Tt[Tt.exit.isin(["收盤", "決策樹"])].groupby(["sess", "sig", "exit", "stop"]).agg(
            筆數=("pts", "size"), 平均停損距離點=("risk", "mean"), 停損出場比例=("how", lambda x: (x == "停損").mean() * 100),
            勝率=("pts", lambda x: (x > 0).mean() * 100), 平均每筆=("pts", "mean")).reset_index()
        one = Tt[(Tt.stop == "結構") & (Tt.exit == "收盤")]
        mrows = []
        for (sn, sg), g in one.groupby(["sess", "sig"]):
            w = g[g.reachE].below_Q
            mrows.append({"sess": sn, "sig": sg, "進場次數": len(g), "曾回到E比例": g.reachE.mean() * 100,
                          "回到E前跌破Q中位": w.median(), "回到E前跌破Q_75分位": w.quantile(0.75), "回到E前跌破Q_90分位": w.quantile(0.9),
                          "進場後最深反向中位": g.dip.median(), "進場後最深反向_75分位": g.dip.quantile(0.75)})
        mae = pd.DataFrame(mrows)
        lines += ["## 3. 停損分析（訓練段；W=30、f=0.5、ext=是、k=0、方向多數；只作描述）", "",
                  "停損方式比較（出場＝收盤或決策樹）：", "", md(sa, 2), "",
                  "停損該放多遠：進場後的不利幅度（點；不管停損，看到收盤）。「回到E前跌破Q」是最後有回到原極點 E 的進場，"
                  f"途中跌破回撤極值 Q 幾點；數字大代表結構停損（Q 外 {buf_txt}）會常被洗掉。", "", md(mae, 1), ""]
    # 4. 選參數與判定
    lines += ["## 4. 選參數與判定（規格第 7 節）", ""]
    sel_rows = []
    for name in ("day", "night"):
        best = select(G, name)
        label = "日盤" if name == "day" else "夜盤"
        if best is None:
            lines += [f"### {label}", "", "- 訓練段沒有合格組合 → 判定不可行（依規格不看驗證與保留段）。", ""]
            top = G[(G.sess == name) & (G.filt == "多數") & (G.n >= 30)].sort_values("ev", ascending=False).head(5)
            if len(top):
                lines += ["訓練段筆數 ≥ 30 中每筆期望值最高的 5 組（只作描述）：", "",
                          md(top[["W", "f", "ext", "sig", "k", "stop", "exit", "n", "win", "ev", "pf", "ev_h1", "ev_h2", "mdd"]], 2), ""]
            continue
        desc = f"W={best.W}、f={best.f}、ext={'是' if best.ext else '否'}、訊號={best.sig}、k={best.k}、停損={best.stop}、出場={best.exit}"
        res = {}
        for seg in ("訓練", "驗證", "測試"):
            A = subset(T, best)
            x = st(A[A.seg == seg].pts.values)
            res[seg] = x
            sel_rows.append(dict(盤=label, 期間=seg, 組合=desc, **x))
        v, t = passes(res["驗證"]), passes(res["測試"])
        verdict = "通過" if (v == "通過" and t == "通過") else "未通過"
        lines += [f"### {label}", "", f"- 選到：{desc}", "", md(pd.DataFrame([r for r in sel_rows if r["盤"] == label]), 2), "",
                  f"- 驗證段：{v}；保留段：{t}。判定：{label}{verdict}。", ""]
        nb = []
        for over in [dict(f=x) for x in F_GRID if x != best.f] + [dict(k=x) for x in K_GRID if x != best.k]:
            A = subset(T, best, **over)
            for seg in ("訓練", "驗證"):
                nb.append(dict(變更=str(over), 期間=seg, **st(A[A.seg == seg].pts.values)))
        lines += ["鄰近參數（只作描述）：", "", md(pd.DataFrame(nb), 2), ""]
        A = subset(T, best)
        ex = A.groupby(["seg", "how"]).size().unstack(fill_value=0).reset_index()
        lines += ["出場方式筆數：", "", md(ex, 0), ""]
    pd.DataFrame(sel_rows).to_csv(out / "selected.csv", index=False)
    lines += ["## 說明", "",
              "- 同一分鐘內高低點先後不明時一律採保守算法（先停損、創新低那根不進場）。停止單實際會有滑價，請參考 tot10。",
              "- 夜盤的方向參考是假設：夜盤 15:00 開盤時美股還沒開，只能用當天日盤和前一晚的費半。",
              "- 結算日日盤只有到期合約到 13:29 的資料，照樣納入。"]
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"完成：{out / 'summary.md'}；進場紀錄 {len(T)} 列")


if __name__ == "__main__":
    main()
