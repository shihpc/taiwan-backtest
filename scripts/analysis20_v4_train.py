#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
v4 研究 §3 訓練段搜尋（2023-08-14 ~ 2025-06-30，只讀訓練段）。
執行：python3 scripts/analysis20_v4_train.py（repo 根；需先通過 analysis20_v4_reconcile.py）
輸出：
  output/v20_train_all.csv       全部變體訓練段統計（規格 §3.3 檔名）
  output/v20_finalist.json       最終候選完整參數＋訓練段算出的常數（規格 §3.3 檔名）
  output/v20_train_variants.csv  與 v20_train_all.csv 相同內容（派工指定檔名的副本）
  output/v20_train_final.json    與 v20_finalist.json 相同內容（派工指定檔名的副本）
  output/v20_train_wrc.json      §3.4 White Reality Check（報告用，不作閘門）
"""
import itertools
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import v4_engine as E  # noqa: E402

OUT = E.ROOT / "output"
SEED, B, BLOCK = 42, 5000, 10
MAX_VARIANTS = 72


# ---------------------------------------------------------------- 變體定義（規格 §2，寫死）
def stage1_variants():
    V = []   # dict(id, family, sub, cfg, coord, star)

    def add(vid, fam, sub, star=False, coord=None, **kw):
        V.append(dict(id=vid, family=fam, sub=sub, cfg=dict(E.BASE_CFG, **kw),
                      coord=coord, star=star))
    for i, n in enumerate([10, 20]):
        for j, k in enumerate([0.5, 0.75, 1.0, 1.25]):
            add(f"F1a_n{n}_k{k}", "F1", "F1a", star=(n == 20 and k in (0.5, 1.0)),
                coord=(i, j), vol=(n, k))
    for i, a in enumerate([0.5, 1.0, 1.5]):
        for j, t in enumerate([0.5, 1.0]):
            add(f"F1b_a{a}R_t{t}R", "F1", "F1b", coord=(i, j), trail=(a, t))
    for i, b in enumerate([0.5, 1.0, 1.5]):
        add(f"F1c_b{b}R", "F1", "F1c", star=(b in (1.0, 1.5)), coord=(i,), be=b)
    for i, m in enumerate([30, 60, 90]):
        add(f"F1d_m{m}", "F1", "F1d", star=(m == 60), coord=(i,), tstop=m)
    for i, N in enumerate([5, 15, 30]):
        add(f"F2a_N{N}", "F2", "F2a", coord=(i,), entry=("delay", N))
    for i, N in enumerate([5, 15, 30]):
        add(f"F2b_N{N}", "F2", "F2b", coord=(i,), entry=("confirm", N))
    for i, G in enumerate([0.005, 0.01]):
        add(f"F2c_G{G}", "F2", "F2c", coord=(i,), entry=("gap", G))
    for i, L in enumerate([20, 60]):
        add(f"F3a_L{L}", "F3", "F3a", coord=(i,), filt=("trend", L))
    add("F3b_skip_ge_P80", "F3", "F3b_hi", coord=(0,), filt=("volhi", "P80"))
    add("F3b_skip_ge_P90", "F3", "F3b_hi", coord=(1,), filt=("volhi", "P90"))
    add("F3b_skip_le_P20", "F3", "F3b_lo", coord=None, filt=("vollo", "P20"))
    add("F3c_same", "F3", "F3c", coord=None, filt=("prevdir", "same"))
    add("F3c_opp", "F3", "F3c", coord=None, filt=("prevdir", "opp"))
    T1S, T2S = [0.0075, 0.01, 0.0125], [0.0175, 0.02, 0.0225]
    for i, t1 in enumerate(T1S):
        for j, t2 in enumerate(T2S):
            if (t1, t2) == (0.01, 0.02):
                continue     # = BASE
            star = (t1 == 0.01) != (t2 == 0.02)   # 單變量擾動四格
            add(f"F4a_t1{t1}_t2{t2}", "F4", "F4a", star=star, coord=(i, j), t1=t1, t2=t2)
    for name in E.F4B_ACTIONS:
        add(f"F4b_{name}", "F4", "F4b", coord=None, act=name)
    assert len(V) == 48, len(V)
    return V


def neighbors(v, V):
    if v["coord"] is None:
        return []
    out = []
    for w in V:
        if w["sub"] != v["sub"] or w["coord"] is None or w["id"] == v["id"]:
            continue
        diff = [abs(a - b) for a, b in zip(v["coord"], w["coord"])]
        if sum(diff) == 1:
            out.append(w["id"])
    return out


# ---------------------------------------------------------------- 評估
def evaluate(days, cfg, consts):
    res = {}
    for slip in (0.0, 1.0, 2.0):
        daily, tr = E.run_variant(days, cfg, consts, cost=E.COST_MOD, slip=slip)
        res[slip] = (daily, tr)
    return res


def seg_metrics(daily, tr, lo, hi):
    m = (daily.date >= lo) & (daily.date <= hi)
    mt = (tr.date >= lo) & (tr.date <= hi) if len(tr) else []
    return E.metrics(daily[m], tr[mt] if len(tr) else tr)


def full_stats(res):
    daily, tr = res[0.0]
    m = E.metrics(daily, tr)
    m["h1"] = seg_metrics(daily, tr, E.TRAIN_START, E.HALF1_END)
    m["h2"] = seg_metrics(daily, tr, "2024-07-01", E.TRAIN_END)
    m["slip1"] = E.metrics(*res[1.0])
    m["slip2"] = E.metrics(*res[2.0])
    p = tr.pnl.to_numpy() if len(tr) else np.array([])
    m["active_rate"] = len(tr) / len(daily) if len(daily) else np.nan
    m["es95"] = float(np.mean(np.sort(p)[:max(1, int(np.ceil(0.05 * len(p))))])) \
        if len(p) else np.nan
    m["exposure_bars"] = float((tr.exit_i - tr.ei + 1).mean()) if len(tr) else np.nan
    m["yearly_tot_pct"] = ({k: round(v, 3) for k, v in
                            tr.groupby(tr.date.str[:4]).pnl_pct.sum().items()}
                           if len(tr) else {})
    m["daily_pct"] = daily.sort_values("date").pnl_pct.to_numpy()
    m["dates"] = daily.sort_values("date").date.to_numpy()
    return m


def deltas(m, b):
    return dict(d_wr=m["wr"] - b["wr"], d_ev_pct=m["ev_pct"] - b["ev_pct"],
                d_ev_pts=m["ev_pts"] - b["ev_pts"], d_tot_pct=m["tot_pct"] - b["tot_pct"],
                d_mdd=m["mdd"] - b["mdd"],
                h1_d_ev=m["h1"]["ev_pct"] - b["h1"]["ev_pct"],
                h2_d_ev=m["h2"]["ev_pct"] - b["h2"]["ev_pct"],
                h1_d_wr=m["h1"]["wr"] - b["h1"]["wr"],
                h2_d_wr=m["h2"]["wr"] - b["h2"]["wr"],
                slip1_d_ev=m["slip1"]["ev_pct"] - b["slip1"]["ev_pct"],
                slip2_d_ev=m["slip2"]["ev_pct"] - b["slip2"]["ev_pct"])


def gates_basic(m, dl, b):
    g = {}
    g["T1"] = m["n"] >= max(100, 0.5 * b["n"])
    g["T2"] = bool(dl["d_wr"] > 0 and dl["d_ev_pct"] > 0)
    g["T2b"] = bool(m["tot_pct"] >= b["tot_pct"])
    g["T3"] = bool(m["mdd"] >= b["mdd"])
    g["T4"] = bool(dl["h1_d_ev"] > 0 and dl["h2_d_ev"] > 0)
    g["T6"] = bool(dl["slip1_d_ev"] > 0)
    return g


def nanfix(x):
    if isinstance(x, (float, np.floating)) and np.isnan(x):
        return None
    if isinstance(x, (np.floating,)):
        return float(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    return x


def rank_key(r):
    return (-r["d_ev_pct"], -r["d_wr"], -r["mdd"])


def git_head():
    try:
        return subprocess.check_output(["git", "-C", str(E.ROOT), "rev-parse", "HEAD"],
                                       text=True).strip()
    except Exception:  # noqa: BLE001
        return None


def main():
    E.check_fingerprints()
    days = E.load_days("modern_train")
    # ---- 防護：訓練段以外的日期一律不得出現
    assert all(E.TRAIN_START <= d["date"] <= E.TRAIN_END for d in days)
    assert not any(d["date"] >= E.VAL_START for d in days)

    # ---- F3b 分位門檻（只用訓練段可評估日的 vol20，寫死於結果檔）
    v20 = np.array([E.vol_n(d, 20) for d in days if d["status"] == "ok"])
    v20 = v20[~np.isnan(v20)]
    consts = {"P80": float(np.percentile(v20, 80)), "P90": float(np.percentile(v20, 90)),
              "P20": float(np.percentile(v20, 20)),
              "_note": "vol20＝前 20 交易日日盤振幅/前日收盤平均；分位取訓練段 status=ok 且 "
                       "vol20 非缺值之日（numpy linear）", "_n_days": int(len(v20))}

    base_res = evaluate(days, E.BASE_CFG, consts)
    B0 = full_stats(base_res)
    eval_dates = B0["dates"]

    V1 = stage1_variants()
    byid = {v["id"]: v for v in V1}
    stats, cache = {}, {}

    def run(vid, cfg):
        if vid not in cache:
            m = full_stats(evaluate(days, cfg, consts))
            assert (m["dates"] == eval_dates).all()
            cache[vid] = m
        return cache[vid]

    rows = []
    for v in V1:
        m = run(v["id"], v["cfg"])
        dl = deltas(m, B0)
        stats[v["id"]] = (m, dl)
    # T5（單族）
    for v in V1:
        m, dl = stats[v["id"]]
        g = gates_basic(m, dl, B0)
        nb = neighbors(v, V1)
        if nb:
            chk = {w: stats[w][1]["d_ev_pct"] for w in nb}
            g["T5"] = all(x > 0 and x >= 0.5 * dl["d_ev_pct"] for x in chk.values())
            nbtxt = "; ".join(f"{w}:{x:+.4f}" for w, x in chk.items())
            t5mode = "neighbors"
        else:
            g["T5"] = bool(dl["h1_d_wr"] > 0 and dl["h2_d_wr"] > 0)
            nbtxt = f"無數值鄰居→兩半ΔWR h1 {dl['h1_d_wr']:+.4f} h2 {dl['h2_d_wr']:+.4f}"
            t5mode = "halves_dWR"
        g["pass"] = all(g[k] for k in ["T1", "T2", "T2b", "T3", "T4", "T5", "T6"])
        rows.append(dict(stage=1, family=v["family"], sub=v["sub"], variant=v["id"],
                         star=v["star"], cfg=v["cfg"], m=m, dl=dl, g=g,
                         neighbors=nbtxt, t5mode=t5mode))

    # ---- 第一階段排名、每族取前 2
    top2 = {}
    for fam in ["F1", "F2", "F3", "F4"]:
        ok = [r for r in rows if r["family"] == fam and r["g"]["pass"]]
        ok.sort(key=lambda r: rank_key(dict(d_ev_pct=r["dl"]["d_ev_pct"],
                                            d_wr=r["dl"]["d_wr"], mdd=r["m"]["mdd"])))
        for i, r in enumerate(ok):
            r["fam_rank"] = i + 1
        top2[fam] = [r["variant"] for r in ok[:2]]

    # ---- 第二階段：至多組合 2 族
    combos = []
    for fa, fb in itertools.combinations(["F1", "F2", "F3", "F4"], 2):
        for a in top2[fa]:
            for b in top2[fb]:
                combos.append((a, b))
    assert len(V1) + len(combos) <= MAX_VARIANTS

    def merge(a, b):
        cfg = dict(E.BASE_CFG)
        for vid in (a, b):
            for k, val in byid[vid]["cfg"].items():
                if val != E.BASE_CFG[k]:
                    assert cfg[k] == E.BASE_CFG[k], (a, b, k)
                    cfg[k] = val
        return cfg

    n_nb_checks = 0
    for a, b in combos:
        vid = f"{a}+{b}"
        m = run(vid, merge(a, b))
        dl = deltas(m, B0)
        g = gates_basic(m, dl, B0)
        parts, ok5 = [], True
        for comp, other in ((a, b), (b, a)):
            nb = neighbors(byid[comp], V1)
            if nb:
                for w in nb:
                    nm = run(f"__nb__{w}+{other}", merge(w, other))
                    n_nb_checks += 1
                    x = deltas(nm, B0)["d_ev_pct"]
                    parts.append(f"{w}+{other}:{x:+.4f}")
                    ok5 &= x > 0
            else:
                okh = dl["h1_d_wr"] > 0 and dl["h2_d_wr"] > 0
                parts.append(f"{comp}無數值鄰居→組合兩半ΔWR {dl['h1_d_wr']:+.4f}/"
                             f"{dl['h2_d_wr']:+.4f}")
                ok5 &= okh
        g["T5"] = bool(ok5)
        g["pass"] = all(g[k] for k in ["T1", "T2", "T2b", "T3", "T4", "T5", "T6"])
        star = byid[a]["star"] or byid[b]["star"]
        rows.append(dict(stage=2, family=f"{byid[a]['family']}+{byid[b]['family']}",
                         sub=f"{byid[a]['sub']}+{byid[b]['sub']}", variant=vid,
                         star=star, cfg=merge(a, b), m=m, dl=dl, g=g,
                         neighbors="; ".join(parts), t5mode="combo"))

    n_variants = len(rows)
    assert n_variants <= MAX_VARIANTS

    # ---- 定案
    passers = [r for r in rows if r["g"]["pass"]]
    passers.sort(key=lambda r: rank_key(dict(d_ev_pct=r["dl"]["d_ev_pct"],
                                             d_wr=r["dl"]["d_wr"], mdd=r["m"]["mdd"])))
    for i, r in enumerate(passers):
        r["overall_rank"] = i + 1
    final = passers[0] if passers else None

    # ---- §3.4 White Reality Check（日損益% 差序列，circular block bootstrap）
    D = np.column_stack([r["m"]["daily_pct"] - B0["daily_pct"] for r in rows])
    T, K = D.shape
    mu = D.mean(axis=0)
    rng = np.random.default_rng(SEED)
    nb_ = int(np.ceil(T / BLOCK))
    Vstat = np.sqrt(T) * mu.max()
    Vb = np.empty(B)
    boot_means_final = np.empty(B)
    fi = rows.index(final) if final else int(np.argmax(mu))
    for i in range(B):
        starts = rng.integers(0, T, nb_)
        idx = (starts[:, None] + np.arange(BLOCK)[None, :]).ravel()[:T] % T
        bm = D[idx].mean(axis=0)
        Vb[i] = np.sqrt(T) * (bm - mu).max()
        boot_means_final[i] = bm[fi] - mu[fi]
    p_rc = float((Vb >= Vstat).mean())
    # 最終候選的窺探校正 p：以其自身統計量對照「全體變體中心化最大值」的分布
    p_final_rc = float((Vb >= np.sqrt(T) * mu[fi]).mean())
    p_final_naive = float((boot_means_final >= mu[fi]).mean())
    wrc = dict(method="White (2000) Reality Check；統計量＝√T×平均日損益差（%，候選−BASE，"
                      "空手日計 0）；circular block bootstrap block=10、B=5000、seed=42；"
                      "同一組重抽日套用全部變體",
               T_days=int(T), K_variants=int(K), best_by_daily_mean=rows[int(np.argmax(mu))]["variant"],
               best_daily_mean_diff_pct=float(mu.max()),
               p_reality_check_best=p_rc,
               finalist=(final["variant"] if final else None),
               finalist_daily_mean_diff_pct=float(mu[fi]) if final else None,
               p_finalist_snooping_adjusted=(p_final_rc if final else None),
               p_finalist_naive_single_test=(p_final_naive if final else None),
               note="不作閘門（規格 §3.4）。p_finalist_snooping_adjusted＝最終候選統計量在"
                    "『K 個變體中心化最大值』bootstrap 分布中的右尾比例。")
    (OUT / "v20_train_wrc.json").write_text(json.dumps(wrc, ensure_ascii=False, indent=1))

    # ---- 輸出 CSV
    def flat(r):
        m, dl, g = r["m"], r["dl"], r["g"]
        cfg = {k: v for k, v in r["cfg"].items() if v != E.BASE_CFG[k]}
        return dict(
            stage=r["stage"], family=r["family"], sub=r["sub"], variant=r["variant"],
            star=r.get("star", False), params=json.dumps(cfg, ensure_ascii=False),
            n=m["n"], wr=m["wr"], ev_pct=m["ev_pct"], ev_pts=m["ev_pts"],
            tot_pct=m["tot_pct"], tot_pts=m["tot_pts"], mdd=m["mdd"],
            stop_rate=m.get("stop_rate"), max_loss=m.get("max_loss"),
            es95=m["es95"], active_rate=m["active_rate"], exposure_bars=m["exposure_bars"],
            d_wr=dl.get("d_wr"), d_ev_pct=dl.get("d_ev_pct"), d_ev_pts=dl.get("d_ev_pts"),
            d_tot_pct=dl.get("d_tot_pct"), d_mdd=dl.get("d_mdd"),
            h1_d_ev_pct=dl.get("h1_d_ev"), h2_d_ev_pct=dl.get("h2_d_ev"),
            h1_d_wr=dl.get("h1_d_wr"), h2_d_wr=dl.get("h2_d_wr"),
            slip1_d_ev_pct=dl.get("slip1_d_ev"), slip2_d_ev_pct=dl.get("slip2_d_ev"),
            neighbor_check=r.get("neighbors", ""), t5_mode=r.get("t5mode", ""),
            T1=g.get("T1"), T2=g.get("T2"), T2b=g.get("T2b"), T3=g.get("T3"),
            T4=g.get("T4"), T5=g.get("T5"), T6=g.get("T6"), pass_all=g.get("pass"),
            fam_rank=r.get("fam_rank"), overall_rank=r.get("overall_rank"),
            in_stage2=(r["stage"] == 1 and r["variant"] in sum(top2.values(), [])),
            yearly_tot_pct=json.dumps(m["yearly_tot_pct"]))
    base_row = dict(stage=0, family="BASE", sub="BASE", variant="BASE_v3SL", star=False,
                    cfg=E.BASE_CFG, m=B0, dl={}, g={})
    df = pd.DataFrame([flat(base_row)] + [flat(r) for r in rows])
    df.to_csv(OUT / "v20_train_all.csv", index=False)
    shutil.copyfile(OUT / "v20_train_all.csv", OUT / "v20_train_variants.csv")

    # ---- finalist JSON
    def mclean(m):
        return {k: nanfix(v) for k, v in m.items()
                if k not in ("daily_pct", "dates", "h1", "h2", "slip1", "slip2")}
    fin = dict(
        spec="docs/v4-research-spec.md", spec_commit="45a9888",
        code_head_at_run=git_head(), stage="訓練段（第一階段）完成、未跑驗證段",
        train_period=[E.TRAIN_START, E.TRAIN_END], fingerprints=E.FINGERPRINTS,
        cost_points=E.COST_MOD, fill_model="gap", slip_main=0.0,
        train_constants=consts, n_variants_evaluated=n_variants,
        n_stage1=len(V1), n_stage2=len(combos), n_combo_neighbor_checks=n_nb_checks,
        stage2_inputs=top2,
        base=dict(cfg=E.BASE_CFG, train=mclean(B0)),
        finalist=None, conclusion="無候選（不跑驗證段，v3-SL 維持現狀）",
        runner_up=[r["variant"] for r in passers[1:3]],
        wrc=wrc)
    if final:
        fin.update(finalist=dict(id=final["variant"], family=final["family"],
                                 sub=final["sub"], star=final["star"], cfg=final["cfg"],
                                 train=mclean(final["m"]),
                                 delta_vs_base={k: nanfix(v) for k, v in final["dl"].items()},
                                 gates=final["g"]),
                   conclusion="有唯一最終候選（待 commit 後跑驗證段）")
    txt = json.dumps(fin, ensure_ascii=False, indent=1, default=nanfix)
    (OUT / "v20_finalist.json").write_text(txt)
    (OUT / "v20_train_final.json").write_text(txt)

    # ---- 主控台摘要
    pd.set_option("display.width", 250)
    print(f"BASE: n={B0['n']} WR={B0['wr']:.4f} EV%={B0['ev_pct']:.4f} "
          f"EVpts={B0['ev_pts']:.2f} TOT%={B0['tot_pct']:.3f} TOTpts={B0['tot_pts']:.0f} "
          f"MDD={B0['mdd']:.0f}")
    print("F3b consts:", {k: v for k, v in consts.items() if not k.startswith('_')})
    show = df[df.stage > 0][["stage", "variant", "star", "n", "wr", "ev_pct", "tot_pct",
                             "mdd", "d_wr", "d_ev_pct", "d_tot_pct", "T1", "T2", "T2b",
                             "T3", "T4", "T5", "T6", "pass_all"]]
    print(show.to_string(index=False, float_format=lambda x: f"{x:.4f}"))
    print("stage2 inputs:", top2, "combos:", len(combos), "nb checks:", n_nb_checks)
    print("variants evaluated:", n_variants)
    print("FINAL:", final["variant"] if final else None)
    print("WRC:", json.dumps({k: v for k, v in wrc.items() if k not in ('method', 'note')},
                             ensure_ascii=False))


if __name__ == "__main__":
    main()
