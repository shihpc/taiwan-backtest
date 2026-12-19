"""補資料＋校驗（2026-12-19，為「台指期短線行為分析」重測用；只抓資料，沒有任何下單碼）。

在主機上跑（需要 FinMind Sponsor token，從環境變數 FINMIND_TOKEN 或 repo 根目錄 .env 讀，不寫進程式）：
    python3 scripts/backfill_market_data.py fetch     # 抓資料，可中斷後重跑（逐日快取）
    python3 scripts/backfill_market_data.py validate  # 只跑校驗，產出報告
    python3 scripts/backfill_market_data.py all       # 依序 fetch + validate

輸出（data/backfill/，parquet）：
    mtx_bars.parquet     小台 1 分 K，日盤＋夜盤；欄位 ts, trade_date, session(day/night), contract, OHLC, volume
    fut_daily.parquet    TaiwanFuturesDaily 小台／大台全月份、兩個盤別（校驗夜盤歸屬日與 OHLC 用）
    us_daily.parquet     USStockPrice：TSM NVDA AMD AVGO MU ^SOX ^GSPC ^IXIC
    fut_inst.parquet     期貨三大法人（TX／MTX／TMF）
    opt_inst.parquet     選擇權三大法人（TXO）
    large_traders.parquet 期貨大額交易人（資料集名稱未確認，抓不到只記在報告、不中斷）
    tick_cache/          逐日 1 分 K 快取（不進 git）
報告：output/backfill/report.json、output/backfill/report.md

口徑：
- 夜盤歸屬日＝期交所口徑「次一交易日」：D 日 15:00 起到 D+1 05:00 的夜盤，trade_date＝D 之後的下一個交易日。
- 合約：每個 (trade_date, session) 取「合併所有抓取日後」總成交量最大的單月合約（排除含 "/" 的價差單）。
- 日盤含 13:45:00 收盤那一根、夜盤含 05:00:00；walkforward 帳冊收盤口徑是 13:44:59，比較時要注意。
- tick 缺完整時間戳時直接停下，不猜日期。最近兩個交易日與 7 天內的日期不寫快取，下次重跑會再抓。
- token 只放在 Authorization 標頭，不進網址；例外訊息只印類型，不印完整網址。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "backfill"
CACHE = OUT / "tick_cache"
REPORT = ROOT / "output" / "backfill"
API = "https://api.finmindtrade.com/api/v4/data"
START = dt.date(2023, 8, 1)
US_SYMBOLS = ["TSM", "NVDA", "AMD", "AVGO", "MU", "^SOX", "^GSPC", "^IXIC"]
DAY_START, DAY_END = "08:45:00", "13:45:00"
NIGHT_START, NIGHT_END = "15:00:00", "05:00:00"


# ---------------- 連線 ----------------
def load_token() -> str:
    tok = os.environ.get("FINMIND_TOKEN", "").strip()
    if not tok:
        env = ROOT / ".env"
        if env.exists():
            for line in env.read_text().splitlines():
                if line.strip().startswith("FINMIND_TOKEN="):
                    tok = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not tok:
        sys.exit("需要 FINMIND_TOKEN（環境變數或 repo 根目錄 .env）")
    return tok


def api_get(params: dict, token: str, tries: int = 5, getter=None) -> list:
    """getter 只供離線測試注入。token 走標頭，錯誤只印類型。"""
    if getter is None:
        import requests
        getter = requests.get
    for i in range(tries):
        try:
            r = getter(API, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=120)
            j = r.json()
        except Exception as e:  # noqa: BLE001
            print(f"  [warn] {params.get('dataset')} {params.get('start_date')} 連線失敗：{type(e).__name__}")
            time.sleep(min(60, 5 * 2 ** i))
            continue
        if j.get("status") == 200:
            return j.get("data", [])
        msg = str(j.get("msg", ""))[:80]
        if "level" in msg.lower() or "register" in msg.lower():
            raise PermissionError(f"{params.get('dataset')} 權限不足")
        print(f"  [warn] {params.get('dataset')} {params.get('start_date')} 回應 {j.get('status')}，重試")
        time.sleep(min(60, 5 * 2 ** i))
    raise RuntimeError(f"{params.get('dataset')} {params.get('start_date')} 連續失敗")


def chunks(start: dt.date, end: dt.date, days: int):
    s = start
    while s <= end:
        e = min(end, s + dt.timedelta(days=days - 1))
        yield s, e
        s = e + dt.timedelta(days=1)


# ---------------- tick -> 1 分 K ----------------
def norm_time(s) -> str:
    s = str(s)
    if ":" in s:
        return s.split(" ")[-1][:8]
    s = s.split(".")[0].zfill(6)
    return f"{s[:2]}:{s[2:4]}:{s[4:6]}"


def next_trading_day(d: str, tdays: list[str]) -> str | None:
    i = np.searchsorted(tdays, d, side="right")
    return tdays[i] if i < len(tdays) else None


def ticks_to_bars(rows: list, fetch_date: str, tdays: list[str]) -> pd.DataFrame:
    """把一次 TaiwanFuturesTick 回傳的 tick 轉成 1 分 K，並標盤別與期交所歸屬日。

    tick 的時間戳日期若存在就用它（FinMind 的 date 欄為 'YYYY-MM-DD HH:MM:SS'），
    否則以 fetch_date 為日期。夜盤：15:00 之後 → 歸屬下一交易日；00:00~05:00 → 前一日夜盤，
    歸屬日＝(前一曆日) 的下一交易日。
    """
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    if "quantity" in df.columns and "volume" not in df.columns:
        df = df.rename(columns={"quantity": "volume"})
    df["contract_date"] = df["contract_date"].astype(str)
    df = df[~df["contract_date"].str.contains("/")].copy()
    if df.empty:
        return pd.DataFrame()
    raw = df["date"].astype(str)
    if (raw.str.len() < 19).any():
        # 沒有完整時間戳就無法判斷夜盤是哪一晚，寧可停下也不要猜（猜錯會整晚歸錯日）
        raise ValueError(f"{fetch_date} 的 tick 缺少完整時間戳，無法判定夜盤歸屬，停止")
    t = df["time"].map(norm_time) if "time" in df.columns else raw.str.slice(11, 19)
    df["cal"] = raw.str.slice(0, 10).values
    df["t"] = t.values
    df["ts"] = pd.to_datetime(df["cal"] + " " + df["t"])
    day = (df["t"] >= DAY_START) & (df["t"] <= DAY_END)
    eve = df["t"] >= NIGHT_START
    morn = df["t"] <= NIGHT_END
    df["session"] = np.where(day, "day", np.where(eve | morn, "night", "other"))
    df = df[df["session"] != "other"].copy()
    # 夜盤開始的曆日：15:00 之後＝當日；05:00 之前＝前一曆日
    start_cal = pd.to_datetime(df["cal"])
    start_cal = start_cal.where(~(df["t"] <= NIGHT_END), start_cal - pd.Timedelta(days=1))
    df["night_start"] = start_cal.dt.strftime("%Y-%m-%d")
    tset = set(tdays)
    td = []
    for s, c, ns in zip(df["session"], df["cal"], df["night_start"]):
        # 日盤只收交易日；非交易日出現的日盤 tick 直接丟掉
        td.append((c if c in tset else None) if s == "day" else next_trading_day(ns, tdays))
    df["trade_date"] = td
    df = df.dropna(subset=["trade_date"])
    out = []
    # 每個單月合約都輸出；近月（量最大）留到所有日期合併後才挑，避免同一晚被兩次抓取各挑不同合約
    for (tdte, sess, near), g in df.groupby(["trade_date", "session", "contract_date"]):
        g = g.sort_values("ts").set_index("ts")
        px = g["price"].astype(float)
        b = px.resample("1min").ohlc()
        b["volume"] = g["volume"].astype(float).resample("1min").sum()
        b = b.dropna(subset=["open"])
        b["trade_date"], b["session"], b["contract"] = tdte, sess, near
        out.append(b.reset_index())
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


# ---------------- fetch ----------------
def trading_days(token, end: dt.date, getter=None) -> list[str]:
    ds = set()
    for s, e in chunks(START, end, 180):
        rows = api_get(dict(dataset="TaiwanFuturesDaily", data_id="MTX", start_date=str(s), end_date=str(e)), token, getter=getter)
        ds |= {r["date"] for r in rows}
    return sorted(ds)


def fetch_dates(tdays: list[str]) -> list[str]:
    """要抓的日期：每個交易日，加上「交易日後一天但不是交易日」的曆日（週六、連假首日），
    才拿得到週五／假日前一晚 00:00~05:00 的夜盤（若 FinMind 依曆日切 tick）。"""
    ts = set(tdays)
    out = set(tdays)
    for d in tdays:
        nxt = str(dt.date.fromisoformat(d) + dt.timedelta(days=1))
        if nxt not in ts:
            out.add(nxt)
    return sorted(out)


def pick_near(allb: pd.DataFrame) -> pd.DataFrame:
    """每個 (trade_date, session) 取總成交量最大的單月合約；同合約同分鐘若有互相矛盾的重複列就停下。"""
    if allb.empty:
        return allb
    allb = allb.drop_duplicates()
    dup = allb.duplicated(["trade_date", "session", "contract", "ts"], keep=False)
    if dup.any():
        raise ValueError(f"同合約同分鐘出現 {int(dup.sum())} 列不一致的 K 棒，請檢查 tick 是否重疊")
    vol = allb.groupby(["trade_date", "session", "contract"])["volume"].sum().reset_index()
    near = vol.sort_values("volume").drop_duplicates(["trade_date", "session"], keep="last")
    return allb.merge(near[["trade_date", "session", "contract"]], on=["trade_date", "session", "contract"])


def fetch_mtx_bars(token, tdays, getter=None, sleep=0.3, today=None):
    CACHE.mkdir(parents=True, exist_ok=True)
    today = today or dt.date.today()
    recent = set(tdays[-2:])   # 最近兩個交易日：夜盤可能還沒收完、資料可能還沒發布，不寫快取
    frames = []
    dates = fetch_dates(tdays)
    for i, d in enumerate(dates):
        f = CACHE / f"{d}.parquet"
        if f.exists():
            if f.stat().st_size > 0:
                frames.append(pd.read_parquet(f))
            continue
        rows = api_get(dict(dataset="TaiwanFuturesTick", data_id="MTX", start_date=d), token, getter=getter)
        b = ticks_to_bars(rows, d, tdays)
        cacheable = d not in recent and (today - dt.date.fromisoformat(d)).days > 7
        if not b.empty:
            frames.append(b)
            if cacheable:
                b.to_parquet(f)
        elif cacheable:
            f.touch()
        if i % 20 == 0:
            print(f"  tick {d} ({i + 1}/{len(dates)})")
        time.sleep(sleep)
    allb = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    return pick_near(allb)


def fetch_range(dataset, data_ids, token, end, days=90, getter=None, start=START):
    rows = []
    for did in data_ids:
        for s, e in chunks(start, end, days):
            p = dict(dataset=dataset, start_date=str(s), end_date=str(e))
            if did:
                p["data_id"] = did
            rows += api_get(p, token, getter=getter)
    return pd.DataFrame(rows)


def fetch(getter=None):
    token = load_token()
    OUT.mkdir(parents=True, exist_ok=True)
    end = dt.date.today()
    tdays = trading_days(token, end, getter)
    print(f"交易日 {len(tdays)} 天 ({tdays[0]} ~ {tdays[-1]})")
    pd.DataFrame({"date": tdays}).to_parquet(OUT / "trading_days.parquet")
    jobs = [
        ("fut_daily", lambda: fetch_range("TaiwanFuturesDaily", ["MTX", "TX"], token, end, 60, getter)),
        ("fut_inst", lambda: fetch_range("TaiwanFuturesInstitutionalInvestors", ["TX", "MTX", "TMF"], token, end, 180, getter)),
        ("opt_inst", lambda: fetch_range("TaiwanOptionInstitutionalInvestors", ["TXO"], token, end, 180, getter)),
        ("large_traders", lambda: fetch_range("TaiwanFuturesOpenInterestLargeTraders", ["TX"], token, end, 180, getter)),
    ]
    status = {}
    us_frames = []
    for sym in US_SYMBOLS:
        try:
            us_frames.append(fetch_range("USStockPrice", [sym], token, end, 400, getter, dt.date(2023, 6, 1)))
            status[f"us_{sym}"] = f"ok {len(us_frames[-1])} 列"
        except Exception as e:  # noqa: BLE001
            status[f"us_{sym}"] = f"失敗：{type(e).__name__}"
    us_df = pd.concat(us_frames, ignore_index=True) if us_frames else pd.DataFrame()
    if not us_df.empty:
        us_df.to_parquet(OUT / "us_daily.parquet")
    for name, fn in jobs:
        try:
            df = fn()
            df.to_parquet(OUT / f"{name}.parquet")
            status[name] = f"ok {len(df)} 列"
        except Exception as e:  # noqa: BLE001
            status[name] = f"失敗：{type(e).__name__}"
        print(f"{name}: {status[name]}")
    bars = fetch_mtx_bars(token, tdays, getter)
    if not bars.empty:
        bars.to_parquet(OUT / "mtx_bars.parquet")
    status["mtx_bars"] = f"ok {len(bars)} 列"
    print(f"mtx_bars: {status['mtx_bars']}")
    (OUT / "fetch_status.json").write_text(json.dumps(status, ensure_ascii=False, indent=1))


# ---------------- validate ----------------
def third_wed(y, m):
    d = dt.date(y, m, 1)
    return d + dt.timedelta(days=(2 - d.weekday()) % 7 + 14)


def validate(bars: pd.DataFrame, daily: pd.DataFrame | None, tdays: list[str], old_day: pd.DataFrame | None = None,
             us: pd.DataFrame | None = None) -> dict:
    rep: dict = {"generated_at": dt.datetime.now().isoformat(timespec="seconds")}
    if bars.empty:
        rep["fatal"] = "沒有任何 1 分 K"
        return rep
    cnt = bars.groupby(["trade_date", "session"]).size().unstack(fill_value=0)
    for s in ("day", "night"):
        if s not in cnt:
            cnt[s] = 0
    rep["days_with_day_bars"] = int((cnt["day"] > 0).sum())
    rep["days_with_night_bars"] = int((cnt["night"] > 0).sum())
    rep["trading_days"] = len(tdays)
    rep["missing_day_session"] = sorted(set(tdays) - set(cnt.index[cnt["day"] > 0]))[:200]
    rep["short_day_session"] = {k: int(v) for k, v in cnt["day"][(cnt["day"] > 0) & (cnt["day"] < 280)].items()}
    nz = cnt["night"][cnt["night"] > 0]
    rep["night_bar_count_median"] = float(nz.median()) if len(nz) else 0.0
    rep["short_night_session"] = {k: int(v) for k, v in nz[nz < 700].items()}
    # 異常值
    b = bars.sort_values(["trade_date", "session", "ts"])
    r = b.groupby(["trade_date", "session"])["close"].pct_change().abs()
    rep["bad_ohlc"] = int(((b["high"] < b["low"]) | (b["low"] <= 0)).sum())
    rep["jump_1min_gt3pct"] = b.loc[r > 0.03, ["trade_date", "session", "ts"]].astype(str).values.tolist()[:50]
    rep["dup_ts"] = int(b.duplicated(["trade_date", "session", "ts"]).sum())
    # 換月：日盤合約切換日與跳空
    dayc = b[b.session == "day"].groupby("trade_date").agg(contract=("contract", "first"), o=("open", "first"), c=("close", "last"))
    sw = dayc["contract"] != dayc["contract"].shift()
    rolls = []
    for d in dayc.index[sw][1:]:
        i = dayc.index.get_loc(d)
        prev = dayc.iloc[i - 1]
        rolls.append(dict(date=d, from_=prev.contract, to=dayc.loc[d, "contract"], gap_pct=round((dayc.loc[d, "o"] / prev.c - 1) * 100, 2)))
    rep["rolls"] = rolls
    sets = {str(third_wed(int(d[:4]), int(d[5:7]))) for d in tdays}
    # 依量挑近月，通常在結算日前幾天到結算日後一天換月；結算日遇假日順延，所以窗口取結算日前 7 天到後 4 天
    def near_settle(d):
        dd = dt.date.fromisoformat(d)
        return any(-4 <= (dt.date.fromisoformat(s) - dd).days <= 7 for s in sets)
    rep["rolls_outside_settlement_window"] = [x["date"] for x in rolls if not near_settle(x["date"])]
    # 對日資料：日盤與夜盤 OHLC
    if daily is not None and not daily.empty:
        dd = daily[daily["futures_id"] == "MTX"].copy()
        dd["contract_date"] = dd["contract_date"].astype(str).str.strip()
        sess_map = {"position": "day", "after_market": "night"}
        dd["session"] = dd["trading_session"].map(sess_map)
        agg = b.groupby(["trade_date", "session"]).agg(contract=("contract", "first"), o=("open", "first"), h=("high", "max"),
                                                       l=("low", "min"), c=("close", "last")).reset_index()
        m = agg.merge(dd, left_on=["trade_date", "session", "contract"], right_on=["date", "session", "contract_date"], how="left")
        out = {}
        for s in ("day", "night"):
            x = m[m.session == s]
            found = x["open"].notna()
            diff = pd.concat([(x.o - x.open).abs(), (x.h - x["max"]).abs(), (x.l - x["min"]).abs(), (x.c - x.close).abs()], axis=1).max(axis=1)
            out[s] = dict(n=int(len(x)), matched_rows=int(found.sum()), exact=int((diff[found] == 0).sum()),
                          within_2pts=int((diff[found] <= 2).sum()), max_diff=float(diff[found].max()) if found.any() else None,
                          worst=x.loc[found].assign(diff=diff[found]).nlargest(5, "diff")[["trade_date", "contract", "diff"]].astype(str).values.tolist())
        rep["ohlc_vs_daily"] = out
        # 夜盤歸屬日交叉檢查：若把夜盤改歸「前一交易日」反而對得更好，代表歸屬口徑錯了
        nt = agg[agg.session == "night"].copy()
        prev = {d: tdays[i - 1] for i, d in enumerate(tdays) if i > 0}
        nt["trade_date"] = nt["trade_date"].map(prev)
        m2 = nt.merge(dd, left_on=["trade_date", "session", "contract"], right_on=["date", "session", "contract_date"], how="inner")
        exact2 = int(((m2.o == m2.open) & (m2.c == m2.close)).sum())
        mn = m[m.session == "night"]
        exact1 = int(((mn.o == mn.open) & (mn.c == mn.close)).sum())
        rep["night_attribution_check"] = dict(next_trading_day_exact=exact1, prev_trading_day_exact=exact2,
                                              verdict=("無夜盤可比對" if exact1 == exact2 == 0 else
                                                       "與 FinMind 日資料口徑一致：次一交易日" if exact1 > exact2 else
                                                       "與 FinMind 日資料不一致（較像前一交易日），夜盤資料先不要用"))
    # 和既有 all_bars.parquet 的日盤重疊比對
    if old_day is not None and not old_day.empty:
        o = old_day.reset_index()[["ts", "close"]].rename(columns={"close": "old"})
        n = b[b.session == "day"][["ts", "close"]]
        j = o.merge(n, on="ts", how="inner")
        rep["vs_all_bars"] = dict(overlap_minutes=int(len(j)), same_close=int((j.old == j.close).sum()),
                                  within_2pts=int(((j.old - j.close).abs() <= 2).sum()))
    if us is not None and not us.empty:
        u = us.sort_values(["stock_id", "date"]).copy()
        u["ret"] = u.groupby("stock_id")["Close"].pct_change()
        def us_check(g):
            d = pd.to_datetime(g.date)
            gaps = d.diff().dt.days
            return dict(n=int(len(g)), first=str(g.date.min()), last=str(g.date.max()),
                        big_moves_gt25pct=g.loc[g.ret.abs() > 0.25, "date"].astype(str).tolist(),
                        dup_dates=int(g.date.duplicated().sum()), bad_close=int((g.Close.isna() | (g.Close <= 0)).sum()),
                        gaps_gt5days=g.loc[gaps > 5, "date"].astype(str).tolist())
        rep["us"] = {s: us_check(g) for s, g in u.groupby("stock_id")}
    return rep


def write_report(rep: dict):
    REPORT.mkdir(parents=True, exist_ok=True)
    (REPORT / "report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str))
    lines = ["# 補資料校驗報告", "", f"產生時間：{rep.get('generated_at')}", ""]
    if "fatal" in rep:
        lines.append(f"**無法校驗：{rep['fatal']}**")
    else:
        lines += [f"- 交易日 {rep['trading_days']} 天；有日盤 1 分 K {rep['days_with_day_bars']} 天、有夜盤 {rep['days_with_night_bars']} 天",
                  f"- 日盤缺漏 {len(rep['missing_day_session'])} 天；日盤少於 280 根 {len(rep['short_day_session'])} 天；夜盤每晚中位數 {rep['night_bar_count_median']} 根、少於 700 根 {len(rep['short_night_session'])} 晚",
                  f"- 異常：高低顛倒或非正價 {rep['bad_ohlc']} 根；1 分鐘漲跌超過 3% {len(rep['jump_1min_gt3pct'])} 根；重複時間 {rep['dup_ts']} 根",
                  f"- 換月 {len(rep['rolls'])} 次，不在結算日前 7 天到後 4 天內的 {len(rep['rolls_outside_settlement_window'])} 次"]
        for s, v in rep.get("ohlc_vs_daily", {}).items():
            lines.append(f"- {s} OHLC 對期交所日資料：{v['matched_rows']}/{v['n']} 天對得到，完全一致 {v['exact']}、差 2 點內 {v['within_2pts']}，最大差 {v['max_diff']}")
        if "night_attribution_check" in rep:
            v = rep["night_attribution_check"]
            lines.append(f"- 夜盤歸屬日：次一交易日口徑完全一致 {v['next_trading_day_exact']} 晚、前一交易日口徑 {v['prev_trading_day_exact']} 晚 → {v['verdict']}")
        if "vs_all_bars" in rep:
            v = rep["vs_all_bars"]
            lines.append(f"- 對既有 all_bars.parquet 日盤：重疊 {v['overlap_minutes']} 分鐘，收盤相同 {v['same_close']}、差 2 點內 {v['within_2pts']}")
        for s, v in rep.get("us", {}).items():
            lines.append(f"- {s}：{v['n']} 天（{v['first']} ~ {v['last']}），單日超過 25% {len(v['big_moves_gt25pct'])} 天、重複日 {v['dup_dates']}、壞價 {v['bad_close']}、超過 5 天空檔 {len(v['gaps_gt5days'])} 處")
    (REPORT / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


def run_validate():
    tdays = pd.read_parquet(OUT / "trading_days.parquet")["date"].tolist()
    bars = pd.read_parquet(OUT / "mtx_bars.parquet") if (OUT / "mtx_bars.parquet").exists() else pd.DataFrame()
    daily = pd.read_parquet(OUT / "fut_daily.parquet") if (OUT / "fut_daily.parquet").exists() else None
    us = pd.read_parquet(OUT / "us_daily.parquet") if (OUT / "us_daily.parquet").exists() else None
    old = ROOT / "data" / "all_bars.parquet"
    old_day = pd.read_parquet(old) if old.exists() else None
    write_report(validate(bars, daily, tdays, old_day, us))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    if cmd in ("fetch", "all"):
        fetch()
    if cmd in ("validate", "all"):
        run_validate()
