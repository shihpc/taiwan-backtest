"""risk_overlay.py 離線測試（合成帳冊，不連網）。用法：python3 paper/test_risk_overlay.py"""
import csv
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import risk_overlay as ro  # noqa: E402

FAILS = []


def check(name, cond):
    print(("ok  " if cond else "FAIL") + "  " + name)
    if not cond:
        FAILS.append(name)


def rows(spec):
    """spec: [(date, r)]；r=None 為空手日。entry_px 固定 10000，pts = r*10000。"""
    out = []
    for d, r in spec:
        if r is None:
            out.append(dict(date=d, traded=False, pts=0.0, r=0.0))
        else:
            out.append(dict(date=d, traded=True, pts=r * 10000, r=r))
    return out


# 1. 週停損：同週兩次 -0.79% 後第三天停，下週恢復
out, _, a, b = ro.run(rows([("2026-12-21", -0.0079), ("2026-12-22", -0.0079), ("2026-12-23", 0.005),
                            ("2026-12-28", 0.004)]))
check("週停損：第三天 0 口", out[2]["units_A"] == 0 and "week_stop" in out[2]["flags_A"])
check("週停損：下週恢復 2 口", out[3]["units_A"] == 2)
check("週停損：被擋那天不計損益", abs(out[2]["cum_A"] - out[1]["cum_A"]) < 1e-12)

# 2. 回落減半：A 版回落 <3% 就恢復，B 版要回到高點
spec = [("2026-01-05", 0.01), ("2026-01-12", -0.0079), ("2026-01-19", -0.0079), ("2026-01-26", -0.0079),
        ("2026-02-02", -0.0079), ("2026-02-09", 0.004), ("2026-02-16", 0.006), ("2026-02-23", 0.006)]
out, _, a, b = ro.run(rows(spec))
# 每週一筆，週停損不觸發；第 5 筆後 dd=3.16% → 第 6 筆兩版都減半，第 5 筆仍 2 口
check("減半：dd 2.37% 時仍 2 口", out[4]["units_A"] == 2)
check("減半：dd≥3% 次日 1 口（A）", out[5]["units_A"] == 1 and "half" in out[5]["flags_A"])
check("減半：dd≥3% 次日 1 口（B）", out[5]["units_B"] == 1)
# A：第 5 筆 1 口 -0.395% → dd 3.555%，第 6 筆仍半；第 6 筆 +0.2% → dd 3.355% 仍半；第 7 筆 +0.3% → dd 3.055% 仍半
# 換一組更直接的恢復測試
spec2 = [("2026-03-02", 0.01), ("2026-03-09", -0.0079), ("2026-03-16", -0.0079), ("2026-03-23", -0.0079),
         ("2026-03-30", -0.0079), ("2026-04-06", 0.02), ("2026-04-13", 0.001), ("2026-04-20", 0.001)]
out, _, a, b = ro.run(rows(spec2))
# 第 5 筆後 dd = 3.16%+0.395% = 3.555%；第 6 筆 1 口 +1% → dd 2.555% → 第 7 筆 A 恢復 2 口、B 仍 1 口
check("恢復：A 版回落 <3% 恢復 2 口", out[6]["units_A"] == 2)
check("恢復：B 版未回高點仍 1 口", out[6]["units_B"] == 1)

# 3. 停機線：回落 ≥7.1% 後全停
import datetime as _dt
mondays = [(_dt.date(2026, 1, 5) + _dt.timedelta(weeks=i)).isoformat() for i in range(18)]
spec3 = [(d, -0.0079) for d in mondays[:15]] + [(d, 0.01) for d in mondays[15:]]
# 每週一筆：4 筆全口數到 3.16%，之後半口每筆 0.395%，第 14 筆後 dd 7.11% → 第 15 筆起全停
out, _, a, b = ro.run(rows(spec3))
check("停機線：A 版觸發", a.halted)
check("停機線：觸發後 0 口且標 halted", out[-1]["units_A"] == 0 and "halted" in out[-1]["flags_A"])
check("停機線：觸發前一筆回落 ≥7.1%、之前未觸發", out[13]["dd_A"] <= -0.071 and out[13]["units_A"] == 1 and out[14]["units_A"] == 0)
check("停機線：觸發後回升也不恢復", out[-1]["cum_A"] == out[13]["cum_A"])

# 4. 空手日、單日上限
out, base, a, b = ro.run(rows([("2026-12-21", None), ("2026-12-22", -0.012)]))
check("空手日 0 口、不計損益", out[0]["units_A"] == 0 and out[0]["cum_A"] == 0)
check("單日上限：r≤-1% 標 daily_cap_breach", "daily_cap_breach" in out[1]["flags_A"])

# 5. 成本口徑：有 pnl_cost3 用它，沒有用 pnl_sim-3
with tempfile.TemporaryDirectory() as t:
    p1 = Path(t) / "paper.csv"
    with open(p1, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "entry_px", "pnl_sim", "pnl_cost3"])
        w.writerow(["2026-12-21", "40000", "100", "97"])
        w.writerow(["2026-12-22", "", "0", "0"])
    p2 = Path(t) / "wf.csv"
    with open(p2, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "entry_px", "pnl_sim"])
        w.writerow(["2026-09-01", "40000", "100"])
        w.writerow(["2026-12-21", "40000", "100"])
    r1 = ro.load_rows(p1, "2026-12-21")
    r2 = ro.load_rows(p2, "2026-12-21")
    check("成本：紙上帳用 pnl_cost3", r1[0]["pts"] == 97 and not r1[1]["traded"])
    check("成本：前推帳用 pnl_sim-3，起算日前忽略", len(r2) == 1 and r2[0]["pts"] == 97)
    # 6. 端到端：CLI 寫出兩個檔、不改輸入
    before = p2.read_bytes()
    res = subprocess.run([sys.executable, str(HERE / "risk_overlay.py"), "--ledger", str(p2),
                          "--start", "2026-09-01", "--out-dir", t], capture_output=True, text=True)
    check("CLI 成功", res.returncode == 0)
    check("輸出兩個檔", (Path(t) / "risk_overlay.csv").exists() and (Path(t) / "risk_overlay_summary.md").exists())
    check("輸入帳冊未被改動", p2.read_bytes() == before)
    check("新台幣換算：兩筆 97 點 × 10 元 × 2 口", "3,880" in (Path(t) / "risk_overlay_summary.md").read_text())

# 7. 規格雜湊與沒有下單碼
check("規格 sha256 符合", ro.hashlib.sha256(ro.SPEC.read_bytes()).hexdigest()
      == (HERE / "risk-overlay-spec.sha256").read_text().split()[0])
src = (HERE / "risk_overlay.py").read_text().lower()
check("程式裡沒有網路或下單碼", not any(k in src for k in ("import requests", "urllib", "socket", "place_order",
                                                    "fubon", "sinopac", "shioaji")))

print(f"\n{'全部通過' if not FAILS else f'{len(FAILS)} 項失敗'}")
sys.exit(1 if FAILS else 0)
