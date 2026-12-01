# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Summarise fi_campaign.py result directories (06 M5 accounting rules).

  python3 fi_report.py OUT_DIR [OUT_DIR ...] [--json summary.json]

Per (workload, netlist):
  * categories, injection checks, throughput (campaign.json timing)
  * per stratum x fault model: n, counts per category, the SDC proportion
    with its two-sided 95 % Clopper-Pearson interval
  * composition, separately for SEU (sequential area) and SET
    (combinational area) -- the two models are never added, as there is no
    measured ratio of their per-area rates:
        rate_S  = sum_h W_h p_h,   W_h = A_h / sum_{h in S} A_h
        SE      = sqrt(sum_h W_h^2 p_h (1 - p_h) / n_h)
        S_area  = sum_h A_h p_h   ("SDC-sensitive area", um^2; for base vs
                                   FT comparisons, since FT adds area)
    for S = the full core and S = VME (VME_STRATA). A_h is the Liberty area
    of stratum h in that model's cell class (the list's stratum_area);
    within a stratum, cells were drawn proportional to area, so p_h is
    already area-weighted. A conservative bound sums the per-stratum
    Clopper-Pearson upper limits.
  * SET pulse width: non-masked proportion of pulses that cover a rising
    clock edge vs pulses that do not, and its trend over width tertiles
    (Cochran-Armitage), plus the predicted coverage mean(w)/T.
"""

import argparse
import csv
import json
import math
import os
from collections import defaultdict

CATS = ("inject_fail", "masked", "corrected", "detected", "sdc", "timeout", "sim_fail")
# Strata (--strata m5 of fault_sampler.py) that make up "VME overall".
VME_STRATA = ("vme_pe", "vme_read_net", "vme_rs", "vme_mt_store", "vme_write_net",
              "other/vme_ctrl", "ft_self/vme")
CLASS_OF = {"SEU": "seq", "SET": "comb"}


# ---------------------------------------------------------------------------
# binomial helpers
# ---------------------------------------------------------------------------
def _binom_cdf(k, n, p):
    if p <= 0:
        return 1.0
    if p >= 1:
        return 1.0 if k >= n else 0.0
    lp, lq = math.log(p), math.log1p(-p)
    s = 0.0
    for i in range(0, k + 1):
        s += math.exp(math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) +
                      i * lp + (n - i) * lq)
    return min(s, 1.0)


def _bisect(f, lo=0.0, hi=1.0, it=80):
    for _ in range(it):
        mid = (lo + hi) / 2
        if f(mid):
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def clopper_pearson(k, n, alpha=0.05):
    """Two-sided (1 - alpha) interval for a binomial proportion."""
    if n == 0:
        return (0.0, 1.0)
    lo = 0.0 if k == 0 else _bisect(lambda p: 1 - _binom_cdf(k - 1, n, p) < alpha / 2)
    hi = 1.0 if k == n else _bisect(lambda p: _binom_cdf(k, n, p) > alpha / 2)
    return (lo, hi)


def zero_event_upper(n, alpha=0.05, two_sided=True):
    """Upper limit on p when 0 of n samples show the event."""
    a = alpha / 2 if two_sided else alpha
    return 1 - a ** (1.0 / n) if n else 1.0


def cochran_armitage(groups):
    """groups: [(score, events, n)]; returns (z, two-sided p)."""
    N = sum(n for _, _, n in groups)
    R = sum(k for _, k, _ in groups)
    if N == 0 or R in (0, N):
        return (0.0, 1.0)
    pbar = R / N
    t = sum(s * (k - n * pbar) for s, k, n in groups)
    sbar = sum(s * n for s, _, n in groups) / N
    var = pbar * (1 - pbar) * sum(n * (s - sbar) ** 2 for s, _, n in groups)
    if var <= 0:
        return (0.0, 1.0)
    z = t / math.sqrt(var)
    return (z, math.erfc(abs(z) / math.sqrt(2)))


# ---------------------------------------------------------------------------
def load(out_dir):
    with open(os.path.join(out_dir, "results.csv")) as fh:
        rows = list(csv.DictReader(fh))
    meta = {}
    p = os.path.join(out_dir, "campaign.json")
    if os.path.exists(p):
        with open(p) as fh:
            meta = json.load(fh)
    return rows, meta


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def stratum_table(rows):
    t = defaultdict(lambda: dict(n=0, area=None, cells=None, domain=None,
                                 cats=defaultdict(int)))
    for r in rows:
        key = (r.get("stratum") or r["domain"], r["fault_model"])
        e = t[key]
        e["n"] += 1
        e["area"] = _f(r.get("stratum_area"))
        e["cells"] = r.get("stratum_cells")
        e["domain"] = r["domain"]
        e["cats"][r["category"]] += 1
    return t


def compose(table, model, members=None, cat="sdc"):
    """Area-weighted proportion of `cat` over the strata of one model."""
    hs = [(k, e) for k, e in table.items() if k[1] == model and e["area"]
          and (members is None or k[0] in members)]
    A = sum(e["area"] for _, e in hs)
    if not hs or not A:
        return None
    rate = var = s_area = cp_hi = 0.0
    for (_, _), e in hs:
        n = e["n"] - e["cats"].get("inject_fail", 0) - e["cats"].get("sim_fail", 0)
        if n <= 0:
            continue
        k = e["cats"].get(cat, 0)
        p = k / n
        w = e["area"] / A
        rate += w * p
        var += w * w * p * (1 - p) / n
        s_area += e["area"] * p
        cp_hi += w * clopper_pearson(k, n)[1]
    return dict(strata=len(hs), area_um2=round(A, 1), rate=rate, se=math.sqrt(var),
                sensitive_area_um2=round(s_area, 2), conservative_upper=cp_hi)


def set_width(rows, clock_ps):
    sets = [r for r in rows if r["fault_model"] == "SET" and r["category"] not in (
        "inject_fail", "sim_fail")]
    if not sets:
        return None
    nm = lambda r: r["category"] != "masked"  # noqa: E731 -- any visible effect
    cov = [r for r in sets if (_f(r.get("set_edges_covered")) or 0) >= 1]
    unc = [r for r in sets if (_f(r.get("set_edges_covered")) or 0) < 1]
    ws = sorted(_f(r["set_width_ps"]) for r in sets)
    cuts = [ws[len(ws) // 3], ws[2 * len(ws) // 3]] if len(ws) >= 3 else [ws[0], ws[-1]]
    groups = []
    for i, (lo, hi) in enumerate(((-1, cuts[0]), (cuts[0], cuts[1]), (cuts[1], 1e9))):
        g = [r for r in sets if lo < _f(r["set_width_ps"]) <= hi]
        groups.append((i, sum(1 for r in g if nm(r)), len(g)))
    z, p = cochran_armitage(groups)
    return dict(n=len(sets), mean_width_ps=sum(ws) / len(ws),
                predicted_cover_fraction=sum(ws) / len(ws) / clock_ps,
                observed_cover_fraction=len(cov) / len(sets),
                covered=dict(n=len(cov), non_masked=sum(1 for r in cov if nm(r))),
                not_covered=dict(n=len(unc), non_masked=sum(1 for r in unc if nm(r))),
                width_tertiles=[dict(tertile=i, non_masked=k, n=n) for i, k, n in groups],
                trend_z=z, trend_p=p)


def summarise(out_dir):
    rows, meta = load(out_dir)
    wl = rows[0].get("workload") or "vme_m4"
    cfg = rows[0]["netlist"]
    cats = defaultdict(int)
    for r in rows:
        cats[r["category"]] += 1
    table = stratum_table(rows)
    strata = []
    for (h, m), e in sorted(table.items()):
        n = e["n"]
        k = e["cats"].get("sdc", 0)
        strata.append(dict(stratum=h, model=m, n=n, area_um2=e["area"],
                           cats=dict(e["cats"]), sdc_ci95=clopper_pearson(k, n)))
    comp = {}
    for m in ("SEU", "SET"):
        for scope, members in (("core", None), ("vme", VME_STRATA)):
            for cat in ("sdc", "detected", "corrected", "timeout"):
                comp[f"{m}/{scope}/{cat}"] = compose(table, m, members, cat)
    walls = [_f(r.get("process_wall_s")) for r in rows if _f(r.get("process_wall_s"))]
    trial = [_f(r.get("trial_wall_s")) for r in rows if _f(r.get("trial_wall_s"))]
    run = [_f(r.get("wall_run_s")) for r in rows if _f(r.get("wall_run_s"))]
    checks = dict(
        inject_effective=sum(1 for r in rows if r.get("inject_effective") == "True"),
        seu=sum(1 for r in rows if r["fault_model"] == "SEU"),
        seu_natural_ok=sum(1 for r in rows if r.get("seu_natural_ok") == "True"),
        set=sum(1 for r in rows if r["fault_model"] == "SET"),
        set_release_ok=sum(1 for r in rows if r.get("set_release_ok") == "True"),
        set_f_pre_ok=sum(1 for r in rows if r.get("set_f_pre_ok") == "True"),
        halt_cycles=sorted({r.get("halt_cycle") for r in rows}))
    clock = _f(rows[0].get("clock_ps")) or 1250
    return dict(
        dir=out_dir, workload=wl, netlist=cfg, n=len(rows), categories=dict(cats),
        detected_and_timeout=sum(1 for r in rows if r.get("detected_and_timeout") == "True"),
        checks=checks, strata=strata, composition=comp, set_width=set_width(rows, clock),
        timing=dict(jobs=meta.get("jobs"), batch_wall_s=meta.get("wall_s"),
                    throughput_per_h=meta.get("throughput_faults_per_h"),
                    process_wall_mean_s=sum(walls) / len(walls) if walls else None,
                    process_wall_median_s=sorted(walls)[len(walls) // 2] if walls else None,
                    trial_wall_mean_s=sum(trial) / len(trial) if trial else None,
                    run_wall_mean_s=sum(run) / len(run) if run else None,
                    preflight=meta.get("preflight"), git=meta.get("git")))


def _fmt_s(x):
    return "-" if x is None else f"{x:.1f} s"


def _fmt_pct(x):
    return "-" if x is None else f"{100 * x:.2f}%"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)
    out = [summarise(d) for d in args.dirs]
    for s in out:
        t = s["timing"]
        print(f"== {s['workload']} / {s['netlist']}: {s['n']} faults  {s['categories']}  "
              f"detected_and_timeout={s['detected_and_timeout']}")
        print(f"   checks {s['checks']}")
        print(f"   timing jobs={t['jobs']} batch {t['batch_wall_s']} s, "
              f"{t['throughput_per_h']} faults/h, process mean {_fmt_s(t['process_wall_mean_s'])} "
              f"(median {_fmt_s(t['process_wall_median_s'])}), trial "
              f"{_fmt_s(t['trial_wall_mean_s'])}, run {_fmt_s(t['run_wall_mean_s'])}")
        for e in s["strata"]:
            print(f"   {e['stratum']:16s} {e['model']} n={e['n']:3d} area={str(e['area_um2']):>10} "
                  f"{e['cats']}  SDC 95% CI [{_fmt_pct(e['sdc_ci95'][0])}, "
                  f"{_fmt_pct(e['sdc_ci95'][1])}]")
        for k, v in s["composition"].items():
            if v and k.endswith("/sdc"):
                print(f"   compose {k:16s} rate {_fmt_pct(v['rate'])} +- {_fmt_pct(v['se'])} "
                      f"(SE), conservative upper {_fmt_pct(v['conservative_upper'])}, "
                      f"sensitive area {v['sensitive_area_um2']} of {v['area_um2']} um2")
        if s["set_width"]:
            print(f"   SET width {json.dumps(s['set_width'])}")
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(out, fh, indent=1, default=str)


if __name__ == "__main__":
    main()
