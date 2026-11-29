#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
v4 研究引擎擴充（規格 docs/v4-research-spec.md，事前登錄 45a9888）。
  - 唯一底層引擎＝audit/engine.py（不修改）：只 import signal_bucket／max_drawdown／
    _round_worse／simulate_day／simulate_day_full。
  - 單純固定 % 停損的變體（BASE、F1a、F2、F3、F4）直接呼叫 engine.simulate_day_full，
    不另寫停損判定。
  - F1b／F1c／F1d（移動停損／保本／時間停損）需要在掃描中途改停損位，engine 無此參數，
    由本檔 sim_ext() 以函式參數擴充；其「初始停損」判定式與 engine 逐字同式
    （adverse >= sl_amt、gap_through、_round_worse），且 test_v4_engine.py 斷言
    sim_ext() 在無擴充參數時與 engine.simulate_day_full 對全部訓練日逐位相同。
  - 資料載入一律以日期切掉驗證段（2025-07-01 起）與前推期；以 assert 防誤用。
"""
import hashlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "audit"))
from engine import (_round_worse, max_drawdown, signal_bucket,  # noqa: E402,F401
                    simulate_day, simulate_day_full)

# ---- 期間（規格 §0.2，寫死） ----
TRAIN_START = "2023-08-14"
TRAIN_END = "2025-06-30"
VAL_START = "2025-07-01"          # 驗證段起：本階段任何程式不得讀到 >= 此日的 K 棒或訊號
HALF1_END = "2024-06-30"          # T4 子期切點
HIST_START, HIST_END = "2005-01-03", "2022-12-30"

COST_MOD, COST_HIST = 2.0, 0.0
BASE_SL = 0.0075

FINGERPRINTS = {  # 規格 §0.3
    "data/all_bars.parquet": "972d2f9d8b50a95e",
    "data/all_taiex_bars.parquet": "6211ecccfabda760",
    "data/us_sox.parquet": "1df482cc8ef8a7af",
    "data/us_sox_long.parquet": "b23a1ea79cfa273d",
}


def check_fingerprints():
    for rel, exp in FINGERPRINTS.items():
        h = hashlib.sha256((ROOT / rel).read_bytes()).hexdigest()[:16]
        assert h == exp, f"資料指紋不符 {rel}: {h} != {exp}（規格前提失效，中止）"


def hm(s):
    """'HH:MM' -> 午夜起分鐘數"""
    h, m = s.split(":")[:2]
    return int(h) * 60 + int(m)


# ---------------------------------------------------------------- 資料載入
def _sox(path, max_date):
    s = pd.read_parquet(ROOT / path).sort_values("date")
    s["date"] = s["date"].astype(str)
    s = s[s["date"] <= max_date]                    # 載入即切
    s = s.copy()
    s["ret"] = s.Close.pct_change()
    s = s.dropna(subset=["ret"])
    return s.date.to_numpy(), s.ret.to_numpy()


def load_days(era):
    """era='modern_train'（MTX 2023-08-14~2025-06-30）或 'hist'（TAIEX 2005~2022）。
    回傳日 dict list（依日期排序），欄位：
      date, s(前一美股日 SOX 報酬), status('ok'/'excluded:...'),
      op/hi/lo/cl(ndarray), t(分鐘數 ndarray), close(最後一根收盤),
      prev_close(前一交易日最後一根收盤), prev2_close, ranges_hist(此日之前的振幅序列),
      closes_hist(此日之前的收盤序列)
    振幅／前日收盤的定義沿 audit/run_research.py:load_days（day 視窗內 high.max-low.min
    除以前一交易日收盤；len(day)>0 的日都計入，含 <200 根的日）。"""
    if era == "modern_train":
        bars = pd.read_parquet(ROOT / "data/all_bars.parquet")
        bars = bars[(bars["date"] >= TRAIN_START) & (bars["date"] <= TRAIN_END)]
        assert bars["date"].max() <= TRAIN_END and bars["date"].min() >= TRAIN_START
        assert not (bars["date"] >= VAL_START).any(), "驗證段 K 棒外洩"
        sd, sr = _sox("data/us_sox.parquet", TRAIN_END)
        assert sd.max() <= TRAIN_END, "驗證段 SOX 外洩"
        groups = bars.groupby("date")
    elif era == "hist":
        bars = pd.read_parquet(ROOT / "data/all_taiex_bars.parquet")
        bars = bars[(bars["date"] >= HIST_START) & (bars["date"] <= HIST_END)]
        assert bars["date"].max() <= HIST_END
        sd, sr = _sox("data/us_sox_long.parquet", HIST_END)
        groups = bars.groupby("date")
    else:
        raise ValueError(era)
    days, ranges, closes = [], [], []
    prev_close = prev2_close = None
    for date, g in groups:
        if era == "modern_train":
            g = g.sort_index()
            day = g.between_time("08:45", "13:44")          # 排除 13:45 定盤 K
            tmin = (day.index.hour * 60 + day.index.minute).to_numpy()
        else:
            day = g.sort_values("minute")
            tmin = np.array([hm(x) for x in day.minute.astype(str)])
        ix = np.searchsorted(sd, date) - 1
        rng_pct = ((float(day.high.max()) - float(day.low.min())) / prev_close
                   if (prev_close and len(day)) else np.nan)
        d = dict(era=era, date=date, s=(float(sr[ix]) if ix >= 0 else np.nan),
                 status="ok", prev_close=prev_close, prev2_close=prev2_close,
                 ranges_hist=list(ranges), closes_hist=list(closes))
        if len(day) < 200:
            d["status"] = "excluded:len<200"
        elif ix < 0:
            d["status"] = "excluded:no_sox"
        else:
            d.update(op=day["open"].to_numpy(float), hi=day["high"].to_numpy(float),
                     lo=day["low"].to_numpy(float), cl=day["close"].to_numpy(float),
                     t=tmin, close=float(day.iloc[-1]["close"]))
        days.append(d)
        if len(day):
            prev2_close = prev_close
            prev_close = float(day.iloc[-1]["close"])
            closes.append(prev_close)
            if not np.isnan(rng_pct):
                ranges.append(rng_pct)
    if era == "modern_train":
        assert all(x["date"] <= TRAIN_END for x in days)
    return days


def vol_n(day, n):
    r = day["ranges_hist"]
    return float(np.mean(r[-n:])) if len(r) >= n else np.nan


# ---------------------------------------------------------------- 訊號
def signal(s, t1=0.01, t2=0.02, overrides=None):
    """回傳 (桶名, 方向, 進場 'open'/'1000'/None)。t1=t2 預設與 engine.signal_bucket 同語意
    （test 斷言）。overrides: {桶名: (方向, 進場)} 供 F4b 改桶動作。"""
    if s < -t2:
        b, d, a = "大跌", None, None
    elif s < -t1:
        b, d, a = "跌", -1, "open"
    elif s < 0:
        b, d, a = "小跌", None, None
    elif s < t1:
        b, d, a = "小漲", 1, "open"
    elif s < t2:
        b, d, a = "漲", 1, "open"
    else:
        b, d, a = "大漲", -1, "1000"
    if overrides and b in overrides:
        d, a = overrides[b]
    return b, d, a


F4B_ACTIONS = {  # 規格 F4b 五格
    "小漲flat": {"小漲": (None, None)},
    "漲flat": {"漲": (None, None)},
    "longflat": {"小漲": (None, None), "漲": (None, None)},
    "跌flat": {"跌": (None, None)},
    "大跌short0845": {"大跌": (-1, "open")},
}


# ---------------------------------------------------------------- 出場模擬
def sim_ext(op, hi, lo, cl, close_px, entry_i, entry_px, d, sl_pct,
            cost=2.0, slip=0.0, trail=None, be=None, tstop=None):
    """gap 模型＋擴充出場。回傳 (pnl, how, exit_px, exit_i)。slip 只加在出場側
    （同 engine；進場側滑價由呼叫端 run_trade 扣）。
    trail=(a,t)：MFE>=a·R 後停損改「最佳價 ∓ t·R」，隨已完成 K 更新、只往有利方向、次一根起生效。
    be=b：MFE>=b·R 後停損改 entry+方向×2 點，次一根起生效。
    tstop=m：自進場後第 m 根已完成 K（index entry_i+m-1）起，每根收盤檢查
             MFE<0.5R 且 該根收盤淨損益（扣成本）<0 → 次一根 open 出場。
    MFE 以已完成 K 的 high/low 計（含進場根）。同根內：先查停損（保守），再更新 MFE。
    初始停損判定式與 engine.simulate_day(gap) 逐字同式。"""
    sl_amt = entry_px * sl_pct
    R = sl_amt
    trigger = entry_px - d * sl_amt
    stop_fill = _round_worse(trigger, d)
    level, kind = None, "stop"          # level=None 表示仍為初始停損
    best = entry_px
    mfe = 0.0
    pending_time = False
    n = len(hi)
    for j in range(entry_i, n):
        o = op[j]
        if pending_time:
            exit_px = o - d * slip
            return (exit_px - entry_px) * d - cost, "time", exit_px, j
        if level is None:   # ---- 初始停損：與 engine 同式
            gap_through = (o <= trigger) if d == 1 else (o >= trigger)
            if gap_through and j > entry_i:
                exit_px = o - d * slip
                return (exit_px - entry_px) * d - cost, "stop_gap", exit_px, j
            adverse = (entry_px - lo[j]) if d == 1 else (hi[j] - entry_px)
            if adverse >= sl_amt:
                exit_px = stop_fill - d * slip
                return (exit_px - entry_px) * d - cost, "stop", exit_px, j
        else:               # ---- 已移動的停損（必在 j>entry_i，因次一根起生效）
            gap_through = (o <= level) if d == 1 else (o >= level)
            if gap_through:
                exit_px = o - d * slip
                return (exit_px - entry_px) * d - cost, kind + "_gap", exit_px, j
            touched = (lo[j] <= level) if d == 1 else (hi[j] >= level)
            if touched:
                exit_px = _round_worse(level, d) - d * slip
                return (exit_px - entry_px) * d - cost, kind, exit_px, j
        # 本根未出場 -> 更新 MFE（已完成 K）
        if d == 1:
            best = max(best, hi[j])
        else:
            best = min(best, lo[j])
        mfe = (best - entry_px) * d
        if trail is not None and mfe >= trail[0] * R:
            new = best - d * trail[1] * R
            cur = trigger if level is None else level
            if (d == 1 and new > cur) or (d == -1 and new < cur):
                level, kind = new, "trail"
        if be is not None and mfe >= be * R:
            new = entry_px + d * 2.0
            cur = trigger if level is None else level
            if (d == 1 and new > cur) or (d == -1 and new < cur):
                level, kind = new, "be"
        if tstop is not None and j >= entry_i + tstop - 1 and j < n - 1:
            if mfe < 0.5 * R and ((cl[j] - entry_px) * d - cost) < 0:
                pending_time = True
    return (close_px - entry_px) * d - cost, "close", close_px, n - 1


def run_trade(day, ei, entry_px, d, sl_pct, cost, slip, fill_model="gap",
              trail=None, be=None, tstop=None):
    """單筆。滑價：進場與出場各 slip 點不利（規格 §1.2）。回傳 dict。"""
    op, hi, lo, cl, cpx = day["op"], day["hi"], day["lo"], day["cl"], day["close"]
    if trail is None and be is None and tstop is None:
        if fill_model == "ideal":
            pnl, how, ex = simulate_day(op, hi, lo, cpx, ei, entry_px, d, sl_pct,
                                        cost=cost, slip=slip, fill_model="ideal")
            xi = None
        else:
            pnl, how, ex, xi = simulate_day_full(op, hi, lo, cpx, ei, entry_px, d,
                                                 sl_pct, cost=cost, slip=slip,
                                                 fill_model="gap")
    else:
        assert fill_model == "gap"
        pnl, how, ex, xi = sim_ext(op, hi, lo, cl, cpx, ei, entry_px, d, sl_pct,
                                   cost=cost, slip=slip, trail=trail, be=be,
                                   tstop=tstop)
    # engine 只在停損類出場扣 slip；收盤出場補扣出場側，進場側一律扣
    if slip:
        pnl -= slip                          # 進場側
        if how == "close":
            pnl -= slip                      # 收盤出場側
    return dict(pnl=pnl, how=how, exit_px=ex, exit_i=xi)


# ---------------------------------------------------------------- 變體
BASE_CFG = dict(t1=0.01, t2=0.02, act=None, vol=None, trail=None, be=None,
                tstop=None, entry=None, filt=None)


def first_at_or_after(t, minute):
    i = int(np.searchsorted(t, minute, side="left"))
    return i if i < len(t) else None


def last_at_or_before(t, minute):
    i = int(np.searchsorted(t, minute, side="right")) - 1
    return i if i >= 0 else None


def day_decision(day, cfg, consts):
    """回傳 None(空手) 或 (ei, entry_px, d, sl_pct)。不合條件＝空手。"""
    bucket, d, at = signal(day["s"], cfg["t1"], cfg["t2"],
                           F4B_ACTIONS[cfg["act"]] if cfg["act"] else None)
    if d is None:
        return None, bucket
    t, op = day["t"], day["op"]
    first_min = 525 if day["era"] == "modern_train" else 540   # 08:45（MTX）/ 09:00（TAIEX）
    # ---- F3 過濾
    f = cfg["filt"]
    if f is not None:
        kind = f[0]
        if kind == "trend":
            L = f[1]
            ch = day["closes_hist"]
            if len(ch) >= L:
                ma = float(np.mean(ch[-L:]))
                pc = ch[-1]
                if pc > ma and d != 1:
                    return None, bucket
                if pc < ma and d != -1:
                    return None, bucket
        elif kind in ("volhi", "vollo"):
            v = vol_n(day, 20)
            if not np.isnan(v):
                thr = consts[f[1]]
                if kind == "volhi" and v >= thr:
                    return None, bucket
                if kind == "vollo" and v <= thr:
                    return None, bucket
        elif kind == "prevdir":
            pc, pc2 = day["prev_close"], day["prev2_close"]
            if pc is not None and pc2 is not None:
                pdir = 1 if pc > pc2 else (-1 if pc < pc2 else 0)
                if f[1] == "same" and pdir != d:
                    return None, bucket
                if f[1] == "opp" and pdir != -d:
                    return None, bucket
    # ---- 進場時點
    if at == "1000":
        ei = first_at_or_after(t, 600)
        if ei is None:
            return "excluded", bucket
    else:
        ei = 0
        e = cfg["entry"]
        if e is not None:
            kind, N = e
            if kind == "delay":
                ei = first_at_or_after(t, first_min + N)
            elif kind == "confirm":
                k = last_at_or_before(t, first_min + N - 1)   # 收盤於 08:45+N 的那根
                ei = first_at_or_after(t, first_min + N)
                if k is None or ei is None:
                    return "excluded", bucket
                c = day["cl"][k]
                ok = (c > op[0]) if d == 1 else (c < op[0])
                if not ok:
                    return None, bucket
            elif kind == "gap":
                pc = day["prev_close"]
                if pc:
                    g = op[0] / pc - 1
                    if np.sign(g) == d and abs(g) >= N:
                        assert day["era"] == "modern_train", "F2c 歷史段不適用"
                        ei = first_at_or_after(t, 540)   # 09:00 那根
            if ei is None:
                return "excluded", bucket
    entry_px = float(op[ei])
    sl = BASE_SL
    if cfg["vol"] is not None:
        n, k = cfg["vol"]
        v = vol_n(day, n)
        sl = float(np.clip(k * v, 0.004, 0.015)) if not np.isnan(v) else BASE_SL
    return (ei, entry_px, d, sl), bucket


def run_variant(days, cfg, consts=None, cost=COST_MOD, slip=0.0, fill_model="gap"):
    """回傳 (daily DataFrame[date,pnl,pnl_pct,active], trades DataFrame)。
    只對 status=='ok' 的日評估；空手日 pnl=0。"""
    consts = consts or {}
    daily, trades = [], []
    tr_ = cfg["trail"]
    trail = (tr_[0], tr_[1]) if tr_ else None
    for day in days:
        if day["status"] != "ok":
            continue
        dec, bucket = day_decision(day, cfg, consts)
        if dec == "excluded":
            raise RuntimeError(f"{day['date']} 進場 K 缺失（未預期）")
        if dec is None:
            daily.append((day["date"], 0.0, 0.0, False))
            continue
        ei, e, d, sl = dec
        r = run_trade(day, ei, e, d, sl, cost, slip, fill_model,
                      trail=trail, be=cfg["be"], tstop=cfg["tstop"])
        pct = r["pnl"] / e * 100
        daily.append((day["date"], r["pnl"], pct, True))
        trades.append(dict(date=day["date"], bucket=bucket, dir=d, ei=ei, entry=e,
                           sl_pct=sl, pnl=r["pnl"], pnl_pct=pct, how=r["how"],
                           exit_px=r["exit_px"], exit_i=r["exit_i"]))
    dd = pd.DataFrame(daily, columns=["date", "pnl", "pnl_pct", "active"])
    return dd, pd.DataFrame(trades)


def metrics(daily, trades):
    """規格 §1.4。"""
    n = len(trades)
    if n == 0:
        return dict(n=0, wr=np.nan, ev_pct=np.nan, ev_pts=np.nan, tot_pct=0.0,
                    tot_pts=0.0, mdd=0.0)
    p = trades.pnl.to_numpy()
    pp = trades.pnl_pct.to_numpy()
    dsorted = daily.sort_values("date")
    return dict(n=n, wr=float((p > 0).mean()), ev_pct=float(pp.mean()),
                ev_pts=float(p.mean()), tot_pct=float(pp.sum()),
                tot_pts=float(p.sum()), mdd=float(max_drawdown(dsorted.pnl.tolist())),
                stop_rate=float((trades.how != "close").mean()),
                max_loss=float(p.min()))
