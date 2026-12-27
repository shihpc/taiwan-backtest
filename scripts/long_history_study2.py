"""小台長期檢驗之二 LH2：把收盤前順勢 CP2 與 09:45 突破規則 A 原樣放到 2011 年起的資料上判定（只輸出統計，不下單）。

規格：docs/LONG_HISTORY_2_SPEC.md（跑前核對 sha256）。規則直接呼叫原研究的函式（close_push_study、open_hour_study），不另寫。

主機（資料已由 scripts/fetch_mtx_kbar.py 抓好並通過校驗）：
    python3 scripts/long_history_study2.py

輸出：output/long_history_study2/summary.md、cp2_trades.csv、a_trades.csv、a_mid_tp_trades.csv（含價格，已列入 .gitignore）。
"""
from __future__ import annotations

import hashlib
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import close_push_study as cps  # noqa: E402
import long_history_study as lh  # noqa: E402
import open_hour_study as ohs  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "docs" / "LONG_HISTORY_2_SPEC.md"
SPEC_SHA = "489204ef7df69add2c7ff376e5a99d92264380c314374434aeed3e1d85daafdc"
BF = ROOT / "data" / "backfill"
OUT = ROOT / "output" / "long_history_study2"

UNSEEN = (lh.PERIODS[0][1], lh.PERIODS[-1][2])        # 2011-01-01～2023-08-13
SEEN_START = lh.SEEN_START                            # 2023-08-14
DISCOVERY_END = "2026-08-20"                          # 先前研究的探索段終點（對照用）
PERIODS = lh.PERIODS
NIGHT_START = "2017-05-15"                            # 夜盤上線日（描述用）
COST_MAIN, COST_STRESS = 0.0125, 0.025                # 進場價的 %
COST_PTS = (5.0, 10.0)                                # 對照：固定點數
T_MIN = 2.5
WIN_MIN = 50.0
GAP_T = 1.0                                           # 規則 A 的跳空門檻（%）
NEAR_LIMIT = 6.5                                      # CP2：|R| 到這裡在 7% 漲跌幅年代可能無法成交（描述用）
RULES = (("CP2", "CP2 收盤前順勢（13:44 整出場）", 300),
         ("A", "A 跳空不補＋09:45 後突破（收盤出場）", 100),
         ("A-mid-tp", "A-mid-tp 同上，區間中線停損＋停利 0.8%", 100))


def check_spec():
    if hashlib.sha256(SPEC.read_bytes()).hexdigest() != SPEC_SHA:
        sys.exit("LONG_HISTORY_2_SPEC.md 的 sha256 和寫定值不同，停止")


# ---------------- 資料 ----------------
def to_bars(k: pd.DataFrame) -> pd.DataFrame:
    """fetch_mtx_kbar 的合併檔（date, hm, contract, open, high, low, close, volume）→ 原研究吃的格式（多一欄 ts）。只留 08:45～13:44。"""
    b = k[(k.hm >= "08:45") & (k.hm <= "13:44")].copy()
    b["date"] = b["date"].astype(str)
    b["ts"] = pd.to_datetime(b["date"] + " " + b["hm"].astype(str))
    return b[["ts", "date", "open", "high", "low", "close", "volume"] + (["contract"] if "contract" in b.columns else [])]


def days_for_a(bars: pd.DataFrame, tdays: list[str] | None) -> list[dict]:
    """規則 A 用：和 open_hour_study 主程式相同（load_days，再補上 G）。"""
    days = ohs.load_days(bars, tdays)
    for s in days:
        if not s["skip"]:
            s["G"] = (s["o"][0] - s["P"]) / s["P"] * 100
    return days


def days_for_cp(bars: pd.DataFrame, tdays: list[str] | None) -> list[dict]:
    """CP2 用：和 close_push_study.run 相同（P 必須是前一交易日 13:44 那根收盤）。"""
    days = ohs.load_days(bars, tdays)
    last = cps.last_hm_by_date(bars)
    for s in days:
        if not s["skip"] and "P" in s and last.get(s["prev_date"]) != cps.OUT_HM:
            s["skip"] = "前一日缺 13:44"
    return days


COLS = ["date", "y", "d", "entry", "exit", "pts", "why", "x"]


def cp2_trades(days: list[dict]) -> pd.DataFrame:
    """x＝R（%）。出場取原研究三種出場裡的「保守」（13:44 開盤）。"""
    rows = []
    for s in days:
        if s["skip"] or "P" not in s:
            continue
        row = cps.day_row(s)
        if row is None:
            continue
        r = cps.trade(s, row)
        if r:
            rows.append((s["date"], s["date"][:4], r["d"], r["entry"], r["exit_保守"], r["pts_保守"], r["why_保守"], row["R"]))
    return pd.DataFrame(rows, columns=COLS)


def a_trades(days: list[dict], stop_kind: str, exit_kind: str) -> pd.DataFrame:
    """x＝跳空 G（%）。"""
    rows = []
    for s in days:
        if s["skip"]:
            continue
        r = ohs.rule_breakout(s, GAP_T, "09:45", False, exit_kind, stop_kind)
        if r:
            rows.append((s["date"], s["date"][:4], r["d"], r["entry"], r["exit"], r["d"] * (r["exit"] - r["entry"]), r["why"], s["G"]))
    return pd.DataFrame(rows, columns=COLS)


def compute(k: pd.DataFrame, tdays: list[str] | None = None) -> dict:
    bars = to_bars(k)
    da, dc = days_for_a(bars, tdays), days_for_cp(bars, tdays)
    skipped = pd.Series([s["skip"] for s in da if s["skip"]], dtype=object).value_counts().to_dict()
    return {"CP2": cp2_trades(dc), "A": a_trades(da, "far", "收盤"), "A-mid-tp": a_trades(da, "mid", "tp0.8"),
            "n_days": len(da) + (1 if len(da) else 0), "skipped": skipped,
            "span": (da[0]["prev_date"], da[-1]["date"]) if da else ("", "")}


# ---------------- 統計與判定 ----------------
def t_stat(x: pd.Series) -> float:
    sd = x.std(ddof=1) if len(x) > 1 else 0.0
    return float(x.mean() / sd * math.sqrt(len(x))) if sd and sd > 0 else float("nan")


def judge(T: pd.DataFrame, min_trades: int) -> tuple[str, list[str]]:
    """規格第五節。只看未看過段。"""
    U = lh.seg(T, *UNSEEN)
    n = len(U)
    if n < min_trades:
        return "筆數不足", [f"1. 未看過段筆數 ≥{min_trades}：{n} 筆 → 未達，不判定"]
    net = lh.pct(U) - COST_MAIN
    tv = t_stat(net)
    c2 = bool(net.mean() > 0 and np.isfinite(tv) and tv >= T_MIN)
    net_s = float((lh.pct(U) - COST_STRESS).mean())
    c3 = bool(net_s > 0)
    per = [(name, lh.seg(T, a, b)) for name, a, b in PERIODS]
    pm = [((lh.pct(g) - COST_MAIN).mean() if len(g) else float("nan")) for _, g in per]
    npos = sum(1 for v in pm if np.isfinite(v) and v > 0)
    c4 = bool(npos >= 3 and np.isfinite(pm[-1]) and pm[-1] > 0)
    win = float((net > 0).mean() * 100)
    c5 = bool(win >= WIN_MIN - 1e-9)
    k = max(3, math.ceil(0.01 * n))
    trimmed = float(net.sort_values().iloc[:-k].mean())
    c6 = bool(trimmed > 0)
    ptxt = "、".join(f"{name} {v:+.4f}%（{len(g)} 筆）" for (name, g), v in zip(per, pm))
    lines = [f"1. 未看過段筆數 ≥{min_trades}：{n} 筆 → 過",
             f"2. 扣 {COST_MAIN}% 每筆 >0 且 t≥{T_MIN}：每筆 {net.mean():+.4f}%、t {tv:.2f} → {'過' if c2 else '未過'}",
             f"3. 扣 {COST_STRESS}% 每筆 >0：{net_s:+.4f}% → {'過' if c3 else '未過'}",
             f"4. 四個分段至少三段為正、且最近一段為正：{ptxt} → {'過' if c4 else '未過'}",
             f"5. 扣 {COST_MAIN}% 勝率 ≥{WIN_MIN:.0f}%：{win:.1f}% → {'過' if c5 else '未過'}",
             f"6. 拿掉最賺的 {k} 筆後每筆仍 >0：{trimmed:+.4f}% → {'過' if c6 else '未過'}"]
    return ("通過" if (c2 and c3 and c4 and c5 and c6) else "未通過"), lines


def pts_line(T: pd.DataFrame) -> str:
    if T.empty:
        return "0 筆"
    return "、".join(f"扣固定 {c:.0f} 點每筆 {(T.pts - c).mean():+.1f} 點（勝率 {((T.pts - c) > 0).mean() * 100:.1f}%）" for c in COST_PTS)


def section(key: str, title: str, min_trades: int, T: pd.DataFrame, full: bool) -> tuple[list[str], str]:
    U = lh.seg(T, *UNSEEN)
    L = [f"### {title}", ""]
    if U.empty:
        return L + ["未看過段 0 筆。", "", f"**{key}：筆數不足**", ""], "筆數不足｜0 筆"
    pre, post = U[U.date < NIGHT_START], U[U.date >= NIGHT_START]
    disc, late = lh.seg(T, SEEN_START, DISCOVERY_END), T[T.date > DISCOVERY_END] if len(T) else T
    L += [f"- 未看過段（2011～2023-08-13）未扣成本：{lh.fmt(lh.stats(U, 0.0))}",
          f"- 未看過段扣 {COST_MAIN}%：{lh.fmt(lh.stats(U, COST_MAIN))}",
          f"- 未看過段扣 {COST_STRESS}%：{lh.fmt(lh.stats(U, COST_STRESS))}",
          f"- 未看過段{pts_line(U)}",
          f"- 夜盤上線前（～2017-05-14）扣 {COST_MAIN}%：{lh.fmt(lh.stats(pre, COST_MAIN))}",
          f"- 夜盤上線後（2017-05-15～2023-08-13）扣 {COST_MAIN}%：{lh.fmt(lh.stats(post, COST_MAIN))}",
          f"- 對照，已看過段 2023-08-14～{DISCOVERY_END}：{lh.fmt(lh.stats(disc, COST_MAIN))}；{pts_line(disc)}",
          f"- 對照，{DISCOVERY_END} 之後：{lh.fmt(lh.stats(late, COST_MAIN))}"]
    if key == "CP2":
        L.append(f"- 未看過段 |R|≥{NEAR_LIMIT}% 的筆數：{int((U.x.abs() >= NEAR_LIMIT).sum())}（2015-06 以前漲跌幅 7%，這些可能無法成交）")
    if full:
        L += [""] + lh.year_table(T)
    verdict, lines = judge(T, min_trades)
    L += ["", "判定：", ""] + lines + ["", f"**{key}：{verdict}**", ""]
    s = lh.stats(U, COST_MAIN)
    brief = (f"{verdict}｜{s['n']} 筆｜勝率 {s['win']:.1f}%｜扣 {COST_MAIN}% 每筆 {s['ev']:+.4f}%｜t {t_stat(lh.pct(U) - COST_MAIN):.2f}"
             f"｜最大回落 {s['mdd']:.1f}%｜扣固定 5 點每筆 {(U.pts - COST_PTS[0]).mean():+.1f} 點")
    return L, brief


def volume_check(k: pd.DataFrame, daily: pd.DataFrame | None) -> str:
    """分 K 量合計÷日資料量（同日同合約、一般交易時段）的逐年中位數。"""
    if daily is None or not len(daily) or not len(k) or "contract" not in k.columns:
        return "量的口徑：沒有日資料可對，略過。"
    dd = daily.copy()
    if "trading_session" in dd.columns:
        dd = dd[dd["trading_session"] == "position"]
    dd = pd.DataFrame(dict(date=dd["date"].astype(str).str.slice(0, 10), contract=dd["contract_date"].astype(str).str.strip(),
                           dv=pd.to_numeric(dd["volume"], errors="coerce")))
    agg = k.assign(date=k["date"].astype(str), contract=k["contract"].astype(str).str.strip()).groupby(["date", "contract"])["volume"].sum().reset_index()
    m = agg.merge(dd, on=["date", "contract"], how="inner")
    m = m[m.dv > 0]
    if m.empty:
        return "量的口徑：分 K 和日資料對不到同一個合約，略過。"
    r = m.volume / m.dv
    by = r.groupby(m.date.str.slice(0, 4)).median()
    off = by[(by < 1.95) | (by > 2.05)]
    odd_days = int(((r < 1.9) | (r > 2.1)).sum())
    txt = f"量的口徑：分 K 量合計÷日資料量的逐年中位數介於 {by.min():.2f}～{by.max():.2f}（{len(m)} 天；偏離 2 超過 5% 的有 {odd_days} 天）。"
    if off.empty:
        return txt + "每年都是 2 倍，是買賣雙邊各算一次；相對量是同一來源的量相除，不受影響。"
    return txt + "不是每年都是 2 倍：" + "、".join(f"{y} 年 {v:.2f}" for y, v in off.items()) + "；這些年份前後的相對量要保留看待。"


def report(res: dict, vol_line: str = "", full: bool = True) -> str:
    L = [f"# 小台長期檢驗之二 LH2（規格 sha256 {SPEC_SHA[:12]}…）", "",
         f"資料：小台近月日盤 1 分 K，{res['n_days']} 天（{res['span'][0]}～{res['span'][1]}）；不評估的日子 {res['skipped']}。", "",
         "2011～2023-08-13 這段，這兩條規則在這次之前都沒有跑過（LH1 報表第三節的收盤前訊號描述除外）；2023-08-14 之後是它們被找出來的那段，只當對照。", ""]
    if vol_line:
        L += [vol_line, ""]
    briefs = []
    for key, title, mn in RULES:
        s, b = section(key, title, mn, res[key], full)
        L += s
        briefs.append(f"- {key}：{b}")
    L += ["## 結論", ""] + briefs + ["",
          "CP2 影子紀錄的 30 筆判定規則不變，這裡的結果不能取代它。規則 A 通過才提議影子紀錄，未通過或筆數不足就結案，不調參重跑。"
          "判定用百分比成本（等於現在指數水準的 5 點與 10 點）；若通過但固定 5 點為負，代表只在現在的成本水準才划算，兩個數字要一起看。", "",
          "模擬研究，未含實際滑價與排隊；不是投資建議。"]
    return "\n".join(L) + "\n"


def main():
    check_spec()
    k, tdays = lh.load()
    daily = pd.read_parquet(BF / "mtx_daily_long.parquet") if (BF / "mtx_daily_long.parquet").exists() else None
    res = compute(k, tdays)
    vol_line = volume_check(k, daily)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.md").write_text(report(res, vol_line), encoding="utf-8")
    for key, name in (("CP2", "cp2_trades.csv"), ("A", "a_trades.csv"), ("A-mid-tp", "a_mid_tp_trades.csv")):
        res[key].to_csv(OUT / name, index=False)
    print(report(res, vol_line, full=False))
    print(f"完整報表：{OUT / 'summary.md'}")


if __name__ == "__main__":
    main()
