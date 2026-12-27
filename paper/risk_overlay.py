"""v3-SL 風控疊加紀錄（規格 risk-overlay-spec.md，凍結）。

從既有帳冊（紙上帳或前推帳）事後算出週停損、回落減半、停機線的疊加帳。
只讀 CSV、寫 CSV／md；不連網、不下單、不連券商，也不改輸入帳冊。

用法：
  python3 paper/risk_overlay.py --ledger paper/paper_ledger.csv --start 2026-12-21 --out-dir paper
  python3 paper/risk_overlay.py --ledger walkforward/ledger.csv --start 2026-09-07 --out-dir /tmp/ro
"""
import argparse
import csv
import datetime as dt
import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = HERE / "risk-overlay-spec.md"
HALT = 0.071
WEEK_STOP = -0.010
HALF_DD = 0.030
DAILY_CAP = -0.010
BASE_UNITS = 2
NTD_PER_PT = 10  # 微台每點 10 元
EPS = 1e-12


def check_spec():
    want = (HERE / "risk-overlay-spec.sha256").read_text().split()[0]
    got = hashlib.sha256(SPEC.read_bytes()).hexdigest()
    if want != got:
        sys.exit("risk-overlay-spec.md 的 sha256 與凍結值不符，停止")


def _num(x):
    try:
        return float(x) if x not in (None, "") else None
    except ValueError:
        return None


def load_rows(path: Path, start: str):
    out = []
    for r in csv.DictReader(open(path, newline="")):
        if r["date"] < start:
            continue
        px = _num(r.get("entry_px"))
        if px:
            c3 = _num(r.get("pnl_cost3"))
            sim = _num(r.get("pnl_sim"))
            if c3 is None and sim is None:
                sys.exit(f"{r['date']} 有進場價但沒有損益，停止")
            pts = c3 if c3 is not None else sim - 3.0
            out.append(dict(date=r["date"], traded=True, pts=pts, r=pts / px))
        else:
            out.append(dict(date=r["date"], traded=False, pts=0.0, r=0.0))
    out.sort(key=lambda x: x["date"])
    dates = [x["date"] for x in out]
    if len(dates) != len(set(dates)):
        sys.exit("帳冊有重複日期，停止")
    return out


class Overlay:
    """一個版本的疊加狀態機。restore='below' 為 A 版，'peak' 為 B 版。"""

    def __init__(self, restore: str):
        self.restore = restore
        self.eq = self.peak = 0.0
        self.halted = False
        self.half = False
        self.week = None
        self.week_acc = 0.0
        self.mdd = 0.0
        self.week_stops = set()
        self.half_days = 0
        self.ntd = 0.0

    def is_halted(self):
        return self.halted or (self.peak - self.eq) >= HALT - EPS

    def step(self, row):
        y, w, _ = dt.date.fromisoformat(row["date"]).isocalendar()
        wk = (y, w)
        if wk != self.week:
            self.week, self.week_acc = wk, 0.0
        dd = self.peak - self.eq
        flags = []
        if self.halted or dd >= HALT - EPS:
            self.halted = True
            u = 0
            flags.append("halted")
        elif self.week_acc <= WEEK_STOP + EPS:
            u = 0
            flags.append("week_stop")
        else:
            if self.restore == "below":
                self.half = dd >= HALF_DD - EPS
            else:
                if dd >= HALF_DD - EPS:
                    self.half = True
                elif dd <= EPS:
                    self.half = False
            u = 1 if self.half else BASE_UNITS
            if self.half:
                flags.append("half")
                if row["traded"]:
                    self.half_days += 1
        c = row["r"] * u / BASE_UNITS if row["traded"] else 0.0
        self.eq += c
        self.week_acc += c
        if self.week_acc <= WEEK_STOP + EPS:
            self.week_stops.add(wk)  # 當週已實現 ≤ −1% 就算一週（含週五才跨線）
        self.peak = max(self.peak, self.eq)
        self.mdd = min(self.mdd, self.eq - self.peak)
        ntd = row["pts"] * NTD_PER_PT * u if row["traded"] else 0.0
        self.ntd += ntd
        return dict(units=u if row["traded"] else 0, flags=";".join(flags),
                    cum=self.eq, dd=self.eq - self.peak, ntd=ntd)


def run(rows):
    a, b = Overlay("below"), Overlay("peak")
    base = peak = mdd = base_ntd = 0.0
    out = []
    for row in rows:
        base += row["r"]
        base_ntd += row["pts"] * NTD_PER_PT * BASE_UNITS if row["traded"] else 0.0
        peak = max(peak, base)
        mdd = min(mdd, base - peak)
        ra, rb = a.step(row), b.step(row)
        flags = []
        if row["traded"] and row["r"] <= DAILY_CAP + EPS:
            flags.append("daily_cap_breach")
        rec = dict(date=row["date"], traded=int(row["traded"]), r=round(row["r"], 6),
                   base_cum=round(base, 6), base_dd=round(base - peak, 6))
        for tag, res in (("A", ra), ("B", rb)):
            f = ";".join(x for x in [res["flags"]] + flags if x)
            rec.update({f"units_{tag}": res["units"], f"flags_{tag}": f,
                        f"cum_{tag}": round(res["cum"], 6), f"dd_{tag}": round(res["dd"], 6),
                        f"ntd_{tag}": round(res["ntd"], 1)})
        out.append(rec)
    return out, dict(base_cum=base, base_mdd=mdd, base_ntd=base_ntd), a, b


def write(out, base, a, b, out_dir: Path, ledger: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    cols = ["date", "traded", "r", "base_cum", "base_dd"] + [
        f"{k}_{t}" for t in ("A", "B") for k in ("units", "flags", "cum", "dd", "ntd")]
    with open(out_dir / "risk_overlay.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(out)
    n = sum(r["traded"] for r in out)
    pct = lambda x: f"{x * 100:+.2f}%"
    lines = [
        "# v3-SL 風控疊加紀錄（只記錄，不下單）",
        "",
        f"- 帳冊：{ledger.name}；期間：{out[0]['date'] if out else '—'} ～ {out[-1]['date'] if out else '—'}；交易 {n} 筆",
        "- 成本口徑：每筆來回 5 點；報酬為佔指數比例，基準 2 口微台",
        "",
        "| 版本 | 累計報酬 | 最大回落 | 週停損觸發週數 | 減半交易日 | 停機線 | 累計新台幣（微台） |",
        "| --- | --- | --- | --- | --- | --- | --- |",
        f"| 原版（恆 2 口） | {pct(base['base_cum'])} | {pct(base['base_mdd'])} | — | — | — | {base['base_ntd']:,.0f} |",
    ]
    for tag, o, name in (("A", a, "A 版（回落 <3% 恢復）"), ("B", b, "B 版（回到高點才恢復）")):
        lines.append(f"| {name} | {pct(o.eq)} | {pct(o.mdd)} | {len(o.week_stops)} | {o.half_days} | "
                     f"{'已觸發' if o.is_halted() else '未觸發'} | {o.ntd:,.0f} |")
    lines += ["", "units 欄＝當天實際下的口數（空手日為 0，flags 仍顯示當時的風控狀態）。", "", "規格：paper/risk-overlay-spec.md。模擬研究紀錄，非投資建議。", ""]
    (out_dir / "risk_overlay_summary.md").write_text("\n".join(lines))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ledger", default=str(HERE / "paper_ledger.csv"))
    ap.add_argument("--start", default="2026-12-21")
    ap.add_argument("--out-dir", default=str(HERE))
    a = ap.parse_args(argv)
    try:
        dt.date.fromisoformat(a.start)
    except ValueError:
        sys.exit("--start 要寫成 YYYY-MM-DD")
    if len(a.start) != 10:
        sys.exit("--start 要寫成 YYYY-MM-DD")
    check_spec()
    ledger = Path(a.ledger)
    if not ledger.exists():
        sys.exit(f"找不到帳冊 {ledger}（紙上執行器還沒記過帳？）")
    rows = load_rows(ledger, a.start)
    out, base, oa, ob = run(rows)
    write(out, base, oa, ob, Path(a.out_dir), ledger)
    print((Path(a.out_dir) / "risk_overlay_summary.md").read_text())


if __name__ == "__main__":
    main()
