#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""漏記補記與漏記檢查（2026-12-26）的離線測試（免 token 免網路）。
執行: python3 walkforward/test_catchup.py"""
import csv
import datetime as dt
import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).parent))
import catchup  # noqa: E402
import check_gaps  # noqa: E402
import shadow_daily as sd  # noqa: E402
import twse_holidays as th  # noqa: E402
import walkforward_daily as wd  # noqa: E402

TPE = ZoneInfo("Asia/Taipei")
FAIL = []


def check(name, ok, detail=""):
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAIL.append(name)


DOC = {"schema": 1, "years": [2026], "closed": ["2026-12-25"], "names": {}}


def cal_ok(url, timeout):
    return json.dumps(DOC).encode()


def cal_404(url, timeout):
    raise RuntimeError("HTTP 404")


def quiet(fn, *a, **k):
    buf = io.StringIO()
    with redirect_stdout(buf):
        r = fn(*a, **k)
    return r, buf.getvalue()


# 費半: 12-08 起每天 +0.5%（→ 多0845）; 12-10 收盤 -5%（→ 12-11 空手）
SOX = {}
px = 1000.0
d = dt.date(2026, 11, 20)
while d <= dt.date(2026, 12, 24):
    if d.weekday() < 5:
        px *= 0.95 if d == dt.date(2026, 12, 10) else 1.005
        SOX[str(d)] = px
    d += dt.timedelta(days=1)
NO_TICK = set()      # 沒有 tick 的日子
API_BOOM = set()     # 抓 tick 會炸的日子
NIGHT = set()        # 事後才落地的次月夜盤 tick 很多的日子
CALLS = []


def fake_api(params):
    if params["dataset"] == "USStockPrice":
        return [{"date": k, "Close": v} for k, v in SOX.items()
                if params["start_date"] <= k <= params["end_date"]]
    day = params["start_date"]
    CALLS.append(day)
    if day in API_BOOM:
        sys.exit("API 失敗: x")
    if day in NO_TICK:
        return []
    base = 40000 + int(day[-2:])
    ticks = [("08:45:00", base), ("10:00:00", base + 5), ("13:44:59", base + 100),
             ("13:45:00", base + 999)]
    out = [{"date": f"{day} {t}", "contract_date": "202612", "price": p, "volume": 1}
           for t, p in ticks]
    if day in NIGHT:   # 結算日: 次月夜盤量大於近月日盤量
        out += [{"date": f"{day} {t}", "contract_date": "202701", "price": 50000, "volume": v}
                for t, v in (("08:45:00", 1), ("13:44:00", 1), ("20:00:00", 99))]
    return out


def seed(path, rows):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(wd.COLS)
        w.writerows(rows)


def row(date, pnl, cum):
    return [date, "x", "0.00123", "小漲0~1%", "多0845", "08:45", "40000.0", "40010.0",
            "close", str(pnl), str(cum)]


SEED = [row("2026-12-08", 10.0, 10.0), row("2026-12-11", -3.3, 6.7),
        row("2026-12-15", 0.1, 6.8)]


def run(now, fetch=cal_ok, seed_rows=SEED):
    tmp = Path(tempfile.mkdtemp())
    names = check_gaps.LEDGERS
    for n in names:
        seed(tmp / n, seed_rows)
    saved = (wd.LEDGER, wd.TOKEN, wd.api_get, sd.LEDGERS, sd.TOKEN, sd.api_get, catchup.LOG)
    wd.LEDGER, wd.TOKEN, wd.api_get = tmp / names[0], "x", fake_api
    sd.LEDGERS, sd.TOKEN, sd.api_get = {"A": tmp / names[1], "B": tmp / names[2]}, "x", fake_api
    catchup.LOG = tmp / "backfill_log.csv"
    CALLS.clear()
    try:
        _, o1 = quiet(wd.main, now=now, holiday_fetch=fetch)
        _, o2 = quiet(sd.main, now=now, holiday_fetch=fetch)
        rc, o3 = quiet(check_gaps.main, now=now, holiday_fetch=fetch, base=tmp, wait=0)
    finally:
        (wd.LEDGER, wd.TOKEN, wd.api_get, sd.LEDGERS, sd.TOKEN, sd.api_get, catchup.LOG) = saved
    led = {n: list(csv.DictReader(open(tmp / n))) for n in names}
    log = list(csv.DictReader(open(tmp / "backfill_log.csv"))) \
        if (tmp / "backfill_log.csv").exists() else []
    return led, log, rc, o1 + o2 + o3


T = lambda *a: dt.datetime(*a, tzinfo=TPE)  # noqa: E731
FULL = [f"2026-12-{x:02d}" for x in (8, 9, 10, 11, 14, 15, 16)]

# ---- 主路徑: 目標日 12-16, 缺 12-09、12-10、12-14 ----
led, log, rc, out = run(T(2026, 12, 16, 21, 7))
for n, rows in led.items():
    check(f"{n} 日期補齊且升冪", [r["date"] for r in rows] == FULL, [r["date"] for r in rows])
    run_sum = 0.0
    good = True
    for r in rows:
        run_sum += float(r["pnl_sim"])
        good &= abs(run_sum - float(r["cum_pnl"])) < 0.06
    check(f"{n} cum_pnl＝損益逐列累加", good, [(r["pnl_sim"], r["cum_pnl"]) for r in rows])
    old = {r[0]: r[:-1] for r in SEED}
    check(f"{n} 已落帳列除 cum_pnl 外原字串不變",
          all([r[c] for c in wd.COLS[:-1]] == old[r["date"]] for r in rows if r["date"] in old))
r9 = led["ledger.csv"][1]
check("補記列數值＝同規則重算", (r9["sox_date"], r9["action"], r9["entry_px"], r9["exit_px"],
      r9["how"], r9["pnl_sim"]) == ("2026-12-08", "多0845", "40009.0", "40109.0", "close", "98.0"), r9)
check("backfill_log 每本三天、不含目標日",
      sorted((r["ledger"], r["date"]) for r in log) == sorted(
          (n, x) for n in led for x in ("2026-12-09", "2026-12-10", "2026-12-14")), log)
check("補齊後漏記檢查通過", rc == 0, out)

# ---- 週末／休市日的班也會補 ----
led, _, rc, out = run(T(2026, 12, 12, 14, 28))
check("週六的班補上 12-09、12-10", [r["date"] for r in led["ledger.csv"]][:4] == FULL[:4] and rc == 0, out)
led, _, rc, out = run(T(2026, 12, 25, 21, 7))
ds = [r["date"] for r in led["ledger.csv"]]
check("休市日(12-25)的班補過去、不記休市日", "2026-12-25" not in ds and "2026-12-24" in ds and rc == 0, ds)

# ---- 目標日 tick 未落地: 不記、不算漏記 ----
NO_TICK.add("2026-12-16")
led, _, rc, out = run(T(2026, 12, 16, 12, 1))
check("目標日未落地→不記、檢查不告警", [r["date"] for r in led["ledger.csv"]] == FULL[:-1] and rc == 0, out)
NO_TICK.clear()

# ---- 補不回來 → 告警, 其他日照補 ----
NO_TICK.add("2026-12-09"); API_BOOM.add("2026-12-10")
led, _, rc, out = run(T(2026, 12, 16, 21, 7))
check("單日失敗不影響其他日", [r["date"] for r in led["ledger.csv"]] ==
      [x for x in FULL if x[-2:] not in ("09", "10")], out)
check("補不回來→exit 1 並列出日期", rc == 1 and "漏記 2 個交易日: 2026-12-09、2026-12-10" in out, out)
NO_TICK.clear(); API_BOOM.clear()

# ---- 空手日補記也要有 tick（防臨時停市假列）----
s2 = [r for r in SEED if r[0] != "2026-12-11"]
led, _, rc, _ = run(T(2026, 12, 16, 21, 7), seed_rows=s2)
r11 = [r for r in led["ledger.csv"] if r["date"] == "2026-12-11"]
check("空手日有 tick→補空手列", len(r11) == 1 and r11[0]["action"] == "空手" and r11[0]["pnl_sim"] == "0.0"
      and "2026-12-11" in CALLS, r11)
NO_TICK.add("2026-12-11")
led, _, rc, out = run(T(2026, 12, 16, 21, 7), seed_rows=s2)
check("空手日無 tick→不補並告警", all("2026-12-11" not in [r["date"] for r in v] for v in led.values())
      and rc == 1, out)
NO_TICK.clear()

# ---- 結算日補記: 用當天日盤的近月, 不被事後落地的夜盤量帶到次月 ----
NIGHT.add("2026-12-09")
led, _, _, out = run(T(2026, 12, 16, 21, 7))
check("結算日補記選到當天的近月", all(v[1]["entry_px"] == "40009.0" for v in led.values()),
      [v[1] for v in led.values()])
NIGHT.clear()

# ---- 補記時間上限 ----
seen = []
saved_b, catchup.BUDGET_SEC = catchup.BUDGET_SEC, -1
_, out = quiet(catchup.run, [dt.date(2026, 12, 9)], seen.append)
catchup.BUDGET_SEC = saved_b
check("超過時間上限→停止並警示", not seen and "留待下一班" in out, out)

# ---- 行事曆讀不到／年度未涵蓋 ----
led, log, rc, out = run(T(2026, 12, 16, 21, 7), fetch=cal_404)
check("行事曆讀不到→只記目標日、不補", [r["date"] for r in led["ledger.csv"]] ==
      ["2026-12-08", "2026-12-11", "2026-12-15", "2026-12-16"] and not log, out)
check("行事曆讀不到→檢查告警(不靜默)", rc == 1 and "無法檢查" in out, out)
cal26 = th.parse(DOC)
try:
    catchup.missing_days(["2026-12-31"], dt.date(2027, 1, 5), cal26); ok = False
except ValueError:
    ok = True
check("年度未涵蓋→ValueError", ok)

# ---- 純 append 與改版前逐位元組相同 ----
tmp = Path(tempfile.mkdtemp()) / "l.csv"
seed(tmp, SEED)
b0 = tmp.read_bytes()
catchup.insert_row(tmp, wd.COLS, ["2026-12-16", "2026-12-15", 0.005, "小漲0~1%", "多0845",
                                  "08:45", 40016.0, 40116.0, "close", 98.0])
check("晚於末列→純 append", tmp.read_bytes() == b0 +
      "2026-12-16,2026-12-15,0.005,小漲0~1%,多0845,08:45,40016.0,40116.0,close,98.0,104.8\r\n".encode())
try:
    catchup.insert_row(tmp, wd.COLS, ["2026-12-16"] + [""] * 8 + [1.0]); ok = False
except ValueError:
    ok = True
check("同日重複寫入→拒絕", ok)
check("單班上限", len(quiet(catchup.catchup_days, ["2026-11-02"], dt.date(2026, 12, 16), cal26)[0])
      == catchup.MAX_PER_RUN)

print()
if FAIL:
    print(f"失敗 {len(FAIL)} 項: {FAIL}"); sys.exit(1)
print("全部通過")
