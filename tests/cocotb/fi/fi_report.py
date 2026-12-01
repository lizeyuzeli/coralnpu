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

  python3 fi_report.py OUT_DIR [OUT_DIR ...] [--lists DIR] [--out-dir REPORT_DIR]

Scope comes from the plan, not from the results. Each batch needs the
sampler output of its list (fault list, candidate table = universe CSV,
sampler summary JSON with every stratum and its Liberty area): OUT_DIR/plan/
by default, or --lists DIR (files named *_{faults,universe,summary}_<wl>_<cfg>.*).

Per batch (workload x netlist):
  * per stratum x fault model: planned, attempted (final record), valid
    (attempted - inject_fail - sim_fail), inject_fail, sim_fail and every
    outcome; detections split into ft_cause only / fault=1 only / both;
    detected_and_timeout kept as its own flag. Every proportion and its
    exact (Clopper-Pearson, two-sided 95 %) interval uses the VALID count.
  * composites, separately for SEU (sequential area) and SET (combinational
    area), never added. A composite is reported only if every stratum of the
    scope that exists in the candidate table has at least one valid sample;
    otherwise it is listed as not reportable with the missing strata (no
    renormalisation over the strata that happen to be present):
        R = sum_h W_h p_h,  W_h = A_h / sum A_h   (area-weighted point)
        SE = sqrt(sum_h W_h^2 p_h (1 - p_h) / n_h)  (information only)
        S = sum_h A_h p_h                           (sensitive area, um^2)
    Interval of R (and of S = R * sum A_h): Sidak-adjusted simultaneous
    Clopper-Pearson box. Each of the H strata gets an exact interval at
    level (1 - alpha)^(1/H); the strata are sampled independently, so all
    H intervals hold together with probability >= 1 - alpha, and since R is
    increasing in every p_h, R lies in [sum W_h L_h, sum W_h U_h] whenever
    they all hold. Coverage >= 95 % by construction (conservative).
  * base vs ftprod of one workload, per scope: S_ftprod / S_base with a
    joint interval (Sidak over the strata of both netlists).
  * SET pulse width: all valid SETs, and separately those whose pulse
    covers a rising clock edge; width in three fixed bins of the 100-500 ps
    model range; Cochran-Armitage trend of the non-masked proportion. Fewer
    than MIN_EVENTS non-masked samples in a group = insufficient evidence
    (stated, test still printed). Per-sample phase, width, window and edge
    coverage are written to set_samples.csv.
  * every non-masked sample with its raw record and log: nonmasked.csv.
"""

import argparse
import csv
import glob
import json
import math
import os
from collections import defaultdict

ALPHA = 0.05
MIN_EVENTS = 10
OUTCOMES = ("masked", "corrected", "detected", "sdc", "timeout")
FAILS = ("inject_fail", "sim_fail")
# strata (--strata m5 of fault_sampler.py) of "VME overall"
VME_STRATA = ("vme_pe", "vme_read_net", "vme_rs", "vme_mt_store", "vme_write_net",
              "other/vme_ctrl", "ft_self/vme")
CLASS_OF = {"SEU": "seq", "SET": "comb"}
# composite scopes: (key, label, members); None = every stratum of the
# candidate table, "planned" = the strata this batch's plan samples
SCOPES = (
    ("core", "full core, standard cells (SRAM macros and ICGs excluded)", None),
    ("vme", "VME overall (B/vme + u_zvt_rs; ftprod also FT-self/VME)", VME_STRATA),
    ("rvv_dp", "RVV datapath (VEU + VRF)", ("rvv_veu", "rvv_vrf")),
    ("rvv_dp_ft", "RVV datapath + RVV FT logic (VEU + VRF + FT-self/RVV)",
     ("rvv_veu", "rvv_vrf", "ft_self/rvv")),
    ("planned", "strata sampled by this batch's plan", "planned"),
)
STRATUM_LABEL = {
    "other/rest": "other/rest = scalar core + RVV control/dispatch/ROB + rvv_core + top/bus",
    "other/vme_ctrl": "other/vme_ctrl = VME control",
    "ft_self/vme": "FT-self/VME = zvt_ft + RS parity storage",
    "ft_self/rvv": "FT-self/RVV = rvv_backend_ft + ft_cause",
}
WIDTH_BINS = ((100, 233), (234, 366), (367, 500))


# ---------------------------------------------------------------------------
# binomial helpers
# ---------------------------------------------------------------------------
def _binom_cdf(k, n, p):
    if k < 0:
        return 0.0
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


def _bisect(f, lo=0.0, hi=1.0, it=60):
    for _ in range(it):
        mid = (lo + hi) / 2
        if f(mid):
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def clopper_pearson(k, n, alpha=ALPHA):
    """Two-sided (1 - alpha) exact interval for a binomial proportion."""
    if n == 0:
        return (0.0, 1.0)
    lo = 0.0 if k == 0 else _bisect(lambda p: 1 - _binom_cdf(k - 1, n, p) < alpha / 2)
    hi = 1.0 if k == n else _bisect(lambda p: _binom_cdf(k, n, p) > alpha / 2)
    return (lo, hi)


def sidak_alpha(h, alpha=ALPHA):
    """Per-interval alpha so that h independent intervals hold jointly with
    probability >= 1 - alpha."""
    return 1 - (1 - alpha) ** (1.0 / h)


def cochran_armitage(groups):
    """groups: [(score, events, n)]; returns (z, two-sided p)."""
    groups = [g for g in groups if g[2] > 0]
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
# loading
# ---------------------------------------------------------------------------
def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _nz(x):
    v = _f(x)
    if v is None:
        return str(x).strip().lower() in ("true",)
    return v != 0


def _find(dirs, kind, wl, cfg):
    ext = "json" if kind == "summary" else "csv"
    for d in dirs:
        hits = sorted(glob.glob(os.path.join(d, f"*{kind}_{wl}_{cfg}.{ext}")))
        if hits:
            return hits[0]
    return None


def load_batch(out_dir, lists=None):
    with open(os.path.join(out_dir, "results.csv")) as fh:
        rows = list(csv.DictReader(fh))
    meta = {}
    p = os.path.join(out_dir, "campaign.json")
    if os.path.exists(p):
        with open(p) as fh:
            meta = json.load(fh)
    attempts = []
    p = os.path.join(out_dir, "attempts.jsonl")
    if os.path.exists(p):
        with open(p) as fh:
            attempts = [json.loads(x) for x in fh if x.strip()]
    plan_dirs = [os.path.join(out_dir, "plan")] + ([lists] if lists else [])
    wl, cfg = meta_wl_cfg(rows, meta, plan_dirs)
    paths = {k: _find(plan_dirs, k, wl, cfg) for k in ("faults", "universe", "summary")}
    if not paths["summary"] or not paths["faults"]:
        raise SystemExit(f"{out_dir}: no plan (sampler summary / fault list) for {wl}/{cfg}; "
                         f"looked in {plan_dirs}")
    with open(paths["summary"]) as fh:
        summ = json.load(fh)
    with open(paths["faults"]) as fh:
        plan_rows = list(csv.DictReader(fh))
    universe = []
    if paths["universe"]:
        with open(paths["universe"]) as fh:
            universe = list(csv.DictReader(fh))
    return dict(dir=out_dir, rows=rows, meta=meta, attempts=attempts, wl=wl, cfg=cfg,
                summary=summ, plan_rows=plan_rows, universe=universe, plan_paths=paths)


def meta_wl_cfg(rows, meta, plan_dirs):
    if rows:
        return rows[0].get("workload") or "vme_m4", rows[0]["netlist"]
    with open(meta["faults"]) as fh:
        r = next(csv.DictReader(fh))
    return r.get("workload") or "vme_m4", r["netlist"]


# ---------------------------------------------------------------------------
# per stratum
# ---------------------------------------------------------------------------
def det_kind(r):
    ftc, flt = _nz(r.get("det_ft_cause")), _nz(r.get("det_fault"))
    return "both" if ftc and flt else "ft_cause" if ftc else "fault" if flt else "none"


def outcome_counts(rows):
    c = defaultdict(int)
    for r in rows:
        cat = r["category"]
        c[cat] += 1
        if cat == "detected":
            c["detected/" + det_kind(r)] += 1
        if r.get("detected_and_timeout") == "True":
            c["detected_and_timeout"] += 1
    return c


# composite / proportion metrics: name -> predicate on a valid row
METRICS = {
    "sdc": lambda r: r["category"] == "sdc",
    "detected": lambda r: r["category"] == "detected",
    "det_ft_cause": lambda r: r["category"] == "detected" and det_kind(r) in ("ft_cause", "both"),
    "det_fault_only": lambda r: r["category"] == "detected" and det_kind(r) == "fault",
    "corrected": lambda r: r["category"] == "corrected",
    "timeout": lambda r: r["category"] == "timeout",
    "non_masked": lambda r: r["category"] != "masked",
}


def stratum_table(b):
    """{(stratum, model): entry} over every stratum of the candidate table."""
    t = {}
    for key, v in b["summary"]["strata"].items():
        stratum, cls = key.rsplit("/", 1)
        model = "SEU" if cls == "seq" else "SET"
        t[(stratum, model)] = dict(stratum=stratum, model=model, area=v["area"], cells=v["cells"],
                                   planned=0, rows=[])
    for r in b["plan_rows"]:
        t[(r["stratum"], r["fault_model"])]["planned"] += 1
    for r in b["rows"]:
        k = (r["stratum"], r["fault_model"])
        assert k in t, f"{b['dir']}: result in stratum {k} not in the candidate table"
        t[k]["rows"].append(r)
    for e in t.values():
        e["attempted"] = len(e["rows"])
        e["valid_rows"] = [r for r in e["rows"] if r["category"] not in FAILS]
        e["valid"] = len(e["valid_rows"])
        e["counts"] = dict(outcome_counts(e["rows"]))
        e["missing"] = e["planned"] - e["attempted"]
        e["metrics"] = {}
        for m, pred in METRICS.items():
            k = sum(1 for r in e["valid_rows"] if pred(r))
            e["metrics"][m] = dict(k=k, n=e["valid"], p=k / e["valid"] if e["valid"] else None,
                                   ci95=clopper_pearson(k, e["valid"]) if e["valid"] else None)
    return t


def scope_members(table, model, members):
    universe = sorted(s for (s, m) in table if m == model)
    if members is None:
        return universe
    if members == "planned":
        return sorted(s for (s, m), e in table.items() if m == model and e["planned"] > 0)
    return [s for s in universe if s in members]


def compose(table, model, strata, metric, alpha=ALPHA, h_total=None):
    """Area-weighted composite of `metric` over `strata` (one model)."""
    es = [table[(s, model)] for s in strata]
    if not es:
        return dict(reportable=False, reason="no stratum of this scope in the candidate table")
    missing = [f"{e['stratum']} (planned {e['planned']}, valid {e['valid']})" for e in es
               if e["valid"] == 0]
    if missing:
        return dict(reportable=False, reason="strata without valid samples", missing=missing,
                    strata=strata)
    A = sum(e["area"] for e in es)
    a_h = sidak_alpha(h_total or len(es), alpha)
    rate = var = lo = hi = 0.0
    for e in es:
        k, n = e["metrics"][metric]["k"], e["valid"]
        p = k / n
        w = e["area"] / A
        rate += w * p
        var += w * w * p * (1 - p) / n
        L, U = clopper_pearson(k, n, a_h)
        lo += w * L
        hi += w * U
    return dict(reportable=True, strata=strata, area_um2=round(A, 1), n_valid=sum(
        e["valid"] for e in es), events=sum(e["metrics"][metric]["k"] for e in es),
                rate=rate, se=math.sqrt(var), sidak_ci95=(lo, hi), per_stratum_alpha=a_h,
                sensitive_area_um2=A * rate, sensitive_area_ci95=(A * lo, A * hi))


# ---------------------------------------------------------------------------
# SET pulse width
# ---------------------------------------------------------------------------
def _wbin(w):
    for i, (lo, hi) in enumerate(WIDTH_BINS):
        if lo <= w <= hi:
            return i
    raise ValueError(w)


def set_rows(rows):
    return [r for r in rows if r["fault_model"] == "SET" and r["category"] not in FAILS]


def set_width(rows, clock_ps=1250.0):
    allsets = set_rows(rows)
    sets = [r for r in allsets if _f(r.get("set_width_ps")) is not None]
    if not sets:
        return None
    nm = lambda r: r["category"] != "masked"  # noqa: E731
    cov = [r for r in sets if (_f(r.get("set_edges_covered")) or 0) >= 1]
    unc = [r for r in sets if (_f(r.get("set_edges_covered")) or 0) < 1]

    def trend(group):
        bins = []
        for i, (lo, hi) in enumerate(WIDTH_BINS):
            g = [r for r in group if _wbin(_f(r["set_width_ps"])) == i]
            bins.append(dict(width_ps=f"{lo}-{hi}", n=len(g), non_masked=sum(1 for r in g if nm(r)),
                             sdc=sum(1 for r in g if r["category"] == "sdc")))
        z, p = cochran_armitage([(i, b["non_masked"], b["n"]) for i, b in enumerate(bins)])
        ev = sum(b["non_masked"] for b in bins)
        return dict(n=len(group), non_masked=ev, bins=bins, trend_z=z, trend_p=p,
                    evidence="sufficient" if ev >= MIN_EVENTS else
                    f"insufficient ({ev} non-masked < {MIN_EVENTS})")

    ws = [_f(r["set_width_ps"]) for r in sets]
    return dict(n=len(sets), without_width=len(allsets) - len(sets),
                mean_width_ps=sum(ws) / len(ws),
                predicted_cover_fraction=sum(ws) / len(ws) / clock_ps,
                observed_cover_fraction=len(cov) / len(sets),
                all_sets=trend(sets), covered=trend(cov),
                not_covered=dict(n=len(unc), non_masked=sum(1 for r in unc if nm(r)),
                                 ids=[r["fault_id"] for r in unc if nm(r)]))


# ---------------------------------------------------------------------------
def summarise(b):
    rows = b["rows"]
    table = stratum_table(b)
    listed = [r["fault_id"] for r in b["plan_rows"]]
    got = [r["fault_id"] for r in rows]
    cats = outcome_counts(rows)
    comp = {}
    for model in ("SEU", "SET"):
        for key, label, members in SCOPES:
            strata = scope_members(table, model, members)
            for metric in METRICS:
                comp[f"{model}/{key}/{metric}"] = dict(label=label, **compose(
                    table, model, strata, metric))
        doms = sorted({s.split("/")[0] for (s, m) in table if m == model})
        for d in doms:
            strata = [s for (s, m) in table if m == model and s.split("/")[0] == d]
            for metric in METRICS:
                comp[f"{model}/domain:{d}/{metric}"] = dict(label=f"domain {d}", **compose(
                    table, model, sorted(strata), metric))
    retried = sorted({a["fault_id"] for a in b["attempts"]
                      if not a["fault_id"].startswith("preflight")})
    checks = dict(
        listed=len(listed), final=len(got), unique_final=len(set(got)),
        duplicates=len(got) - len(set(got)),
        missing=sorted(set(listed) - set(got)), unlisted=sorted(set(got) - set(listed)),
        retried_ids=retried, attempts_archived=len(b["attempts"]),
        inject_effective=sum(1 for r in rows if r.get("inject_effective") == "True"),
        seu=sum(1 for r in rows if r["fault_model"] == "SEU"),
        seu_natural_ok=sum(1 for r in rows if r.get("seu_natural_ok") == "True"),
        set=sum(1 for r in rows if r["fault_model"] == "SET"),
        set_release_ok=sum(1 for r in rows if r.get("set_release_ok") == "True"),
        set_f_pre_ok=sum(1 for r in rows if r.get("set_f_pre_ok") == "True"))
    walls = [_f(r.get("process_wall_s")) for r in rows if _f(r.get("process_wall_s"))]
    m = b["meta"]
    other_rest = defaultdict(lambda: [0, 0.0])
    for u in b["universe"]:
        if u["domain"] == "other" and u["subdomain"] != "vme_ctrl":
            other_rest[(u["subdomain"], u["cell_class"])][0] += int(u["cells"])
            other_rest[(u["subdomain"], u["cell_class"])][1] += float(u["area_um2"])
    return dict(
        dir=b["dir"], workload=b["wl"], netlist=b["cfg"], plan=b["plan_paths"],
        seed=b["summary"].get("seed"), netlist_sha256=b["summary"].get("sha256"),
        n_listed=len(listed), n_final=len(rows), categories=dict(cats), checks=checks,
        strata=[dict({k: v for k, v in e.items() if k not in ("rows", "valid_rows")})
                for _, e in sorted(table.items(), key=lambda kv: (kv[0][1], kv[0][0]))],
        other_rest_composition={f"{s}/{c}": dict(cells=n, area=round(a, 1))
                                for (s, c), (n, a) in sorted(other_rest.items())},
        composition=comp, set_width=set_width(rows),
        timing=dict(jobs=m.get("jobs"), segments=m.get("segments"),
                    wall_s_all_segments=m.get("wall_s_all_segments") or m.get("wall_s"),
                    throughput_per_h=m.get("throughput_faults_per_h"),
                    process_wall_mean_s=sum(walls) / len(walls) if walls else None,
                    start=m.get("start"), end=m.get("end"), git=m.get("git"),
                    preflights=m.get("preflights") or ([m["preflight"]] if m.get("preflight")
                                                       else None)),
        _table=table)


def compare(sb, sf, alpha=ALPHA):
    """ftprod vs base of one workload: sensitive-area ratio per scope."""
    out = {}
    for model in ("SEU", "SET"):
        keys = [k for k, _, mem in SCOPES if mem != "planned"]
        keys += sorted({k.split("/")[1] for k in sb["composition"]
                        if k.startswith(model + "/domain:")})
        for key in keys:
            for metric in ("sdc", "non_masked", "detected", "corrected"):
                cb = sb["composition"].get(f"{model}/{key}/{metric}")
                cf = sf["composition"].get(f"{model}/{key}/{metric}")
                if not cb or not cf or not cb["reportable"] or not cf["reportable"]:
                    continue
                h = len(cb["strata"]) + len(cf["strata"])
                jb = compose(sb["_table"], model, cb["strata"], metric, alpha, h)
                jf = compose(sf["_table"], model, cf["strata"], metric, alpha, h)
                sb_, sf_ = jb["sensitive_area_um2"], jf["sensitive_area_um2"]
                lo = jf["sensitive_area_ci95"][0] / jb["sensitive_area_ci95"][1] \
                    if jb["sensitive_area_ci95"][1] > 0 else None
                hi = jf["sensitive_area_ci95"][1] / jb["sensitive_area_ci95"][0] \
                    if jb["sensitive_area_ci95"][0] > 0 else math.inf
                out[f"{model}/{key}/{metric}"] = dict(
                    rate_base=cb["rate"], rate_ftprod=cf["rate"], s_base=sb_, s_ftprod=sf_,
                    ratio=sf_ / sb_ if sb_ > 0 else None, ratio_joint_ci95=(lo, hi),
                    strata_base=cb["strata"], strata_ftprod=cf["strata"])
    return out


# ---------------------------------------------------------------------------
# output
# ---------------------------------------------------------------------------
def _pct(x):
    return "-" if x is None else f"{100 * x:.2f}%"


def _ci(c):
    return "-" if not c else f"[{_pct(c[0])}, {_pct(c[1])}]"


def print_batch(s, pr):
    c = s["checks"]
    pr(f"== {s['workload']} / {s['netlist']}  seed {s['seed']}  netlist {str(s['netlist_sha256'])[:16]}")
    pr(f"   listed {c['listed']}  final {c['final']}  missing {len(c['missing'])}  "
       f"duplicates {c['duplicates']}  unlisted {len(c['unlisted'])}  retried ids "
       f"{len(c['retried_ids'])}  archived attempts {c['attempts_archived']}")
    pr(f"   categories {s['categories']}")
    pr(f"   injection: effective {c['inject_effective']}/{c['final']}, SEU natural "
       f"{c['seu_natural_ok']}/{c['seu']}, SET release {c['set_release_ok']}/{c['set']}, "
       f"SET f_pre {c['set_f_pre_ok']}/{c['set']}")
    t = s["timing"]
    pr(f"   timing: {t['start']} -> {t['end']}, segments {t['segments']}, run wall "
       f"{t['wall_s_all_segments']} s, {t['throughput_per_h']} faults/h, jobs {t['jobs']}")
    pr("   stratum                model  plan  att valid if sf | masked corr det(ftc/flt/both) "
       "sdc tmo d&t | SDC% [95% CI on valid]")
    for e in s["strata"]:
        k = e["counts"]
        g = lambda n: k.get(n, 0)  # noqa: E731
        mm = e["metrics"]["sdc"]
        pr(f"   {e['stratum']:22s} {e['model']:5s} {e['planned']:5d} {e['attempted']:4d} "
           f"{e['valid']:5d} {g('inject_fail'):2d} {g('sim_fail'):2d} | {g('masked'):6d} "
           f"{g('corrected'):4d} {g('detected'):3d}({g('detected/ft_cause')}/{g('detected/fault')}"
           f"/{g('detected/both')}) {g('sdc'):4d} {g('timeout'):3d} {g('detected_and_timeout'):3d}"
           f" | {_pct(mm['p'])} {_ci(mm['ci95'])}   area {e['area']}")
    if s["other_rest_composition"]:
        pr(f"   other/rest consists of {s['other_rest_composition']}")
    for model in ("SEU", "SET"):
        for key, label, _ in SCOPES:
            v = s["composition"][f"{model}/{key}/sdc"]
            if v["reportable"]:
                pr(f"   compose {model}/{key:9s} SDC {_pct(v['rate'])} (SE {_pct(v['se'])}), "
                   f"Sidak 95% {_ci(v['sidak_ci95'])}, events {v['events']}/{v['n_valid']}, "
                   f"S {v['sensitive_area_um2']:.1f} of {v['area_um2']} um2  [{', '.join(v['strata'])}]")
            else:
                pr(f"   compose {model}/{key:9s} not reportable: {v['reason']} "
                   f"{v.get('missing', '')}")
    sw = s["set_width"]
    if sw:
        pr(f"   SET width: n {sw['n']}, cover fraction observed {sw['observed_cover_fraction']:.3f} "
           f"vs mean(w)/T {sw['predicted_cover_fraction']:.3f}; not covered: "
           f"{sw['not_covered']['non_masked']}/{sw['not_covered']['n']} non-masked")
        for g in ("all_sets", "covered"):
            v = sw[g]
            pr(f"     {g:9s} n {v['n']} non-masked {v['non_masked']} bins "
               f"{[(b['width_ps'], b['non_masked'], b['n']) for b in v['bins']]} trend z "
               f"{v['trend_z']:.2f} p {v['trend_p']:.3f} -> {v['evidence']}")


def write_csvs(summaries, batches, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    nm_fields = ["workload", "netlist", "fault_id", "fault_model", "stratum", "domain", "subdomain",
                 "instance", "cell_ref", "pin", "cycle", "set_offset_ps", "set_width_ps",
                 "set_edges_covered", "category", "det_fault", "det_ft_cause",
                 "detected_and_timeout", "first_detect_cycle", "output_mismatch", "corr_vme",
                 "corr_rvv", "halt_cycle", "timeout", "sim_error", "raw", "log"]
    set_fields = ["workload", "netlist", "fault_id", "stratum", "set_offset_ps", "set_width_ps",
                  "width_bin", "set_window_ps", "set_edges_covered", "category"]
    st_fields = ["workload", "netlist", "stratum", "model", "area", "cells", "planned", "attempted",
                 "valid", "missing", "inject_fail", "sim_fail"] + list(OUTCOMES) + [
                     "detected/ft_cause", "detected/fault", "detected/both",
                     "detected_and_timeout", "sdc_p", "sdc_lo", "sdc_hi", "non_masked_p",
                     "non_masked_lo", "non_masked_hi"]
    with open(os.path.join(out_dir, "nonmasked.csv"), "w", newline="") as f1, \
            open(os.path.join(out_dir, "set_samples.csv"), "w", newline="") as f2, \
            open(os.path.join(out_dir, "strata.csv"), "w", newline="") as f3:
        w1 = csv.DictWriter(f1, fieldnames=nm_fields, extrasaction="ignore")
        w2 = csv.DictWriter(f2, fieldnames=set_fields, extrasaction="ignore")
        w3 = csv.DictWriter(f3, fieldnames=st_fields)
        for w in (w1, w2, w3):
            w.writeheader()
        for s, b in zip(summaries, batches):
            for r in b["rows"]:
                base = dict(r, workload=s["workload"], netlist=s["netlist"])
                if r["category"] != "masked":
                    w1.writerow(dict(base, raw=os.path.join(b["dir"], "raw",
                                                            r["fault_id"] + ".json"),
                                     log=os.path.join(b["dir"], r.get("log") or "")))
                if r["fault_model"] == "SET":
                    w2.writerow(dict(base, width_bin=WIDTH_BINS[_wbin(_f(r["set_width_ps"]))]))
            for e in s["strata"]:
                k = e["counts"]
                row = dict(workload=s["workload"], netlist=s["netlist"], stratum=e["stratum"],
                           model=e["model"], area=e["area"], cells=e["cells"],
                           planned=e["planned"], attempted=e["attempted"], valid=e["valid"],
                           missing=e["missing"])
                for n in FAILS + OUTCOMES + ("detected/ft_cause", "detected/fault",
                                             "detected/both", "detected_and_timeout"):
                    row[n] = k.get(n, 0)
                for m in ("sdc", "non_masked"):
                    v = e["metrics"][m]
                    row[f"{m}_p"] = v["p"]
                    row[f"{m}_lo"], row[f"{m}_hi"] = v["ci95"] or ("", "")
                w3.writerow(row)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dirs", nargs="+")
    ap.add_argument("--lists", default=None, help="directory with the sampler outputs")
    ap.add_argument("--out-dir", default=None, help="write summary.json/.txt and the CSVs here")
    ap.add_argument("--json", default=None, help="(compat) summary JSON path")
    args = ap.parse_args(argv)
    batches = [load_batch(d, args.lists) for d in args.dirs]
    summaries = [summarise(b) for b in batches]
    lines = []

    def pr(x=""):
        print(x)
        lines.append(x)

    for s in summaries:
        print_batch(s, pr)
    # pooled SET width per workload and over everything (unweighted samples)
    pooled = {}
    for wl in sorted({s["workload"] for s in summaries}) + ["all"]:
        rows = [r for b in batches if wl in ("all", b["wl"]) for r in b["rows"]]
        pooled[wl] = set_width(rows)
        v = pooled[wl]
        if v:
            pr(f"== SET width pooled ({wl}): n {v['n']}, cover {v['observed_cover_fraction']:.3f} "
               f"vs {v['predicted_cover_fraction']:.3f}, not covered non-masked "
               f"{v['not_covered']['non_masked']}/{v['not_covered']['n']}")
            for g in ("all_sets", "covered"):
                x = v[g]
                pr(f"     {g:9s} n {x['n']} non-masked {x['non_masked']} bins "
                   f"{[(b['width_ps'], b['non_masked'], b['n']) for b in x['bins']]} "
                   f"z {x['trend_z']:.2f} p {x['trend_p']:.3f} -> {x['evidence']}")
    comps = {}
    for wl in sorted({s["workload"] for s in summaries}):
        sb = next((s for s in summaries if s["workload"] == wl and s["netlist"] == "base"), None)
        sf = next((s for s in summaries if s["workload"] == wl and s["netlist"] == "ftprod"), None)
        if sb and sf:
            comps[wl] = compare(sb, sf)
            pr(f"== {wl}: ftprod vs base, sensitive area S = sum A_h p_h (joint Sidak 95%)")
            for k, v in comps[wl].items():
                if k.endswith("/sdc") or k.endswith("/non_masked"):
                    r = "-" if v["ratio"] is None else f"{v['ratio']:.3f}"
                    lo, hi = v["ratio_joint_ci95"]
                    pr(f"   {k:34s} rate {_pct(v['rate_base'])} -> {_pct(v['rate_ftprod'])}  "
                       f"S {v['s_base']:.1f} -> {v['s_ftprod']:.1f} um2  ratio {r} "
                       f"[{'-' if lo is None else f'{lo:.3f}'}, {hi:.3f}]")
    out = dict(batches=[{k: v for k, v in s.items() if k != "_table"} for s in summaries],
               set_width_pooled=pooled, comparisons=comps,
               rules=dict(alpha=ALPHA, interval_stratum="Clopper-Pearson on valid samples",
                          interval_composite="Sidak-adjusted simultaneous Clopper-Pearson box",
                          min_events_trend=MIN_EVENTS, width_bins=WIDTH_BINS))
    if args.out_dir:
        write_csvs(summaries, batches, args.out_dir)
        with open(os.path.join(args.out_dir, "summary.txt"), "w") as fh:
            fh.write("\n".join(lines) + "\n")
        with open(os.path.join(args.out_dir, "summary.json"), "w") as fh:
            json.dump(out, fh, indent=1, default=str)
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(out, fh, indent=1, default=str)
    return out


if __name__ == "__main__":
    main()
