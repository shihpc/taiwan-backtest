"""CP2 影子紀錄：收盤前順勢、13:44 整出場。收盤後用逐筆成交回算，只記錄，不下單、不連券商。

規格：paper/cp2-shadow-spec.md（跑前核對 sha256）。

    python3 paper/cp2_shadow.py run              # 依序補記還沒記過的交易日（可重跑、已記的不改）
    python3 paper/cp2_shadow.py report           # 只重寫 cp2_summary.md 並印出
    python3 paper/cp2_shadow.py check 2026-12-28 # 印出某一天算出來的結果，不寫檔

需要 FINMIND_TOKEN（環境變數；主機由 ~/.config/paper.env 載入）。
輸出在 paper/（或 CP2_DIR）：cp2_days.csv、cp2_ledger.csv、cp2_summary.md，都不進 git。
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

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "walkforward"))
import backfill_market_data as bf  # noqa: E402  共用 FinMind 連線（token 走標頭、錯誤不印網址）
import twse_holidays  # noqa: E402  家族休市行事曆（讀不到就只排週末）

SPEC = HERE / "cp2-shadow-spec.md"
SPEC_SHA = "f8e0a0341e6182303960b448e58f890811a70bcc20ff3d679e0ca32601d051c3"
TPE = ZoneInfo("Asia/Taipei")

FWD_START = "2026-12-25"   # 前推起點；前一個交易日只用來取 P
DEADLINE = "2027-06-30"
N_JUDGE = 30
THR, LIMIT_R, STOP_PCT = 1.0, 9.0, 0.2
DELAY_S = 2
COSTS = (5, 10)
DAY_START, DAY_END = "08:45:00", "13:44:59"
STALE_DAYS = 7             # 超過這麼多天還沒有逐筆資料，記為缺資料後往下走
READY_HM = (15, 0)         # 當天台北 15:00 以後才處理當天（日盤已收）
EPS = 1e-9                 # 門檻比較的浮點容差（剛好 1.0%、9.0% 不因浮點誤差落到另一邊）
_UNSET = object()

DAY_COLS = ["date", "contract", "n_ticks", "close", "close_t", "status", "R", "sig_px", "px_1339", "px_1344"]
LEDGER_COLS = ["date", "contract", "d", "P", "sig_px", "R", "entry", "entry_t", "exit", "exit_t", "why", "pts",
               "entry_dl", "exit_dl", "why_dl", "pts_dl"]


def check_spec():
    if hashlib.sha256(SPEC.read_bytes()).hexdigest() != SPEC_SHA:
        sys.exit("cp2-shadow-spec.md 的 sha256 和寫定值不同，停止")


def outdir() -> Path:
    return Path(os.environ.get("CP2_DIR") or HERE)


def third_wed(y: int, m: int) -> str:
    d = dt.date(y, m, 1)
    d += dt.timedelta(days=(2 - d.weekday()) % 7)
    return str(d + dt.timedelta(weeks=2))


def is_settle(date: str) -> bool:
    return date == third_wed(int(date[:4]), int(date[5:7]))


# ---------------- 逐筆 ----------------
def day_ticks(rows: list, date: str | None = None) -> tuple[str, list[str], list[float]] | None:
    """回傳（合約、時間 HH:MM:SS 清單、價格清單），只含日盤量最大的單月合約；沒有日盤成交回 None。
    有給 date 時只收時間戳日期等於 date 的成交。"""
    by: dict[str, list] = {}
    for k, r in enumerate(rows):
        c = str(r.get("contract_date", ""))
        if not c or "/" in c:
            continue
        raw = str(r.get("date", ""))
        if len(raw) < 19:
            raise ValueError("逐筆資料缺少完整時間戳，停止")
        if date is not None and raw[:10] != date:
            continue
        t = raw[11:19]
        if not (DAY_START <= t <= DAY_END):
            continue
        vol = float(r.get("volume", r.get("quantity", 0)) or 0)
        by.setdefault(c, []).append((raw[11:], k, t, float(r["price"]), vol))
    if not by:
        return None
    contract = max(sorted(by), key=lambda c: sum(x[4] for x in by[c]))
    tk = sorted(by[contract], key=lambda x: (x[0], x[1]))   # 依時間；同一時間維持資料原順序
    return contract, [x[2] for x in tk], [x[3] for x in tk]


def first_at(t: list[str], hms: str) -> int | None:
    """第一筆時間 ≥ hms、且和 hms 同一分鐘的成交位置。"""
    lo, hi = 0, len(t)
    while lo < hi:
        mid = (lo + hi) // 2
        if t[mid] < hms:
            lo = mid + 1
        else:
            hi = mid
    return lo if lo < len(t) and t[lo][:5] == hms[:5] else None


def last_in_minute(t: list[str], hm: str) -> int | None:
    """hm 這一分鐘內最後一筆成交的位置（hm 形如 '13:38'）。"""
    end = hm + ":59"
    lo, hi = 0, len(t)
    while lo < hi:
        mid = (lo + hi) // 2
        if t[mid] <= end:
            lo = mid + 1
        else:
            hi = mid
    i = lo - 1
    return i if i >= 0 and t[i][:5] == hm else None


def simulate(t: list[str], px: list[float], d: int, i_in: int, i_out: int) -> dict:
    entry = px[i_in]
    stop = entry * (1 - d * STOP_PCT / 100)
    for j in range(i_in + 1, i_out):
        if (d > 0 and px[j] <= stop + 1e-6) or (d < 0 and px[j] >= stop - 1e-6):   # 剛好到價也算（浮點容差）
            return dict(entry=entry, entry_t=t[i_in], exit=px[j], exit_t=t[j], why="停損", pts=d * (px[j] - entry))
    return dict(entry=entry, entry_t=t[i_in], exit=px[i_out], exit_t=t[i_out], why="時間", pts=d * (px[i_out] - entry))


def add_s(hms: str, s: int) -> str:
    x = dt.datetime.strptime(hms, "%H:%M:%S") + dt.timedelta(seconds=s)
    return x.strftime("%H:%M:%S")


def evaluate(date: str, ticks, prev: dict | None, prev_is_adjacent: bool) -> tuple[dict, dict | None]:
    """回傳（當日紀錄、交易或 None）。prev＝前一交易日的當日紀錄。"""
    contract, t, px = ticks
    day = dict(date=date, contract=contract, n_ticks=len(t), close=px[-1], close_t=t[-1], status="", R="",
               sig_px="", px_1339="", px_1344="")
    i_sig, i_in, i_out = last_in_minute(t, "13:38"), first_at(t, "13:39:00"), first_at(t, "13:44:00")
    if i_sig is not None:
        day["sig_px"] = px[i_sig]
    if i_in is not None:
        day["px_1339"] = px[i_in]
    if i_out is not None:
        day["px_1344"] = px[i_out]

    def out(status):
        day["status"] = status
        return day, None

    if prev is None or not prev_is_adjacent or prev.get("status") == "缺資料" or prev.get("close") in ("", None):
        return out("排除：前一日缺資料")
    if is_settle(date):
        return out("排除：結算日")
    if is_settle(prev["date"]):
        return out("排除：結算次日")
    if str(prev["contract"]) != str(contract):
        return out("排除：換約")
    if str(prev["close_t"]) < "13:44:00":
        return out("排除：前一日缺 13:44")
    if i_sig is None or i_in is None or i_out is None:
        return out("排除：缺尾盤成交")
    P = float(prev["close"])
    R = (px[i_sig] / P - 1) * 100
    day["R"] = R
    if abs(R) < THR - EPS:
        return out("無訊號")
    if abs(R) >= LIMIT_R - EPS:
        return out("排除：接近漲跌停")
    d = 1 if R > 0 else -1
    tr = dict(date=date, contract=contract, d=d, P=P, sig_px=px[i_sig], R=R, **simulate(t, px, d, i_in, i_out))
    j_in, j_out = first_at(t, add_s("13:39:00", DELAY_S)), first_at(t, add_s("13:44:00", DELAY_S))
    if j_in is not None and j_out is not None:
        dl = simulate(t, px, d, j_in, j_out)
        tr.update(entry_dl=dl["entry"], exit_dl=dl["exit"], why_dl=dl["why"], pts_dl=dl["pts"])
    else:
        tr.update(entry_dl="", exit_dl="", why_dl="", pts_dl="")
    day["status"] = "交易"
    return day, tr


# ---------------- 檔案 ----------------
def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def append_csv(path: Path, cols: list[str], row: dict):
    new = not path.exists() or path.stat().st_size == 0   # 空檔（建立時當掉）也要補表頭
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        if new:
            w.writeheader()
        w.writerow({c: row.get(c, "") for c in cols})


# ---------------- 主流程 ----------------
def trading_days(token: str, today: dt.date, getter=None) -> list[str]:
    """TaiwanFuturesDaily 有資料的日期＝已收盤且資料已發布的交易日。"""
    start = dt.date.fromisoformat(FWD_START) - dt.timedelta(days=14)
    rows = bf.api_get(dict(dataset="TaiwanFuturesDaily", data_id="MTX", start_date=str(start), end_date=str(today)),
                      token, getter=getter)
    ds = set()
    for r in rows:
        if str(r.get("trading_session", "position")) == "position":
            ds.add(str(r["date"])[:10])
    return sorted(ds)


def fetch_ticks(token: str, date: str, getter=None):
    rows = bf.api_get(dict(dataset="TaiwanFuturesTick", data_id="MTX", start_date=date), token, getter=getter)
    return day_ticks(rows, date)


def missing_between(prev: str, date: str, cal) -> list[str]:
    """prev 與 date 之間（不含兩端）看起來應該開市、卻沒有紀錄的日子。cal 讀不到時只排週末。"""
    out = []
    d = dt.date.fromisoformat(prev) + dt.timedelta(days=1)
    end = dt.date.fromisoformat(date)
    while d < end:
        if d.weekday() < 5 and not (cal is not None and cal.is_holiday(str(d))):
            out.append(str(d))
        d += dt.timedelta(days=1)
    return out


def run(now: dt.datetime | None = None, getter=None, token: str | None = None, cal=_UNSET) -> str:
    now = now or dt.datetime.now(TPE)
    token = token or bf.load_token()
    if cal is _UNSET:
        cal = twse_holidays.load()
    od = outdir()
    od.mkdir(parents=True, exist_ok=True)
    days_path, ledger_path = od / "cp2_days.csv", od / "cp2_ledger.csv"
    done = {r["date"]: r for r in read_csv(days_path)}
    booked = {r["date"] for r in read_csv(ledger_path)}
    lost = sorted(d for d, r in done.items() if r["status"] == "交易" and d not in booked)
    if lost:
        sys.exit(f"帳冊不一致：{lost} 在 cp2_days.csv 記為交易，但 cp2_ledger.csv 沒有這一筆；請先檢查，未寫入任何資料")
    tdays = trading_days(token, now.date(), getter)
    before = [d for d in tdays if d < FWD_START]
    if not before:
        sys.exit("找不到前推起點之前的交易日，停止")
    todo = [before[-1]] + [d for d in tdays if d >= FWD_START]
    last = max(done) if done else ""
    for k, d in enumerate(todo):
        if d in done:
            continue
        if d < last:
            print(f"{d} 在交易日清單裡比已記的 {last} 還早才出現，不回頭補記")
            continue
        dd = dt.date.fromisoformat(d)
        ready = dt.datetime(dd.year, dd.month, dd.day, *READY_HM, tzinfo=TPE)
        if now < ready:
            print(f"{d} 日盤還沒收完，這次先不記")
            break
        stale = (now.date() - dd).days > STALE_DAYS
        ticks = fetch_ticks(token, d, getter)
        if ticks is None:
            if stale:
                row = dict(date=d, status="缺資料")
                append_csv(days_path, DAY_COLS, row)
                done[d] = {c: row.get(c, "") for c in DAY_COLS}
                last = d
                print(f"{d} 超過 {STALE_DAYS} 天仍沒有逐筆資料，記為缺資料")
                continue
            print(f"{d} 逐筆資料還沒發布，停在這一天，下次再補")
            break
        if not stale and ticks[1][-1] < "13:44:00" and not is_settle(d):
            print(f"{d} 逐筆只到 {ticks[1][-1]}，尾盤還沒到齊，停在這一天，下次再補")
            break
        if k == 0:
            contract, t, px = ticks
            row = dict(date=d, contract=contract, n_ticks=len(t), close=px[-1], close_t=t[-1], status="取 P 用")
            tr = None
        else:
            prev = done.get(todo[k - 1])
            adjacent = prev is not None and not missing_between(todo[k - 1], d, cal)
            row, tr = evaluate(d, ticks, prev, adjacent)
        # 先寫交易帳、再寫當日紀錄：中途當掉時，下次會重算這一天，而交易帳已有這一天就不再重複寫
        if tr and d not in booked:
            append_csv(ledger_path, LEDGER_COLS, tr)
            booked.add(d)
        append_csv(days_path, DAY_COLS, row)
        done[d] = {c: row.get(c, "") for c in DAY_COLS}
        last = d
        print(f"{d} {row['status']}" + (f"｜{'多' if tr['d'] > 0 else '空'} {tr['entry']:.0f}→{tr['exit']:.0f}（{tr['why']}）{tr['pts']:+.0f} 點" if tr else ""))
    return report(now)


def fnum(x) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return float("nan")


def stats(pts: list[float], cost: float) -> dict:
    net = [p - cost for p in pts if not math.isnan(p)]
    if not net:
        return dict(n=0)
    cum, peak, mdd = 0.0, 0.0, 0.0
    for x in net:
        cum += x
        peak = max(peak, cum)
        mdd = max(mdd, peak - cum)
    return dict(n=len(net), win=sum(x > 0 for x in net) / len(net) * 100, ev=sum(net) / len(net), tot=sum(net),
                worst=min(net), mdd=mdd)


def fmt(st: dict) -> str:
    if not st.get("n"):
        return "0 筆"
    return (f"{st['n']} 筆｜勝率 {st['win']:.1f}%｜每筆 {st['ev']:+.1f} 點｜累計 {st['tot']:+.0f} 點"
            f"｜最差 {st['worst']:+.0f}｜最大回落 {st['mdd']:.0f} 點")


def forward_trades(trades: list[dict]) -> list[dict]:
    """前推起點以後的交易，依日期排序；同一天重複的列只算第一筆。"""
    seen, out = set(), []
    for r in sorted((r for r in trades if r["date"] >= FWD_START), key=lambda r: r["date"]):
        if r["date"] not in seen:
            seen.add(r["date"])
            out.append(r)
    return out


def judge(trades: list[dict], today: str) -> tuple[str, list[str]]:
    """規格第六節。回傳（結論、各項說明）。只算期限（含）以前的交易。"""
    tr = [r for r in forward_trades(trades) if r["date"] <= DEADLINE]
    if len(tr) < N_JUDGE:
        if today > DEADLINE:
            return "不可判定", [f"到 {DEADLINE} 只有 {len(tr)} 筆，不滿 {N_JUDGE} 筆；是否繼續由使用者決定。"]
        return "累積中", [f"目前 {len(tr)} 筆，滿 {N_JUDGE} 筆才判定；中途不下結論、不改規則。"]
    tr = tr[:N_JUDGE]
    pts = [fnum(r["pts"]) for r in tr]
    dl = [fnum(r["pts_dl"]) for r in tr]
    s5, s10, sd = stats(pts, 5), stats(pts, 10), stats(dl, 5)
    c1, c2, c3 = s5.get("ev", -1) > 0, s10.get("ev", -1) > 0, s5.get("win", 0) >= 50
    c4 = bool(sd.get("n")) and sd["ev"] > 0
    mark = lambda c: "過" if c else "未過"  # noqa: E731
    lines = [f"1. 扣 5 點平均每筆 >0：{s5.get('ev', float('nan')):+.1f} 點 → {mark(c1)}",
             f"2. 扣 10 點平均每筆 >0：{s10.get('ev', float('nan')):+.1f} 點 → {mark(c2)}",
             f"3. 扣 5 點勝率 ≥50%：{s5.get('win', float('nan')):.1f}% → {mark(c3)}",
             f"4. 延遲 {DELAY_S} 秒版扣 5 點平均每筆 >0："
             + (f"{sd['ev']:+.1f} 點（{sd['n']} 筆有延遲價）" if sd.get("n") else "沒有可用的延遲價") + f" → {mark(c4)}"]
    return ("通過" if c1 and c2 and c3 and c4 else "未通過"), lines


def report(now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(TPE)
    od = outdir()
    days, trades = read_csv(od / "cp2_days.csv"), read_csv(od / "cp2_ledger.csv")
    fwd = [r for r in days if r["date"] >= FWD_START]
    # 只算當日紀錄也標為「交易」的那幾筆；兩邊對不上的列出來，不默默算進去
    traded = {r["date"] for r in days if r["status"] == "交易"}
    orphan = sorted({r["date"] for r in trades if r["date"] >= FWD_START} - traded)
    trades = [r for r in trades if r["date"] in traded]
    tr = forward_trades(trades)
    L = [f"# CP2 影子紀錄（規格 sha256 {SPEC_SHA[:12]}…）", "",
         f"更新：{now.strftime('%Y-%m-%d %H:%M')}（台北）。只記錄，不下單。", "",
         f"規則：前收→13:38 漲跌 {THR:.1f}%≤|R|<{LIMIT_R:.0f}% → 13:39:00 起第一筆進場；停損 {STOP_PCT}%；13:44:00 起第一筆出場。", ""]
    if fwd:
        cnt: dict[str, int] = {}
        for r in fwd:
            cnt[r["status"]] = cnt.get(r["status"], 0) + 1
        L += [f"已記 {len(fwd)} 個交易日（{fwd[0]['date']}～{fwd[-1]['date']}）：" + "、".join(f"{k} {v}" for k, v in sorted(cnt.items())), ""]
    else:
        L += ["還沒有 2026-12-25 以後的交易日紀錄。", ""]
    if orphan:
        L += [f"**注意：交易帳有、當日紀錄卻不是「交易」的日期 {orphan}，沒有算進下面的數字，請檢查。**", ""]
    pts = [fnum(r["pts"]) for r in tr]
    dl = [fnum(r["pts_dl"]) for r in tr]
    L += ["## 累計", ""]
    for c in COSTS:
        L.append(f"- 扣 {c} 點：{fmt(stats(pts, c))}")
    L.append(f"- 延遲 {DELAY_S} 秒版、扣 5 點：{fmt(stats(dl, 5))}")
    L.append(f"- 停損出場 {sum(r['why'] == '停損' for r in tr)} 筆；多 {sum(r['d'] == '1' for r in tr)} 筆、空 {sum(r['d'] == '-1' for r in tr)} 筆")
    if tr:
        L += ["", "## 最近 10 筆", "", "| 日期 | 方向 | R% | 進場 | 出場 | 原因 | 點數 |", "|---|---|---:|---:|---:|---|---:|"]
        for r in tr[-10:]:
            L.append(f"| {r['date']} | {'多' if r['d'] == '1' else '空'} | {fnum(r['R']):+.2f} | {fnum(r['entry']):.0f} | "
                     f"{fnum(r['exit']):.0f} | {r['why']} | {fnum(r['pts']):+.0f} |")
    verdict, lines = judge(trades, str(now.date()))
    L += ["", f"## 判定（最早的 {N_JUDGE} 筆）", ""] + lines + ["", f"**結論：{verdict}**", "",
                                                         "模擬紀錄，不是投資建議；通過也只代表可以討論最小口數的實單。"]
    md = "\n".join(L) + "\n"
    od.mkdir(parents=True, exist_ok=True)
    (od / "cp2_summary.md").write_text(md, encoding="utf-8")
    return md


def check(date: str, getter=None, token: str | None = None) -> str:
    token = token or bf.load_token()
    now = dt.datetime.now(TPE)
    tdays = trading_days(token, now.date(), getter)
    if date not in tdays:
        return f"{date} 不在已發布的交易日清單裡"
    i = tdays.index(date)
    if i == 0:
        return f"{date} 前面沒有交易日可取 P"
    pt = fetch_ticks(token, tdays[i - 1], getter)
    ticks = fetch_ticks(token, date, getter)
    if ticks is None:
        return f"{date} 沒有日盤逐筆資料"
    prev = None
    if pt is not None:
        prev = dict(date=tdays[i - 1], contract=pt[0], close=pt[2][-1], close_t=pt[1][-1], status="")
    day, tr = evaluate(date, ticks, prev, True)
    return f"{day}\n{tr}"


def main():
    check_spec()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        print(run())
    elif cmd == "report":
        print(report())
    elif cmd == "check" and len(sys.argv) > 2:
        print(check(sys.argv[2]))
    else:
        sys.exit("用法：cp2_shadow.py run | report | check YYYY-MM-DD")


if __name__ == "__main__":
    main()
