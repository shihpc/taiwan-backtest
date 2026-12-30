"""obs_shadow.py 的離線測試：假的 FinMind、暫存資料夾，不連網。
    python3 paper/test_obs_shadow.py
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import obs_shadow as o  # noqa: E402

TPE = o.TPE
SEED = o.load_seed()
SEED_END = max(SEED)

# 原研究（/mnt/project-files/ma-cross-swing，2026-12-30）的交易清單：交叉日、進場日、出場日、原因
REF_L = [('2005-10-21', '2005-11-24', '2006-03-22', '跌破季線2%'), ('2006-07-28', '2006-08-31', '2007-03-02', '到期'),
         ('2007-12-19', '2008-02-29', '2008-06-03', '跌破季線2%'), ('2008-07-17', '2009-02-16', '2009-08-05', '到期'),
         ('2010-04-19', '2010-04-26', '2010-05-06', '跌破季線2%'), ('2010-05-26', '2010-07-29', '2011-01-14', '到期'),
         ('2011-05-09', '2011-05-10', '2011-06-16', '跌破季線2%'), ('2011-08-05', '2011-11-02', '2011-11-18', '跌破季線2%'),
         ('2012-06-12', '2012-08-09', '2012-10-23', '跌破季線2%'), ('2012-12-27', '2012-12-28', '2013-06-20', '跌破季線2%'),
         ('2013-08-26', '2013-09-05', '2014-03-06', '到期'), ('2013-10-14', '2013-10-15', '2014-04-14', '到期'),
         ('2014-10-20', '2014-12-22', '2015-06-04', '跌破季線2%'), ('2015-07-14', '2015-10-22', '2015-12-09', '跌破季線2%'),
         ('2016-01-20', '2016-02-26', '2016-05-03', '跌破季線2%'), ('2018-06-27', '2018-07-13', '2018-08-16', '跌破季線2%'),
         ('2018-09-06', '2018-09-21', '2018-10-05', '跌破季線2%'), ('2018-10-16', '2019-01-17', '2019-05-17', '跌破季線2%'),
         ('2019-08-16', '2019-09-05', '2020-01-30', '跌破季線2%'), ('2020-03-24', '2020-06-04', '2020-09-24', '跌破季線2%'),
         ('2021-10-14', '2021-11-08', '2022-02-24', '跌破季線2%'), ('2022-04-21', '2022-11-29', '2023-06-06', '到期'),
         ('2023-10-24', '2023-11-07', '2024-05-09', '到期'), ('2024-10-23', '2024-10-24', '2025-01-13', '跌破季線2%'),
         ('2025-03-27', '2025-06-11', '2025-12-02', '到期')]
REF_B = [('2008-07-17', '2008-09-08', '2008-09-11', '停損'), ('2011-08-05', '2011-09-28', '2011-10-26', '到季線'),
         ('2015-07-14', '2015-08-27', '2015-10-06', '到季線'), ('2022-04-21', '2022-05-16', '2022-06-20', '停損'),
         ('2025-03-27', '2025-04-11', '2025-05-14', '到季線'), ('2026-12-02', '2026-12-17', '2026-12-29', '未結')]

MINS = [f"{h:02d}:{m:02d}" for h in range(8, 14) for m in range(60) if "08:45" <= f"{h:02d}:{m:02d}" <= "13:44"]


def flat_day(d, px, contract="202701", upto="13:44"):
    return [dict(date=d, minute=m + ":00", futures_id="MTX", contract_date=contract, open=px, high=px, low=px, close=px, volume=10)
            for m in MINS if m <= upto]


def gap_day(d, base, direction=1, contract="202701"):
    """跳空 1.5%、前 60 分鐘不回吐、10:00 那根收盤突破、之後順勢走到收盤多 100 點。"""
    o0 = float(round(base * (1 + 0.015 * direction)))
    rows = []
    for m in MINS:
        if m < "09:45":
            op = cl = o0
            hi, lo = (o0 + 50, o0) if direction > 0 else (o0, o0 - 50)
        elif m < "10:00":
            op = cl = hi = lo = o0 + 10 * direction
        elif m == "10:00":
            op = o0 + 10 * direction
            cl = o0 + 100 * direction
            hi, lo = max(op, cl), min(op, cl)
        elif m < "13:44":
            op = cl = hi = lo = o0 + 100 * direction
        else:
            op = o0 + 100 * direction
            cl = o0 + 200 * direction
            hi, lo = max(op, cl), min(op, cl)
        rows.append(dict(date=d, minute=m + ":00", futures_id="MTX", contract_date=contract, open=op, high=hi, low=lo, close=cl, volume=10))
    return rows


class Fake:
    """假的 FinMind。tdays＝交易日；taiex＝{日: (收盤, 最後一根時間)}；daily＝{日: 收盤}；mtx＝{日: rows}。"""

    def __init__(self, tdays, taiex=None, daily=None, mtx=None, fail=(), taiex_rows=None, daily_rows=None):
        self.tdays, self.taiex, self.daily, self.mtx, self.fail = tdays, taiex or {}, daily or {}, mtx or {}, set(fail)
        self.taiex_rows, self.daily_rows = taiex_rows or {}, daily_rows or {}      # 直接指定回傳列（測回傳別天、區間、0）
        self.calls = []

    def __call__(self, url, params=None, headers=None, timeout=None):
        self.calls.append((params["dataset"], params.get("data_id"), params.get("start_date")))
        ds, d = params["dataset"], params.get("start_date")
        if ds in self.fail:
            data, status = [], 500
        elif ds == "TaiwanFuturesDaily":
            data, status = [dict(date=x, trading_session="position") for x in self.tdays if d <= x <= params["end_date"]], 200
        elif ds == "TaiwanStockKBar":
            c = self.taiex.get(d)
            data, status = ([dict(date=d, minute="09:00:00", close=1.0), dict(date=d, minute=c[1] + ":00", close=c[0])] if c else []), 200
            if d in self.taiex_rows:
                data = self.taiex_rows[d]
        elif ds == "TaiwanStockPrice":
            data, status = ([dict(date=d, close=self.daily[d])] if d in self.daily else []), 200
            if d in self.daily_rows:
                data = self.daily_rows[d]
        elif ds == "TaiwanFuturesKBar":
            data, status = self.mtx.get(d, []), 200
        else:
            raise AssertionError(ds)
        body = dict(status=status, data=data, msg="")
        return type("R", (), {"json": lambda self_: body})()


def at(d, hm=(23, 35)):
    x = dt.date.fromisoformat(d)
    return dt.datetime(x.year, x.month, x.day, *hm, tzinfo=TPE)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["OBS_DIR"] = self.tmp.name
        self.od = Path(self.tmp.name)
        self._sleep = o.bf.time.sleep
        o.bf.time.sleep = lambda s: None

    def tearDown(self):
        o.bf.time.sleep = self._sleep
        os.environ.pop("OBS_DIR", None)
        self.tmp.cleanup()

    def led(self):
        return o.read_csv(self.od / "obs_ledger.csv")


class TestSpec(unittest.TestCase):
    def test_sha_matches(self):
        self.assertEqual(hashlib.sha256(o.SPEC.read_bytes()).hexdigest(), o.SPEC_SHA)

    def test_seed_sha_and_check(self):
        self.assertEqual(hashlib.sha256(o.SEED.read_bytes()).hexdigest(), o.SEED_SHA)
        o.check_spec()
        for name in ("SPEC_SHA", "SEED_SHA"):
            old = getattr(o, name)
            setattr(o, name, "0" * 64)
            try:
                with self.assertRaises(SystemExit):
                    o.check_spec()
            finally:
                setattr(o, name, old)

    def test_no_order_code(self):
        src = (HERE / "obs_shadow.py").read_text(encoding="utf-8").lower()
        for w in ("shioaji", "place_order", "ibkr", "broker", "requests.post"):
            self.assertNotIn(w, src)

    def test_constants_match_spec(self):
        spec = o.SPEC.read_text(encoding="utf-8")
        for s in ("2026-12-31", "2029-12-31", "2032-12-31", "2036-12-31", "取最早的 30 筆", "取最早的 5 筆", "0.05%", "MA60 × 0.98", "低 8% 以上", "超過 30 天", "超過 7 天", "8 天以前", "必須是 13:30 以後", "至少 200 根"):
            self.assertIn(s, spec)
        self.assertEqual((o.FWD_START, o.CROSS_FROM, o.GAP_T, o.COSTS_A, o.COST_SWING), ("2026-12-31", "2026-12-02", 1.0, (5.0, 10.0), 0.05))
        self.assertEqual((o.STALE_DAYS, o.A_STALE_DAYS, o.PROBE_AGE, o.TAIEX_LAST_HM, o.A_LAST_HM, o.READY_HM), (7, 30, 8, "13:30", "13:44", (15, 0)))
        self.assertEqual(o.JUDGE, {"A": dict(n=30, deadline="2029-12-31"), "L": dict(n=5, deadline="2032-12-31"), "B": dict(n=5, deadline="2036-12-31")})
        self.assertEqual((o.L_WINDOW, o.L_MAXHOLD, o.L_EXIT, o.B_WINDOW, o.B_DROP, o.B_MAXHOLD), (250, 120, 0.98, 40, -0.08, 30))


class TestSwingRules(unittest.TestCase):
    def test_parity_with_original_study(self):
        T = o.swing_trades(o.series(SEED), "2005-01-01")
        for rule, ref in (("L", REF_L), ("B", REF_B)):
            mine = [(t["key"], t["entry"], t["exit"], t["why"]) for t in T if t["rule"] == rule]
            self.assertEqual(mine, ref)

    def test_only_crosses_from_cutoff(self):
        T = o.swing_trades(o.series(SEED))
        self.assertEqual([(t["rule"], t["key"], t["entry"], t["why"]) for t in T], [("B", "2026-12-02", "2026-12-17", "未結")])
        self.assertAlmostEqual(T[0]["px"], 38267.23, places=2)
        self.assertAlmostEqual(T[0]["ref"], 36102.06, places=2)

    def test_net_is_percent_after_cost(self):
        T = [t for t in o.swing_trades(o.series(SEED), "2005-01-01") if t["rule"] == "L" and t["key"] == "2005-10-21"][0]
        self.assertAlmostEqual(T["net"], (6391.26 / 6111.89 - 1) * 100 - 0.05, places=6)
        self.assertEqual(T["days"], 77)

    def _mk(self, c):
        return o.series(dict(zip([str(dt.date(2030, 1, 1) + dt.timedelta(days=i)) for i in range(len(c))], c)))

    def test_cross_definition(self):
        S = self._mk([10000.0] * 125 + [9980.0, 9970.0])
        self.assertEqual(o.crosses(S), [125])                      # 第 125 天季線第一次低於半年線
        self.assertEqual(o.crosses(self._mk([10000.0] * 127)), [])

    def test_b_needs_drop_then_ma5(self):
        base = [10000.0] * 125 + [9980.0]
        t, c0 = 125, 9980.0
        # 交叉後：跌 9%（觸發）、續跌、橫盤，直到收盤站上 5 日線才進場；之後跌破最低收盤 → 停損
        S = self._mk(base + [c0 * x for x in (0.91, 0.90, 0.89, 0.89, 0.89, 0.89, 0.90, 0.88)])
        e, q, why, lo = o.rule_b(S, t)
        self.assertEqual((e - t, q - t, why), (7, 8, "停損"))
        self.assertAlmostEqual(lo, c0 * 0.89)
        # 還沒出場
        S = self._mk(base + [c0 * x for x in (0.91, 0.90, 0.89, 0.89, 0.89, 0.89, 0.90, 0.895)])
        self.assertEqual(o.rule_b(S, t)[1:3], (t + 8, "未結"))
        # 收盤剛好等於最低收盤不算跌破
        S = self._mk(base + [c0 * x for x in (0.91, 0.90, 0.89, 0.89, 0.89, 0.89, 0.90, 0.89)])
        self.assertEqual(o.rule_b(S, t)[2], "未結")
        # 只跌 7.9% 不觸發；剛好 8% 觸發
        self.assertIsNone(o.rule_b(self._mk(base + [c0 * x for x in (0.921, 0.93, 0.94, 0.95, 0.96)]), t))
        self.assertIsNotNone(o.rule_b(self._mk(base + [c0 * x for x in (0.9199, 0.93, 0.94, 0.95, 0.96)]), t))
        # 站上季線 → 停利
        S = self._mk(base + [c0 * x for x in (0.91, 0.90, 0.89, 0.89, 0.89, 0.89, 0.90, 1.2)])
        self.assertEqual(o.rule_b(S, t)[1:3], (t + 8, "到季線"))

    def test_b_window_and_maxhold(self):
        base = [10000.0] * 125 + [9980.0]
        t, c0 = 125, 9980.0
        # 第 41 天才跌到 8%：超過 40 日視窗，不進場
        self.assertIsNone(o.rule_b(self._mk(base + [c0 * 0.95] * 40 + [c0 * 0.90, c0 * 0.96]), t))
        self.assertIsNotNone(o.rule_b(self._mk(base + [c0 * 0.95] * 38 + [c0 * 0.90, c0 * 0.96]), t))
        # 進場後 30 天都沒碰停損停利 → 到期
        S = self._mk(base + [c0 * x for x in (0.91, 0.90, 0.89, 0.89, 0.89, 0.89, 0.90)] + [c0 * 0.90] * 31)
        e, q, why, _ = o.rule_b(S, t)
        self.assertEqual((q - e, why), (30, "到期"))

    def test_l_requires_rising_ma60(self):
        c = [12000.0 - 10 * i for i in range(200)]                 # 一路緩跌，收盤都在季線下
        t = 150
        m60 = float(self._mk(c)["M60"][-1])
        S1 = self._mk(c + [m60 + 50] * 3)                          # 收盤站上季線，但季線還在下彎 → 不進場
        self.assertTrue(S1["C"][200] > S1["M60"][200] and not S1["M60"][200] > S1["M60"][199])
        self.assertIsNone(o.rule_l(S1, t))
        r2 = o.rule_l(self._mk(c + [20000.0] * 3), t)              # 大漲到季線翻揚 → 當天進場
        self.assertEqual((r2[0], r2[2]), (200, "未結"))
        r3 = o.rule_l(self._mk(c + [20000.0, 20000.0, 5000.0]), t)  # 收盤跌破季線 98% → 出場
        self.assertEqual(r3[:3], (200, 202, "跌破季線2%"))
        long = [12000.0 - 10 * i for i in range(400)]
        self.assertEqual(o.rule_l(self._mk(long + [20000.0] * 2), 150)[0], 400)   # 交叉後第 250 天：還在視窗內
        self.assertIsNone(o.rule_l(self._mk(long + [20000.0] * 2), 149))          # 第 251 天：超過視窗

    def test_random_benchmark(self):
        S = o.series(SEED)
        C, N = S["C"], S["N"]
        want = float(np.mean([C[i + 30] / C[i] - 1 for i in range(121, N - 30)]) * 100 - 0.05)
        self.assertAlmostEqual(o.random_benchmark(S, [30]), want, places=9)
        self.assertAlmostEqual(o.random_benchmark(S, [30, 0]), (want - 0.05) / 2, places=9)
        # 只用到指定日期（含）為止的收盤
        cut = "2015-06-30"
        n = sum(1 for d in S["D"] if d <= cut)
        want2 = float(np.mean([C[i + 30] / C[i] - 1 for i in range(121, n - 30)]) * 100 - 0.05)
        self.assertAlmostEqual(o.random_benchmark(S, [30], upto=cut), want2, places=9)
        self.assertNotAlmostEqual(want, want2, places=3)


TD = ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-04", "2027-01-05", "2027-01-06"]


class TestTaiex(Base):
    def test_first_run_picks_kbar_and_appends(self):
        f = Fake(TD, taiex={SEED_END: (SEED[SEED_END], "13:30"), "2026-12-30": (38800.0, "13:30"), "2026-12-31": (38900.0, "13:30")})
        closes, notes = o.update_taiex(TD, at("2026-12-31"), "tok", f, self.od)
        rows = o.read_csv(self.od / "obs_taiex.csv")
        self.assertEqual([(r["date"], float(r["close"]), r["src"]) for r in rows], [("2026-12-30", 38800.0, "kbar"), ("2026-12-31", 38900.0, "kbar")])
        self.assertEqual(closes["2026-12-31"], 38900.0)
        self.assertEqual(closes[SEED_END], SEED[SEED_END])
        self.assertTrue(any("來源已對過種子檔" in n for n in notes))
        # 再跑一次：不重抓、不重寫
        f2 = Fake(TD, taiex={})
        o.update_taiex(TD[:4], at("2026-12-31"), "tok", f2, self.od)
        self.assertEqual(f2.calls, [])
        self.assertEqual(len(o.read_csv(self.od / "obs_taiex.csv")), 2)

    def test_falls_back_to_daily_and_sticks(self):
        f = Fake(TD, taiex={SEED_END: (SEED[SEED_END] + 5, "13:30"), "2026-12-30": (1.0, "13:30")}, daily={SEED_END: SEED[SEED_END] + 0.5, "2026-12-30": 38801.0})
        o.update_taiex(TD, at("2026-12-30"), "tok", f, self.od)
        self.assertEqual([(r["date"], float(r["close"]), r["src"]) for r in o.read_csv(self.od / "obs_taiex.csv")], [("2026-12-30", 38801.0, "daily")])
        f2 = Fake(TD, taiex={"2026-12-31": (1.0, "13:30")}, daily={"2026-12-31": 38902.0})
        o.update_taiex(TD, at("2026-12-31"), "tok", f2, self.od)
        self.assertEqual(o.read_csv(self.od / "obs_taiex.csv")[-1]["close"], "38902.0")
        self.assertTrue(all(c[0] == "TaiwanStockPrice" for c in f2.calls))

    def test_kbar_request_failure_falls_back(self):
        f = Fake(TD, daily={SEED_END: SEED[SEED_END], "2026-12-30": 38801.0}, fail={"TaiwanStockKBar"})
        o.update_taiex(TD, at("2026-12-30"), "tok", f, self.od)
        self.assertEqual(o.read_csv(self.od / "obs_taiex.csv")[0]["src"], "daily")

    def test_no_source_matches_stops(self):
        f = Fake(TD, taiex={SEED_END: (SEED[SEED_END] + 1.5, "13:30")}, daily={SEED_END: SEED[SEED_END] - 1.5})
        with self.assertRaises(RuntimeError):
            o.update_taiex(TD, at("2026-12-30"), "tok", f, self.od)
        self.assertFalse((self.od / "obs_taiex.csv").exists())

    def test_tolerance_edge(self):
        f = Fake(TD, taiex={SEED_END: (SEED[SEED_END] + 0.99, "13:30")})
        o.update_taiex(TD[:2], at("2026-12-29"), "tok", f, self.od)   # 對得上，不丟例外

    def test_incomplete_kbar_waits_then_flags(self):
        tx = {SEED_END: (SEED[SEED_END], "13:30"), "2026-12-30": (38800.0, "13:29"), "2026-12-31": (38900.0, "13:30")}
        _, notes = o.update_taiex(TD, at("2026-12-31"), "tok", Fake(TD, taiex=tx), self.od)
        self.assertFalse((self.od / "obs_taiex.csv").exists())           # 12/30 不完整 → 不跳過去記 12/31
        self.assertTrue(any("還沒到" in n for n in notes))
        _, notes = o.update_taiex(TD, at("2027-01-08"), "tok", Fake(TD, taiex=tx), self.od)
        self.assertTrue(any("⚠" in n and "2026-12-30" in n for n in notes))
        self.assertFalse((self.od / "obs_taiex.csv").exists())
        tx["2026-12-30"] = (38800.0, "13:30")
        o.update_taiex(TD[:4], at("2027-01-08"), "tok", Fake(TD, taiex=tx), self.od)
        self.assertEqual(len(o.read_csv(self.od / "obs_taiex.csv")), 2)

    def test_stale_boundary(self):
        tx = {SEED_END: (SEED[SEED_END], "13:30")}
        _, n7 = o.update_taiex(TD, at("2027-01-06"), "tok", Fake(TD, taiex=tx), self.od)      # 12/30 之後第 7 天
        _, n8 = o.update_taiex(TD, at("2027-01-07"), "tok", Fake(TD, taiex=tx), self.od)      # 第 8 天
        self.assertFalse(any("⚠" in n for n in n7))
        self.assertTrue(any("⚠" in n for n in n8))

    def test_kbar_rows_for_other_dates_or_zero_are_ignored(self):
        ok = {SEED_END: (SEED[SEED_END], "13:30")}
        stale = [dict(date="2026-12-29", minute="13:30:00", close=38774.44)]                    # 要 12/30，回的是 12/29
        _, notes = o.update_taiex(TD, at("2026-12-30"), "tok", Fake(TD, taiex=ok, taiex_rows={"2026-12-30": stale}), self.od)
        self.assertFalse((self.od / "obs_taiex.csv").exists())
        self.assertTrue(any("還沒到" in n for n in notes))
        rng = [dict(date=x, minute="13:30:00", close=39000.0 + i) for i, x in enumerate(["2026-12-30", "2026-12-31", "2027-01-04"])]   # 回一整段
        o.update_taiex(TD[:5], at("2027-01-04"), "tok", Fake(TD, taiex=ok, taiex_rows={x: rng for x in ("2026-12-30", "2026-12-31", "2027-01-04")}), self.od)
        self.assertEqual([(r["date"], float(r["close"])) for r in o.read_csv(self.od / "obs_taiex.csv")],
                         [("2026-12-30", 39000.0), ("2026-12-31", 39001.0), ("2027-01-04", 39002.0)])
        zero = [dict(date="2027-01-05", minute="13:30:00", close=0.0)]
        o.update_taiex(TD[:6], at("2027-01-05"), "tok", Fake(TD, taiex=ok, taiex_rows={"2027-01-05": zero}), self.od)
        self.assertEqual(len(o.read_csv(self.od / "obs_taiex.csv")), 3)
        # 最後一根是 0 時不退回用更早的一根（13:25～13:29 是集合競價前的數值）
        partial = [dict(date="2027-01-05", minute="13:25:00", close=38790.0), dict(date="2027-01-05", minute="13:30:00", close=0.0)]
        self.assertIsNone(o.taiex_close_of(partial, "2027-01-05"))
        o.update_taiex(TD[:6], at("2027-01-05"), "tok", Fake(TD, taiex=ok, taiex_rows={"2027-01-05": partial}), self.od)
        self.assertEqual(len(o.read_csv(self.od / "obs_taiex.csv")), 3)
        self.assertEqual(o.taiex_close_of([dict(date="2027-01-05 13:30:00", minute="13:30:00", close=5.0), dict(date="2027-01-06", minute="13:31", close=9.0)], "2027-01-05"), (5.0, "13:30"))

    def test_daily_rows_for_other_dates_or_zero_are_ignored(self):
        f = Fake(TD, daily={SEED_END: SEED[SEED_END]}, daily_rows={"2026-12-30": [dict(date="2026-12-29", close=38774.44)]}, fail={"TaiwanStockKBar"})
        o.update_taiex(TD, at("2026-12-30"), "tok", f, self.od)
        self.assertFalse((self.od / "obs_taiex.csv").exists())
        f = Fake(TD, daily={SEED_END: SEED[SEED_END]}, daily_rows={"2026-12-30": [dict(date="2026-12-30", close=0)]}, fail={"TaiwanStockKBar"})
        o.update_taiex(TD, at("2026-12-30"), "tok", f, self.od)
        self.assertFalse((self.od / "obs_taiex.csv").exists())

    def test_unparseable_kbar_falls_back(self):
        bad = [dict(date=SEED_END, minute="??", close=38774.44)]
        f = Fake(TD, taiex_rows={SEED_END: bad}, daily={SEED_END: SEED[SEED_END], "2026-12-30": 38801.0})
        o.update_taiex(TD, at("2026-12-30"), "tok", f, self.od)
        self.assertEqual(o.read_csv(self.od / "obs_taiex.csv")[0]["src"], "daily")

    def test_today_before_ready_time_not_fetched(self):
        tx = {SEED_END: (SEED[SEED_END], "13:30"), "2026-12-30": (38800.0, "13:30")}
        f = Fake(TD, taiex=tx)
        o.update_taiex(TD, at("2026-12-30", (14, 59)), "tok", f, self.od)
        self.assertFalse((self.od / "obs_taiex.csv").exists())
        o.update_taiex(TD, at("2026-12-30", (15, 0)), "tok", f, self.od)
        self.assertEqual(len(o.read_csv(self.od / "obs_taiex.csv")), 1)

    def test_seed_rows_not_overridden(self):
        (self.od / "obs_taiex.csv").write_text("date,close,src\n2026-12-29,1.0,kbar\n2026-12-30,38800.0,kbar\n", encoding="utf-8")
        closes = o.all_closes(self.od)
        self.assertEqual(closes["2026-12-29"], SEED["2026-12-29"])
        self.assertEqual(closes["2026-12-30"], 38800.0)


class TestRecordSwing(Base):
    def test_preinstall_b_then_exit(self):
        notes = o.record_swing(o.series(SEED), self.od)
        led = self.led()
        self.assertEqual([(r["rule"], r["key"], r["event"], r["date"], r["phase"]) for r in led], [("B", "2026-12-02", "進場", "2026-12-17", "安裝前")])
        self.assertAlmostEqual(float(led[0]["ref"]), 36102.06, places=2)
        self.assertEqual(len(notes), 1)
        self.assertEqual(o.record_swing(o.series(SEED), self.od), [])     # 重跑不重複
        self.assertEqual(len(self.led()), 1)
        c = dict(SEED)
        c["2026-12-30"] = 36000.0                                          # 收盤跌破 36,102.06 → 停損
        o.record_swing(o.series(c), self.od)
        led = self.led()
        self.assertEqual([(r["event"], r["date"], r["why"], r["phase"], r["days"]) for r in led[1:]], [("出場", "2026-12-30", "停損", "安裝前", "8")])
        self.assertAlmostEqual(float(led[1]["net"]), (36000.0 / 38267.23 - 1) * 100 - 0.05, places=4)
        o.record_swing(o.series(c), self.od)
        self.assertEqual(len(self.led()), 2)

    def test_new_l_entry_is_new_phase(self):
        c = dict(SEED)
        c["2026-12-30"] = 38800.0
        d = dt.date(2026, 12, 31)
        days = []
        while len(days) < 80:
            if d.weekday() < 5:
                days.append(str(d))
            d += dt.timedelta(days=1)
        for x in days:
            c[x] = 60000.0                                                  # 大漲：站上季線且季線翻揚
        o.record_swing(o.series(c), self.od)
        ent = [r for r in self.led() if r["rule"] == "L" and r["event"] == "進場"]
        self.assertEqual(len(ent), 1)
        self.assertEqual(ent[0]["phase"], "新")
        self.assertEqual(ent[0]["date"], "2026-12-31")

    def test_phase_boundary(self):
        self.assertEqual(o.phase_of("2026-12-30"), "安裝前")
        self.assertEqual(o.phase_of("2026-12-31"), "新")

    def test_mismatch_warns_and_keeps_ledger(self):
        o.record_swing(o.series(SEED), self.od)
        c = dict(SEED)
        c["2026-12-17"] = 38000.0                                           # 資料被改：進場價不同
        c["2026-12-30"] = 30000.0
        notes = o.record_swing(o.series(c), self.od)
        self.assertTrue(any("⚠" in n for n in notes))
        self.assertEqual(len(self.led()), 1)                                # 不改、不補出場

    def test_vanished_entry_warns(self):
        o.append_csv(self.od / "obs_ledger.csv", o.LEDGER_COLS, dict(rule="L", key="2026-12-02", event="進場", date="2026-12-31", d=1, px=1.0, phase="新"))
        notes = o.record_swing(o.series(SEED), self.od)
        self.assertTrue(any("⚠ L（2026-12-02 交叉）" in n for n in notes))


def mtx_world():
    mtx = {"2026-12-28": flat_day("2026-12-28", 20000.0), "2026-12-29": flat_day("2026-12-29", 20000.0),
           "2026-12-30": flat_day("2026-12-30", 20000.0), "2026-12-31": gap_day("2026-12-31", 20000.0, 1),
           "2027-01-04": flat_day("2027-01-04", 20500.0), "2027-01-05": gap_day("2027-01-05", 20500.0, -1),
           "2027-01-06": flat_day("2027-01-06", 20000.0)}
    return mtx


class TestA(Base):
    def test_trade_numbers(self):
        f = Fake(TD, mtx=mtx_world())
        notes = o.run_a(TD, at("2027-01-06"), "tok", f, self.od)
        days = o.read_csv(self.od / "obs_a_days.csv")
        self.assertEqual([(r["date"], r["status"]) for r in days],
                         [("2026-12-31", "交易"), ("2027-01-04", "無訊號"), ("2027-01-05", "交易"), ("2027-01-06", "無訊號")])
        led = self.led()
        self.assertEqual([(r["rule"], r["key"], r["phase"]) for r in led], [("A", "2026-12-31", "新"), ("A", "2027-01-05", "新")])
        up, dn = led
        self.assertEqual((float(up["d"]), float(up["px"]), float(up["ref"]), float(up["pts"]), up["why"]), (1.0, 20400.0, 20500.0, 100.0, "收盤"))
        o0 = float(round(20500.0 * 0.985))
        self.assertEqual((float(dn["d"]), float(dn["px"]), float(dn["ref"]), float(dn["pts"])), (-1.0, o0 - 100, o0 - 200, 100.0))
        self.assertAlmostEqual(float(up["net"]), (100 - 5) / 20400 * 100, places=5)
        self.assertEqual(float(days[0]["gap"]), 1.5)
        self.assertEqual(len(notes), 4)
        self.assertNotIn("2026-12-30", [r["date"] for r in days])          # 12/30 在分界前，不記
        # 重跑：不重抓、不重寫
        f2 = Fake(TD, mtx={})
        self.assertEqual(o.run_a(TD, at("2027-01-06"), "tok", f2, self.od), [])
        self.assertEqual(f2.calls, [])
        self.assertEqual(len(self.led()), 2)

    def test_matches_original_function(self):
        w = mtx_world()
        prev, today = o.fk.kbar_day(w["2026-12-30"], "2026-12-30"), o.fk.kbar_day(w["2026-12-31"], "2026-12-31")
        row, tr = o.evaluate_a(prev, today, "2026-12-31", TD)
        bars = pd.concat([o.to_bars(prev), o.to_bars(today)], ignore_index=True)
        s = [x for x in o.ohs.load_days(bars, TD) if x["date"] == "2026-12-31"][0]
        s["G"] = (s["o"][0] - s["P"]) / s["P"] * 100
        r = o.ohs.rule_breakout(s, 1.0, "09:45", False, "收盤", "far")
        self.assertEqual((tr["px"], tr["ref"], tr["d"], tr["why"]), (r["entry"], r["exit"], r["d"], r["why"]))

    def test_calls_original_rule_with_frozen_arguments(self):
        w = mtx_world()
        prev, today = o.fk.kbar_day(w["2026-12-30"], "2026-12-30"), o.fk.kbar_day(w["2026-12-31"], "2026-12-31")
        seen, orig = [], o.ohs.rule_breakout
        o.ohs.rule_breakout = lambda s, *a: (seen.append((s["hm"][0], s["o"][0], s["P"], a)), orig(s, *a))[1]
        try:
            o.evaluate_a(prev, today, "2026-12-31", TD)
        finally:
            o.ohs.rule_breakout = orig
        self.assertEqual(seen, [("08:45", 20300.0, 20000.0, (1.0, "09:45", False, "收盤", "far"))])

    def test_opening_bar_is_0845(self):
        rows = gap_day("2026-12-31", 20000.0, 1)
        rows[0].update(open=20500.0, high=20500.0)                       # 08:45 那根開在 +2.5%
        prev, today = o.fk.kbar_day(flat_day("2026-12-30", 20000.0), "2026-12-30"), o.fk.kbar_day(rows, "2026-12-31")
        self.assertEqual(o.evaluate_a(prev, today, "2026-12-31", TD)[0]["gap"], 2.5)

    def test_settlement_days_do_not_stall(self):
        td = ["2027-01-18", "2027-01-19", "2027-01-20", "2027-01-21", "2027-01-22"]            # 1/20 是結算日
        mtx = {"2027-01-18": flat_day("2027-01-18", 20000.0), "2027-01-19": flat_day("2027-01-19", 20000.0),
               "2027-01-20": flat_day("2027-01-20", 20000.0, upto="13:29"),                    # 近月只到 13:29
               "2027-01-21": gap_day("2027-01-21", 20000.0, 1, contract="202702"),
               "2027-01-22": gap_day("2027-01-22", 20500.0, -1, contract="202702")}
        f = Fake(td, mtx=mtx)
        o.run_a(td, at("2027-01-22"), "tok", f, self.od)
        days = [(r["date"], r["status"]) for r in o.read_csv(self.od / "obs_a_days.csv")]
        self.assertEqual(days, [("2027-01-18", "前一日缺資料"), ("2027-01-19", "無訊號"), ("2027-01-20", "結算日"), ("2027-01-21", "結算次日"), ("2027-01-22", "交易")])
        self.assertNotIn(("TaiwanFuturesKBar", "MTX", "2027-01-20"), f.calls)                  # 結算日不抓分 K
        self.assertEqual([r["key"] for r in self.led()], ["2027-01-22"])
        self.assertTrue(o.is_settle("2027-01-20") and not o.is_settle("2027-01-21") and o.is_settle("2027-02-17"))

    def test_gate_is_inclusive_at_1500(self):
        o.run_a(TD[:4], at("2026-12-31", (15, 0)), "tok", Fake(TD, mtx=mtx_world()), self.od)
        self.assertEqual(len(o.read_csv(self.od / "obs_a_days.csv")), 1)

    def test_day_appearing_late_is_not_backfilled(self):
        td = [d for d in TD if d != "2027-01-04"]
        o.run_a(td, at("2027-01-06"), "tok", Fake(td, mtx=mtx_world()), self.od)
        notes = o.run_a(TD, at("2027-01-06"), "tok", Fake(TD, mtx=mtx_world()), self.od)
        self.assertNotIn("2027-01-04", [r["date"] for r in o.read_csv(self.od / "obs_a_days.csv")])
        self.assertTrue(any("不回頭補記" in n for n in notes))

    def test_stop_exit(self):
        rows = gap_day("2026-12-31", 20000.0, 1)
        for r in rows:
            if r["minute"] >= "11:00:00":
                r.update(open=20200.0, high=20200.0, low=20200.0, close=20200.0)   # 跌破區間低點 20300 → 停損
        prev, today = o.fk.kbar_day(flat_day("2026-12-30", 20000.0), "2026-12-30"), o.fk.kbar_day(rows, "2026-12-31")
        row, tr = o.evaluate_a(prev, today, "2026-12-31", TD)
        self.assertEqual(row["status"], "交易")
        self.assertLess(tr["pts"], 0)
        self.assertNotEqual(tr["why"], "收盤")

    def test_small_gap_no_trade(self):
        prev = o.fk.kbar_day(flat_day("2026-12-30", 20000.0), "2026-12-30")
        today = o.fk.kbar_day(gap_day("2026-12-31", 20000.0 * 0.99, 1), "2026-12-31")     # 跳空約 0.49%
        row, tr = o.evaluate_a(prev, today, "2026-12-31", TD)
        self.assertEqual((row["status"], tr), ("無訊號", None))

    def test_skips(self):
        prev = o.fk.kbar_day(flat_day("2026-12-30", 20000.0), "2026-12-30")
        today = o.fk.kbar_day(gap_day("2026-12-31", 20000.0, 1), "2026-12-31")
        self.assertEqual(o.evaluate_a(None, today, "2026-12-31", TD)[0]["status"], "前一日缺資料")
        short = o.fk.kbar_day(flat_day("2026-12-30", 20000.0, upto="13:40"), "2026-12-30")
        self.assertEqual(o.evaluate_a(short, today, "2026-12-31", TD)[0]["status"], "前一日缺資料")
        self.assertEqual(o.evaluate_a(prev, today, "2026-12-31", ["2026-12-29", "2026-12-31"])[0]["status"], "前一日缺資料")
        roll = o.fk.kbar_day(gap_day("2026-12-31", 20000.0, 1, contract="202702"), "2026-12-31")
        self.assertEqual(o.evaluate_a(prev, roll, "2026-12-31", TD)[0]["status"], "換約")
        # 結算日（2027-01-20 是 1 月第三個週三）與結算次日
        p19 = o.fk.kbar_day(flat_day("2027-01-19", 20000.0), "2027-01-19")
        d20 = o.fk.kbar_day(gap_day("2027-01-20", 20000.0, 1), "2027-01-20")
        d21 = o.fk.kbar_day(gap_day("2027-01-21", 20000.0, 1), "2027-01-21")
        td = ["2027-01-19", "2027-01-20", "2027-01-21"]
        self.assertEqual(o.evaluate_a(p19, d20, "2027-01-20", td)[0]["status"], "結算日")
        self.assertEqual(o.evaluate_a(o.fk.kbar_day(flat_day("2027-01-20", 20000.0), "2027-01-20"), d21, "2027-01-21", td)[0]["status"], "結算次日")

    def test_incomplete_day_waits_then_marked_missing(self):
        w = mtx_world()
        w["2026-12-31"] = [r for r in w["2026-12-31"] if r["minute"] <= "13:40:00"]
        notes = o.run_a(TD, at("2027-01-05"), "tok", Fake(TD, mtx=w), self.od)
        self.assertFalse((self.od / "obs_a_days.csv").exists())
        self.assertTrue(any("還沒到齊" in n for n in notes))
        o.run_a(TD, at("2027-01-30"), "tok", Fake(TD, mtx=w), self.od)      # 第 30 天：還在等
        self.assertFalse((self.od / "obs_a_days.csv").exists())
        o.run_a(TD, at("2027-01-31"), "tok", Fake(TD, mtx=w), self.od)      # 第 31 天：記缺資料、往下走
        days = o.read_csv(self.od / "obs_a_days.csv")
        self.assertEqual([(r["date"], r["status"]) for r in days][:2], [("2026-12-31", "缺資料"), ("2027-01-04", "前一日缺資料")])
        self.assertEqual([r["key"] for r in self.led()], ["2027-01-05"])

    def test_today_before_ready_time(self):
        o.run_a(TD[:4], at("2026-12-31", (14, 0)), "tok", Fake(TD, mtx=mtx_world()), self.od)
        self.assertFalse((self.od / "obs_a_days.csv").exists())

    def test_inconsistent_ledger_stops(self):
        o.append_csv(self.od / "obs_a_days.csv", o.A_DAY_COLS, dict(date="2026-12-31", status="交易"))
        with self.assertRaises(RuntimeError):
            o.run_a(TD, at("2027-01-06"), "tok", Fake(TD, mtx=mtx_world()), self.od)
        self.assertFalse((self.od / "obs_ledger.csv").exists())

    def test_ledger_written_before_day_row(self):
        # 模擬「交易帳寫了、當日紀錄還沒寫」就中斷：重跑不會重複記這一筆
        o.append_csv(self.od / "obs_ledger.csv", o.LEDGER_COLS, dict(rule="A", key="2026-12-31", event="當沖", date="2026-12-31", d=1, px=20400, ref=20500, pts=100, phase="新"))
        o.run_a(TD[:4], at("2026-12-31"), "tok", Fake(TD, mtx=mtx_world()), self.od)
        self.assertEqual(len([r for r in self.led() if r["key"] == "2026-12-31"]), 1)
        self.assertEqual(o.read_csv(self.od / "obs_a_days.csv")[0]["status"], "交易")


def a_rows(pts, start="2027-01-04", phase="新"):
    d0 = dt.date.fromisoformat(start)
    return [dict(rule="A", key=str(d0 + dt.timedelta(days=i)), event="當沖", date=str(d0 + dt.timedelta(days=i)), d=1, px=20000, ref=20000 + p, why="收盤",
                 days=0, pts=p, net=0, phase=phase) for i, p in enumerate(pts)]


def swing_rows(rule, nets, days=30, start_year=2027, phase="新"):
    out = []
    for i, n in enumerate(nets):
        key = f"{start_year + i}-01-05"
        out.append(dict(rule=rule, key=key, event="進場", date=f"{start_year + i}-02-01", d=1, px=10000, phase=phase))
        out.append(dict(rule=rule, key=key, event="出場", date=f"{start_year + i}-03-15", d=1, px=10000, why="到期", days=days, net=n, phase=phase))
    return [{k: str(v) for k, v in r.items()} for r in out]


class TestJudge(unittest.TestCase):
    S = o.series(SEED)

    def j(self, rule, rows, today="2027-06-01"):
        return o.judge(rule, [{k: str(v) for k, v in r.items()} for r in rows], today, self.S)

    def test_a_accumulating_and_undecidable(self):
        v, lines = self.j("A", a_rows([50] * 29))
        self.assertEqual(v, "累積中")
        self.assertIn("29／30", lines[0])
        self.assertEqual(self.j("A", a_rows([50] * 29), today="2030-01-01")[0], "不可判定")
        self.assertEqual(self.j("A", a_rows([50] * 29), today="2029-12-31")[0], "累積中")

    def test_a_pass(self):
        self.assertEqual(self.j("A", a_rows([30] * 15 + [-8] * 15))[0], "通過觀察期")

    def test_a_each_criterion(self):
        # 1 未過：扣 5 點平均 ≤ 0
        v, lines = self.j("A", a_rows([5] * 30))
        self.assertEqual(v, "未通過")
        self.assertIn("未過", lines[0])
        # 2 未過：扣 5 點為正、扣 10 點不為正（勝率仍 ≥50%）
        v, lines = self.j("A", a_rows([12] * 20 + [3] * 10))
        self.assertEqual((v, "未過" in lines[0], "未過" in lines[1], "未過" in lines[3]), ("未通過", False, True, False))
        # 3 未過：靠單一筆
        v, lines = self.j("A", a_rows([3000] + [6] * 14 + [-20] * 15))
        self.assertEqual((v, "未過" in lines[0], "未過" in lines[1], "未過" in lines[2]), ("未通過", False, False, True))
        # 4 未過：勝率不到 50%
        v, lines = self.j("A", a_rows([500] * 14 + [-5] * 16))
        self.assertEqual((v, "未過" in lines[0], "未過" in lines[2], "未過" in lines[3]), ("未通過", False, False, True))
        # 勝率剛好 50% 算過；剛好 5 點（淨 0）不算贏
        self.assertNotIn("未過", self.j("A", a_rows([500] * 15 + [5] * 15))[1][3])

    def test_a_costs_and_boundaries(self):
        # 剛好 5 點（淨 0）不算贏：14 筆大賺 + 16 筆剛好 5 點 → 勝率 46.7%
        self.assertIn("未過", self.j("A", a_rows([500] * 14 + [5] * 16))[1][3])
        # 拿掉最賺一筆後要「扣 5 點」仍為正：其餘每筆 +3 點 → 扣成本為 −2
        v, lines = self.j("A", a_rows([1000] + [3] * 29))
        self.assertEqual(("未過" in lines[0], "未過" in lines[2]), (False, True))
        # 剛好等於 0 不算過
        self.assertIn("未過", self.j("A", a_rows([5] * 30))[1][0])
        self.assertIn("未過", self.j("A", a_rows([10] * 30))[1][1])
        self.assertIn("未過", self.j("A", a_rows([100] + [5] * 29))[1][2])
        # 期限當天的交易算數
        rows = a_rows([50] * 29) + a_rows([50], start="2029-12-31")
        self.assertEqual(self.j("A", rows, today="2030-02-01")[0], "通過觀察期")

    def test_swing_takes_earliest_by_exit_and_freezes_benchmark(self):
        rows = swing_rows("L", [5] * 5)
        late = [dict(rule="L", key="2026-12-02", event="進場", date="2027-01-10", d=1, px=10000, phase="新"),      # 最早進場、最晚出場 → 不在前 5 筆
                dict(rule="L", key="2026-12-02", event="出場", date="2031-12-01", d=1, px=10000, why="到期", days=120, net=-90, phase="新")]
        self.assertEqual(self.j("L", late + rows, today="2032-01-01")[0], "通過觀察期")
        # 基準只用到第 5 筆出場日：之後行情怎麼走都不改變已出的判定
        c = dict(SEED)
        d = dt.date(2031, 4, 1)
        px = 38774.44
        for _ in range(1500):
            px *= 1.01
            c[str(d)] = px
            d += dt.timedelta(days=1)
        S2 = o.series(c)
        rows5 = [{k: str(v) for k, v in r.items()} for r in swing_rows("L", [1.5] * 5)]
        seen, orig = [], o.random_benchmark
        o.random_benchmark = lambda S, days, upto=None: (seen.append(upto), orig(S, days, upto))[1]
        try:
            mixed = [{k: str(v) for k, v in r.items()} for r in swing_rows("L", [1.5] * 6)]
            o.judge("L", mixed, "2040-01-01", self.S)
        finally:
            o.random_benchmark = orig
        self.assertEqual(seen, ["2031-03-15"])                     # 第 5 筆的出場日（不是進場日、不是第 1 或第 6 筆）
        a = o.judge("L", rows5, "2040-01-01", self.S)
        b = o.judge("L", rows5, "2040-01-01", S2)
        self.assertEqual(a, b)
        self.assertEqual(o.random_benchmark(S2, [30] * 5, upto="2031-03-15"), o.random_benchmark(self.S, [30] * 5))

    def test_a_uses_first_30_only_and_ignores_old_and_late(self):
        rows = a_rows([50] * 30) + a_rows([-5000] * 5, start="2027-03-01")
        self.assertEqual(self.j("A", rows)[0], "通過觀察期")
        rows = a_rows([-5000] * 5, start="2026-12-01", phase="安裝前") + a_rows([50] * 30)
        self.assertEqual(self.j("A", rows)[0], "通過觀察期")
        rows = a_rows([50] * 29) + a_rows([50], start="2030-01-02")
        self.assertEqual(self.j("A", rows, today="2030-02-01")[0], "不可判定")

    def test_swing_judgment(self):
        bench = o.random_benchmark(self.S, [30] * 5)
        self.assertGreater(bench, 0)
        for rule in ("L", "B"):
            self.assertEqual(self.j(rule, swing_rows(rule, [5, 5, 5, 5]))[0], "累積中")
            self.assertEqual(self.j(rule, swing_rows(rule, [5, 5, 5, 5, 5]), today="2031-06-01")[0], "通過觀察期")
            v, lines = self.j(rule, swing_rows(rule, [-1, -1, -1, -1, -1]), today="2031-06-01")
            self.assertEqual((v, len(lines)), ("未通過", 3))
            # 靠單一筆 → 第 2 項未過
            v, lines = self.j(rule, swing_rows(rule, [40, -1, -1, -1, -1]), today="2031-06-01")
            self.assertEqual((v, "未過" in lines[0], "未過" in lines[1]), ("未通過", False, True))
            # 為正但輸給同持有天數任意進場 → 第 3 項未過
            x = bench / 2
            v, lines = self.j(rule, swing_rows(rule, [x] * 5), today="2031-06-01")
            self.assertEqual((v, "未過" in lines[0], "未過" in lines[1], "未過" in lines[2]), ("未通過", False, False, True))
            # 安裝前的不算
            self.assertEqual(self.j(rule, swing_rows(rule, [5] * 5, phase="安裝前"), today="2031-06-01")[0], "累積中")
        self.assertEqual(self.j("L", swing_rows("L", [5] * 4), today="2033-01-01")[0], "不可判定")
        self.assertEqual(self.j("B", swing_rows("B", [5] * 4), today="2033-01-01")[0], "累積中")
        self.assertEqual(self.j("B", swing_rows("B", [5] * 4), today="2037-01-01")[0], "不可判定")
        # 期限後才出場的不算
        self.assertEqual(self.j("L", swing_rows("L", [5] * 5, start_year=2029), today="2034-01-01")[0], "不可判定")

    def test_open_swing_trade_not_counted(self):
        rows = swing_rows("L", [5] * 5)[:-1]                                  # 最後一筆只有進場
        self.assertEqual(self.j("L", rows, today="2031-06-01")[0], "累積中")


class TestRunAndReport(Base):
    def world(self):
        tx = {SEED_END: (SEED[SEED_END], "13:30"), "2026-12-30": (38800.0, "13:30"), "2026-12-31": (38900.0, "13:30"),
              "2027-01-04": (39000.0, "13:30"), "2027-01-05": (39100.0, "13:30"), "2027-01-06": (39200.0, "13:30")}
        return Fake(TD, taiex=tx, mtx=mtx_world())

    def test_full_run_and_idempotent(self):
        md, rc = o.run(at("2027-01-06"), self.world(), "tok")
        self.assertEqual(rc, 0)
        for s in ("只記錄，不下單", "現在的位置", "觀察期判定", "安裝前就在場內的交易", "B：持有中［安裝前］", "36,102.06", "L：等待中", "累積中", "已有 2／30 筆", "不構成下單依據"):
            self.assertIn(s, md)
        self.assertEqual((self.od / "obs_summary.md").read_text(encoding="utf-8"), md)
        n_led, n_days, n_tx = len(self.led()), len(o.read_csv(self.od / "obs_a_days.csv")), len(o.read_csv(self.od / "obs_taiex.csv"))
        self.assertEqual((n_led, n_days, n_tx), (3, 4, 5))
        md2, rc2 = o.run(at("2027-01-06"), self.world(), "tok")
        self.assertEqual(rc2, 0)
        self.assertEqual((len(self.led()), len(o.read_csv(self.od / "obs_a_days.csv")), len(o.read_csv(self.od / "obs_taiex.csv"))), (n_led, n_days, n_tx))
        self.assertIn("不連網", o.__doc__)
        self.assertIn("B：持有中", o.report(at("2027-01-07")))

    def test_swing_failure_does_not_block_a(self):
        f = self.world()
        f.taiex[SEED_END] = (1.0, "13:30")
        md, rc = o.run(at("2027-01-06"), f, "tok")
        self.assertEqual(rc, 1)
        self.assertIn("⚠ L、B 這次沒有更新", md)
        self.assertEqual(len(o.read_csv(self.od / "obs_a_days.csv")), 4)
        self.assertFalse((self.od / "obs_taiex.csv").exists())

    def test_a_failure_does_not_block_swing(self):
        f = self.world()
        f.fail = {"TaiwanFuturesKBar"}
        md, rc = o.run(at("2027-01-06"), f, "tok")
        self.assertEqual(rc, 1)
        self.assertIn("⚠ A 這次沒有更新", md)
        self.assertEqual(len(o.read_csv(self.od / "obs_taiex.csv")), 5)

    def test_probe_blocks_a_when_old_bars_incomplete(self):
        f = self.world()
        f.mtx["2026-12-29"] = flat_day("2026-12-29", 20000.0, upto="13:00")     # 2027-01-06 往前至少 8 天的最後一個交易日
        md, rc = o.run(at("2027-01-06"), f, "tok")
        self.assertEqual(rc, 1)
        self.assertIn("A 的分 K 資料檢查沒過", md)
        self.assertFalse((self.od / "obs_a_days.csv").exists())
        self.assertEqual(len(o.read_csv(self.od / "obs_taiex.csv")), 5)          # L、B 照常

    def test_probe_details(self):
        w = mtx_world()
        td = ["2026-12-15", "2026-12-16", "2026-12-17"] + TD                                   # 12/16 是結算日
        w["2026-12-15"] = flat_day("2026-12-15", 20000.0)
        w["2026-12-16"] = flat_day("2026-12-16", 20000.0, upto="13:29")
        w["2026-12-17"] = flat_day("2026-12-17", 20000.0)
        # 12/24 往前 8 天是 12/16（結算日）→ 改用 12/15
        notes = o.probe_a(td, at("2026-12-24"), "tok", Fake(td, mtx=w))
        self.assertIn("A 資料檢查：2026-12-15 的分 K 300 根", notes[0])
        # 到 13:44 但不到 200 根 → 沒過
        w["2026-12-15"] = [r for r in flat_day("2026-12-15", 20000.0) if r["minute"] >= "10:30:00"]
        with self.assertRaises(RuntimeError):
            o.probe_a(td[:1], at("2026-12-24"), "tok", Fake(td, mtx=w))
        # 「最近的交易日」只是訊息：抓不到也不丟例外
        notes = o.probe_a(["2026-12-30"], at("2026-12-30"), "tok", Fake(td, fail={"TaiwanFuturesKBar"}))
        self.assertIn("抓不到", notes[0])

    def test_running_line_reports_both_costs(self):
        for r in a_rows([30, 30]):
            o.append_csv(self.od / "obs_ledger.csv", o.LEDGER_COLS, r)
        self.assertIn("扣 5 點每筆 +25.0 點（扣 10 點 +20.0）", o.report(at("2027-02-01")))

    def test_probe_notes_and_runs_once(self):
        f = self.world()
        md, rc = o.run(at("2026-12-30"), f, "tok")                               # 安裝當晚：A 還沒有可記的日子
        self.assertEqual(rc, 0)
        self.assertIn("A 資料檢查：最近的交易日 2026-12-30 分 K 最後一根 13:44", md)
        self.assertNotIn("資料檢查沒過", md)
        o.run(at("2027-01-06"), f, "tok")
        n = len(f.calls)
        md, rc = o.run(at("2027-01-06"), f, "tok")                               # 已有紀錄後不再檢查
        self.assertNotIn("A 資料檢查", md)
        self.assertEqual([c for c in f.calls[n:] if c[0] == "TaiwanFuturesKBar"], [])

    def test_calendar_window_follows_the_slower_file(self):
        f = self.world()
        o.run(at("2027-01-06"), f, "tok")
        (self.od / "obs_taiex.csv").write_text("date,close,src\n2026-12-30,38800.0,kbar\n", encoding="utf-8")   # 指數停在 12/30、A 已到 1/6
        f.calls.clear()
        o.run(at("2027-01-06"), f, "tok")
        self.assertEqual([c[2] for c in f.calls if c[0] == "TaiwanFuturesDaily"], ["2026-12-16"])

    def test_report_offline_on_empty_dir(self):
        md = o.report(at("2026-12-30"))
        self.assertIn("A：還沒有記到任何交易日", md)
        self.assertIn("最近一次季線跌破半年線：2026-12-02", md)
        self.assertIn("B：2026-12-17 收盤 38,267.23 已進場［安裝前］，帳冊還沒記", md)
        self.assertNotIn("B：等待中", md)

    def test_trading_days_window(self):
        f = Fake(TD)
        self.assertEqual(o.trading_days("tok", at("2027-01-06"), f), TD)
        self.assertEqual(f.calls[0][2], "2026-12-15")
        o.trading_days("tok", at("2027-03-06"), f, since="2027-03-01")
        self.assertEqual(f.calls[1][2], "2027-02-15")


if __name__ == "__main__":
    unittest.main(verbosity=1)
