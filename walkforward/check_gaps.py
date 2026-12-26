#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""漏記檢查（2026-12-26）: 三本帳冊在目標日之前若還缺任何交易日 → exit 1,
由 walkforward.yml 末步 notify-failure 開 issue 告警。

- 跑在補記與 commit 之後: 補得回來的不會告警, 只有補不回來的才會。
- 目標日當天缺記不算（tick 可能尚未落地, 由下一班補; 整班沒跑由 claude-harness
  freshness_watchdog 看末列日期）。
- 行事曆讀不到／年度未涵蓋 → 分不出休市日, 同樣 exit 1（不知道就告警, 不靜默當正常）。
- 颱風臨時停市: 行事曆補進之前會告警, 補進後自動解除。
免 token。"""
import csv
import datetime as dt
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent))
import catchup  # noqa: E402
import twse_holidays  # noqa: E402

HERE = Path(__file__).parent
LEDGERS = ["ledger.csv", "ledger_shadow_1rbe.csv", "ledger_shadow_1rbe_ts.csv"]
RETRY_WAIT_SEC = 10


def load_calendar(fetch=None, tries=3, wait=RETRY_WAIT_SEC):
    for i in range(tries):
        cal = twse_holidays.load(fetch)
        if cal is not None:
            return cal
        if i < tries - 1:
            time.sleep(wait)
    return None


def main(now=None, holiday_fetch=None, base=HERE, wait=RETRY_WAIT_SEC) -> int:
    now = now or dt.datetime.now(ZoneInfo("Asia/Taipei"))
    target = (now - dt.timedelta(hours=12)).date()
    cal = load_calendar(holiday_fetch, wait=wait)
    bad = False
    for name in LEDGERS:
        try:
            with open(base / name, newline="") as f:
                have = [r["date"] for r in csv.DictReader(f)]
            if not have:
                raise ValueError("帳冊是空的")
            days = catchup.missing_days(have, target, cal)
        except (OSError, KeyError, ValueError) as e:
            why = str(e) if isinstance(e, ValueError) else type(e).__name__
            print(f"::error::{name} 無法檢查漏記（{why}）")
            bad = True
            continue
        if days:
            print(f"::error::{name} 漏記 {len(days)} 個交易日: {'、'.join(map(str, days))}")
            bad = True
        else:
            print(f"{name}: {min(have)} 到 {target} 前一日沒有漏記")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
