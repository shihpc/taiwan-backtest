"""觀察級影子紀錄 OBS1：站回季線轉多 L、急跌搶反彈 B、09:45 突破 A。收盤後回算，只記錄，不下單、不連券商。

規格：paper/obs-shadow-spec.md（跑前核對 sha256）。

    python3 paper/obs_shadow.py run       # 補記還沒記過的交易日（可重跑、已記的不改），重寫摘要並印出
    python3 paper/obs_shadow.py report    # 只用已有的檔重寫 obs_summary.md 並印出（不連網）

需要 FINMIND_TOKEN（環境變數；主機由 ~/.config/paper.env 載入）。
輸出在 paper/（或 OBS_DIR）：obs_taiex.csv、obs_a_days.csv、obs_ledger.csv、obs_summary.md，都不進 git。
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import math
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "scripts"))
import backfill_market_data as bf  # noqa: E402  共用 FinMind 連線（token 走標頭、錯誤不印網址）
import fetch_mtx_kbar as fk  # noqa: E402  小台分 K 的整理方式（kbar_day）
import open_hour_study as ohs  # noqa: E402  規則 A 的原研究函式

SPEC = HERE / "obs-shadow-spec.md"
SPEC_SHA = "b20890b8bfcec963f37da90ae31ff8c77e0407a9f74c1d02512f45e0663f0cae"
SEED = HERE / "obs_taiex_seed.csv"
SEED_SHA = "f735ac26063c64008219099d3aaacdbda04c833ac25c4eb331edf0297482dcdf"
TPE = ZoneInfo("Asia/Taipei")

FWD_START = "2026-12-31"      # 進場日在這天（含）以後算「新」；A 從這天開始記
CROSS_FROM = "2026-12-02"     # 只看這天（含）以後的交叉
STALE_DAYS = 7                # 加權指數：超過就在摘要示警（不跳過）
A_STALE_DAYS = 30             # A：分 K 超過這麼多天仍不完整才記缺資料
PROBE_AGE = 8                 # A 資料檢查用的交易日至少要這麼多天以前
READY_HM = (15, 0)            # 當天台北 15:00 以後才處理當天
SEED_TOL = 1.0                # 來源對照種子檔的容許差（點）
PX_TOL = 0.011                # 重算進場價和帳冊相比的容許差
TAIEX_LAST_HM = "13:30"       # 13:25～13:29 是集合競價前的數值，不能當收盤
SOURCES = ("kbar", "daily")   # 加權指數收盤的來源，依序試
A_LAST_HM = "13:44"
# L、B
COST_SWING = 0.05             # 每筆來回（%）
L_WINDOW, L_MAXHOLD, L_EXIT = 250, 120, 0.98
B_WINDOW, B_DROP, B_MAXHOLD = 40, -0.08, 30
# A
GAP_T = 1.0
COSTS_A = (5.0, 10.0)
# 觀察期判定
JUDGE = {"A": dict(n=30, deadline="2029-12-31"), "L": dict(n=5, deadline="2032-12-31"), "B": dict(n=5, deadline="2036-12-31")}
NAMES = {"L": "L 站回季線轉多", "B": "B 急跌搶反彈", "A": "A 跳空不補＋09:45 後突破"}

LEDGER_COLS = ["rule", "key", "event", "date", "d", "px", "ref", "why", "days", "pts", "net", "phase"]
A_DAY_COLS = ["date", "contract", "n_bars", "last_hm", "status", "gap"]
TAIEX_COLS = ["date", "close", "src"]


def check_spec():
    if hashlib.sha256(SPEC.read_bytes()).hexdigest() != SPEC_SHA:
        sys.exit("obs-shadow-spec.md 的 sha256 和寫定值不同，停止")
    if not SEED.exists() or hashlib.sha256(SEED.read_bytes()).hexdigest() != SEED_SHA:
        sys.exit("obs_taiex_seed.csv 不見了或 sha256 和寫定值不同，停止")


def outdir() -> Path:
    return Path(os.environ.get("OBS_DIR") or HERE)


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_csv(path: Path, cols: list[str], row: dict):
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        if new:
            w.writeheader()
        w.writerow({c: row.get(c, "") for c in cols})


def fnum(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return float("nan")


def phase_of(entry_date: str) -> str:
    return "新" if entry_date >= FWD_START else "安裝前"


# ---------------- L、B：規則（和原研究 study.py 相同的寫法） ----------------
def series(closes: dict) -> dict:
    """closes＝{日期: 收盤}。回傳日期、收盤與三條均線（numpy，不足期數為 nan）。"""
    s = pd.Series(closes, dtype=float).sort_index()
    return dict(D=list(s.index), C=s.values, M5=s.rolling(5).mean().values, M60=s.rolling(60).mean().values,
                M120=s.rolling(120).mean().values, N=len(s))


def crosses(S: dict) -> list[int]:
    M, H = S["M60"], S["M120"]
    return [t for t in range(121, S["N"]) if M[t] < H[t] and M[t - 1] >= H[t - 1]]


def rule_b(S: dict, t: int):
    """回傳 (進場位置, 出場位置, 原因, 停損價)；還沒進場回 None。原因「未結」＝還沒出場。"""
    C, M5, M, H, N = S["C"], S["M5"], S["M60"], S["M120"], S["N"]
    hit = False
    for k in range(t + 1, min(N, t + B_WINDOW + 1)):
        if M[k] >= H[k]:
            return None
        if C[k] / C[t] - 1 <= B_DROP:
            hit = True
        if hit and C[k] > M5[k]:
            e = k
            lo = float(C[t:k + 1].min())
            for q in range(e + 1, min(N, e + B_MAXHOLD + 1)):
                if C[q] < lo:
                    return e, q, "停損", lo
                if C[q] >= M[q]:
                    return e, q, "到季線", lo
            return (e, e + B_MAXHOLD, "到期", lo) if e + B_MAXHOLD < N else (e, N - 1, "未結", lo)
    return None


def rule_l(S: dict, t: int):
    """回傳 (進場位置, 出場位置, 原因, None)；還沒進場回 None。"""
    C, M, N = S["C"], S["M60"], S["N"]
    for k in range(t + 1, min(N, t + L_WINDOW + 1)):
        if C[k] > M[k] and M[k] > M[k - 1]:
            e = k
            for q in range(e + 1, min(N, e + L_MAXHOLD + 1)):
                if C[q] < M[q] * L_EXIT:
                    return e, q, "跌破季線2%", None
            return (e, e + L_MAXHOLD, "到期", None) if e + L_MAXHOLD < N else (e, N - 1, "未結", None)
    return None


SWING = {"L": rule_l, "B": rule_b}


def swing_trades(S: dict, cross_from: str = CROSS_FROM) -> list[dict]:
    """cross_from 以後每個交叉、每條規則目前算出來的交易（含未結）。"""
    out = []
    for t in crosses(S):
        if S["D"][t] < cross_from:
            continue
        for rule, fn in SWING.items():
            r = fn(S, t)
            if r is None:
                continue
            e, q, why, ref = r
            C, D = S["C"], S["D"]
            out.append(dict(rule=rule, key=D[t], entry=D[e], px=float(C[e]), ref=ref, exit=D[q], xpx=float(C[q]), why=why, days=q - e,
                            net=float((C[q] / C[e] - 1) * 100 - COST_SWING)))
    return out


def random_benchmark(S: dict, days: list[int], upto: str | None = None) -> float:
    """「同樣持有天數、任意一天進場」的平均報酬（%，扣同樣成本），各筆取平均。只用到 upto（含）為止的收盤。"""
    C = S["C"]
    N = S["N"] if upto is None else int(np.searchsorted(np.array(S["D"]), upto, side="right"))
    vals = []
    for h in days:
        h = int(h)
        if h <= 0 or 121 + h >= N:
            vals.append(-COST_SWING)
            continue
        st = np.arange(121, N - h)
        vals.append(float(np.mean(C[st + h] / C[st] - 1) * 100 - COST_SWING))
    return float(np.mean(vals)) if vals else float("nan")


# ---------------- 加權指數收盤 ----------------
def load_seed() -> dict:
    return {r["date"]: float(r["close"]) for r in read_csv(SEED)}


def taiex_close_of(rows: list, d: str) -> tuple[float, str] | None:
    """TaiwanStockKBar（TAIEX）的回傳 → 日期等於 d、依時間最後那一根的 (收盤, 時間 HH:MM)。
    沒有當天的列，或最後那一根的收盤不是正數，回 None（不退而求其次用更早的一根）。"""
    best = None
    for r in rows or []:
        if str(r.get("date", ""))[:10] != d:      # 只收當天的列（回傳別天或一段區間都不算）
            continue
        hm = fk.norm_hm(r.get("minute", ""))
        if best is None or hm >= best[1]:
            best = (fnum(r.get("close")), hm)
    if best is None or not math.isfinite(best[0]) or best[0] <= 0:
        return None
    return best


def fetch_taiex_day(token, d: str, src: str, getter=None) -> float | None:
    """某一天的加權指數收盤；資料還沒有（或 K 棒還沒到收盤）回 None。"""
    if src == "kbar":
        got = taiex_close_of(bf.api_get(dict(dataset="TaiwanStockKBar", data_id="TAIEX", start_date=d), token, getter=getter), d)
        return got[0] if got and got[1] >= TAIEX_LAST_HM else None
    rows = bf.api_get(dict(dataset="TaiwanStockPrice", data_id="TAIEX", start_date=d, end_date=d), token, getter=getter)
    for r in rows or []:
        c = fnum(r.get("close"))
        if str(r.get("date", ""))[:10] == d and math.isfinite(c) and c > 0:
            return c
    return None


def pick_source(token, seed: dict, getter=None) -> tuple[str, float]:
    """用種子檔最後一天對照，回傳第一個對得上的來源；都對不上就丟例外。"""
    seed_end, seen = max(seed), []
    for src in SOURCES:
        try:
            c = fetch_taiex_day(token, seed_end, src, getter)
        except (RuntimeError, PermissionError, ValueError) as e:
            seen.append(f"{src}：{e}")
            continue
        if c is not None and abs(c - seed[seed_end]) <= SEED_TOL:
            return src, c
        seen.append(f"{src}：{'沒有資料' if c is None else f'{c:.2f}'}")
    raise RuntimeError(f"加權指數 {seed_end} 的收盤（種子檔 {seed[seed_end]:.2f}）兩個來源都對不上（{'；'.join(seen)}）")


def update_taiex(tdays: list[str], now: dt.datetime, token, getter, od: Path) -> tuple[dict, list[str]]:
    """把種子檔之後的交易日收盤補進 obs_taiex.csv。回傳（全部收盤, 訊息）。來源對不上種子就丟例外。"""
    seed = load_seed()
    if len(seed) < 200:
        raise RuntimeError("加權指數種子檔不見了或太短")
    seed_end = max(seed)
    path = od / "obs_taiex.csv"
    old = read_csv(path)
    have = {r["date"]: float(r["close"]) for r in old}
    notes = []
    if old:
        src = old[0].get("src") or ""
        if src not in SOURCES:
            raise RuntimeError("obs_taiex.csv 的來源欄不對")
    else:                                          # 第一次：先確認資料來源和種子檔是同一個序列
        src, c = pick_source(token, seed, getter)
        notes.append(f"加權指數來源已對過種子檔（{seed_end} 收盤 {c:.2f}，來源 {src}）")
    for d in tdays:
        if d <= seed_end or d in have:
            continue
        dd = dt.date.fromisoformat(d)
        if now < dt.datetime(dd.year, dd.month, dd.day, *READY_HM, tzinfo=TPE):
            break
        c = fetch_taiex_day(token, d, src, getter)
        if c is None:
            if (now.date() - dd).days > STALE_DAYS:
                notes.append(f"⚠ 加權指數 {d} 超過 {STALE_DAYS} 天仍沒有資料，L、B 停在這一天")
            else:
                notes.append(f"加權指數 {d} 的資料還沒到，下次再補")
            break
        append_csv(path, TAIEX_COLS, dict(date=d, close=c, src=src))
        have[d] = c
    closes = dict(seed)
    closes.update({d: c for d, c in have.items() if d > seed_end})
    return closes, notes


def all_closes(od: Path) -> dict:
    seed = load_seed()
    closes = dict(seed)
    if seed:
        closes.update({r["date"]: float(r["close"]) for r in read_csv(od / "obs_taiex.csv") if r["date"] > max(seed)})
    return closes


def record_swing(S: dict, od: Path) -> list[str]:
    """把重算出來、帳冊還沒有的進場／出場補記進去。回傳訊息（含和帳冊不一致的警告）。"""
    path = od / "obs_ledger.csv"
    led = read_csv(path)
    ent = {(r["rule"], r["key"]): r for r in led if r["event"] == "進場"}
    ext = {(r["rule"], r["key"]) for r in led if r["event"] == "出場"}
    notes = []
    now_trades = swing_trades(S)
    gone = sorted(set(ent) - {(t["rule"], t["key"]) for t in now_trades} - ext)
    for rule, key in gone:
        if rule in SWING:
            notes.append(f"⚠ {rule}（{key} 交叉）帳冊有進場，但用現在的收盤重算已沒有這一筆；帳冊不改，之後不再替這一筆補記出場")
    for tr in now_trades:
        k = (tr["rule"], tr["key"])
        ph = phase_of(tr["entry"])
        if k not in ent:
            row = dict(rule=tr["rule"], key=tr["key"], event="進場", date=tr["entry"], d=1, px=tr["px"],
                       ref=("" if tr["ref"] is None else tr["ref"]), phase=ph)
            append_csv(path, LEDGER_COLS, row)
            ent[k] = {c: str(row.get(c, "")) for c in LEDGER_COLS}
            notes.append(f"{tr['rule']}（{tr['key']} 交叉）{tr['entry']} 收盤 {tr['px']:.2f} 進場［{ph}］")
        elif ent[k]["date"] != tr["entry"] or abs(fnum(ent[k]["px"]) - tr["px"]) > PX_TOL:
            notes.append(f"⚠ {tr['rule']}（{tr['key']} 交叉）重算的進場是 {tr['entry']} {tr['px']:.2f}，和帳冊的 {ent[k]['date']} {ent[k]['px']} 不同；帳冊不改，之後不再替這一筆補記出場")
            continue
        if tr["why"] != "未結" and k not in ext:
            row = dict(rule=tr["rule"], key=tr["key"], event="出場", date=tr["exit"], d=1, px=tr["xpx"], why=tr["why"], days=tr["days"],
                       net=round(tr["net"], 6), phase=ent[k]["phase"])
            append_csv(path, LEDGER_COLS, row)
            ext.add(k)
            notes.append(f"{tr['rule']}（{tr['key']} 交叉）{tr['exit']} 收盤 {tr['xpx']:.2f} 出場（{tr['why']}）淨 {tr['net']:+.2f}%")
    return notes


# ---------------- A：每日 ----------------
def trading_days(token, now: dt.datetime, getter=None, since: str | None = None) -> list[str]:
    """since（已記到的最後一天）往前 14 天起算；沒有就從種子檔最後一天前 14 天。"""
    start = dt.date.fromisoformat(since or "2026-12-29") - dt.timedelta(days=14)
    rows = bf.api_get(dict(dataset="TaiwanFuturesDaily", data_id="MTX", start_date=str(start), end_date=str(now.date())), token, getter=getter)
    return sorted({str(r["date"])[:10] for r in rows if str(r.get("trading_session", "position")) == "position"})


def fetch_kbar(token, d: str, getter=None) -> pd.DataFrame:
    return fk.kbar_day(bf.api_get(dict(dataset="TaiwanFuturesKBar", data_id="MTX", start_date=d), token, getter=getter), d)


def to_bars(k: pd.DataFrame) -> pd.DataFrame:
    b = k[(k.hm >= "08:45") & (k.hm <= "13:44")].copy()
    b["date"] = b["date"].astype(str)
    b["ts"] = pd.to_datetime(b["date"] + " " + b["hm"].astype(str))
    return b[["ts", "date", "open", "high", "low", "close", "volume", "contract"]]


def evaluate_a(prev: pd.DataFrame, today: pd.DataFrame, d: str, tdays: list[str]) -> tuple[dict, dict | None]:
    """回傳（當日紀錄, 交易或 None）。直接用原研究的 load_days 與 rule_breakout。"""
    tb = to_bars(today)
    row = dict(date=d, contract=(str(tb.contract.iloc[0]) if len(tb) else ""), n_bars=len(tb), last_hm=(tb.ts.max().strftime("%H:%M") if len(tb) else ""))
    if prev is None or not len(prev) or prev.hm.max() < A_LAST_HM:
        row["status"] = "前一日缺資料"
        return row, None
    frames = [to_bars(prev), tb]
    days = ohs.load_days(pd.concat(frames, ignore_index=True), tdays)
    s = next((x for x in days if x["date"] == d), None)
    if s is None:
        row["status"] = "當日根數不足" if len(tb) < ohs.MIN_BARS else "前一日缺資料"
        return row, None
    if s["skip"]:
        row["status"] = s["skip"]
        return row, None
    s["G"] = (s["o"][0] - s["P"]) / s["P"] * 100
    row["gap"] = round(s["G"], 3)
    r = ohs.rule_breakout(s, GAP_T, "09:45", False, "收盤", "far")
    if r is None:
        row["status"] = "無訊號"
        return row, None
    pts = r["d"] * (r["exit"] - r["entry"])
    row["status"] = "交易"
    return row, dict(rule="A", key=d, event="當沖", date=d, d=r["d"], px=r["entry"], ref=r["exit"], why=r["why"], days=0, pts=pts,
                     net=round((pts - COSTS_A[0]) / r["entry"] * 100, 6), phase="新")


def is_settle(d: str) -> bool:
    """每月第三個週三（和原研究 load_days 的結算日定義相同）。"""
    t = pd.Timestamp(d)
    return ohs.third_wed(t.year, t.month).strftime("%Y-%m-%d") == d


def probe_a(tdays: list[str], now: dt.datetime, token, getter) -> list[str]:
    """還沒記到任何一天時的資料檢查：抓一個 PROBE_AGE 天以前、不是結算日的交易日，確認分 K 完整；沒過就丟例外。
    另回報最近一個交易日到了沒（只是訊息，抓不到也不影響）。"""
    old = [d for d in tdays if (now.date() - dt.date.fromisoformat(d)).days >= PROBE_AGE and not is_settle(d)]
    notes = []
    if old:
        k = fetch_kbar(token, old[-1], getter)
        n = int(((k.hm >= "08:45") & (k.hm <= A_LAST_HM)).sum()) if len(k) else 0
        if n < ohs.MIN_BARS or k.hm.max() < A_LAST_HM:
            raise RuntimeError(f"A 的分 K 資料檢查沒過：{old[-1]} 只有 {n} 根、最後一根 {k.hm.max() if len(k) else '—'}")
        notes.append(f"A 資料檢查：{old[-1]} 的分 K {n} 根、到 {A_LAST_HM}")
    ready = [d for d in tdays if now >= dt.datetime(*map(int, d.split("-")), *READY_HM, tzinfo=TPE)]
    if ready and (not old or ready[-1] != old[-1]):
        try:
            k = fetch_kbar(token, ready[-1], getter)
            last = k.hm.max() if len(k) else "還沒有"
        except (RuntimeError, ValueError, PermissionError) as e:
            last = f"抓不到（{type(e).__name__}）"
        notes.append(f"A 資料檢查：最近的交易日 {ready[-1]} 分 K 最後一根 {last}")
    return notes


def run_a(tdays: list[str], now: dt.datetime, token, getter, od: Path) -> list[str]:
    days_path, ledger_path = od / "obs_a_days.csv", od / "obs_ledger.csv"
    done = {r["date"]: r for r in read_csv(days_path)}
    booked = {r["key"] for r in read_csv(ledger_path) if r["rule"] == "A"}
    lost = sorted(d for d, r in done.items() if r["status"] == "交易" and d not in booked)
    if lost:
        raise RuntimeError(f"帳冊不一致：{lost} 在 obs_a_days.csv 記為交易，但 obs_ledger.csv 沒有這一筆；A 未寫入任何資料")
    notes, last = [], (max(done) if done else "")
    for i, d in enumerate(tdays):
        if d < FWD_START or d in done:
            continue
        if d < last:
            notes.append(f"A：{d} 比已記的 {last} 還早才出現，不回頭補記")
            continue
        dd = dt.date.fromisoformat(d)
        if now < dt.datetime(dd.year, dd.month, dd.day, *READY_HM, tzinfo=TPE):
            break
        skip = "結算日" if is_settle(d) else ("結算次日" if i > 0 and is_settle(tdays[i - 1]) else None)
        if skip:                                   # 規則本來就不評估；不抓分 K（結算日近月只到 13:30，不能卡在這裡）
            row = dict(date=d, status=skip)
            append_csv(days_path, A_DAY_COLS, row)
            done[d], last = row, d
            notes.append(f"A：{d} {skip}")
            continue
        stale = (now.date() - dd).days > A_STALE_DAYS
        today = fetch_kbar(token, d, getter)
        if not len(today) or today.hm.max() < A_LAST_HM:
            if not stale:
                notes.append(f"A：{d} 的分 K 還沒到齊，下次再補")
                break
            row = dict(date=d, n_bars=len(today), last_hm=(today.hm.max() if len(today) else ""), status="缺資料")
            append_csv(days_path, A_DAY_COLS, row)
            done[d], last = row, d
            notes.append(f"A：{d} 超過 {A_STALE_DAYS} 天分 K 仍不完整，記為缺資料")
            continue
        prev = fetch_kbar(token, tdays[i - 1], getter) if i > 0 else None
        row, tr = evaluate_a(prev, today, d, tdays)
        if tr and d not in booked:                 # 先寫交易帳、再寫當日紀錄
            append_csv(ledger_path, LEDGER_COLS, tr)
            booked.add(d)
        append_csv(days_path, A_DAY_COLS, row)
        done[d], last = row, d
        notes.append(f"A：{d} {row['status']}" + (f"｜{'多' if tr['d'] > 0 else '空'} {tr['px']:.0f}→{tr['ref']:.0f}（{tr['why']}）{tr['pts']:+.0f} 點" if tr else ""))
    return notes


# ---------------- 判定與摘要 ----------------
def closed_trades(led: list[dict], rule: str) -> list[dict]:
    """已出場的交易（依出場日排序）。A 每列就是一筆。"""
    if rule == "A":
        return sorted(({"key": r["key"], "date": r["date"], "exit": r["date"], "pts": fnum(r["pts"]), "px": fnum(r["px"]), "phase": r["phase"],
                        "days": 0, "net": fnum(r["net"])} for r in led if r["rule"] == "A"), key=lambda x: x["date"])
    ent = {r["key"]: r for r in led if r["rule"] == rule and r["event"] == "進場"}
    out = []
    for r in led:
        if r["rule"] == rule and r["event"] == "出場" and r["key"] in ent:
            out.append({"key": r["key"], "date": ent[r["key"]]["date"], "exit": r["date"], "px": fnum(ent[r["key"]]["px"]),
                        "net": fnum(r["net"]), "days": int(fnum(r["days"])), "phase": ent[r["key"]]["phase"], "why": r["why"]})
    return sorted(out, key=lambda x: x["exit"])


def ex_best(x: list[float]) -> float:
    return float(np.mean(sorted(x)[:-1])) if len(x) > 1 else float("nan")


def judge(rule: str, led: list[dict], today: str, S: dict | None = None) -> tuple[str, list[str]]:
    """規格第五節。只算「新」的、已出場、且在期限內的交易，取最早的 n 筆。"""
    cfg = JUDGE[rule]
    new = [t for t in closed_trades(led, rule) if t["phase"] == "新" and t["exit"] <= cfg["deadline"]]
    n = len(new)
    if n < cfg["n"]:
        if today > cfg["deadline"]:
            return "不可判定", [f"到 {cfg['deadline']} 只有 {n} 筆，不滿 {cfg['n']} 筆"]
        return "累積中", [f"已有 {n}／{cfg['n']} 筆（只算到 {cfg['deadline']}）"]
    use = new[:cfg["n"]]
    if rule == "A":
        p = np.array([t["pts"] for t in use])
        c = [bool((p - COSTS_A[0]).mean() > 0), bool((p - COSTS_A[1]).mean() > 0), bool(ex_best(list(p - COSTS_A[0])) > 0),
             bool(((p - COSTS_A[0]) > 0).mean() * 100 >= 50 - 1e-9)]
        lines = [f"1. 扣 5 點平均每筆 >0：{(p - COSTS_A[0]).mean():+.1f} 點 → {'過' if c[0] else '未過'}",
                 f"2. 扣 10 點平均每筆 >0：{(p - COSTS_A[1]).mean():+.1f} 點 → {'過' if c[1] else '未過'}",
                 f"3. 拿掉最賺一筆後扣 5 點仍 >0：{ex_best(list(p - COSTS_A[0])):+.1f} 點 → {'過' if c[2] else '未過'}",
                 f"4. 扣 5 點勝率 ≥50%：{((p - COSTS_A[0]) > 0).mean() * 100:.1f}% → {'過' if c[3] else '未過'}"]
    else:
        x = [t["net"] for t in use]
        bench = random_benchmark(S, [t["days"] for t in use], upto=use[-1]["exit"]) if S is not None else float("nan")
        c = [bool(np.mean(x) > 0), bool(ex_best(x) > 0), bool(math.isfinite(bench) and np.mean(x) > bench)]
        lines = [f"1. 扣 {COST_SWING}% 平均每筆 >0：{np.mean(x):+.2f}% → {'過' if c[0] else '未過'}",
                 f"2. 拿掉最賺一筆後平均仍 >0：{ex_best(x):+.2f}% → {'過' if c[1] else '未過'}",
                 f"3. 高於同持有天數任意進場的平均：{np.mean(x):+.2f}% 對 {bench:+.2f}% → {'過' if c[2] else '未過'}"]
    return ("通過觀察期" if all(c) else "未通過"), lines


def swing_status(S: dict, led: list[dict]) -> list[str]:
    """L、B 現在的位置：最近的交叉、均線、等待中的條件。"""
    if S["N"] < 122:
        return ["加權指數資料不足。"]
    C, D, M5, M, H = S["C"], S["D"], S["M5"], S["M60"], S["M120"]
    i = S["N"] - 1
    L = [f"- 加權指數 {D[i]} 收盤 {C[i]:,.2f}；5 日線 {M5[i]:,.0f}、季線 {M[i]:,.0f}（{'上揚' if M[i] > M[i - 1] else '下彎或持平'}）、半年線 {H[i]:,.0f}。"]
    xs = [t for t in crosses(S) if D[t] >= CROSS_FROM]
    if not xs:
        return L + [f"- {CROSS_FROM} 以後還沒有季線跌破半年線。"]
    t = xs[-1]
    L.append(f"- 最近一次季線跌破半年線：{D[t]}（收盤 {C[t]:,.2f}），至今 {i - t} 個交易日。")
    ent = {(r["rule"], r["key"]): r for r in led if r["event"] == "進場"}
    ext = {(r["rule"], r["key"]): r for r in led if r["event"] == "出場"}
    calc = {(x["rule"], x["key"]): x for x in swing_trades(S)}
    for rule, win in (("B", B_WINDOW), ("L", L_WINDOW)):
        k = (rule, D[t])
        if k not in ent and k in calc:             # 規則已進場但帳冊還沒有這一筆（還沒執行過 run）
            L.append(f"- {rule}：{calc[k]['entry']} 收盤 {calc[k]['px']:,.2f} 已進場［{phase_of(calc[k]['entry'])}］，帳冊還沒記，下次執行會補記。")
        elif k in ext:
            L.append(f"- {rule}：這次交叉的交易已在 {ext[k]['date']} 出場（{ext[k]['why']}，淨 {fnum(ext[k]['net']):+.2f}%）［{ent[k]['phase']}］。")
        elif k in ent:
            e = ent[k]
            held = i - D.index(e["date"]) if e["date"] in D else 0
            now_pct = (C[i] / fnum(e["px"]) - 1) * 100
            if rule == "B":
                L.append(f"- B：持有中［{e['phase']}］，{e['date']} 收盤 {fnum(e['px']):,.2f} 進場，帳面 {now_pct:+.2f}%，已 {held} 日（最長 {B_MAXHOLD}）。"
                         f"停損：收盤跌破 {fnum(e['ref']):,.2f}；停利：收盤站上季線 {M[i]:,.0f}。")
            else:
                L.append(f"- L：持有中［{e['phase']}］，{e['date']} 收盤 {fnum(e['px']):,.2f} 進場，帳面 {now_pct:+.2f}%，已 {held} 日（最長 {L_MAXHOLD}）。"
                         f"出場：收盤跌破季線的 98%（{M[i] * L_EXIT:,.0f}）。")
        elif i - t >= win:
            L.append(f"- {rule}：這次交叉的 {win} 日視窗已過，沒有進場。")
        elif rule == "B":
            if M[i] >= H[i]:
                L.append("- B：季線已回到半年線之上，這次交叉取消。")
            else:
                hit = bool((C[t + 1:i + 1] / C[t] - 1 <= B_DROP).any())
                L.append(f"- B：等待中（視窗剩 {win - (i - t)} 日）。{'已出現' if hit else '還沒出現'}比交叉日收盤低 8% 的收盤（門檻 {C[t] * (1 + B_DROP):,.0f}）"
                         + ("，等收盤站上 5 日線。" if hit else "。"))
        else:
            L.append(f"- L：等待中（視窗剩 {win - (i - t)} 日）。條件：收盤高於季線 {M[i]:,.0f} 且季線上揚。")
    return L


def report(now: dt.datetime | None = None, notes: list[str] | None = None, errors: list[str] | None = None) -> str:
    now = now or dt.datetime.now(TPE)
    od = outdir()
    led = read_csv(od / "obs_ledger.csv")
    S = series(all_closes(od))
    today = str(now.date())
    L = [f"# 觀察級影子紀錄 OBS1（只記錄，不下單；規格 sha256 {SPEC_SHA[:12]}…）", "", f"更新：{now.strftime('%Y-%m-%d %H:%M')}（台北）", ""]
    for e in errors or []:
        L += [f"**⚠ {e}**", ""]
    L += ["## 現在的位置", ""] + swing_status(S, led) + [""]
    adays = read_csv(od / "obs_a_days.csv")
    if adays:
        st = pd.Series([r["status"] for r in adays]).value_counts().to_dict()
        L += [f"- A：已記 {len(adays)} 個交易日（{adays[0]['date']}～{adays[-1]['date']}）：{st}。", ""]
    else:
        L += ["- A：還沒有記到任何交易日。", ""]
    L += ["## 觀察期判定", ""]
    for rule in ("L", "B", "A"):
        v, lines = judge(rule, led, today, S)
        new = [t for t in closed_trades(led, rule) if t["phase"] == "新"]
        if rule == "A" and new:
            p = np.array([t["pts"] for t in new])
            acc = f"累計 {len(new)} 筆，扣 5 點每筆 {(p - COSTS_A[0]).mean():+.1f} 點（扣 10 點 {(p - COSTS_A[1]).mean():+.1f}）、勝率 {((p - COSTS_A[0]) > 0).mean() * 100:.0f}%"
        elif new:
            acc = f"累計 {len(new)} 筆，平均每筆 {np.mean([t['net'] for t in new]):+.2f}%"
        else:
            acc = "還沒有已出場的新交易"
        L += [f"- {NAMES[rule]}：**{v}**｜{acc}"] + [f"  - {x}" for x in lines]
    pre = [r for r in led if r["phase"] == "安裝前"]
    if pre:
        L += ["", "## 安裝前就在場內的交易（只列出，不列入判定）", ""]
        for r in pre:
            L.append(f"- {r['rule']}（{r['key']} 交叉）{r['event']} {r['date']} 收盤 {fnum(r['px']):,.2f}" + (f"（{r['why']}，淨 {fnum(r['net']):+.2f}%）" if r["event"] == "出場" else ""))
    rows = [r for r in led if r["phase"] == "新"]
    if rows:
        L += ["", "## 新交易明細（最近 15 列）", ""]
        for r in rows[-15:]:
            if r["rule"] == "A":
                L.append(f"- A {r['date']} {'多' if fnum(r['d']) > 0 else '空'} {fnum(r['px']):.0f}→{fnum(r['ref']):.0f}（{r['why']}）{fnum(r['pts']):+.0f} 點")
            else:
                L.append(f"- {r['rule']}（{r['key']} 交叉）{r['event']} {r['date']} 收盤 {fnum(r['px']):,.2f}" + (f"（{r['why']}，{r['days']} 日，淨 {fnum(r['net']):+.2f}%）" if r["event"] == "出場" else ""))
    if notes:
        L += ["", "## 這次執行", ""] + [f"- {x}" for x in notes]
    L += ["", "通過觀察期只代表繼續記錄；三條規則在歷史資料上都沒有通過下單級門檻，這本帳不構成下單依據。"]
    md = "\n".join(L) + "\n"
    od.mkdir(parents=True, exist_ok=True)
    (od / "obs_summary.md").write_text(md, encoding="utf-8")
    return md


def run(now: dt.datetime | None = None, getter=None, token: str | None = None) -> tuple[str, int]:
    """回傳（摘要, 結束碼）。L／B 與 A 各自處理，一邊出錯不影響另一邊；有錯結束碼為 1。"""
    now = now or dt.datetime.now(TPE)
    token = token or bf.load_token()
    od = outdir()
    od.mkdir(parents=True, exist_ok=True)
    notes, errors = [], []
    marks = [r["date"] for r in read_csv(od / "obs_a_days.csv")[-1:]] + [r["date"] for r in read_csv(od / "obs_taiex.csv")[-1:]]
    tdays = trading_days(token, now, getter, since=(min(marks) if len(marks) == 2 else None))
    if not tdays:
        sys.exit("抓不到交易日清單，停止")
    try:
        closes, n1 = update_taiex(tdays, now, token, getter, od)
        notes += n1 + record_swing(series(closes), od)
    except (RuntimeError, ValueError, PermissionError) as e:
        errors.append(f"L、B 這次沒有更新：{e}")
    try:
        if not read_csv(od / "obs_a_days.csv"):
            notes += probe_a(tdays, now, token, getter)
        notes += run_a(tdays, now, token, getter, od)
    except (RuntimeError, ValueError, PermissionError) as e:
        errors.append(f"A 這次沒有更新：{e}")
    return report(now, notes, errors), (1 if errors else 0)


def main():
    check_spec()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        md, rc = run()
        print(md)
        sys.exit(rc)
    elif cmd == "report":
        print(report())
    else:
        sys.exit("用法：obs_shadow.py run | report")


if __name__ == "__main__":
    main()
