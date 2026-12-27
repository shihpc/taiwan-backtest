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

check("停機線：最後一天才跨線，摘要也算觸發", ro.run(rows(spec3[:14]))[2].is_halted())

# 3b. 優先順序與週停損累計含減半口數
mon = [(_dt.date(2026, 1, 5) + _dt.timedelta(weeks=i)) for i in range(5)]
spec4 = [(d.isoformat(), -0.0079) for d in mon[:4]]  # dd 3.16% → 第 5 週起減半
w5 = mon[4]
spec4 += [((w5 + _dt.timedelta(days=k)).isoformat(), -0.008) for k in range(4)]
out, _, a, b = ro.run(rows(spec4))
# 第 5 週半口每筆 -0.4%：-0.4、-0.8、-1.2 → 第 4 天週停損（減半口數也計入週累計）
check("週停損累計含減半口數", out[5]["units_A"] == 1 and out[6]["units_A"] == 1 and out[7]["units_A"] == 0
      and "week_stop" in out[7]["flags_A"] and "half" not in out[7]["flags_A"])
check("週停損觸發週數：跨線那週算一週", len(a.week_stops) == 1)
spec5 = [("2026-01-05", -0.004), ("2026-01-09", -0.007)]  # 週五才跨線，之後沒有交易
check("週停損觸發週數：週五跨線也算", len(ro.run(rows(spec5))[2].week_stops) == 1)

# 3c. B 版回到高點後恢復、ISO 跨年週
spec6 = [("2026-03-02", 0.01), ("2026-03-09", -0.0079), ("2026-03-16", -0.0079), ("2026-03-23", -0.0079),
         ("2026-03-30", -0.0079), ("2026-04-06", 0.08), ("2026-04-13", 0.001)]
out, _, a, b = ro.run(rows(spec6))
check("B 版回到高點後恢復 2 口", out[5]["units_B"] == 1 and out[6]["units_B"] == 2)
spec7 = [("2026-12-30", -0.006), ("2027-01-01", -0.006), ("2027-01-04", 0.003)]
out, _, a, b = ro.run(rows(spec7))
check("ISO 跨年同一週合併計算、下週恢復", "week_stop" not in out[1]["flags_A"] and out[2]["units_A"] == 2
      and len(a.week_stops) == 1)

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
    # 重複日期、缺損益、日期格式要停下
    p3 = Path(t) / "dup.csv"
    p3.write_text("date,entry_px,pnl_sim\n2026-12-21,40000,10\n2026-12-21,40000,10\n")
    r3 = subprocess.run([sys.executable, str(HERE / "risk_overlay.py"), "--ledger", str(p3), "--start", "2026-12-01",
                         "--out-dir", t], capture_output=True, text=True)
    check("重複日期停下", r3.returncode != 0 and "重複" in r3.stderr)
    p4 = Path(t) / "nopnl.csv"
    p4.write_text("date,entry_px,pnl_sim\n2026-12-21,40000,\n")
    r4 = subprocess.run([sys.executable, str(HERE / "risk_overlay.py"), "--ledger", str(p4), "--start", "2026-12-01",
                         "--out-dir", t], capture_output=True, text=True)
    check("有進場價缺損益停下", r4.returncode != 0)
    r5 = subprocess.run([sys.executable, str(HERE / "risk_overlay.py"), "--ledger", str(p2), "--start", "2026-9-7",
                         "--out-dir", t], capture_output=True, text=True)
    check("--start 格式錯誤停下", r5.returncode != 0)

# 7. 規格雜湊與沒有下單碼
check("規格 sha256 符合", ro.hashlib.sha256(ro.SPEC.read_bytes()).hexdigest()
      == (HERE / "risk-overlay-spec.sha256").read_text().split()[0])
src = (HERE / "risk_overlay.py").read_text().lower()
check("程式裡沒有網路或下單碼", not any(k in src for k in ("import requests", "urllib", "socket", "place_order",
                                                    "fubon", "sinopac", "shioaji")))

print(f"\n{'全部通過' if not FAILS else f'{len(FAILS)} 項失敗'}")
sys.exit(1 if FAILS else 0)
