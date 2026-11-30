#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
v5 研究 第二段：驗證段（只跑一次）＋（驗證全過才跑）歷史段。
規格 docs/v5-research-spec.md（8621dbb）§3 步驟 4～5，判準照 docs/v4-research-spec.md（45a9888）
§4 V1～V5（v5 刪除 V6）與 §5 H1／H2。
執行：python3 scripts/analysis21_v5_validate.py（repo 根；不接受任何命令列參數）

前置：output/v21_finalist.json 必須已在 git HEAD 中 commit，且工作樹中該檔無修改，否則拒跑。
只讀 v21_finalist.json 的候選設定；不得以前推期資料（2026-09 起）——載入即切、assert。
輸出：output/v21_validation.json；驗證全過才另寫 output/v21_hist.json。
"""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import v4_engine as E  # noqa: E402

OUT = E.ROOT / "output"
FIN = OUT / "v21_finalist.json"
FIN_REL = "output/v21_finalist.json"

VAL_START, VAL_END = "2025-07-01", "2026-08-20"     # 規格 v4 §0.2（寫死）
FORWARD_START = "2026-09-01"                        # 前推保留：完全不讀
SEED, B, BLOCK = 42, 5000, 10
V1_MIN_DWR = 0.02            # +2.0 個百分點
V2_MIN_DEV_PCT = 0.014       # +0.014%／筆（EV% 單位為 %）
V5_MIN_N = 60
H2_MIN_YEARS = 9


def git(*args):
    return subprocess.run(["git", "-C", str(E.ROOT), *args], capture_output=True, text=True)


def require_committed():
    r = git("ls-files", "--error-unmatch", FIN_REL)
    if r.returncode != 0:
        sys.exit(f"拒跑：{FIN_REL} 未納入 git。")
    r = git("cat-file", "-e", f"HEAD:{FIN_REL}")
    if r.returncode != 0:
        sys.exit(f"拒跑：{FIN_REL} 不在 HEAD。")
    if git("diff", "--quiet", "HEAD", "--", FIN_REL).returncode != 0:
        sys.exit(f"拒跑：{FIN_REL} 工作樹／暫存區與 HEAD 不同。")
    head_txt = git("show", f"HEAD:{FIN_REL}").stdout
    assert head_txt == FIN.read_text(), "拒跑：v21_finalist.json 內容與 HEAD 不同"
    return git("rev-parse", "HEAD").stdout.strip(), \
        git("log", "-1", "--format=%H", "--", FIN_REL).stdout.strip()


# ---------------------------------------------------------------- 驗證段載入
def load_days_window(lo, hi):
    """與 v4_engine.load_days('modern_train') 同一套邏輯（逐行同式），差別只在期間：
    K 棒取 TRAIN_START ~ VAL_END（訓練段 K 棒只作為振幅／收盤歷史，供前日收盤等指標用；
    不會產生交易），回傳日期落在 [lo, hi] 的日。SOX 切到 VAL_END。"""
    bars = pd.read_parquet(E.ROOT / "data/all_bars.parquet")
    bars = bars[(bars["date"] >= E.TRAIN_START) & (bars["date"] <= VAL_END)]
    assert bars["date"].max() <= VAL_END and not (bars["date"] >= FORWARD_START).any(), \
        "前推期 K 棒外洩"
    sd, sr = E._sox("data/us_sox.parquet", VAL_END)
    assert sd.max() <= VAL_END and not (sd >= FORWARD_START).any(), "前推期 SOX 外洩"
    groups = bars.groupby("date")
    days, ranges, closes = [], [], []
    prev_close = prev2_close = None
    for date, g in groups:
        g = g.sort_index()
        day = g.between_time("08:45", "13:44")          # 排除 13:45 定盤 K
        tmin = (day.index.hour * 60 + day.index.minute).to_numpy()
        ix = np.searchsorted(sd, date) - 1
        rng_pct = ((float(day.high.max()) - float(day.low.min())) / prev_close
                   if (prev_close and len(day)) else np.nan)
        d = dict(era="modern_train", date=date, s=(float(sr[ix]) if ix >= 0 else np.nan),
                 status="ok", prev_close=prev_close, prev2_close=prev2_close,
                 ranges_hist=list(ranges), closes_hist=list(closes))
        if len(day) < 200:
            d["status"] = "excluded:len<200"
        elif ix < 0:
            d["status"] = "excluded:no_sox"
        else:
            d.update(op=day["open"].to_numpy(float), hi=day["high"].to_numpy(float),
                     lo=day["low"].to_numpy(float), cl=day["close"].to_numpy(float),
                     t=tmin, close=float(day.iloc[-1]["close"]))
        days.append(d)
        if len(day):
            prev2_close = prev_close
            prev_close = float(day.iloc[-1]["close"])
            closes.append(prev_close)
            if not np.isnan(rng_pct):
                ranges.append(rng_pct)
    out = [x for x in days if lo <= x["date"] <= hi]
    assert all(x["date"] < FORWARD_START for x in out)
    return out


def loader_parity_selftest():
    """自測：本檔載入器在訓練段的輸出須與 v4_engine.load_days('modern_train') 完全相同
    （訓練段 K 棒與 SOX 只到 2025-06-30 的版本 vs 本檔多載到 VAL_END 的版本：歷史欄位
    只依賴過去，故應逐位相同）。只比資料結構、不計任何績效。"""
    a = E.load_days("modern_train")
    b = load_days_window(E.TRAIN_START, E.TRAIN_END)
    assert len(a) == len(b)
    for x, y in zip(a, b):
        assert x.keys() == y.keys(), x["date"]
        for k in x:
            vx, vy = x[k], y[k]
            if isinstance(vx, np.ndarray):
                assert np.array_equal(vx, vy), (x["date"], k)
            elif isinstance(vx, float) and np.isnan(vx):
                assert np.isnan(vy), (x["date"], k)
            else:
                assert vx == vy, (x["date"], k)
    return len(a)


# ---------------------------------------------------------------- 指標
def stats(daily, tr):
    m = E.metrics(daily, tr)
    if len(tr):
        g = tr.groupby(tr.date.str[:4])
        m["yearly"] = {y: dict(n=int(len(x)), wr=float((x.pnl > 0).mean()),
                               ev_pct=float(x.pnl_pct.mean()), ev_pts=float(x.pnl.mean()),
                               tot_pct=float(x.pnl_pct.sum()), tot_pts=float(x.pnl.sum()))
                       for y, x in g}
    else:
        m["yearly"] = {}
    m["n_eval_days"] = int(len(daily))
    return m


def paired_block_bootstrap(dc, db, active_c, active_b):
    """配對 circular block bootstrap：以日曆交易日為單位、block=10、B=5000、seed=42；
    同一組重抽日同時套用候選與 BASE，各自重算 EV%（出勤筆 pnl% 平均），回傳 ΔEV% 分布。"""
    T = len(dc)
    rng = np.random.default_rng(SEED)
    nb = int(np.ceil(T / BLOCK))
    out = np.empty(B)
    for i in range(B):
        starts = rng.integers(0, T, nb)
        idx = (starts[:, None] + np.arange(BLOCK)[None, :]).ravel()[:T] % T
        ac, ab = active_c[idx], active_b[idx]
        evc = dc[idx][ac].mean() if ac.any() else np.nan
        evb = db[idx][ab].mean() if ab.any() else np.nan
        out[i] = evc - evb
    return out


def clean(x):
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, (np.floating, float)):
        return None if np.isnan(x) else float(x)
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, np.bool_):
        return bool(x)
    return x


def main():
    if len(sys.argv) > 1:
        sys.exit("拒跑：本腳本不接受命令列參數。")
    head, fin_commit = require_committed()
    E.check_fingerprints()
    fin = json.loads(FIN.read_text())
    assert fin["spec_commit"] == "8621dbb"
    if not fin.get("finalist"):
        sys.exit("v21_finalist.json 結論為無候選，不跑驗證段。")
    cand_id = fin["finalist"]["id"]
    cfg = fin["finalist"]["cfg"]
    for k in ("trail",):
        if cfg.get(k) is not None:
            cfg[k] = tuple(cfg[k])
    for k in ("vol", "entry", "filt"):
        if cfg.get(k) is not None:
            cfg[k] = tuple(cfg[k])
    assert set(cfg) == set(E.BASE_CFG)
    consts = fin["train_constants"]          # 訓練段寫死的常數，驗證段不重算

    n_parity = loader_parity_selftest()

    # ---- 驗證段（只跑一次）
    days = load_days_window(VAL_START, VAL_END)
    assert days and days[0]["date"] >= VAL_START and days[-1]["date"] <= VAL_END
    res = {}
    for name, c in (("cand", cfg), ("base", E.BASE_CFG)):
        for slip in (0.0, 1.0, 2.0):
            res[(name, slip)] = E.run_variant(days, c, consts, cost=E.COST_MOD, slip=slip)
    dc, tc = res[("cand", 0.0)]
    db, tb = res[("base", 0.0)]
    assert (dc.date.to_numpy() == db.date.to_numpy()).all(), "日期集合不同"
    assert dc.date.max() < FORWARD_START
    mc, mb = stats(dc, tc), stats(db, tb)
    s1c, s1b = E.metrics(*res[("cand", 1.0)]), E.metrics(*res[("base", 1.0)])
    s2c, s2b = E.metrics(*res[("cand", 2.0)]), E.metrics(*res[("base", 2.0)])

    d_wr = mc["wr"] - mb["wr"]
    d_ev = mc["ev_pct"] - mb["ev_pct"]
    d_ev1 = s1c["ev_pct"] - s1b["ev_pct"]
    d_ev2 = s2c["ev_pct"] - s2b["ev_pct"]
    boot = paired_block_bootstrap(dc.pnl_pct.to_numpy(), db.pnl_pct.to_numpy(),
                                  dc.active.to_numpy(bool), db.active.to_numpy(bool))
    lb90 = float(np.nanpercentile(boot, 10))

    V = {
        "V1": dict(rule="WR_cand − WR_base ≥ +2.0 個百分點", d_wr=d_wr,
                   pass_=bool(d_wr >= V1_MIN_DWR)),
        "V2": dict(rule="ΔEV% ≥ +0.014%／筆（滑價 0），且滑價 1 點／邊 ΔEV% > 0",
                   d_ev_pct_slip0=d_ev, d_ev_pct_slip1=d_ev1, d_ev_pct_slip2_report=d_ev2,
                   pass_=bool(d_ev >= V2_MIN_DEV_PCT and d_ev1 > 0)),
        "V3": dict(rule="MDD_cand ≥ MDD_base（點，含起始權益 0）", mdd_cand=mc["mdd"],
                   mdd_base=mb["mdd"], pass_=bool(mc["mdd"] >= mb["mdd"])),
        "V4": dict(rule="配對 circular block bootstrap（交易日、block=10、B=5000、seed=42）"
                        "ΔEV% 單尾 90% 下界 > 0", lower90=lb90,
                   boot_mean=float(np.nanmean(boot)), boot_n_nan=int(np.isnan(boot).sum()),
                   T_days=int(len(dc)), pass_=bool(lb90 > 0)),
        "V5": dict(rule="n_val ≥ 60 且 ≥ 0.5 × n_val(BASE)", n_cand=mc["n"], n_base=mb["n"],
                   pass_=bool(mc["n"] >= V5_MIN_N and mc["n"] >= 0.5 * mb["n"])),
    }
    all_pass = all(v["pass_"] for v in V.values())
    for v in V.values():
        v["pass"] = v.pop("pass_")

    def pack(m, s1, s2):
        return dict(n=m["n"], wr=m["wr"], ev_pct=m["ev_pct"], ev_pts=m["ev_pts"],
                    tot_pct=m["tot_pct"], tot_pts=m["tot_pts"], mdd=m["mdd"],
                    stop_rate=m.get("stop_rate"), max_loss=m.get("max_loss"),
                    n_eval_days=m["n_eval_days"], ev_pct_slip1=s1["ev_pct"],
                    ev_pct_slip2=s2["ev_pct"], yearly=m["yearly"])

    out = dict(
        spec="docs/v5-research-spec.md", spec_commit="8621dbb",
        inherits="docs/v4-research-spec.md", inherits_commit="45a9888",
        finalist_file_commit=fin_commit, head_at_run=head,
        period=[VAL_START, VAL_END], first_eval_day=dc.date.min(),
        last_eval_day=dc.date.max(), fill_model="gap", cost_points=E.COST_MOD,
        candidate=dict(id=cand_id, cfg=cfg), loader_parity_train_days=n_parity,
        cand=pack(mc, s1c, s2c), base=pack(mb, s1b, s2b),
        delta=dict(d_wr=d_wr, d_ev_pct=d_ev, d_ev_pts=mc["ev_pts"] - mb["ev_pts"],
                   d_tot_pct=mc["tot_pct"] - mb["tot_pct"],
                   d_tot_pts=mc["tot_pts"] - mb["tot_pts"], d_mdd=mc["mdd"] - mb["mdd"]),
        criteria=V, all_V1_V5_pass=all_pass,
        conclusion=("驗證段 V1～V5 全過（待歷史段 H1／H2）" if all_pass
                    else "驗證段未通過＝v5 不採用（不跑歷史段）"),
        note="總損益（% 與點數）照列、不入判準（v5 刪除 V6）。")
    (OUT / "v21_validation.json").write_text(
        json.dumps(clean(out), ensure_ascii=False, indent=1))
    print(json.dumps(clean(dict(cand=out["cand"], base=out["base"], delta=out["delta"],
                                criteria=V, all_pass=all_pass)),
                     ensure_ascii=False, indent=1))

    if not all_pass:
        print("驗證段未全過：不跑歷史段。")
        return

    # ---- 歷史段（v4 §5）：成本 0、% 尺度；開盤桶一律延遲一根（09:01 open），BASE 與候選同
    assert cfg["entry"] is None or cfg["entry"][0] != "gap", "F2c 歷史段不適用"
    hdays = E.load_days("hist")

    def hist_cfg(c):
        c = dict(c)
        if c["entry"] is None:
            c["entry"] = ("delay", 1)          # 09:00+1 → 09:01 open
        # F2a／F2b 的「08:45＋N」對應「09:00＋N」：day_decision 依 era 以 540 為基準
        return c

    hc_d, hc_t = E.run_variant(hdays, hist_cfg(cfg), consts, cost=E.COST_HIST, slip=0.0)
    hb_d, hb_t = E.run_variant(hdays, hist_cfg(E.BASE_CFG), consts, cost=E.COST_HIST,
                               slip=0.0)
    assert (hc_d.date.to_numpy() == hb_d.date.to_numpy()).all()
    hc, hb = stats(hc_d, hc_t), stats(hb_d, hb_t)
    years = sorted(set(hc["yearly"]) | set(hb["yearly"]))
    yd = {y: (hc["yearly"].get(y, {}).get("ev_pct", np.nan)
              - hb["yearly"].get(y, {}).get("ev_pct", np.nan)) for y in years}
    n_pos = int(sum(1 for v in yd.values() if v > 0))
    H = {"H1": dict(rule="全期 ΔEV% ≥ 0 且 ΔWR ≥ 0", d_ev_pct=hc["ev_pct"] - hb["ev_pct"],
                    d_wr=hc["wr"] - hb["wr"],
                    pass_=bool(hc["ev_pct"] - hb["ev_pct"] >= 0 and hc["wr"] - hb["wr"] >= 0)),
         "H2": dict(rule="18 年中 ΔEV% > 0 的年數 ≥ 9", n_years=len(years),
                    n_pos_years=n_pos, yearly_d_ev_pct=yd, pass_=bool(n_pos >= H2_MIN_YEARS))}
    for v in H.values():
        v["pass"] = v.pop("pass_")
    hout = dict(spec_commit="8621dbb", period=[E.HIST_START, E.HIST_END],
                proxy="TAIEX 1 分 K", cost=E.COST_HIST,
                entry_note="開盤桶 BASE 與候選皆改 09:01 open（v4 §5.2）",
                cand=dict(n=hc["n"], wr=hc["wr"], ev_pct=hc["ev_pct"], tot_pct=hc["tot_pct"],
                          mdd_pts=hc["mdd"], yearly=hc["yearly"]),
                base=dict(n=hb["n"], wr=hb["wr"], ev_pct=hb["ev_pct"], tot_pct=hb["tot_pct"],
                          mdd_pts=hb["mdd"], yearly=hb["yearly"]),
                criteria=H, all_pass=all(v["pass"] for v in H.values()))
    (OUT / "v21_hist.json").write_text(json.dumps(clean(hout), ensure_ascii=False, indent=1))
    print(json.dumps(clean(dict(cand=hout["cand"] | {"yearly": None},
                                base=hout["base"] | {"yearly": None}, criteria=H)),
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
