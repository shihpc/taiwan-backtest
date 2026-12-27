"""小台長期檢驗 LH1：帶量突破開盤區間、雜訊帶順勢，放到 2011 年起沒被任何規則看過的資料上判定（只輸出統計，不下單）。

規格：docs/LONG_HISTORY_SPEC.md（跑前核對 sha256）。

主機（先跑 scripts/fetch_mtx_kbar.py 把資料抓完並通過校驗）：
    python3 scripts/long_history_study.py

輸出：output/long_history_study/summary.md、orb_trades.csv、band_trades.csv（含價格，已列入 .gitignore，不推公開 repo）。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import us_hours_study as us  # noqa: E402  共用雜訊帶引擎（band_trades）與穩健回歸（ols）

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "LONG_HISTORY_SPEC.md"
SPEC_SHA = "e6bb192a352a3fbfbaef6418702c096fd1377c5974ed3c7b27ba0d3366886a2e"
BF = ROOT / "data" / "backfill"
OUT = ROOT / "output" / "long_history_study"

N = 300                                   # 日盤 08:45～13:44 共 300 根
MINS = [f"{h:02d}:{m:02d}" for h in range(8, 14) for m in range(60) if "08:45" <= f"{h:02d}:{m:02d}" <= "13:44"]
IX = {m: i for i, m in enumerate(MINS)}
MIN_BARS = 280
SEEN_START, SEEN_END = "2023-08-14", "2026-12-24"     # 這段已被先前的規則反覆看過
PERIODS = (("2011–2013", "2011-01-01", "2013-12-31"), ("2014–2016", "2014-01-01", "2016-12-31"),
           ("2017–2019", "2017-01-01", "2019-12-31"), ("2020–2023/08", "2020-01-01", "2023-08-13"))
COST_MAIN, COST_STRESS = 0.0125, 0.025    # 每筆來回成本（進場價的 %）；約等於指數 40,000 點時的 5 點與 10 點
COST_PTS = 5.0                            # 對照用：固定 5 點
# L1 帶量突破開盤區間
OR_BARS = 30                              # 開盤區間＝08:45～09:14
OR_LAST = IX["11:00"]                     # 最晚在 11:00 那一根收盤突破
RV_BARS, RV_DAYS, RV_THR = 5, 20, 1.5     # 突破那 5 分鐘的量 ÷ 前 20 天同時段中位數 ≥ 1.5
# L2 雜訊帶順勢
BAND_CHECKS = tuple(range(29, 270, 30))   # 09:14、09:44、…、13:14 那一根收盤
BAND_FLAT = IX["13:39"]                   # 13:39 收盤後、13:40 開盤平倉
# 判定
MIN_TRADES = 300
T_MIN = 3.0
T_DIFF = 2.0
# 描述：收盤前順勢
CP_SIG, CP_IN, CP_OUT = IX["13:38"], IX["13:39"], IX["13:44"]


def check_spec():
    if hashlib.sha256(SPEC.read_bytes()).hexdigest() != SPEC_SHA:
        sys.exit("LONG_HISTORY_SPEC.md 的 sha256 和寫定值不同，停止")


def third_wed(y: int, m: int) -> str:
    d = dt.date(y, m, 1)
    return (d + dt.timedelta(days=(2 - d.weekday()) % 7 + 14)).isoformat()


# ---------------- 資料 → 日 × 分鐘矩陣 ----------------
def build_days(b: pd.DataFrame, tdays: list[str] | None = None) -> dict:
    """b 欄位：date, hm, open, high, low, close, volume，可選 contract。tdays＝交易日清單（判斷前一日是否相鄰）。"""
    b = b[(b.hm >= MINS[0]) & (b.hm <= MINS[-1])]
    has_con = "contract" in b.columns
    days, skipped = [], {}
    for d, g in b.groupby("date", sort=True):
        if len(g) < MIN_BARS or (has_con and g["contract"].nunique() != 1):
            skipped["K 棒不足或合約不單一"] = skipped.get("K 棒不足或合約不單一", 0) + 1
            continue
        g = g.drop_duplicates("hm").set_index("hm").reindex(MINS)
        c = g["close"].astype(float).ffill().bfill().values
        prev = np.r_[c[0], c[:-1]]
        miss = g["close"].isna().values
        o = np.where(miss, prev, g["open"].astype(float).fillna(0).values)
        o[0] = g["open"].iloc[0] if not miss[0] else c[0]
        h = np.where(miss, c, g["high"].astype(float).fillna(0).values)
        l = np.where(miss, c, g["low"].astype(float).fillna(0).values)
        v = g["volume"].astype(float).fillna(0).values
        days.append(dict(date=str(d), contract=str(g["contract"].dropna().iloc[0]) if has_con else "", o=o, h=h, l=l, c=c, v=v))
    n = len(days)
    st = lambda k: np.vstack([s[k] for s in days]) if n else np.zeros((0, N))  # noqa: E731
    C, Op, H, L, Vol = st("c"), st("o"), st("h"), st("l"), st("v")
    tp = (H + L + C) / 3
    cv, cpv = np.cumsum(Vol, axis=1), np.cumsum(tp * Vol, axis=1)
    V = np.where(cv > 0, cpv / np.where(cv > 0, cv, 1), C)
    pos = {d: i for i, d in enumerate(tdays)} if tdays else None
    prevc, ok, why = np.full(n, np.nan), np.zeros(n, bool), [""] * n
    for i, s in enumerate(days):
        t = dt.date.fromisoformat(s["date"])
        if i == 0:
            why[i] = "第一天"
            continue
        p = days[i - 1]
        pt = dt.date.fromisoformat(p["date"])
        if s["date"] == third_wed(t.year, t.month):
            why[i] = "結算日"
        elif p["date"] == third_wed(pt.year, pt.month):
            why[i] = "結算次日"
        elif has_con and p["contract"] != s["contract"]:
            why[i] = "換約"
        elif pos is not None and (s["date"] not in pos or p["date"] not in pos or pos[s["date"]] - pos[p["date"]] != 1):
            why[i] = "前一日缺資料"
        else:
            prevc[i], ok[i] = p["c"][-1], True
    dates = [s["date"] for s in days]
    return dict(n=n, C=C, Op=Op, H=H, L=L, Vol=Vol, V=V, O=Op[:, 0].copy() if n else np.zeros(0), prevc=prevc,
                tradable=ok, why=why, skipped=skipped, dates=dates, trade_date=dates, usdate=dates, dst=[False] * n)


# ---------------- L1：帶量突破開盤區間 ----------------
def orb_trades(S: dict) -> pd.DataFrame:
    """09:15～11:00 第一根收盤超出 08:45～09:14 高低點 → 下一根開盤順勢進場；停損＝區間另一端；13:44 開盤出場。
    rv＝突破那 5 分鐘（含突破那根）的量 ÷ 前 20 個有效日同一時段的量的中位數。"""
    C, Op, H, L, Vol = S["C"], S["Op"], S["H"], S["L"], S["Vol"]
    cols = ["date", "y", "d", "tin", "entry", "exit", "pts", "rv", "why"]
    rows = []
    for x in range(RV_DAYS, S["n"]):
        if not S["tradable"][x]:
            continue
        hi, lo = H[x, :OR_BARS].max(), L[x, :OR_BARS].min()
        for j in range(OR_BARS, OR_LAST + 1):
            d = 1 if C[x, j] > hi else (-1 if C[x, j] < lo else 0)
            if not d:
                continue
            v5 = Vol[x - RV_DAYS:x + 1, j - RV_BARS + 1:j + 1].sum(axis=1)
            base = float(np.median(v5[:-1]))
            rv = float(v5[-1] / base) if base > 0 else float("nan")
            entry, stop, px, why = Op[x, j + 1], (lo if d > 0 else hi), Op[x, -1], "時間"
            for k in range(j + 1, N - 1):
                if (d > 0 and L[x, k] <= stop) or (d < 0 and H[x, k] >= stop):
                    px, why = (min(stop, Op[x, k]) if d > 0 else max(stop, Op[x, k])), "停損"
                    break
            rows.append((S["dates"][x], S["dates"][x][:4], d, j + 1, entry, px, d * (px - entry), rv, why))
            break
    return pd.DataFrame(rows, columns=cols)


def band(S: dict) -> pd.DataFrame:
    t = us.band_trades(S, lookback=14, checks=BAND_CHECKS, flat=BAND_FLAT)
    return t.rename(columns={"usdate": "date"})[["date", "y", "d", "tin", "tout", "entry", "exit", "pts", "why"]]


# ---------------- 統計與判定 ----------------
def seg(T: pd.DataFrame, a: str, b: str) -> pd.DataFrame:
    return T[(T.date >= a) & (T.date <= b)] if len(T) else T


def pct(T: pd.DataFrame) -> pd.Series:
    return T.pts / T.entry * 100


def day_t(T: pd.DataFrame, cost: float) -> float:
    """同一天的交易加總後，對「每日損益（%）」做 t 檢定。"""
    if T.empty:
        return float("nan")
    s = (pct(T) - cost).groupby(T.date).sum()
    sd = s.std(ddof=1)
    return float(s.mean() / sd * math.sqrt(len(s))) if len(s) > 1 and sd > 0 else float("nan")


def stats(T: pd.DataFrame, cost: float) -> dict:
    if T.empty:
        return dict(n=0)
    net = pct(T) - cost
    cum = net.cumsum().values
    dd = (np.maximum.accumulate(np.r_[0.0, cum]) - np.r_[0.0, cum]).max()
    w, l = net[net > 0], net[net <= 0]
    return dict(n=len(net), win=(net > 0).mean() * 100, ev=net.mean(), tot=net.sum(), worst=net.min(), mdd=dd,
                payoff=(w.mean() / -l.mean()) if len(w) and len(l) and l.mean() < 0 else float("nan"))


def fmt(st: dict) -> str:
    if not st.get("n"):
        return "0 筆"
    return (f"{st['n']} 筆｜勝率 {st['win']:.1f}%｜每筆 {st['ev']:+.4f}%｜賺賠比 {st['payoff']:.2f}｜累計 {st['tot']:+.1f}%"
            f"｜最差 {st['worst']:+.2f}%｜最大回落 {st['mdd']:.1f}%")


def welch_t(a: pd.Series, b: pd.Series) -> float:
    if len(a) < 2 or len(b) < 2:
        return float("nan")
    se = math.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))
    return float((a.mean() - b.mean()) / se) if se > 0 else float("nan")


def judge(T: pd.DataFrame) -> tuple[str, list[str]]:
    """規格第六節。T＝一條規則全部的交易；未看過段＝2011～2023-08-13，已看過段＝2023-08-14～2026-12-24。"""
    U = seg(T, PERIODS[0][1], PERIODS[-1][2])
    n = len(U)
    if n < MIN_TRADES:
        return "筆數不足", [f"1. 未看過段筆數 ≥{MIN_TRADES}：{n} 筆 → 未達，不判定"]
    net, tv = pct(U) - COST_MAIN, day_t(U, COST_MAIN)
    c2 = bool(net.mean() > 0 and np.isfinite(tv) and tv >= T_MIN)
    net_s = (pct(U) - COST_STRESS).mean()
    c3 = bool(net_s > 0)
    per = [(name, seg(T, a, b)) for name, a, b in PERIODS]
    pm = [((pct(g) - COST_MAIN).mean() if len(g) else float("nan")) for _, g in per]
    npos = sum(1 for v in pm if np.isfinite(v) and v > 0)
    c4 = bool(npos >= 3 and np.isfinite(pm[-1]) and pm[-1] > 0)
    seen = seg(T, SEEN_START, SEEN_END)
    sm = (pct(seen) - COST_MAIN).mean() if len(seen) else float("nan")
    c5 = bool(np.isfinite(sm) and sm > 0)
    k = max(3, math.ceil(0.01 * n))
    trimmed = float(net.sort_values().iloc[:-k].mean())
    c6 = bool(trimmed > 0)
    ptxt = "、".join(f"{name} {v:+.4f}%（{len(g)} 筆）" for (name, g), v in zip(per, pm))
    lines = [f"1. 未看過段筆數 ≥{MIN_TRADES}：{n} 筆 → 過",
             f"2. 扣 {COST_MAIN}% 每筆 >0 且每日損益 t≥{T_MIN:.0f}：每筆 {net.mean():+.4f}%、t {tv:.2f} → {'過' if c2 else '未過'}",
             f"3. 扣 {COST_STRESS}% 每筆 >0：{net_s:+.4f}% → {'過' if c3 else '未過'}",
             f"4. 四個分段至少三段為正、且最近一段為正：{ptxt} → {'過' if c4 else '未過'}",
             f"5. 已看過段（{SEEN_START}～{SEEN_END}）扣 {COST_MAIN}% 每筆 >0：{sm:+.4f}%（{len(seen)} 筆） → {'過' if c5 else '未過'}",
             f"6. 拿掉最賺的 {k} 筆後每筆仍 >0：{trimmed:+.4f}% → {'過' if c6 else '未過'}"]
    return ("通過" if (c2 and c3 and c4 and c5 and c6) else "未通過"), lines


def year_table(T: pd.DataFrame) -> list[str]:
    L = ["| 年 | 筆數 | 勝率 | 未扣成本每筆 | 扣 0.0125% 每筆 | 扣固定 5 點每筆（點） |", "|---|---:|---:|---:|---:|---:|"]
    for y, g in T.groupby("y"):
        s = stats(g, COST_MAIN)
        L.append(f"| {y} | {s['n']} | {s['win']:.1f}% | {pct(g).mean():+.4f}% | {s['ev']:+.4f}% | {(g.pts - COST_PTS).mean():+.1f} |")
    return L


def section(title: str, T: pd.DataFrame, full: bool, judged: bool = True) -> tuple[list[str], str]:
    U, seen = seg(T, PERIODS[0][1], PERIODS[-1][2]), seg(T, SEEN_START, SEEN_END)
    L = [f"### {title}", ""]
    if U.empty:
        return L + ["未看過段 0 筆。", ""], "筆數不足｜0 筆"
    L += [f"- 未看過段（2011～2023-08-13）未扣成本：{fmt(stats(U, 0.0))}",
          f"- 未看過段扣 {COST_MAIN}%：{fmt(stats(U, COST_MAIN))}",
          f"- 未看過段扣 {COST_STRESS}%：{fmt(stats(U, COST_STRESS))}",
          f"- 未看過段扣固定 5 點（當年實際的成本水準）：每筆 {(U.pts - COST_PTS).mean():+.1f} 點、勝率 {((U.pts - COST_PTS) > 0).mean() * 100:.1f}%",
          f"- 已看過段扣 {COST_MAIN}%：{fmt(stats(seen, COST_MAIN))}"]
    if full:
        L += [""] + year_table(T)
    if not judged:                            # 對照用的段落不判定、不印通過與否
        return L + [""], ""
    verdict, lines = judge(T)
    L += ["", "判定：", ""] + lines + ["", f"**{title}：{verdict}**", ""]
    s = stats(U, COST_MAIN)
    brief = (f"{verdict}｜{s['n']} 筆｜勝率 {s['win']:.1f}%｜扣 {COST_MAIN}% 每筆 {s['ev']:+.4f}%｜每日 t {day_t(U, COST_MAIN):.2f}"
             f"｜最大回落 {s['mdd']:.1f}%｜扣固定 5 點每筆 {(U.pts - COST_PTS).mean():+.1f} 點")
    return L, brief


def volume_lines(orb: pd.DataFrame) -> tuple[list[str], str]:
    """量大突破和量小突破的差別（未看過段）。"""
    U = seg(orb, PERIODS[0][1], PERIODS[-1][2])
    U = U[np.isfinite(U.rv)] if len(U) else U
    hi, lo = U[U.rv >= RV_THR - 1e-9], U[U.rv < RV_THR - 1e-9]
    if len(hi) < 30 or len(lo) < 30:
        return ["量大或量小的突破不到 30 筆，無法比較。", ""], "無法比較"
    a, b = pct(hi), pct(lo)
    tv = welch_t(a, b)
    okv = bool(a.mean() > b.mean() and np.isfinite(tv) and tv >= T_DIFF)
    L = [f"- 量大（≥{RV_THR}）：{len(hi)} 筆、未扣成本每筆 {a.mean():+.4f}%、勝率 {(a > 0).mean() * 100:.1f}%",
         f"- 量小（<{RV_THR}）：{len(lo)} 筆、未扣成本每筆 {b.mean():+.4f}%、勝率 {(b > 0).mean() * 100:.1f}%",
         f"- 差距 {a.mean() - b.mean():+.4f}%、t {tv:.2f}（門檻 {T_DIFF:.0f}）→ **量能條件{'有用' if okv else '沒有顯示出用處'}**", ""]
    return L, ("有用" if okv else "沒有顯示出用處") + f"（差距 {a.mean() - b.mean():+.4f}%、t {tv:.2f}）"


def cp_lines(S: dict) -> list[str]:
    """描述：收盤前順勢（CP1 的訊號）逐年是否存在。不判定。"""
    C, Op, pc = S["C"], S["Op"], S["prevc"]
    rows = []
    for x in range(S["n"]):
        if not S["tradable"][x]:
            continue
        R = (C[x, CP_SIG] / pc[x] - 1) * 100
        rows.append((S["dates"][x][:4], R, (C[x, CP_OUT] / Op[x, CP_IN] - 1) * 100, (Op[x, CP_OUT] / Op[x, CP_IN] - 1) * 100))
    d = pd.DataFrame(rows, columns=["y", "R", "last", "last_open"])
    L = ["| 年 | 天數 | 斜率 | 穩健 t | |R|≥1% 筆數 | 順向到 13:44 開盤（未扣成本） |", "|---|---:|---:|---:|---:|---:|"]
    for y, g in d.groupby("y"):
        b, _, t, n = us.ols(g.R.values, g["last"].values)
        big = g[g.R.abs() >= 1.0]
        m = (np.sign(big.R) * big.last_open).mean() if len(big) else float("nan")
        L.append(f"| {y} | {n} | {b:.4f} | {t:.2f} | {len(big)} | {m:+.4f}% |")
    return L + [""]


def report(S: dict, orb: pd.DataFrame, bd: pd.DataFrame, full: bool = True) -> str:
    whys = pd.Series([w for w in S["why"] if w], dtype=object).value_counts().to_dict()
    L = [f"# 小台長期檢驗 LH1（規格 sha256 {SPEC_SHA[:12]}…）", "",
         f"資料：小台近月日盤 1 分 K，有效日 {S['n']} 天" + (f"（{S['dates'][0]}～{S['dates'][-1]}）" if S["n"] else "")
         + f"；整天略過 {S['skipped']}；不交易的日子 {whys}。", "",
         "2011～2023-08-13 這段，這兩條規則在這次之前都沒有跑過；2023-08-14 之後已被反覆看過，只當對照。", "",
         "## 一、L1 帶量突破開盤區間", ""]
    hi = orb[orb.rv >= RV_THR - 1e-9] if len(orb) else orb
    s1, v1 = section(f"L1 帶量突破（突破時量 ≥ 平常的 {RV_THR} 倍）", hi, full)
    L += s1 + ["量能有沒有用（未看過段，量大對量小）：", ""]
    vl, vv = volume_lines(orb)
    L += vl
    if full and len(orb):
        s0, _ = section("對照：所有突破（不看量，不判定）", orb, False, judged=False)
        L += s0
    L += ["## 二、L2 雜訊帶順勢", ""]
    s2, v2 = section("L2 雜訊帶順勢", bd, full)
    L += s2
    if full:
        L += ["## 三、描述：收盤前順勢的訊號逐年是否存在（不判定）", "",
              "13:39 開→13:44 收的漲跌，對「前收→13:38 漲跌」的回歸；以及 |R|≥1% 時順向做到 13:44 開盤的平均。", ""] + cp_lines(S)
    L += ["## 結論", "", f"- L1 帶量突破：{v1}", f"- 量能條件：{vv}", f"- L2 雜訊帶順勢：{v2}", "",
          "通過只代表值得做影子紀錄（只記錄不下單）。成本用進場價的百分比計（等於現在指數水準的 5 點與 10 點）；"
          "早年指數低，固定 5 點相當於更高的百分比，所以「固定 5 點」那個數字會比較差，那是當年的實際情況；"
          "若判定通過但固定 5 點為負，代表這個規律只在現在的成本水準才划算，兩個數字要一起看。未通過就結案，不調參重跑。", "",
          "模擬研究，未含實際滑價與排隊；不是投資建議。"]
    return "\n".join(L) + "\n"


def compute(b: pd.DataFrame, tdays: list[str] | None = None) -> tuple:
    S = build_days(b, tdays)
    return S, orb_trades(S), band(S)


def load() -> tuple[pd.DataFrame, list[str]]:
    if not (BF / "kbar_fetch_ok.json").exists() or not (BF / "mtx_kbar_day.parquet").exists():
        sys.exit("資料還沒抓完或校驗沒過：請先跑 python3 scripts/fetch_mtx_kbar.py（可用 status 看進度）")
    b = pd.read_parquet(BF / "mtx_kbar_day.parquet")
    import fetch_mtx_kbar as fk
    return b, fk.trading_days(pd.read_parquet(BF / "mtx_daily_long.parquet"))


def main():
    check_spec()
    b, tdays = load()
    S, orb, bd = compute(b, tdays)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.md").write_text(report(S, orb, bd), encoding="utf-8")
    orb.to_csv(OUT / "orb_trades.csv", index=False)
    bd.to_csv(OUT / "band_trades.csv", index=False)
    print(report(S, orb, bd, full=False))
    print(f"完整報表：{OUT / 'summary.md'}")


if __name__ == "__main__":
    main()
