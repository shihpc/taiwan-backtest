#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""小台 v3-SL 紙上執行器（第 2 階段）
規格: paper-spec.md（sha256 a9049c2c…，2026-12-17T16:21:38Z 凍結，跑起來後不回改）
本檔只算訊號、用行情模擬成交、和前推帳對帳。**沒有任何下單碼，也不連任何券商。**

指令:
  plan      08:30 算今天的桶與動作 -> plans/YYYY-MM-DD.json
  run       08:44 起每 30 秒抓快照, 13:45 後收尾 -> paper_ledger.csv
  reconcile 前推帳落帳後對帳 -> reconcile.csv, 印連續一致天數
  probe     印 FinMind 期貨快照原始資料, 用來確認小台代碼(上線前先跑)
  replay    用 1 分 K 離線回放(測試用) -> 指定輸出檔
環境變數: FINMIND_TOKEN, MTX_SNAPSHOT_ID(probe 確認後填), MTX_SNAPSHOT_ID_NEXT(結算日用),
          PAPER_DIR(輸出目錄, 預設本檔目錄), TWB_REPO(taiwan-backtest 路徑, 讀休市日用)
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import sys
import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from zoneinfo import ZoneInfo

TPE = ZoneInfo("Asia/Taipei")
SL_PCT = 0.0075
COST = 2.0                  # 與前推帳同口徑
COST3, SLIP = 3.0, 1.0      # 參考口徑: 3 點 + 每邊 1 點滑價
STALE_SEC = 90
LIMIT_BAND = 0.095
HALT_PCT = 0.071            # 暫定停機線(第 7 項未定), 只標記不擋
OLD_LINE = -2044.0
POLL_SEC = 30
T_OPEN, T_1000, T_LAST = dt.time(8, 45), dt.time(10, 0), dt.time(13, 44, 59)
API = "https://api.finmindtrade.com/api/v4/data"
SNAP_API = "https://api.finmindtrade.com/api/v4/taiwan_futures_snapshot"
HERE = Path(__file__).resolve().parent
OUT = Path(os.environ.get("PAPER_DIR", HERE))
# 放在 taiwan-backtest/paper/ 時, repo 就是上一層
REPO_DEFAULT = HERE.parent if (HERE.parent / "walkforward").exists() else HERE.parent / "taiwan-backtest"
COLS = ["date", "sox_date", "sox_ret", "bucket", "action", "entry_time", "entry_px",
        "exit_px", "how", "pnl_sim", "cum_pnl", "pnl_cost3", "source", "flags"]


# ---------------------------------------------------------------- 訊號
def bucket_of(ret: float) -> tuple[str, str]:
    """與 walkforward_daily.py 同邊界。"""
    if ret < -0.02:
        return "大跌<-2%", "空手"
    if ret < -0.01:
        return "跌-2~-1%", "空0845"
    if ret < 0:
        return "小跌-1~0", "空手"
    if ret < 0.01:
        return "小漲0~1%", "多0845"
    if ret < 0.02:
        return "漲1~2%", "多0845"
    return "大漲>2%", "空1000"


def make_plan(target: dt.date, sox_rows: list[dict]) -> dict:
    """sox_rows: [{date:'YYYY-MM-DD', Close:float}], 任意順序。取 < target 的最近兩筆。"""
    rows = sorted((r for r in sox_rows if r["date"] < str(target)), key=lambda r: r["date"])
    plan = {"date": str(target), "settlement": is_settlement_day(target)}
    if len(rows) < 2:
        plan.update(sox_date="", sox_ret=None, bucket="", action="空手", flags=["no_sox"])
        return plan
    ret = rows[-1]["Close"] / rows[-2]["Close"] - 1
    bucket, action = bucket_of(ret)
    plan.update(sox_date=rows[-1]["date"], sox_ret=round(ret, 5), bucket=bucket,
                action=action, flags=[])
    return plan


def prev_weekday(d: dt.date) -> dt.date:
    """目標日前一個平日 = 預期的「前晚」美股交易日(美股休市日不另排, 該日會記 no_sox)。"""
    d -= dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def is_settlement_day(d: dt.date) -> bool:
    """每月第三個週三。"""
    return d.weekday() == 2 and 15 <= d.day <= 21


# ---------------------------------------------------------------- 快照與狀態機
@dataclass
class Snap:
    ts: dt.datetime            # 台北時間
    open: float
    high: float                # 當日累積
    low: float
    close: float
    ref: float                 # 平盤參考價(漲跌停判斷)


@dataclass
class Session:
    plan: dict
    state: str = "WAIT"        # WAIT / IN_POSITION / EXITED / FLAT
    entry_time: str = ""
    entry_px: float | None = None
    sgn: int = 0
    h0: float | None = None
    l0: float | None = None
    exit_px: float | None = None
    how: str = ""
    last_px: float | None = None
    last_ts: str = ""
    flags: list = field(default_factory=list)

    def __post_init__(self):
        if self.plan["action"] == "空手":
            self.state = "FLAT"

    # -- 持久化: 每次狀態改變寫檔, 重啟從檔案接續
    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, s: str) -> "Session":
        d = json.loads(s)
        plan = d.pop("plan")
        obj = cls(plan=plan)
        for k, v in d.items():
            setattr(obj, k, v)
        return obj

    def _flag(self, f):
        if f not in self.flags:
            self.flags.append(f)

    def on_snapshot(self, s: Snap, now: dt.datetime | None = None) -> bool:
        """吃一筆快照; 回傳狀態是否改變。now=None 表示回放(以快照時間為準)。"""
        now = now or s.ts
        t = s.ts.timetz().replace(tzinfo=None)
        if t < T_OPEN or t > T_LAST:
            return False
        prev_ts = dt.datetime.fromisoformat(self.last_ts) if self.last_ts else None
        if (self.state == "IN_POSITION" and prev_ts
                and (s.ts - prev_ts).total_seconds() > STALE_SEC):
            self._flag("gap")
        self.last_px, self.last_ts = s.close, s.ts.isoformat()
        changed = False
        if self.state == "WAIT":
            changed = self._try_entry(s, t, now)
        if self.state == "IN_POSITION":
            changed |= self._check_stop(s)
        return changed

    def _try_entry(self, s: Snap, t: dt.time, now: dt.datetime) -> bool:
        act = self.plan["action"]
        if act.endswith("0845"):
            px, tag = s.open, "08:45"
            if t > dt.time(8, 46):
                self._flag("late_start")
        elif act == "空1000":
            if t < T_1000:
                return False
            px, tag = s.close, "10:00"
        else:
            return False
        if (now - s.ts).total_seconds() > STALE_SEC:
            self._flag("stale")
            self.state = "FLAT"
            return True
        if s.ref and abs(px / s.ref - 1) > LIMIT_BAND:
            self._flag("limit")
            self.state = "FLAT"
            return True
        self.sgn = 1 if act.startswith("多") else -1
        self.entry_time, self.entry_px = tag, float(px)
        # 08:45 以開盤價進場: 開盤後任何新高低都算; 10:00 記下進場當下的當日高低
        self.h0, self.l0 = (px, px) if tag == "08:45" else (s.high, s.low)
        self.state = "IN_POSITION"
        return True

    def _check_stop(self, s: Snap) -> bool:
        r = self.entry_px * SL_PCT
        if self.sgn < 0:
            lvl = self.entry_px + r
            hit = s.close >= lvl or (s.high > self.h0 and s.high >= lvl)
        else:
            lvl = self.entry_px - r
            hit = s.close <= lvl or (s.low < self.l0 and s.low <= lvl)
        if hit:
            self.exit_px, self.how, self.state = self.entry_px - self.sgn * r, "stop", "EXITED"
            return True
        return False

    def finalize(self) -> dict:
        """13:45 後呼叫。回傳一列帳冊(不含 cum_pnl)。"""
        if self.state == "IN_POSITION":
            if self.last_px is None:
                self._flag("no_data")
            else:
                if dt.datetime.fromisoformat(self.last_ts).time() < dt.time(13, 40):
                    self._flag("stale_close")   # 最後一筆離 13:44 太遠(多半是當機)
                self.exit_px, self.how, self.state = self.last_px, "close", "EXITED"
        if self.state == "WAIT":          # 一整天沒有可用快照
            self._flag("no_data")
            self.state = "FLAT"
        gross = 0.0
        if self.how:
            gross = (self.exit_px - self.entry_px) * self.sgn
        traded = bool(self.how)
        p = self.plan
        return {
            "date": p["date"], "sox_date": p.get("sox_date", ""),
            "sox_ret": p.get("sox_ret") if p.get("sox_ret") is not None else "",
            "bucket": p.get("bucket", ""), "action": p["action"],
            "entry_time": self.entry_time if traded else "",
            "entry_px": self.entry_px if traded else "",
            "exit_px": round(self.exit_px, 1) if traded else "",
            "how": self.how,
            "pnl_sim": round(gross - COST, 1) if traded else 0.0,
            "pnl_cost3": round(gross - COST3 - 2 * SLIP, 1) if traded else 0.0,
            "flags": ";".join(p.get("flags", []) + self.flags),
        }


# ---------------------------------------------------------------- 帳冊
def append_ledger(path: Path, row: dict, source: str) -> dict | None:
    rows = list(csv.DictReader(open(path))) if path.exists() else []
    if any(r["date"] == row["date"] for r in rows):
        print(f"{row['date']} 已記帳, 跳過")
        return None
    cum = (float(rows[-1]["cum_pnl"]) if rows else 0.0) + float(row["pnl_sim"])
    row = dict(row, cum_pnl=round(cum, 1), source=source)
    # 暫定停機線: 只標記
    vals = [0.0] + [float(r["cum_pnl"]) for r in rows] + [cum]
    peak, mdd = -1e18, 0.0
    for v in vals:
        peak = max(peak, v)
        mdd = min(mdd, v - peak)
    last_px = row["entry_px"] or next((float(r["entry_px"]) for r in reversed(rows)
                                       if r["entry_px"]), None)
    flags = [f for f in row["flags"].split(";") if f]
    if last_px and mdd <= -HALT_PCT * float(last_px):
        flags.append("would_halt")
    if mdd < OLD_LINE:
        flags.append("below_2044")
    row["flags"] = ";".join(flags)
    new = not path.exists()
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        if new:
            w.writeheader()
        w.writerow(row)
    return row


# ---------------------------------------------------------------- 對帳
TOL = {"entry_0845": 2.0, "entry_1000": 30.0, "exit_close": 30.0, "pnl": 40.0}


def _f(x):
    return float(x) if x not in ("", None) else None


def compare_day(p: dict, l: dict) -> list[str]:
    """回傳不一致原因; 空 list 表示一致。p=紙上列, l=前推帳列。"""
    why = []
    for k in ("sox_date", "bucket", "action"):
        if p[k] != l[k]:
            why.append(f"訊號不同:{k}")
    if why or p["action"] == "空手":
        if p["action"] == "空手" and p.get("how"):
            why.append("空手卻有成交")
        return why
    if not p["how"]:
        return why + ["紙上未進場:" + (p.get("flags") or "?")]
    tol = TOL["entry_0845"] if l["entry_time"] == "08:45" else TOL["entry_1000"]
    if abs(_f(p["entry_px"]) - _f(l["entry_px"])) > tol:
        why.append("進場價")
    if p["how"] != l["how"]:
        why.append("停損判定" + ("(快照粒度?)" if l["how"] == "stop" else ""))
    elif p["how"] == "close" and abs(_f(p["exit_px"]) - _f(l["exit_px"])) > TOL["exit_close"]:
        why.append("收盤價")
    if abs(_f(p["pnl_sim"]) - _f(l["pnl_sim"])) > TOL["pnl"] and "停損判定" not in "".join(why):
        why.append("損益")
    if why and "settlement" in (p.get("flags") or ""):
        why.append("結算日")
    return why


def reconcile(paper_path: Path, ledger_path: Path, out_path: Path) -> int:
    paper = list(csv.DictReader(open(paper_path))) if paper_path.exists() else []
    led = {r["date"]: r for r in csv.DictReader(open(ledger_path))}
    out, streak = [], 0
    pap = {r["date"]: r for r in paper}
    start = min(pap) if pap else None
    # 紙上開始後, 前推帳有記帳而紙上沒有的日子算不一致(當機或漏跑不能被略過)
    days = sorted(set(pap) | {d for d in led if start and d >= start})
    for day in days:
        p, l = pap.get(day), led.get(day)
        if p is None:
            streak = 0
            out.append({"date": day, "result": "不一致", "reasons": "紙上缺資料", "streak": 0})
            continue
        if l is None:
            out.append({"date": p["date"], "result": "待比", "reasons": "", "streak": streak})
            continue
        why = compare_day(p, l)
        streak = 0 if why else streak + 1
        out.append({"date": p["date"], "result": "不一致" if why else "一致",
                    "reasons": ";".join(why), "streak": streak})
    with open(out_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "result", "reasons", "streak"])
        w.writeheader()
        w.writerows(out)
    print(f"連續一致 {streak} 個交易日（門檻 20）" + ("，已過第 2 道門檻" if streak >= 20 else ""))
    return streak


# ---------------------------------------------------------------- 資料來源
def finmind_get(url, params):
    import requests
    tok = os.environ.get("FINMIND_TOKEN", "")
    if not tok:
        sys.exit("需要 FINMIND_TOKEN")
    # token 走 Authorization 標頭、不進網址：requests 的連線例外訊息會帶完整網址，放 query 會漏進 cron log
    r = requests.get(url, params=params, headers={"Authorization": f"Bearer {tok}"}, timeout=30)
    j = r.json()
    if j.get("status") not in (200, None):
        raise RuntimeError(f"FinMind 失敗: {j.get('msg')}")
    return j.get("data", [])


def fetch_sox(target: dt.date) -> list[dict]:
    rows = finmind_get(API, dict(dataset="USStockPrice", data_id="^SOX",
                                 start_date=str(target - dt.timedelta(days=12)),
                                 end_date=str(target)))
    return [{"date": r["date"], "Close": float(r["Close"])} for r in rows]


def snapshot_id(target: dt.date) -> str:
    if is_settlement_day(target):
        if os.environ.get("MTX_SNAPSHOT_ID_NEXT"):
            return os.environ["MTX_SNAPSHOT_ID_NEXT"]
        print("結算日但未設 MTX_SNAPSHOT_ID_NEXT, 改用近月")
    sid = os.environ.get("MTX_SNAPSHOT_ID", "")
    if not sid:
        sys.exit("先跑 probe 確認小台代碼, 再設 MTX_SNAPSHOT_ID")
    return sid


def fetch_snapshot(sid: str) -> Snap | None:
    """FinMind taiwan_futures_snapshot。欄位依官方文件; 代碼格式未驗證(見 probe)。"""
    rows = finmind_get(SNAP_API, {"data_id": sid})
    rows = [r for r in rows if str(r.get("futures_id")) == sid]  # 找不到就當沒資料, 不拿別的合約
    if not rows:
        return None
    r = rows[0]
    ts = dt.datetime.fromisoformat(str(r["date"])).replace(tzinfo=TPE)
    close = float(r["close"])
    return Snap(ts, float(r["open"]), float(r["high"]), float(r["low"]), close,
                close - float(r.get("change_price") or 0.0))


class ReplayBars:
    """1 分 K 轉快照: 每根兩筆(:00 開盤價, :59 收盤並計入高低), 只供離線測試。"""

    def __init__(self, bars, ref: float | None = None):
        self.bars, self.ref = bars, ref

    def __iter__(self):
        hi = lo = op = None
        for ts, b in self.bars.iterrows():
            t0 = ts.to_pydatetime().replace(tzinfo=TPE)
            if op is None:
                op = hi = lo = b.open
                ref = self.ref or b.open
            hi, lo = max(hi, b.open), min(lo, b.open)
            yield Snap(t0, op, hi, lo, b.open, ref)
            hi, lo = max(hi, b.high), min(lo, b.low)
            yield Snap(t0 + dt.timedelta(seconds=59), op, hi, lo, b.close, ref)


# ---------------------------------------------------------------- 指令
def _paths(day: str):
    (OUT / "plans").mkdir(parents=True, exist_ok=True)
    (OUT / "state").mkdir(parents=True, exist_ok=True)
    return OUT / "plans" / f"{day}.json", OUT / "state" / f"{day}.json"


def _skip(target):
    repo = Path(os.environ.get("TWB_REPO", REPO_DEFAULT))
    sys.path.insert(0, str(repo / "walkforward"))
    try:
        from twse_holidays import skip_reason
    except ImportError:
        return "週末" if target.weekday() >= 5 else None
    return skip_reason(target)


def cmd_plan(target: dt.date, deadline: dt.datetime | None = None):
    plan_p, _ = _paths(str(target))
    if plan_p.exists():
        print(plan_p.read_text()); return
    if (why := _skip(target)):
        print(f"{target} 非交易日: {why}"); return
    want = str(prev_weekday(target))
    while True:
        try:
            plan = make_plan(target, fetch_sox(target))
        except Exception as e:  # 網路或 API 錯: 視同還沒拿到
            print("費半抓取失敗:", type(e).__name__)
            plan = make_plan(target, [])
        if plan["sox_date"] >= want:
            break
        if not deadline or dt.datetime.now(TPE) >= deadline:
            # 規格 §3.1: 08:40 仍拿不到前晚費半 -> no_sox, 當天不進場
            plan = dict(make_plan(target, []), stale_sox_date=plan["sox_date"])
            break
        time.sleep(60)                     # 08:40 前每分鐘重試
    if plan["settlement"]:
        plan["flags"].append("settlement")
    plan_p.write_text(json.dumps(plan, ensure_ascii=False, indent=1))
    print(json.dumps(plan, ensure_ascii=False))


def cmd_run(target: dt.date):
    plan_p, state_p = _paths(str(target))
    if not plan_p.exists():
        if (why := _skip(target)):
            print(f"{target} 非交易日: {why}"); return
        sys.exit("沒有今日計畫, 先跑 plan")
    plan = json.loads(plan_p.read_text())
    sess = Session.from_json(state_p.read_text()) if state_p.exists() else Session(plan)
    end = dt.datetime.combine(target, dt.time(13, 45, 30), TPE)
    sid = snapshot_id(target) if sess.state in ("WAIT", "IN_POSITION") else ""
    while sess.state in ("WAIT", "IN_POSITION") and dt.datetime.now(TPE) < end:
        try:
            s = fetch_snapshot(sid)
        except Exception as e:  # 網路錯: 下一輪再試, 斷太久由 gap 旗標記錄
            print("快照失敗:", type(e).__name__); s = None
        if s and s.ts.date() == target:
            sess.on_snapshot(s, now=dt.datetime.now(TPE))
            state_p.write_text(sess.to_json())  # 每輪都寫, 重啟可接續
        time.sleep(POLL_SEC)
    while dt.datetime.now(TPE) < end:
        time.sleep(5)
    row = sess.finalize()
    state_p.write_text(sess.to_json())
    out = append_ledger(OUT / "paper_ledger.csv", row, "finmind_snapshot")
    if out:
        print(f"{out['date']} 紙上: {out['bucket']} {out['action']} {out['how'] or '空手'} "
              f"pnl={out['pnl_sim']} 累積={out['cum_pnl']} {out['flags']}")


def cmd_probe():
    for r in finmind_get(SNAP_API, {"data_id": os.environ.get("PROBE_ID", "")})[:400]:
        fid = str(r.get("futures_id", ""))
        if any(k in fid for k in ("MX", "MTX", "TMF", "TX")):
            print(json.dumps(r, ensure_ascii=False))


def cmd_replay(bars_path, sox_path, start, end, out_path):
    import pandas as pd
    bars = pd.read_parquet(bars_path)
    sox = pd.read_parquet(sox_path)[["date", "Close"]].to_dict("records")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()
    prev_close = None
    for day, g in bars.groupby("date"):
        if start <= day <= end:
            g = g.between_time("08:45", "13:44")
            if len(g):
                sess = Session(make_plan(dt.date.fromisoformat(day), sox))
                for s in ReplayBars(g, prev_close):
                    sess.on_snapshot(s)
                append_ledger(out_path, sess.finalize(), "replay_1min")
        prev_close = float(g.close.iloc[-1]) if len(g) else prev_close


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["plan", "run", "reconcile", "probe", "replay"])
    ap.add_argument("--date")
    ap.add_argument("--ledger", default=str(Path(os.environ.get("TWB_REPO", REPO_DEFAULT)) / "walkforward" / "ledger.csv"))
    ap.add_argument("--bars"); ap.add_argument("--sox")
    ap.add_argument("--start", default="0000"); ap.add_argument("--end", default="9999")
    ap.add_argument("--out", default=str(OUT / "paper_replay.csv"))
    a = ap.parse_args(argv)
    today = dt.date.fromisoformat(a.date) if a.date else dt.datetime.now(TPE).date()
    if a.cmd == "plan":
        cmd_plan(today, dt.datetime.combine(today, dt.time(8, 40), TPE))
    elif a.cmd == "run":
        cmd_run(today)
    elif a.cmd == "reconcile":
        reconcile(OUT / "paper_ledger.csv", Path(a.ledger), OUT / "reconcile.csv")
    elif a.cmd == "probe":
        cmd_probe()
    else:
        cmd_replay(a.bars, a.sox, a.start, a.end, a.out)


if __name__ == "__main__":
    main()
