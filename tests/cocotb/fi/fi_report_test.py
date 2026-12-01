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
"""fi_report.py on constructed batches: scope, denominators, intervals,
SET grouping and the detection split (06 M5 accounting rules)."""

import csv
import json
import math
import os
import random
import tempfile
import unittest

import fi_report as R

# a small candidate table: (stratum, class) -> area
UNIVERSE = {
    ("vme_pe", "seq"): 300.0, ("vme_pe", "comb"): 1000.0,
    ("vme_mt_store", "seq"): 200.0,
    ("rvv_veu", "seq"): 100.0, ("rvv_veu", "comb"): 400.0,
    ("rvv_vrf", "seq"): 50.0,
    ("other/rest", "seq"): 350.0, ("other/rest", "comb"): 600.0,
}


def make_batch(root, name, results, plan_counts, wl="vme_gemm", cfg="base"):
    """results: list of dicts (stratum, fault_model, category, extra...);
    plan_counts: {(stratum, model): planned}."""
    d = os.path.join(root, name)
    os.makedirs(os.path.join(d, "plan"))
    summary = dict(cfg=cfg, workload=wl, seed=1, sha256="0" * 64,
                   strata={f"{s}/{c}": dict(cells=10, area=a) for (s, c), a in UNIVERSE.items()})
    with open(os.path.join(d, "plan", f"x_summary_{wl}_{cfg}.json"), "w") as fh:
        json.dump(summary, fh)
    plan = []
    for (s, m), n in plan_counts.items():
        for i in range(n):
            plan.append(dict(fault_id=f"{s}-{m}-{i}", stratum=s, fault_model=m, netlist=cfg,
                             workload=wl))
    with open(os.path.join(d, "plan", f"x_faults_{wl}_{cfg}.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["fault_id", "stratum", "fault_model", "netlist",
                                           "workload"])
        w.writeheader()
        w.writerows(plan)
    fields = ["fault_id", "stratum", "fault_model", "netlist", "workload", "domain", "category",
              "det_fault", "det_ft_cause", "detected_and_timeout", "set_width_ps",
              "set_edges_covered", "inject_effective", "log"]
    cnt = {}
    with open(os.path.join(d, "results.csv"), "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in results:
            k = (r["stratum"], r["fault_model"])
            i = cnt[k] = cnt.get(k, -1) + 1
            row = dict(fault_id=f"{k[0]}-{k[1]}-{i}", netlist=cfg, workload=wl,
                       domain=k[0].split("/")[0], det_fault=0, det_ft_cause=0,
                       detected_and_timeout="False", inject_effective="True")
            row.update(r)
            w.writerow(row)
    return d


def rows(stratum, model, **cats):
    out = []
    for cat, n in cats.items():
        out += [dict(stratum=stratum, fault_model=model, category=cat) for _ in range(n)]
    return out


class ReportTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fi_report_test_")

    def summ(self, d):
        return R.summarise(R.load_batch(d))

    def test_denominator_excludes_failures(self):
        res = rows("vme_pe", "SEU", sdc=1, masked=6, inject_fail=2, sim_fail=1)
        d = make_batch(self.tmp, "den", res, {("vme_pe", "SEU"): 12})
        s = self.summ(d)
        e = next(e for e in s["strata"] if e["stratum"] == "vme_pe" and e["model"] == "SEU")
        self.assertEqual((e["planned"], e["attempted"], e["valid"], e["missing"]), (12, 10, 7, 2))
        m = e["metrics"]["sdc"]
        self.assertEqual((m["k"], m["n"]), (1, 7))
        self.assertAlmostEqual(m["p"], 1 / 7)
        lo, hi = R.clopper_pearson(1, 7)
        self.assertEqual(m["ci95"], (lo, hi))
        # exact CP reference values for 1/7
        self.assertAlmostEqual(lo, 0.003610, places=5)
        self.assertAlmostEqual(hi, 0.578723, places=5)

    def test_missing_stratum_not_renormalised(self):
        # RVV-style plan: VME strata not planned
        plan = {("rvv_veu", "SEU"): 4, ("rvv_vrf", "SEU"): 4, ("other/rest", "SEU"): 4}
        res = (rows("rvv_veu", "SEU", sdc=1, masked=3) + rows("rvv_vrf", "SEU", masked=4) +
               rows("other/rest", "SEU", masked=4))
        s = self.summ(make_batch(self.tmp, "miss", res, plan, wl="rvv_mm"))
        c = s["composition"]
        self.assertFalse(c["SEU/core/sdc"]["reportable"])
        self.assertIn("vme_pe (planned 0, valid 0)", c["SEU/core/sdc"]["missing"])
        self.assertIn("vme_mt_store (planned 0, valid 0)", c["SEU/core/sdc"]["missing"])
        self.assertFalse(c["SEU/vme/sdc"]["reportable"])
        dp = c["SEU/rvv_dp/sdc"]
        self.assertTrue(dp["reportable"])
        self.assertEqual(dp["strata"], ["rvv_veu", "rvv_vrf"])
        self.assertAlmostEqual(dp["rate"], (100 * 0.25 + 50 * 0) / 150)
        pl = c["SEU/planned/sdc"]
        self.assertEqual(pl["strata"], ["other/rest", "rvv_veu", "rvv_vrf"])
        self.assertAlmostEqual(pl["area_um2"], 500.0)
        # SET: nothing planned at all -> not reportable, never a "0 %"
        self.assertFalse(c["SET/core/sdc"]["reportable"])

    def test_zero_valid_blocks_composite(self):
        plan = {(s, m): 3 for (s, c) in UNIVERSE for m in [{"seq": "SEU", "comb": "SET"}[c]]}
        res = []
        for (s, m) in plan:
            res += rows(s, m, masked=3) if s != "vme_mt_store" else rows(s, m, sim_fail=3)
        s = self.summ(make_batch(self.tmp, "zero", res, plan))
        e = next(e for e in s["strata"] if e["stratum"] == "vme_mt_store")
        self.assertEqual((e["attempted"], e["valid"]), (3, 0))
        self.assertIsNone(e["metrics"]["sdc"]["p"])
        c = s["composition"]
        self.assertFalse(c["SEU/core/sdc"]["reportable"])
        self.assertEqual(c["SEU/core/sdc"]["missing"], ["vme_mt_store (planned 3, valid 0)"])
        self.assertFalse(c["SEU/vme/sdc"]["reportable"])
        self.assertTrue(c["SET/core/sdc"]["reportable"])     # mt_store has no SET stratum here
        self.assertTrue(c["SEU/rvv_dp/sdc"]["reportable"])

    def test_composite_point_and_sidak_box(self):
        plan = {(s, {"seq": "SEU", "comb": "SET"}[c]): 20 for (s, c) in UNIVERSE}
        res = []
        ks = {"vme_pe": 2, "vme_mt_store": 10, "rvv_veu": 0, "rvv_vrf": 1, "other/rest": 0}
        for (s, m) in plan:
            k = ks[s] if m == "SEU" else 0
            res += rows(s, m, sdc=k, masked=20 - k)
        s = self.summ(make_batch(self.tmp, "box", res, plan))
        v = s["composition"]["SEU/core/sdc"]
        A = sum(a for (st, c), a in UNIVERSE.items() if c == "seq")
        want = sum(UNIVERSE[(st, "seq")] * ks[st] / 20 for st in ks) / A
        self.assertAlmostEqual(v["rate"], want)
        H = 5
        a_h = 1 - 0.95 ** (1 / H)
        lo = sum(UNIVERSE[(st, "seq")] / A * R.clopper_pearson(ks[st], 20, a_h)[0] for st in ks)
        hi = sum(UNIVERSE[(st, "seq")] / A * R.clopper_pearson(ks[st], 20, a_h)[1] for st in ks)
        self.assertAlmostEqual(v["sidak_ci95"][0], lo)
        self.assertAlmostEqual(v["sidak_ci95"][1], hi)
        self.assertAlmostEqual(v["sensitive_area_um2"], A * want)
        # one stratum: the box is the plain 95 % CP interval
        one = R.compose(s["_table"], "SEU", ["vme_pe"], "sdc")
        self.assertEqual(one["sidak_ci95"], R.clopper_pearson(2, 20))

    def test_sidak_box_coverage(self):
        """Monte Carlo: the composite interval covers the true area-weighted
        rate in >= 95 % of repetitions (unequal n, mixed p, zero cells)."""
        rnd = random.Random(7)
        strata = [("a", 600.0, 50, 0.0), ("b", 300.0, 200, 0.02), ("c", 250.0, 50, 0.9),
                  ("d", 40.0, 100, 0.1), ("e", 10.0, 50, 0.3)]
        A = sum(a for _, a, _, _ in strata)
        truth = sum(a * p for _, a, _, p in strata) / A
        a_h = R.sidak_alpha(len(strata))
        cover, reps = 0, 300
        for _ in range(reps):
            lo = hi = 0.0
            for _, a, n, p in strata:
                k = sum(rnd.random() < p for _ in range(n))
                L, U = R.clopper_pearson(k, n, a_h)
                lo += a / A * L
                hi += a / A * U
            cover += lo <= truth <= hi
        self.assertGreaterEqual(cover / reps, 0.95)

    def test_detection_split_and_flags(self):
        res = [dict(stratum="vme_pe", fault_model="SEU", category="detected", det_ft_cause=4,
                    det_fault=0),
               dict(stratum="vme_pe", fault_model="SEU", category="detected", det_ft_cause=0,
                    det_fault=1),
               dict(stratum="vme_pe", fault_model="SEU", category="detected", det_ft_cause=2,
                    det_fault=1, detected_and_timeout="True"),
               dict(stratum="vme_pe", fault_model="SEU", category="corrected"),
               dict(stratum="vme_pe", fault_model="SEU", category="masked")]
        s = self.summ(make_batch(self.tmp, "det", res, {("vme_pe", "SEU"): 5}))
        e = next(e for e in s["strata"] if e["stratum"] == "vme_pe" and e["model"] == "SEU")
        k = e["counts"]
        self.assertEqual((k["detected"], k["detected/ft_cause"], k["detected/fault"],
                          k["detected/both"], k["detected_and_timeout"]), (3, 1, 1, 1, 1))
        self.assertEqual(e["metrics"]["det_ft_cause"]["k"], 2)
        self.assertEqual(e["metrics"]["det_fault_only"]["k"], 1)
        self.assertEqual(e["metrics"]["corrected"]["k"], 1)
        self.assertEqual(e["metrics"]["non_masked"]["k"], 4)

    def test_set_width_groups(self):
        # covered: widths 150 (masked), 300 (sdc), 450 (sdc); uncovered: 120,
        # 250, 480 masked plus one non-masked uncovered at 200
        spec = [(150, 1, "masked"), (300, 1, "sdc"), (450, 2, "sdc"), (120, 0, "masked"),
                (250, 0, "masked"), (480, 0, "masked"), (200, 0, "detected"),
                (233, 1, "masked"), (234, 1, "masked"), (367, 0, "inject_fail")]
        res = [dict(stratum="vme_pe", fault_model="SET", category=c, set_width_ps=w,
                    set_edges_covered=e) for w, e, c in spec]
        s = self.summ(make_batch(self.tmp, "setw", res, {("vme_pe", "SET"): len(spec)}))
        sw = s["set_width"]
        self.assertEqual(sw["n"], 9)                        # inject_fail excluded
        a = sw["all_sets"]["bins"]
        self.assertEqual([(b["n"], b["non_masked"]) for b in a], [(4, 1), (3, 1), (2, 1)])
        c = sw["covered"]["bins"]
        self.assertEqual([(b["n"], b["non_masked"], b["sdc"]) for b in c],
                         [(2, 0, 0), (2, 1, 1), (1, 1, 1)])
        self.assertEqual(sw["covered"]["n"], 5)
        self.assertEqual(sw["not_covered"]["n"], 4)
        self.assertEqual(sw["not_covered"]["non_masked"], 1)
        self.assertTrue(sw["covered"]["evidence"].startswith("insufficient"))
        self.assertAlmostEqual(sw["observed_cover_fraction"], 5 / 9)

    def test_ids_missing_duplicate(self):
        res = rows("vme_pe", "SEU", masked=3)
        d = make_batch(self.tmp, "ids", res, {("vme_pe", "SEU"): 4})
        s = self.summ(d)
        self.assertEqual(s["checks"]["missing"], ["vme_pe-SEU-3"])
        self.assertEqual(s["checks"]["duplicates"], 0)

    def test_cp_matches_known_values(self):
        # 0/200: upper = 1 - 0.025^(1/200)
        self.assertAlmostEqual(R.clopper_pearson(0, 200)[1], 1 - 0.025 ** (1 / 200), places=6)
        lo, hi = R.clopper_pearson(5, 100)
        self.assertAlmostEqual(lo, 0.016432, places=5)
        self.assertAlmostEqual(hi, 0.112834, places=5)
        self.assertTrue(math.isclose(R.sidak_alpha(1), 0.05))


if __name__ == "__main__":
    unittest.main()
