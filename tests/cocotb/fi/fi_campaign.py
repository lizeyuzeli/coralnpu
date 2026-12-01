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
"""Run a fault list on a gate-level model, one simulator process per fault.

Uses the runner Bazel generated for //tests/cocotb/fi:fi_trial_<cfg>_vcs
(build it first; the VCS model is compiled once by Bazel and reused by
every fault). Each fault gets a private work directory that mirrors the
runner's runfiles tree with symlinks, so parallel processes never share a
sim_build directory; the fault row goes in as $FI_FAULT and the trial
writes <fault_id>.json. Every process starts the model from time 0.

  bazel build --config=vcs //tests/cocotb/fi:fi_trial_base_vcs
  python3 tests/cocotb/fi/fi_campaign.py \\
      --runner bazel-bin/tests/cocotb/fi/fi_trial_base_vcs_cocotb_runner.sh \\
      --faults faults_base.csv --out OUT_DIR --jobs 4

Outputs in OUT_DIR: results.csv (one row per fault: the fault row, the
injection evidence, the raw criteria and the category), raw/<id>.json,
logs/<id>.log, campaign.json (timing, host, commit, preflight). Before the
list, the driver checks that the runner's runfiles hold this tree's trial
modules and runs one fault-free trial that must reproduce the list's
fault-free window (halt cycle count, output, status 0x1); it stops otherwise.
"""

import argparse
import csv
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

RESULT_FIELDS = [
    # fault row
    "fault_id", "netlist", "netlist_sha256", "seed", "domain", "subdomain", "cell_class",
    "fault_model", "instance", "cell_ref", "cell_area", "pin", "pin_function", "u_time", "cycle",
    "window_cycles", "clock_ps", "set_offset_ps", "set_width_ps", "workload", "stratum",
    "stratum_cells", "stratum_area",
    # injection evidence
    "inj_ns", "inject_effective", "inj_pre", "inj_post", "inj_note", "seu_natural_ok",
    "set_window_ps", "set_edges_covered", "set_f_pre_ok", "set_release_ok",
    # classification and its raw criteria
    "category", "detected_and_timeout", "det_fault", "det_ft_cause", "first_detect_cycle",
    "first_detect_raw", "status_final_raw", "halted", "halt_cycle", "timeout", "budget_cycles",
    "cycles_run", "output_read", "output_match", "output_mismatch", "corr_vme", "corr_rvv",
    "corr_events", "sim_error",
    # measurement
    "clock_period_ps", "sim_precision_ps", "trial_wall_s", "wall_to_exec_s", "wall_run_s",
    "process_wall_s", "returncode", "log",
]


def _mirror(runfiles, work):
    """work/ mirrors runfiles/ with one level of symlinks; work/_main is a
    real directory whose entries are symlinks, so sim_build is private."""
    os.makedirs(os.path.join(work, "_main"))
    for e in os.listdir(runfiles):
        if e != "_main":
            os.symlink(os.path.join(runfiles, e), os.path.join(work, e))
    for e in os.listdir(os.path.join(runfiles, "_main")):
        os.symlink(os.path.join(runfiles, "_main", e), os.path.join(work, "_main", e))


def _flat(rec, row):
    out = {k: row.get(k, "") for k in RESULT_FIELDS}
    for k in RESULT_FIELDS:
        if k in rec:
            v = rec[k]
            out[k] = json.dumps(v) if isinstance(v, (dict, list, tuple)) else v
    fd = rec.get("first_detect") or {}
    out["first_detect_cycle"] = fd.get("cycle", "")
    out["first_detect_raw"] = f"0x{fd['raw']:08x}" if fd else ""
    st = rec.get("status_final") or {}
    out["status_final_raw"] = f"0x{st['raw']:08x}" if st else ""
    return out


def _pythonpath(runfiles):
    """The PYTHONPATH Bazel gives the test (cocotb_test's TestEnvironment):
    every external Python repository of the runfiles tree, relative to
    _main, plus the test module's directory."""
    skip = {"_main", "bazel_tools", "MANIFEST", "_repo_mapping"}
    reps = sorted(e for e in os.listdir(runfiles)
                  if e not in skip and "python_3_" not in e
                  and os.path.isdir(os.path.join(runfiles, e)))
    return ":".join([f"../{e}" for e in reps] + ["tests/cocotb/fi"])


def run_one(row, runner, runfiles, out, keep_work, tmp_root):
    fid = row["fault_id"]
    work = tempfile.mkdtemp(prefix=f"fi_{fid}_", dir=tmp_root)
    _mirror(runfiles, work)
    res_dir = os.path.join(out, "raw")
    log_path = os.path.join(out, "logs", f"{fid}.log")
    env = dict(os.environ)
    for k in ("RUNFILES_MANIFEST_FILE", "TESTBRIDGE_TEST_ONLY", "COCOTB_TEST_FILTER",
              "PYTHONHOME"):
        env.pop(k, None)
    env.update(RUNFILES_DIR=work, TEST_SRCDIR=work, TEST_WORKSPACE="_main",
               PYTHONPATH=_pythonpath(runfiles),
               TEST_TMPDIR=os.path.join(work, "tmp"),
               TEST_UNDECLARED_OUTPUTS_DIR=os.path.join(work, "outputs"),
               FI_RESULT_DIR=res_dir, FI_FAULT=json.dumps(row))
    os.makedirs(env["TEST_TMPDIR"])
    os.makedirs(env["TEST_UNDECLARED_OUTPUTS_DIR"])
    rel = os.path.relpath(runner, os.path.join(runfiles, "_main")) if runner.startswith(
        runfiles) else os.path.join("tests/cocotb/fi", os.path.basename(runner))
    t0 = time.time()
    with open(log_path, "w") as log:
        p = subprocess.run(["bash", rel], cwd=os.path.join(work, "_main"), env=env,
                           stdout=log, stderr=subprocess.STDOUT)
    wall = time.time() - t0
    if not keep_work:
        shutil.rmtree(work, ignore_errors=True)
    rpath = os.path.join(res_dir, f"{fid}.json")
    if os.path.exists(rpath):
        with open(rpath) as fh:
            rec = json.load(fh)
    else:  # the process died before the trial wrote its record
        tail = open(log_path, errors="replace").read()[-2000:]
        rec = dict(row, category="sim_fail", detected_and_timeout=False,
                   sim_error=f"no result record; simulator exit {p.returncode}; log tail: {tail}")
    rec["process_wall_s"] = round(wall, 3)
    rec["returncode"] = p.returncode
    rec["log"] = os.path.relpath(log_path, out)
    with open(rpath, "w") as fh:
        json.dump(rec, fh, indent=1, default=str)
    return rec


def _check_runfiles(runfiles):
    """The runner's runfiles must hold the trial modules of this source tree
    (a runner built before a module was added runs stale or fails)."""
    here = os.path.dirname(os.path.abspath(__file__))
    bad = []
    for name in ("fi_trial.py", "fi_lib.py", "fi_classify.py", "fi_workloads.py"):
        rf = os.path.join(runfiles, "_main", "tests", "cocotb", "fi", name)
        src = os.path.join(here, name)
        if not os.path.exists(rf):
            bad.append(f"{name}: missing from the runfiles")
        elif _sha(rf) != _sha(src):
            bad.append(f"{name}: differs from {src}")
    if bad:
        sys.exit("runner is stale, rebuild it (bazel build --config=vcs ...): " + "; ".join(bad))


def _sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _git(here):
    try:
        head = subprocess.run(["git", "-C", here, "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", here, "status", "--porcelain", "--", "."],
                               capture_output=True, text=True, check=True).stdout.strip()
        return dict(commit=head, fi_dir_dirty=bool(dirty))
    except (OSError, subprocess.CalledProcessError):
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runner", required=True, help="bazel-bin/.../fi_trial_<cfg>_vcs_cocotb_runner.sh")
    ap.add_argument("--faults", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument("--ids", default=None, help="comma-separated fault ids (default: all)")
    ap.add_argument("--tmp", default=None, help="parent of the per-fault work directories")
    ap.add_argument("--keep-work", action="store_true")
    ap.add_argument("--no-preflight", action="store_true",
                    help="skip the fault-free trial run before the list")
    args = ap.parse_args(argv)

    args.out = os.path.abspath(args.out)   # the trial runs in its own work directory
    runner = os.path.abspath(args.runner)
    runfiles = runner + ".runfiles"
    assert os.path.isdir(os.path.join(runfiles, "_main")), runfiles
    _check_runfiles(runfiles)
    with open(args.faults) as fh:
        rows = list(csv.DictReader(fh))
    if args.ids:
        want = set(args.ids.split(","))
        rows = [r for r in rows if r["fault_id"] in want]
    os.makedirs(os.path.join(args.out, "raw"), exist_ok=True)
    os.makedirs(os.path.join(args.out, "logs"), exist_ok=True)
    tmp_root = args.tmp or os.path.join(args.out, "work")
    os.makedirs(tmp_root, exist_ok=True)

    meta = dict(runner=runner, faults=os.path.abspath(args.faults), n=len(rows), jobs=args.jobs,
                pythonpath=_pythonpath(runfiles), git=_git(os.path.dirname(os.path.abspath(
                    __file__))),
                host=socket.gethostname(), nproc=os.cpu_count(), python=sys.version.split()[0],
                start=time.strftime("%Y-%m-%d %H:%M:%S"))

    # preflight: one fault-free trial through the same path must reproduce
    # the fault-free run the list was drawn against
    if rows and not args.no_preflight:
        r0 = rows[0]
        wl = r0.get("workload") or ""
        pre = dict(fault_id=f"preflight-{wl + '-' if wl else ''}{r0['netlist']}",
                   netlist=r0["netlist"], fault_model="NONE", cycle=0,
                   window_cycles=r0.get("window_cycles", ""))
        if wl:
            pre["workload"] = wl
        rec = run_one(pre, runner, runfiles, args.out, args.keep_work, tmp_root)
        ok = (rec.get("category") == "masked" and rec.get("output_match") is True
              and (rec.get("status_final") or {}).get("raw") == 1
              and str(rec.get("cycles_run")) == str(r0.get("window_cycles")))
        meta["preflight"] = {k: rec.get(k) for k in (
            "category", "cycles_run", "output_match", "status_final", "corr_vme", "corr_rvv",
            "clock_period_ps", "sim_precision_ps", "trial_wall_s", "process_wall_s", "sim_error")}
        print(f"preflight: {meta['preflight']}", flush=True)
        if not ok:
            sys.exit(f"preflight failed (see {rec.get('log')}): {meta['preflight']}")
    t0 = time.time()
    recs = {}
    lock = threading.Lock()
    with ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futs = {ex.submit(run_one, r, runner, runfiles, args.out, args.keep_work, tmp_root): r
                for r in rows}
        for f in as_completed(futs):
            r = futs[f]
            try:
                rec = f.result()
            except Exception as e:  # noqa: BLE001 -- driver error: keep going, record it
                rec = dict(r, category="sim_fail", sim_error=f"campaign driver: {e!r}")
            with lock:
                recs[r["fault_id"]] = rec
                print(f"[{len(recs)}/{len(rows)}] {r['fault_id']} {r.get('fault_model')} "
                      f"{r.get('domain')} -> {rec.get('category')} "
                      f"({rec.get('process_wall_s')} s)", flush=True)
    meta["wall_s"] = round(time.time() - t0, 1)
    meta["end"] = time.strftime("%Y-%m-%d %H:%M:%S")

    with open(os.path.join(args.out, "results.csv"), "w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=RESULT_FIELDS)
        wr.writeheader()
        for r in rows:
            wr.writerow(_flat(recs[r["fault_id"]], r))
    walls = [recs[r["fault_id"]].get("process_wall_s") or 0 for r in rows]
    trial = [recs[r["fault_id"]].get("trial_wall_s") or 0 for r in rows]
    cats = {}
    for r in rows:
        c = recs[r["fault_id"]].get("category")
        cats[c] = cats.get(c, 0) + 1
    meta.update(categories=cats,
                process_wall_s=dict(mean=round(sum(walls) / len(walls), 2), min=min(walls),
                                    max=max(walls)) if walls else None,
                trial_wall_s=dict(mean=round(sum(trial) / len(trial), 2), min=min(trial),
                                  max=max(trial)) if trial else None,
                throughput_faults_per_h=round(3600 * len(rows) / meta["wall_s"], 1)
                if meta["wall_s"] else None)
    with open(os.path.join(args.out, "campaign.json"), "w") as fh:
        json.dump(meta, fh, indent=1)
    print(json.dumps(meta, indent=1))


if __name__ == "__main__":
    main()
