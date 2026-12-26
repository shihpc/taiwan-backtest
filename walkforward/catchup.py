#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""前推帳漏記的補記共用函式（2026-12-26，正式帳與兩本影子帳共用）。

為什麼要有它: GitHub cron 延遲若超過台北隔日 12:00, `target=(now-12h)` 會滾成隔天,
前一個交易日就永久漏記（2026-12-01、12-09、12-10、12-14 四天即此）。現在每班除了目標日,
也把帳冊首日之後所有漏記的過去交易日補上。

口徑:
- 只補「缺的日子」; 已落帳列的日期、訊號、進出場、pnl_sim 一律不動,
  只有補記日之後各列的 cum_pnl（衍生欄）依補進來的損益平移。
- 補記日的計算與正常班同一個函式（規則凍結）; 唯一差別是選近月時只看 15:00 前的 tick,
  好還原當天正常班看到的合約（夜盤 tick 事後才落地, 結算日會改變成交量最大的合約）。
- **行事曆讀不到或年度未涵蓋時不補**（fail-closed）: 過去的休市日與漏記日只能靠行事曆分辨。
  目標日的判定仍照舊 fail-open, 兩者刻意不同。
- 每筆補記寫進 backfill_log.csv（ledger, date, filled_at）, 前端據此標「補」。
"""
from __future__ import annotations

import csv
import datetime as dt
import time
from pathlib import Path

HERE = Path(__file__).parent
LOG = HERE / "backfill_log.csv"
LOG_COLS = ["ledger", "date", "filled_at"]
MAX_PER_RUN = 10    # 單班最多補幾天（每天要抓一次整日 tick, job 逾時 15 分）
BUDGET_SEC = 150    # 補記時間上限: API 卡住時不可拖到 job 逾時、讓目標日那列來不及 commit


def missing_days(have, target: dt.date, cal) -> list[dt.date]:
    """帳冊首日之後、target 之前（不含）缺記的交易日, 升冪。
    cal 為 None 或任一候選日年度未涵蓋 → 丟 ValueError（呼叫端決定略過或告警）。"""
    have = set(have)
    if not have:
        return []
    if cal is None:
        raise ValueError("行事曆讀不到")
    out, d = [], dt.date.fromisoformat(min(have)) + dt.timedelta(days=1)
    while d < target:
        s = str(d)
        if d.weekday() < 5 and s not in have:
            if not cal.covers(s):
                raise ValueError(f"行事曆未涵蓋 {d.year} 年")
            if not cal.is_holiday(s):
                out.append(d)
        d += dt.timedelta(days=1)
    return out


def catchup_days(have, target: dt.date, cal) -> list[dt.date]:
    """本班要補的日子; 判不出來時印警示、回空清單（漏記由 check_gaps.py 告警）。"""
    try:
        days = missing_days(have, target, cal)
    except ValueError as e:
        print(f"::warning::{e}, 本班不補記過去漏掉的交易日")
        return []
    if len(days) > MAX_PER_RUN:
        print(f"::warning::漏記 {len(days)} 天, 本班先補最早 {MAX_PER_RUN} 天")
    return days[:MAX_PER_RUN]


def run(days, record) -> None:
    """逐日補記。單日失敗不影響其他日; 超過時間上限就停, 剩下的由下一班補。"""
    t0 = time.monotonic()
    for d in days:
        if time.monotonic() - t0 > BUDGET_SEC:
            print(f"::warning::補記超過 {BUDGET_SEC} 秒, {d} 起留待下一班")
            return
        try:
            record(d)
        except (Exception, SystemExit) as e:  # noqa: BLE001 — 訊息可能含網址, 只印類型
            print(f"::warning::{d} 補記失敗({type(e).__name__})")


def insert_row(path: Path, cols: list[str], row: list) -> float:
    """把一列寫進帳冊（row 不含 cum_pnl, 末欄為未四捨五入的 pnl）, 回傳該列 cum。
    日期晚於末列 → 純 append（與改版前逐位元組相同）;
    否則插到日期序的位置, 其後各列 cum_pnl 加上本列損益, 其餘欄位原字串保留。"""
    date, pnl = row[0], row[-1]
    rows = []
    if path.exists():
        with open(path, newline="") as f:
            rows = list(csv.DictReader(f))
    if any(r["date"] == date for r in rows):
        raise ValueError(f"{date} 已在帳冊內")
    before = [r for r in rows if r["date"] < date]
    after = [r for r in rows if r["date"] > date]
    cum = (float(before[-1]["cum_pnl"]) if before else 0.0) + pnl
    out = row[:-1] + [round(pnl, 1), round(cum, 1)]
    if not after:
        new = not path.exists()
        with open(path, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(cols)
            w.writerow(out)
        return cum
    for r in after:
        r["cum_pnl"] = str(round(float(r["cum_pnl"]) + round(pnl, 1), 1))
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows([r[c] for c in cols] for r in before)
        w.writerow(out)
        w.writerows([r[c] for c in cols] for r in after)
    tmp.replace(path)
    return cum


def log_backfill(ledger: str, date: str, now: dt.datetime, log: Path | None = None) -> None:
    log = log or LOG
    new = not log.exists()
    with open(log, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(LOG_COLS)
        w.writerow([ledger, date, now.strftime("%Y-%m-%dT%H:%M:%S%z")])
