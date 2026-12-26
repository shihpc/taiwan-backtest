# 暫時驗證用（合併前移除）：以改版後的 simulate_day 重算每一列已落帳資料並比對, 不寫檔。
import csv, datetime as dt, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import walkforward_daily as wd, shadow_daily as sd
cache = {}
raw = wd.api_get
def api(p):
    k = tuple(sorted(p.items()))
    if k not in cache: cache[k] = raw(p)
    return cache[k]
wd.api_get = sd.api_get = api
rd = lambda p: {r["date"]: r for r in csv.DictReader(open(p, newline=""))}
off, sh = rd(wd.LEDGER), {k: rd(p) for k, p in sd.LEDGERS.items()}
def cmp(tag, d, row, old):
    new = [str(x) for x in row[:-1]] + [str(round(row[-1], 1))]
    o = [old[c] for c in wd.COLS[:-1]]
    same = new == o
    print(("SAME " if same else "DIFF ") + tag, d, "" if same else f"old={o} new={new}", flush=True)
    return same
n = bad = 0
for d in sorted(off):
    cache.clear()
    try:
        r = wd.simulate_day(dt.date.fromisoformat(d), past=True)
        n += 1; bad += not (r and cmp("ledger", d, r, off[d]))
        ks = [k for k in sh if d in sh[k]]
        if ks:
            for k, row in sd.simulate_day(dt.date.fromisoformat(d), ks, past=True).items():
                n += 1; bad += not cmp("shadow" + k, d, row, sh[k][d])
    except (Exception, SystemExit) as e:
        bad += 1; print("ERR", d, type(e).__name__, flush=True)
print(f"REPLAY rows={n} diff_or_err={bad}")
