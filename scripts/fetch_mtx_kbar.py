"""抓小台 2011 年起的日盤 1 分 K（FinMind TaiwanFuturesKBar），給長期檢驗用（只抓資料，沒有任何下單碼）。

主機（需要 FinMind Sponsor token，從環境變數 FINMIND_TOKEN 或 repo 根目錄 .env 讀；可中斷後重跑，逐日快取）：
    python3 scripts/fetch_mtx_kbar.py            # 抓資料＋合併＋校驗
    python3 scripts/fetch_mtx_kbar.py status     # 只看進度

輸出（data/backfill/，不進 git）：
    kbar_cache/YYYY-MM-DD.parquet   逐日快取（近月、日盤 08:45～13:45；抓不到分 K 的日子不寫，重跑會再試）
    mtx_daily_long.parquet          TaiwanFuturesDaily 小台全月份（交易日清單與校驗用）
    mtx_kbar_day.parquet            合併後的日盤 1 分 K；欄位 date, hm, contract, open, high, low, close, volume
    kbar_fetch_ok.json              校驗通過才寫；long_history_study.py 看到這個檔才會跑

口徑：
- 每個交易日取「日盤總成交量最大」的單月合約（contract_date 為 6 位數字；週契約與價差單不要）。
- 只留 08:45～13:45 的 K 棒；夜盤不抓（夜盤的歸屬日在這個資料集裡沒有說明，避免猜）。
- 交易日清單來自 TaiwanFuturesDaily（一般交易時段）；最近 7 天的日期不抓（資料可能還沒發布完）。
- 正式抓之前先試抓最早與最近各一個交易日：欄位、時間格式或根數不對就立刻停下並印出欄位名，不會空跑一小時。
- 校驗不過（缺漏或不足 280 根的日子超過 1%、不是從 2011-01 開始、最高最低價對不上日資料、和既有逐筆回補對不上或沒得對）就不產生合併檔。
- token 只放在 Authorization 標頭；錯誤訊息只印類型與日期。
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import backfill_market_data as bf  # noqa: E402  共用連線（token 走標頭、重試）與分段

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "backfill"
CACHE = OUT / "kbar_cache"
DAILY = OUT / "mtx_daily_long.parquet"
FILE = OUT / "mtx_kbar_day.parquet"
OKFILE = OUT / "kbar_fetch_ok.json"
START = dt.date(2011, 1, 3)
DAY_START, DAY_END = "08:45", "13:45"
COLS = ["date", "hm", "contract", "open", "high", "low", "close", "volume"]
MATCH_MIN = 0.98            # 校驗：和日資料／既有回補資料的吻合比例下限
MISS_MAX = 0.01             # 校驗：整天沒有分 K 或不足 280 根的交易日比例上限
OLD_MIN_ROWS = 1000         # 校驗：和既有逐筆回補至少要有這麼多根重疊
GAP_MAX = 20                # 交易日清單裡相鄰兩天最多隔幾個日曆天（超過代表日資料有一段沒抓到）
FIRST_BY = "2011-01-31"     # 校驗：第一個有分 K 的日子不能晚於這天
RECENT_DAYS = 7             # 最近幾天的日期不抓
PROBE_MIN = 280             # 試抓的那一天至少要有這麼多根（08:45～13:44）
EMPTY_RUN_MAX = 5           # 連續這麼多個交易日抓不到分 K 就停
MONTH_RE = re.compile(r"^\d{6}$")


def norm_hm(x) -> str:
    """把各種時間寫法（08:45:00、8:45、084500、2024-01-02 08:45:00）轉成 HH:MM；認不得就停。"""
    t = str(x).strip().replace("T", " ").split(" ")[-1]
    m = re.match(r"^(\d{1,2}):(\d{2})", t)
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    if re.fullmatch(r"\d{5,6}(\.0+)?", t):
        z = t.split(".")[0].zfill(6)
        return f"{z[:2]}:{z[2:4]}"
    raise ValueError(f"認不得的時間格式（長度 {len(t)}），停止")


def kbar_day(rows: list, d: str) -> pd.DataFrame:
    """把一天的 TaiwanFuturesKBar 回傳整理成近月日盤 1 分 K。沒有可用資料回空表。"""
    if not rows:
        return pd.DataFrame(columns=COLS)
    df = pd.DataFrame(rows)
    need = {"contract_date", "open", "high", "low", "close", "volume"}
    if not need <= set(df.columns) or not ({"minute"} <= set(df.columns) or "date" in df.columns):
        raise ValueError(f"{d} 的分 K 欄位和預期不同（實際欄位：{sorted(map(str, df.columns))}），停止")
    if "futures_id" in df.columns:            # 有商品欄就只留小台
        df = df[df["futures_id"].astype(str).str.strip() == "MTX"]
        if df.empty:
            return pd.DataFrame(columns=COLS)
    if "minute" in df.columns:
        hm = df["minute"].map(norm_hm)
    else:                                     # 沒有 minute 欄時，時間必須在 date 欄裡
        raw = df["date"].astype(str)
        if (raw.str.len() < 16).any():
            raise ValueError(f"{d} 的分 K 沒有時間欄，停止")
        hm = raw.map(norm_hm)
    df = df.assign(hm=hm, contract=df["contract_date"].astype(str).str.strip().str.replace(r"\.0+$", "", regex=True))
    if "date" in df.columns:                  # 有日期欄就只留當天（夜盤跨日的列不要）
        df = df[df["date"].astype(str).str.slice(0, 10) == d]
        if df.empty:
            return pd.DataFrame(columns=COLS)
    df = df[df["contract"].map(lambda c: bool(MONTH_RE.match(c))) & (df.hm >= DAY_START) & (df.hm <= DAY_END)]
    if df.empty:
        return pd.DataFrame(columns=COLS)
    for c in ("open", "high", "low", "close", "volume"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna(subset=["open", "high", "low", "close"])
    vol = df.groupby("contract")["volume"].sum()
    near = vol.sort_index().idxmax()          # 量相同時取月份較近的
    g = df[df.contract == near].copy()
    if g.duplicated("hm").any():
        raise ValueError(f"{d} 同一分鐘有重複的 K 棒，停止")
    g["date"] = d
    return g.sort_values("hm")[COLS].reset_index(drop=True)


def fetch_daily(token, end: dt.date, getter=None) -> pd.DataFrame:
    rows = []
    for s, e in bf.chunks(START, end, 180):
        rows += bf.api_get(dict(dataset="TaiwanFuturesDaily", data_id="MTX", start_date=str(s), end_date=str(e)), token, getter=getter)
    return pd.DataFrame(rows)


def trading_days(daily: pd.DataFrame) -> list[str]:
    """有一般交易時段（日盤）資料的日期。"""
    if not len(daily):
        return []
    if "trading_session" in daily.columns:
        daily = daily[daily["trading_session"] == "position"]
    return sorted(daily["date"].astype(str).str.slice(0, 10).unique())


WAITS = (600, 600, 900)      # 連續失敗（多半是每小時用量上限）時，等這麼多秒再試；都不行才停


def get_patient(params: dict, token, getter=None, pause=time.sleep) -> list:
    for w in (*WAITS, None):
        try:
            return bf.api_get(params, token, getter=getter)
        except RuntimeError:
            if w is None:
                raise
            print(f"  連續失敗，等 {w // 60} 分鐘後再試（上面印的回應碼若是 402，就是碰到每小時用量上限）", flush=True)
            pause(w)


def progress(tdays: list[str]) -> tuple[int, int]:
    done = sum((CACHE / f"{d}.parquet").exists() for d in tdays)
    return done, len(tdays)


def write_cache(b: pd.DataFrame, f: Path):
    tmp = f.with_suffix(".tmp")
    b.to_parquet(tmp)
    tmp.replace(f)                            # 先寫暫存檔再改名，中途被砍不會留下壞檔


def old_enough(d: str, today: dt.date) -> bool:
    return (today - dt.date.fromisoformat(d)).days > RECENT_DAYS


def old_match(bars: pd.DataFrame, old: pd.DataFrame | None) -> tuple[float, int]:
    """和既有逐筆回補（日盤）比同日、同分鐘、同合約的最高與最低價。回傳（相同比例，重疊根數）。
    比高低價而不比收盤：同一秒有多筆成交時，逐筆回補的分鐘收盤不保證是最後一筆，高低價不受影響；時間標籤錯位一樣抓得到。"""
    if old is None or not len(old) or not len(bars):
        return float("nan"), 0
    o = old[old.session == "day"].copy()
    o["date"] = pd.to_datetime(o["trade_date"]).dt.strftime("%Y-%m-%d")
    o["hm"] = pd.to_datetime(o["ts"]).dt.strftime("%H:%M")
    keys = ["date", "hm"] + (["contract"] if "contract" in o.columns else [])
    if "contract" in o.columns:
        o["contract"] = o["contract"].astype(str).str.strip()
    j = bars.merge(o[keys + ["high", "low"]], on=keys, how="inner", suffixes=("", "_old"))
    if not len(j):
        return float("nan"), 0
    return float(((j.high == j.high_old) & (j.low == j.low_old)).mean()), int(len(j))


def load_old() -> pd.DataFrame | None:
    return pd.read_parquet(OUT / "mtx_bars.parquet") if (OUT / "mtx_bars.parquet").exists() else None


def probe(token, days: list[str], getter=None, old: pd.DataFrame | None = None) -> None:
    """正式抓之前先試抓最早與最近各一個交易日；不對就立刻停下（只試 2 次，不久等）。
    最近那一天若在既有逐筆回補裡，順便比一次高低價，時間標籤不對馬上知道。"""
    for d in dict.fromkeys([days[0], days[-1]]):
        try:
            rows = bf.api_get(dict(dataset="TaiwanFuturesKBar", data_id="MTX", start_date=d), token, tries=2, getter=getter)
        except RuntimeError:
            sys.exit(f"試抓 {d} 的分 K 失敗（回應碼見上一行）：這個資料集可能不存在、參數不合或暫時連不上；請把這幾行貼回來")
        cols = sorted(map(str, rows[0].keys())) if rows else []
        sample = {k: str(rows[0].get(k))[:25] for k in ("date", "minute", "contract_date", "futures_id") if k in rows[0]} if rows else {}
        print(f"試抓 {d}：回傳 {len(rows)} 列、欄位 {cols}、第一列 {sample}", flush=True)
        b = kbar_day(rows, d)
        n = int((b.hm <= "13:44").sum()) if len(b) else 0
        print(f"試抓 {d}：整理後日盤 {n} 根", flush=True)
        if n < PROBE_MIN:
            sys.exit(f"試抓 {d} 只整理出 {n} 根（應該約 300 根），停止；請把上面幾行貼回來")
        same, k = old_match(b, old)
        if k >= 200:
            print(f"試抓 {d}：和既有逐筆回補同一分鐘最高最低價相同的比例 {same * 100:.1f}%（{k} 根）", flush=True)
            if same < MATCH_MIN:
                sys.exit(f"試抓 {d} 和既有逐筆回補對不上（門檻 {MATCH_MIN * 100:.0f}%），停止；請把上面幾行貼回來")


def fetch(getter=None, sleep: float = 0.35, today: dt.date | None = None, pause=time.sleep) -> list[str]:
    token = bf.load_token()
    today = today or dt.date.today()
    CACHE.mkdir(parents=True, exist_ok=True)
    daily = fetch_daily(token, today, getter)
    if daily.empty:
        sys.exit("抓不到 TaiwanFuturesDaily，停止")
    daily.to_parquet(DAILY)
    tdays = [d for d in trading_days(daily) if old_enough(d, today)]
    if not tdays:
        sys.exit("沒有可抓的交易日，停止")
    gaps = [(a, b) for a, b in zip(tdays, tdays[1:]) if (dt.date.fromisoformat(b) - dt.date.fromisoformat(a)).days > GAP_MAX]
    if gaps:
        sys.exit(f"交易日清單在 {gaps[0][0]}～{gaps[0][1]} 之間斷了超過 {GAP_MAX} 天（日資料可能有一段沒抓到），停止；重跑一次，還是一樣就把這一行貼回來")
    print(f"交易日 {len(tdays)} 天（{tdays[0]}～{tdays[-1]}）；已有快取 {progress(tdays)[0]} 天", flush=True)
    probe(token, tdays, getter, load_old())
    empty_run = 0
    for i, d in enumerate(tdays):
        f = CACHE / f"{d}.parquet"
        if f.exists():
            empty_run = 0                     # 只有「這次連續抓不到」才停；中間隔著已抓到的日子就重算
            continue
        rows = get_patient(dict(dataset="TaiwanFuturesKBar", data_id="MTX", start_date=d), token, getter, pause)
        b = kbar_day(rows, d)
        if len(b):
            write_cache(b, f)
            empty_run = 0
        else:                                 # 抓不到就不寫快取（重跑會再試），校驗時算缺漏
            empty_run += 1
            print(f"  [warn] {d} 沒有分 K（回傳 {len(rows)} 列）", flush=True)
            if empty_run >= EMPTY_RUN_MAX:
                sys.exit(f"連續 {EMPTY_RUN_MAX} 個交易日沒有分 K，停止；請把上面幾行貼回來")
        if i % 50 == 0:
            print(f"  分 K {d}（{i + 1}/{len(tdays)}）", flush=True)
        time.sleep(sleep)
    return tdays


def consolidate(tdays: list[str]) -> pd.DataFrame:
    frames = []
    for d in tdays:
        f = CACHE / f"{d}.parquet"
        if f.exists():
            try:
                b = pd.read_parquet(f)
            except Exception:  # noqa: BLE001  壞掉的快取檔：刪掉，當成沒抓到（校驗會算缺漏，重跑會再抓）
                print(f"  [warn] {d} 的快取檔讀不了，已刪除", flush=True)
                f.unlink()
                continue
            if len(b):
                frames.append(b)
    allb = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=COLS)
    return allb


def validate(bars: pd.DataFrame, daily: pd.DataFrame, old: pd.DataFrame | None = None, tdays: list[str] | None = None) -> tuple[bool, list[str], dict]:
    """四項都過才算通過：缺漏與短日、起始日、和日資料（最高最低價）、和既有逐筆回補（同分鐘最高最低價）。回傳（是否通過，說明，數字）。
    tdays＝應該要有分 K 的交易日（預設＝日資料裡的全部交易日）。"""
    L, info, ok = [], {}, True
    if bars.empty:
        return False, ["✗ 沒有任何分 K"], info
    tdays = trading_days(daily) if tdays is None else tdays
    cnt = bars[bars.hm <= "13:44"].groupby("date").size()
    miss = sorted(set(tdays) - set(cnt.index))
    info["days"], info["trading_days"], info["missing_days"] = int(len(cnt)), len(tdays), len(miss)
    info["short_days"] = int((cnt < 280).sum())
    info["first"], info["last"] = str(cnt.index.min()), str(cnt.index.max())
    short = sorted(cnt.index[cnt < 280])
    good = len(miss) + len(short) <= MISS_MAX * max(len(tdays), 1)
    ok &= good
    L.append(f"{'✓' if good else '✗'} 有分 K 的交易日 {len(cnt)}／{len(tdays)} 天（{info['first']}～{info['last']}）；"
             f"整天沒有資料 {len(miss)} 天{'（例如 ' + '、'.join(miss[:5]) + '）' if miss else ''}、"
             f"少於 280 根 {len(short)} 天{'（例如 ' + '、'.join(short[:5]) + '）' if short else ''}，"
             f"合計上限 {MISS_MAX * 100:.0f}%；每日根數中位數 {int(cnt.median())}")
    good = info["first"] <= FIRST_BY
    ok &= good
    L.append(f"{'✓' if good else '✗'} 第一個有分 K 的日子 {info['first']}（不能晚於 {FIRST_BY}）")
    # 和日資料對照（同合約、一般交易時段）
    dd = daily.copy()
    dd["date"] = dd["date"].astype(str).str.slice(0, 10)
    dd["contract"] = dd["contract_date"].astype(str).str.strip()
    if "trading_session" in dd.columns:
        dd = dd[dd["trading_session"] == "position"]
    agg = bars.groupby(["date", "contract"]).agg(h=("high", "max"), l=("low", "min"), v=("volume", "sum")).reset_index()
    m = agg.merge(dd[["date", "contract", "max", "min", "volume"]], on=["date", "contract"], how="inner")
    if len(m) < 0.9 * len(agg):
        ok = False
        L.append(f"✗ 只有 {len(m)}／{len(agg)} 天在日資料找得到同一個合約")
    else:
        hl = float(((m.h == m["max"].astype(float)) & (m.l == m["min"].astype(float))).mean())
        vr = float((m.v / m["volume"].astype(float).replace(0, float("nan"))).median())
        info["hl_match"], info["vol_ratio"] = hl, vr
        good = hl >= MATCH_MIN
        ok &= good
        L.append(f"{'✓' if good else '✗'} 分 K 的當日最高最低價和日資料相同的比例 {hl * 100:.1f}%（門檻 {MATCH_MIN * 100:.0f}%）；"
                 f"分 K 量合計÷日資料量的中位數 {vr:.2f}")
    # 和既有逐筆回補（2023-08 之後）對照。沒得對或重疊太少也算不過（時間標籤整體錯位只有這項抓得到）。
    same, k = old_match(bars, old)
    info["old_rows"] = k
    if k >= OLD_MIN_ROWS:
        info["old_match"] = same
        good = same >= MATCH_MIN
        ok &= good
        L.append(f"{'✓' if good else '✗'} 和既有逐筆回補資料同一分鐘最高最低價相同的比例 {same * 100:.1f}%（{k} 根，門檻 {MATCH_MIN * 100:.0f}%）")
    else:
        ok = False
        L.append(f"✗ 找不到既有的逐筆回補資料（data/backfill/mtx_bars.parquet）或重疊不到 {OLD_MIN_ROWS} 根（實際 {k} 根），無法確認分 K 的時間標籤")
    return bool(ok), L, info


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "status":
        if not DAILY.exists():
            sys.exit("還沒開始抓")
        done, total = progress([d for d in trading_days(pd.read_parquet(DAILY)) if old_enough(d, dt.date.today())])
        print(f"已抓 {done}／{total} 天；{'校驗已通過' if OKFILE.exists() else '尚未完成校驗'}")
        return
    OKFILE.unlink(missing_ok=True)
    FILE.unlink(missing_ok=True)              # 舊的合併檔一併拿掉，校驗通過才重寫
    try:
        tdays = fetch()
    except PermissionError as e:
        sys.exit(f"{e}：TaiwanFuturesKBar 需要 sponsor 權限，請把這一行貼回來")
    except RuntimeError as e:
        sys.exit(f"{e}；已抓的部分都留著，重跑同一行指令會接著抓")
    except ValueError as e:
        sys.exit(f"{e}；請把這一行貼回來")
    bars = consolidate(tdays)
    ok, lines, info = validate(bars, pd.read_parquet(DAILY), load_old(), tdays)
    print("\n".join(lines))
    if not ok:
        sys.exit("校驗沒過，不寫合併檔；請把上面幾行貼回來")
    bars.to_parquet(FILE)
    OKFILE.write_text(json.dumps(dict(info, rows=int(len(bars)), finished=dt.datetime.now().isoformat(timespec="seconds")),
                                 ensure_ascii=False, indent=1))
    print(f"完成：{len(bars)} 根，已寫入 {FILE}")


if __name__ == "__main__":
    main()
