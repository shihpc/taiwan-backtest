#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
v5 研究 第一段：依 v5 閘門選出最終候選（規格 docs/v5-research-spec.md，commit 8621dbb；
繼承 docs/v4-research-spec.md，commit 45a9888）。只讀訓練段（2023-08-14 ~ 2025-06-30）。
執行：python3 scripts/analysis21_v5_select.py（repo 根）

步驟（v5 §3 步驟 1～3）：
  1. 第一階段結果直接沿用 v4 的 output/v20_train_all.csv（不重新判定指標值），只依 v5 閘門
     T1～T6（刪除 T2b）重新判定通過者與排序。
     另：為自測與 §3.4 窺探量測，以同一程式（v4_engine＋analysis20_v4_train 的函式）重算 48 個
     變體的訓練段統計，斷言與 CSV 逐欄一致（重算結果不參與判定）。
  2. 第二階段組合依 v4 §3.2：每族取通過者前 2 名，跨族兩兩組合；組合變體的訓練段績效實跑；
     組合同樣須過 T1～T6（T5 依 v4 §3.2 組合定義，實作沿 analysis20_v4_train.py 的組合段）。
  3. 所有通過者中訓練段 ΔEV% 最高者為唯一最終候選（同值依 ΔWR，再依 MDD）。
輸出：
  output/v21_train_v5.csv   全部變體（第一階段 48＋第二階段組合）在 v5 閘門下的判定
  output/v21_finalist.json  最終候選完整參數（驗證腳本只讀此檔）
"""
import itertools
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import v4_engine as E  # noqa: E402
import analysis20_v4_train as V4  # noqa: E402  （只 import 函式；其 main() 不執行）

OUT = E.ROOT / "output"
V4_CSV = OUT / "v20_train_all.csv"
V4_FIN = OUT / "v20_finalist.json"
GATES_V5 = ["T1", "T2", "T3", "T4", "T5", "T6"]          # v5：刪除 T2b
SEED, B, BLOCK = 42, 5000, 10
FAMS = ["F1", "F2", "F3", "F4"]


def git_head():
    try:
        return subprocess.check_output(["git", "-C", str(E.ROOT), "rev-parse", "HEAD"],
                                       text=True).strip()
    except Exception:  # noqa: BLE001
        return None


def tobool(x):
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    return str(x).strip() == "True"


def main():
    E.check_fingerprints()
    v4 = pd.read_csv(V4_CSV)
    v4fin = json.loads(V4_FIN.read_text())
    consts = v4fin["train_constants"]          # F3b 分位門檻：沿用 v4 寫死值

    days = E.load_days("modern_train")
    # ---- 資料防護（沿 v4）：訓練段以外的日期一律不得出現
    assert all(E.TRAIN_START <= d["date"] <= E.TRAIN_END for d in days)
    assert not any(d["date"] >= E.VAL_START for d in days)

    # ---- 重算 F3b 分位門檻，須與 v4 寫死值相同（自測）
    v20 = np.array([E.vol_n(d, 20) for d in days if d["status"] == "ok"])
    v20 = v20[~np.isnan(v20)]
    for k, q in (("P80", 80), ("P90", 90), ("P20", 20)):
        assert float(np.percentile(v20, q)) == consts[k], k

    B0 = V4.full_stats(V4.evaluate(days, E.BASE_CFG, consts))
    eval_dates = B0["dates"]
    base_row = v4[v4.stage == 0].iloc[0]
    for k in ("n", "wr", "ev_pct", "tot_pct", "mdd"):
        assert np.isclose(B0[k], base_row[k], rtol=0, atol=1e-12), ("BASE", k)

    V1 = V4.stage1_variants()
    byid = {v["id"]: v for v in V1}
    cache = {}

    def run(vid, cfg):
        if vid not in cache:
            m = V4.full_stats(V4.evaluate(days, cfg, consts))
            assert (m["dates"] == eval_dates).all()
            cache[vid] = m
        return cache[vid]

    # ---- 第一階段：讀 v4 CSV、依 v5 閘門重新判定
    s1 = v4[v4.stage == 1].copy()
    assert len(s1) == 48 and set(s1.variant) == set(byid)
    for g in ["T1", "T2", "T2b", "T3", "T4", "T5", "T6", "pass_all"]:
        s1[g] = s1[g].map(tobool)
    # 自測：v4 pass_all ＝ T1～T6 且 T2b
    assert (s1.pass_all == s1[GATES_V5 + ["T2b"]].all(axis=1)).all()
    s1["pass_v5"] = s1[GATES_V5].all(axis=1)

    # 自測：以同一程式重算 48 個變體，與 CSV 逐欄一致（不參與判定）
    num_cols = ["n", "wr", "ev_pct", "ev_pts", "tot_pct", "tot_pts", "mdd", "d_wr",
                "d_ev_pct", "d_tot_pct", "h1_d_ev_pct", "h2_d_ev_pct", "h1_d_wr",
                "h2_d_wr", "slip1_d_ev_pct"]
    max_abs_diff = 0.0
    for _, r in s1.iterrows():
        m = run(r.variant, byid[r.variant]["cfg"])
        dl = V4.deltas(m, B0)
        re = dict(n=m["n"], wr=m["wr"], ev_pct=m["ev_pct"], ev_pts=m["ev_pts"],
                  tot_pct=m["tot_pct"], tot_pts=m["tot_pts"], mdd=m["mdd"],
                  d_wr=dl["d_wr"], d_ev_pct=dl["d_ev_pct"], d_tot_pct=dl["d_tot_pct"],
                  h1_d_ev_pct=dl["h1_d_ev"], h2_d_ev_pct=dl["h2_d_ev"],
                  h1_d_wr=dl["h1_d_wr"], h2_d_wr=dl["h2_d_wr"],
                  slip1_d_ev_pct=dl["slip1_d_ev"])
        for c in num_cols:
            a, b = re[c], r[c]
            if pd.isna(b) and (a is None or (isinstance(a, float) and np.isnan(a))):
                continue
            diff = abs(float(a) - float(b))
            max_abs_diff = max(max_abs_diff, diff)
            assert diff < 1e-9, (r.variant, c, a, b)
        g = V4.gates_basic(m, dl, B0)
        for k in ("T1", "T2", "T2b", "T3", "T4", "T6"):
            assert g[k] == r[k], (r.variant, k)

    def rk(d_ev, d_wr, mdd):
        return V4.rank_key(dict(d_ev_pct=d_ev, d_wr=d_wr, mdd=mdd))

    top2 = {}
    s1["fam_rank_v5"] = np.nan
    for fam in FAMS:
        ok = s1[(s1.family == fam) & s1.pass_v5].copy()
        ok = ok.loc[sorted(ok.index, key=lambda i: rk(ok.at[i, "d_ev_pct"],
                                                    ok.at[i, "d_wr"], ok.at[i, "mdd"]))]
        for i, idx in enumerate(ok.index):
            s1.at[idx, "fam_rank_v5"] = i + 1
        top2[fam] = list(ok.variant[:2])

    # ---- 第二階段：至多組合 2 族（沿 analysis20_v4_train.py 組合段）
    combos = []
    for fa, fb in itertools.combinations(FAMS, 2):
        for a in top2[fa]:
            for b in top2[fb]:
                combos.append((a, b))
    assert len(V1) + len(combos) <= V4.MAX_VARIANTS

    def merge(a, b):
        cfg = dict(E.BASE_CFG)
        for vid in (a, b):
            for k, val in byid[vid]["cfg"].items():
                if val != E.BASE_CFG[k]:
                    assert cfg[k] == E.BASE_CFG[k], (a, b, k)
                    cfg[k] = val
        return cfg

    s2rows, n_nb_checks = [], 0
    for a, b in combos:
        vid = f"{a}+{b}"
        cfg = merge(a, b)
        m = run(vid, cfg)
        dl = V4.deltas(m, B0)
        g = V4.gates_basic(m, dl, B0)
        parts, ok5 = [], True
        for comp, other in ((a, b), (b, a)):
            nb = V4.neighbors(byid[comp], V1)
            if nb:
                for w in nb:
                    nm = run(f"__nb__{w}+{other}", merge(w, other))
                    n_nb_checks += 1
                    x = V4.deltas(nm, B0)["d_ev_pct"]
                    parts.append(f"{w}+{other}:{x:+.4f}")
                    ok5 &= bool(x > 0)
            else:
                okh = bool(dl["h1_d_wr"] > 0 and dl["h2_d_wr"] > 0)
                parts.append(f"{comp}無數值鄰居→組合兩半ΔWR {dl['h1_d_wr']:+.4f}/"
                             f"{dl['h2_d_wr']:+.4f}")
                ok5 &= okh
        g["T5"] = bool(ok5)
        g["pass_v5"] = all(g[k] for k in GATES_V5)
        s2rows.append(dict(a=a, b=b, vid=vid, cfg=cfg, m=m, dl=dl, g=g,
                           nb="; ".join(parts),
                           star=bool(byid[a]["star"] or byid[b]["star"])))

    # ---- 輸出 CSV（第一階段沿 v4 欄位＋v5 判定；第二階段實跑）
    def row_from_m(stage, fam, sub, vid, star, cfg, m, dl, g, nbtxt, t5mode):
        p = {k: v for k, v in cfg.items() if v != E.BASE_CFG[k]}
        return dict(stage=stage, family=fam, sub=sub, variant=vid, star=star,
                    params=json.dumps(p, ensure_ascii=False),
                    n=m["n"], wr=m["wr"], ev_pct=m["ev_pct"], ev_pts=m["ev_pts"],
                    tot_pct=m["tot_pct"], tot_pts=m["tot_pts"], mdd=m["mdd"],
                    stop_rate=m.get("stop_rate"), max_loss=m.get("max_loss"),
                    es95=m["es95"], active_rate=m["active_rate"],
                    exposure_bars=m["exposure_bars"],
                    d_wr=dl.get("d_wr"), d_ev_pct=dl.get("d_ev_pct"),
                    d_ev_pts=dl.get("d_ev_pts"), d_tot_pct=dl.get("d_tot_pct"),
                    d_mdd=dl.get("d_mdd"), h1_d_ev_pct=dl.get("h1_d_ev"),
                    h2_d_ev_pct=dl.get("h2_d_ev"), h1_d_wr=dl.get("h1_d_wr"),
                    h2_d_wr=dl.get("h2_d_wr"), slip1_d_ev_pct=dl.get("slip1_d_ev"),
                    slip2_d_ev_pct=dl.get("slip2_d_ev"), neighbor_check=nbtxt,
                    t5_mode=t5mode, T1=g.get("T1"), T2=g.get("T2"), T2b=g.get("T2b"),
                    T3=g.get("T3"), T4=g.get("T4"), T5=g.get("T5"), T6=g.get("T6"),
                    pass_v4=g.get("pass_v4"), pass_v5=g.get("pass_v5"),
                    yearly_tot_pct=json.dumps(m["yearly_tot_pct"]))

    out = []
    b0 = v4[v4.stage == 0].iloc[0].to_dict()
    b0.update(pass_v4=None, pass_v5=None, source="v20_train_all.csv")
    out.append(b0)
    for _, r in s1.iterrows():
        d = r.to_dict()
        d["pass_v4"] = d.pop("pass_all")
        d["source"] = "v20_train_all.csv（沿用，未重新判定指標值）"
        for k in ("fam_rank", "overall_rank", "in_stage2"):
            d.pop(k, None)
        out.append(d)
    for c in s2rows:
        g = dict(c["g"])
        g["pass_v4"] = bool(g["pass_v5"] and g["T2b"])
        d = row_from_m(2, f"{byid[c['a']]['family']}+{byid[c['b']]['family']}",
                       f"{byid[c['a']]['sub']}+{byid[c['b']]['sub']}", c["vid"],
                       c["star"], c["cfg"], c["m"], c["dl"], g, c["nb"], "combo")
        d["source"] = "v21 實跑（訓練段）"
        out.append(d)
    df = pd.DataFrame(out)

    # ---- 定案（所有通過者中 ΔEV% 最高）
    cand = df[(df.stage > 0) & (df.pass_v5 == True)].copy()  # noqa: E712
    cand = cand.loc[sorted(cand.index, key=lambda i: rk(cand.at[i, "d_ev_pct"],
                                                      cand.at[i, "d_wr"], cand.at[i, "mdd"]))]
    df["fam_rank_v5"] = np.nan
    for fam in FAMS:
        for i, v in enumerate(s1[(s1.family == fam) & s1.pass_v5]
                              .sort_values("fam_rank_v5").variant):
            df.loc[df.variant == v, "fam_rank_v5"] = i + 1
    df["overall_rank_v5"] = np.nan
    for i, idx in enumerate(cand.index):
        df.at[idx, "overall_rank_v5"] = i + 1
    df["in_stage2_v5"] = (df.stage == 1) & df.variant.isin(sum(top2.values(), []))
    df.to_csv(OUT / "v21_train_v5.csv", index=False)

    final_vid = cand.variant.iloc[0] if len(cand) else None

    # ---- §3.4 White Reality Check（報告用，不作閘門；K＝48＋組合數）
    keys = list(s1.variant) + [c["vid"] for c in s2rows]
    D = np.column_stack([cache[k]["daily_pct"] - B0["daily_pct"] for k in keys])
    T, K = D.shape
    mu = D.mean(axis=0)
    rng = np.random.default_rng(SEED)
    nb_ = int(np.ceil(T / BLOCK))
    Vb = np.empty(B)
    fi = keys.index(final_vid) if final_vid else int(np.argmax(mu))
    bmf = np.empty(B)
    for i in range(B):
        starts = rng.integers(0, T, nb_)
        idx = (starts[:, None] + np.arange(BLOCK)[None, :]).ravel()[:T] % T
        bm = D[idx].mean(axis=0)
        Vb[i] = np.sqrt(T) * (bm - mu).max()
        bmf[i] = bm[fi] - mu[fi]
    wrc = dict(method="同 v4（analysis20_v4_train.py）：統計量＝√T×平均日損益差（%，候選−BASE，"
                      "空手日計 0）；circular block bootstrap block=10、B=5000、seed=42",
               T_days=int(T), K_variants=int(K),
               best_by_daily_mean=keys[int(np.argmax(mu))],
               best_daily_mean_diff_pct=float(mu.max()),
               p_reality_check_best=float((Vb >= np.sqrt(T) * mu.max()).mean()),
               finalist=final_vid,
               finalist_daily_mean_diff_pct=float(mu[fi]) if final_vid else None,
               p_finalist_snooping_adjusted=(float((Vb >= np.sqrt(T) * mu[fi]).mean())
                                             if final_vid else None),
               p_finalist_naive_single_test=(float((bmf >= mu[fi]).mean())
                                             if final_vid else None),
               note="不作閘門（v4 §3.4）。v5 的條件在看過 v4 訓練段結果後才改（v5 §2），"
                    "此 p 值不反映那層事後選擇。")

    # ---- finalist JSON
    def mclean(m):
        return {k: V4.nanfix(v) for k, v in m.items()
                if k not in ("daily_pct", "dates", "h1", "h2", "slip1", "slip2")}

    def gclean(g):
        return {k: bool(v) for k, v in g.items()}

    fin = dict(
        spec="docs/v5-research-spec.md", spec_commit="8621dbb",
        inherits="docs/v4-research-spec.md", inherits_commit="45a9888",
        code_head_at_run=git_head(),
        stage="第一段完成：依 v5 閘門選出最終候選；驗證段尚未跑",
        gates=GATES_V5, gates_note="v5 刪除 T2b（訓練段）與 V6（驗證段）",
        train_period=[E.TRAIN_START, E.TRAIN_END],
        val_period=["2025-07-01", "2026-08-20"],
        fingerprints=E.FINGERPRINTS, cost_points=E.COST_MOD, fill_model="gap",
        slip_main=0.0, train_constants=consts,
        stage1_source="output/v20_train_all.csv（v4，沿用）",
        stage1_passers_v5=list(s1[s1.pass_v5].variant),
        stage2_inputs=top2, n_stage2=len(combos), n_combo_neighbor_checks=n_nb_checks,
        stage2=[dict(id=c["vid"], cfg=c["cfg"], gates=gclean(c["g"]),
                     n=c["m"]["n"], d_ev_pct=c["dl"]["d_ev_pct"], d_wr=c["dl"]["d_wr"],
                     neighbor_check=c["nb"]) for c in s2rows],
        selftest=dict(rerun_vs_v4_csv_max_abs_diff=max_abs_diff,
                      note="48 個變體以同一程式重算，數值欄與 v4 CSV 逐欄 |差|<1e-9；"
                           "T1/T2/T2b/T3/T4/T6 判定一致"),
        base=dict(cfg=E.BASE_CFG, train=mclean(B0)),
        finalist=None, conclusion="無候選（不跑驗證段，v3-SL 維持現狀）",
        runner_up=list(cand.variant[1:3]), wrc=wrc)
    if final_vid:
        if final_vid in byid:
            cfg, fam, sub, star = (byid[final_vid]["cfg"], byid[final_vid]["family"],
                                   byid[final_vid]["sub"], byid[final_vid]["star"])
            g = {k: bool(s1.loc[s1.variant == final_vid, k].iloc[0])
                 for k in ["T1", "T2", "T2b", "T3", "T4", "T5", "T6", "pass_v5"]}
        else:
            c = next(c for c in s2rows if c["vid"] == final_vid)
            cfg, star = c["cfg"], c["star"]
            fam = f"{byid[c['a']]['family']}+{byid[c['b']]['family']}"
            sub = f"{byid[c['a']]['sub']}+{byid[c['b']]['sub']}"
            g = gclean(c["g"])
        m = cache[final_vid]
        fin.update(finalist=dict(id=final_vid, family=fam, sub=sub, star=star, cfg=cfg,
                                 train=mclean(m),
                                 delta_vs_base={k: V4.nanfix(v)
                                                for k, v in V4.deltas(m, B0).items()},
                                 gates=g),
                   conclusion="有唯一最終候選（commit 後才可跑驗證段）")
    (OUT / "v21_finalist.json").write_text(
        json.dumps(fin, ensure_ascii=False, indent=1, default=V4.nanfix))

    # ---- 主控台摘要
    pd.set_option("display.width", 250)
    print(f"BASE: n={B0['n']} WR={B0['wr']:.4f} EV%={B0['ev_pct']:.4f} "
          f"EVpts={B0['ev_pts']:.2f} TOT%={B0['tot_pct']:.3f} "
          f"TOTpts={B0['tot_pts']:.0f} MDD={B0['mdd']:.0f}")
    print("rerun vs v4 CSV max|diff|:", max_abs_diff)
    print("stage1 passers (v5):", list(s1[s1.pass_v5].variant))
    print("stage2 inputs:", top2, "combos:", len(combos), "nb checks:", n_nb_checks)
    show = df[df.stage == 2][["variant", "n", "wr", "ev_pct", "tot_pct", "mdd", "d_wr",
                              "d_ev_pct", "d_tot_pct", "T1", "T2", "T2b", "T3", "T4",
                              "T5", "T6", "pass_v5", "neighbor_check"]]
    print(show.to_string(index=False))
    print("passers ranked:", list(cand.variant))
    print("FINAL:", final_vid)
    print("WRC:", json.dumps({k: v for k, v in wrc.items() if k not in ("method", "note")},
                             ensure_ascii=False))


if __name__ == "__main__":
    main()
