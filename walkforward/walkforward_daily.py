#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Playbook v3 前推對帳 — 每日模擬記帳
  規則: v3-SL (2026-09-04 定版, 不得回頭改; 見 ../README.md 停損/停利括號研究)
  = v3 方向規則 + 停損 0.75%(進場價計, 觸價出場) + 未觸損收盤平, 無停利
  舊版 v3(無停損)帳冊封存於 ledger_v3_nostop.csv
  原 v3 定版註記:
    前晚費半(^SOX)  大跌<-2%: 空手 | 跌-2~-1%: 08:45空->13:44 | 小跌-1~0: 空手
                   小漲0~1%: 08:45多->13:44 | 漲1~2%: 08:45多->13:44 | 大漲>2%: 10:00空->13:44
  成本 2 點。逐日 append walkforward/ledger.csv, 冪等(同日已記帳即跳過)。
  2026-09-05 口徑統一: 收盤出場=13:44 最後成交(<=13:44:59), 不含 13:45 定盤 tick
  (2026-09-03/04 兩列為舊 13:45 口徑, 不回改; 稽核 AUDIT-REPORT P1 節)。
  目標日: 台北時間 hour<12 回推一天(防 cron 延遲跨午夜, 同 taiwan-flows target_trading_day)。
  資料未落地/非交易日 -> 正常結束(exit 0), 由下一班或隔日補。
  非交易日 = 週末 ∪ 家族行事曆國定假日(twse_holidays.py, 2026-09-29 起; 讀不到則只排週末)。
  2026-12-26 起: 目標日之外, 每班也補記帳冊首日之後漏掉的過去交易日(catchup.py)。
"""
import csv
import os
import sys
import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

sys.path.insert(0, str(Path(__file__).parent))
import catchup  # noqa: E402
import twse_holidays  # noqa: E402
from twse_holidays import skip_reason  # noqa: E402

API = "https://api.finmindtrade.com/api/v4/data"
TOKEN = os.environ.get("FINMIND_TOKEN", "")
COST = 2.0
SL_PCT = 0.0075   # v3-SL 停損(進場價比例)
HERE = Path(__file__).parent
LEDGER = HERE / "ledger.csv"
COLS = ["date", "sox_date", "sox_ret", "bucket", "action",
        "entry_time", "entry_px", "exit_px", "how", "pnl_sim", "cum_pnl"]

def api_get(params):
    p = dict(params, token=TOKEN)
    r = requests.get(API, params=p, timeout=90)
    j = r.json()
    if j.get("status") != 200:
        sys.exit(f"API 失敗: {j.get('msg')}")
    return j.get("data", [])

def simulate_day(target, past=False):
    """算一個交易日的模擬列。回傳 [date..how, 未捨入 pnl]; 資料未落地回 None(不記帳)。
    past=True(補記過去的日子)時, 空手日也要看得到日盤 tick 才記——證明那天真的有開盤,
    避免行事曆還沒補進的臨時停市日被補成空手假列。"""
    tstr = str(target)
    # 前晚費半: 取 < target 的最近兩個美股日算報酬
    sox = api_get(dict(dataset="USStockPrice", data_id="^SOX",
                       start_date=str(target - dt.timedelta(days=12)),
                       end_date=tstr))
    sox = [r for r in sox if r["date"] < tstr]
    if len(sox) < 2:
        sys.exit(f"費半資料不足 ({len(sox)} 筆)")
    sox_date = sox[-1]["date"]
    sox_ret = sox[-1]["Close"] / sox[-2]["Close"] - 1

    if sox_ret < -0.02:
        bucket, action = "大跌<-2%", "空手"
    elif sox_ret < -0.01:
        bucket, action = "跌-2~-1%", "空0845"
    elif sox_ret < 0:
        bucket, action = "小跌-1~0", "空手"
    elif sox_ret < 0.01:
        bucket, action = "小漲0~1%", "多0845"
    elif sox_ret < 0.02:
        bucket, action = "漲1~2%", "多0845"
    else:
        bucket, action = "大漲>2%", "空1000"

    entry_t, entry_px, exit_px, pnl, how = "", "", "", 0.0, ""
    if action != "空手" or past:
        tick = api_get(dict(dataset="TaiwanFuturesTick", data_id="MTX",
                            start_date=tstr))
        if not tick:
            print(f"{tstr} 無 tick 資料(未落地或非交易日), 本班不記帳"); return
        df = pd.DataFrame(tick)
        df["contract_date"] = df["contract_date"].astype(str)
        df = df[~df["contract_date"].str.contains("/")]
        # 補記時只用 15:00 前的 tick 選近月: 當晚夜盤 tick 事後才落地, 結算日會把近月換成次月,
        # 與當天正常班選到的不同(2026-09-16、11-18 重算實測)。正常班選法不動。
        sel = df[df["date"].astype(str).str.slice(11, 19) < "15:00:00"] if past else df
        if past and sel.empty:
            print(f"{tstr} 日盤 tick 空, 本班不記帳"); return
        near = sel.groupby("contract_date")["volume"].sum().idxmax()
        df = df[df["contract_date"] == near].copy()
        df["t"] = df["date"].astype(str).str.slice(11, 19)
        # 收盤口徑統一 13:44(2026-09-05 使用者裁定): 不含 13:45 定盤 tick,
        # 與回測主張 A/B(a19)口徑一致; 帳冊既有歷史列(13:45 口徑)不回改。
        day = df[(df["t"] >= "08:45:00") & (df["t"] <= "13:44:59")]
        if day.empty:
            print(f"{tstr} 日盤 tick 空, 本班不記帳"); return
    if action != "空手":
        day = day.sort_values("t")
        px = day["price"].astype(float)
        o0845 = float(px.iloc[0])
        after10 = day[day["t"] >= "10:00:00"]
        o10 = float(after10["price"].astype(float).iloc[0]) if len(after10) else o0845
        c1344 = float(px.iloc[-1])
        if action == "空0845":
            entry_t, entry_px, sgn = "08:45", o0845, -1
            seg = day
        elif action == "多0845":
            entry_t, entry_px, sgn = "08:45", o0845, 1
            seg = day
        else:  # 空1000
            entry_t, entry_px, sgn = "10:00", o10, -1
            seg = day[day["t"] >= "10:00:00"]
        # v3-SL: 進場後依時間序掃停損 0.75%
        sl_px = entry_px * SL_PCT
        px_seq = seg["price"].astype(float).to_numpy()
        adverse = (px_seq - entry_px) * -sgn
        hit = (adverse >= sl_px).nonzero()[0]
        if len(hit):
            exit_px = entry_px - sgn * sl_px
            pnl = -sl_px - COST
            how = "stop"
        else:
            exit_px = c1344
            pnl = (exit_px - entry_px) * sgn - COST
            how = "close"
    return [tstr, sox_date, round(sox_ret, 5), bucket, action,
            entry_t, entry_px, round(exit_px, 1) if exit_px != "" else "",
            how, pnl]


def record(target, now, past=False):
    row = simulate_day(target, past)
    if row is None:
        return
    cum = catchup.insert_row(LEDGER, COLS, row)
    if past:
        catchup.log_backfill(LEDGER.name, row[0], now)
    rows = read_rows()
    n_act = sum(1 for r in rows if r["action"] != "空手")
    print(f"{row[0]} {'補記' if past else '記帳'}: {row[3]} -> {row[4]}, "
          f"pnl={row[-1]:+.1f}, 累積={cum:+.1f} 點 (出勤 {n_act} 日)")
    # 對帳警戒: 累積回落超過回測 MDD (-2044) 即在 log 標紅
    peak, mdd = -1e9, 0.0
    for v in [0.0] + [float(r["cum_pnl"]) for r in rows]:
        peak = max(peak, v)
        mdd = min(mdd, v - peak)
    print(f"目前回落 {mdd:+.1f} 點 (回測 MDD -2044; 超過即停機檢討)")
    if mdd < -2044:
        print("::warning::前推回落已超過回測 MDD, 依紀律應停機檢討")


def read_rows():
    if not LEDGER.exists():
        return []
    with open(LEDGER, newline="") as f:
        return list(csv.DictReader(f))


def main(now=None, holiday_fetch=None):
    # now／holiday_fetch 只供離線測試注入; 生產呼叫仍是 main()
    if not TOKEN:
        sys.exit("需要 FINMIND_TOKEN")
    now = now or dt.datetime.now(ZoneInfo("Asia/Taipei"))
    target = (now - dt.timedelta(hours=12)).date()  # hour<12 -> 前一天
    # 非交易日(週末 ∪ 家族行事曆國定假日)一律跳過、不記帳; 行事曆讀不到則只排週末(fail-open)
    skip = skip_reason(target, holiday_fetch)
    if skip:
        print(skip)
    elif any(r["date"] == str(target) for r in read_rows()):
        print(f"{target} 已記帳, 跳過")
    else:
        record(target, now)
    # 目標日先記, 再補過去漏掉的交易日; 單日補記失敗不影響其他日, 補不回來由 check_gaps.py 告警
    days = catchup.catchup_days([r["date"] for r in read_rows()], target,
                                twse_holidays.load(holiday_fetch))
    catchup.run(days, lambda d: record(d, now, past=True))

if __name__ == "__main__":
    main()
