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

Long runs (06 M5) are resumable and keep every attempt:
  * a fault whose raw/<id>.json is final (written by the driver, has
    "returncode") is never run again; re-invoking the same command on the
    same OUT_DIR runs only the missing ids. An incomplete record (process
    killed mid-run) is moved to attempts/ and the fault is run again.
  * a process that died without a trial record (driver-level sim_fail) is
    retried up to --retries times; the failed attempt is kept in attempts/
    and listed in attempts.jsonl. A completed trial is never re-run,
    whatever its category.
  * progress.jsonl gets one line per finished fault, segments.jsonl one
    line per driver invocation; an exclusive lock on OUT_DIR/.lock stops
    two drivers from sharing a directory.
  * --collect rebuilds results.csv/campaign.json from raw/ without running.
"""

import argparse
import csv
import fcntl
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
        rec = dict(row, category="sim_fail", detected_and_timeout=False, driver_no_record=True,
                   sim_error=f"no result record; simulator exit {p.returncode}; log tail: {tail}")
    rec["process_wall_s"] = round(wall, 3)
    rec["returncode"] = p.returncode
    rec["log"] = os.path.relpath(log_path, out)
    tmp = rpath + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(rec, fh, indent=1, default=str)
    os.replace(tmp, rpath)   # a final record (has "returncode") appears atomically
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


def _final(path):
    """The final record of a fault, or None (missing or incomplete)."""
    try:
        with open(path) as fh:
            rec = json.load(fh)
    except (OSError, ValueError):
        return None
    return rec if "returncode" in rec and rec.get("category") else None


def _jsonl(path, obj):
    with open(path, "a") as fh:
        fh.write(json.dumps(obj, default=str) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _archive(out, fid, reason):
    """Move raw/<fid>.json and logs/<fid>.log (whatever exists) to
    attempts/<fid>.aN.*; N counts the attempts already archived."""
    adir = os.path.join(out, "attempts")
    os.makedirs(adir, exist_ok=True)
    n = 1
    while any(os.path.exists(os.path.join(adir, f"{fid}.a{n}{ext}")) for ext in (".json", ".log")):
        n += 1
    moved = {}
    for sub, ext in (("raw", ".json"), ("raw", ".json.tmp"), ("logs", ".log")):
        src = os.path.join(out, sub, fid + ext)
        if os.path.exists(src):
            dst = os.path.join(adir, f"{fid}.a{n}{ext}")
            os.replace(src, dst)
            moved[ext] = os.path.relpath(dst, out)
    entry = dict(t=time.strftime("%Y-%m-%d %H:%M:%S"), fault_id=fid, attempt=n, reason=reason,
                 files=moved)
    _jsonl(os.path.join(out, "attempts.jsonl"), entry)
    return entry


def _write_results(out, rows, meta):
    recs = {r["fault_id"]: _final(os.path.join(out, "raw", f"{r['fault_id']}.json")) for r in rows}
    done = [r for r in rows if recs[r["fault_id"]]]
    with open(os.path.join(out, "results.csv"), "w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=RESULT_FIELDS)
        wr.writeheader()
        for r in done:
            wr.writerow(_flat(recs[r["fault_id"]], r))
    walls = [recs[r["fault_id"]].get("process_wall_s") or 0 for r in done]
    trial = [recs[r["fault_id"]].get("trial_wall_s") or 0 for r in done]
    cats = {}
    for r in done:
        c = recs[r["fault_id"]].get("category")
        cats[c] = cats.get(c, 0) + 1
    segs = []
    sp = os.path.join(out, "segments.jsonl")
    if os.path.exists(sp):
        with open(sp) as fh:
            segs = [json.loads(x) for x in fh if x.strip()]
    ends = [s for s in segs if s.get("event") == "end"]
    seg_wall = sum(s.get("wall_s") or 0 for s in ends)
    seg_run = sum(s.get("ran") or 0 for s in ends)
    attempts = []
    ap_ = os.path.join(out, "attempts.jsonl")
    if os.path.exists(ap_):
        with open(ap_) as fh:
            attempts = [json.loads(x) for x in fh if x.strip()]
    meta.update(n_list=len(rows), n_final=len(done), missing=[r["fault_id"] for r in rows
                                                               if not recs[r["fault_id"]]],
                categories=cats, segments=len(ends), attempts_archived=len(attempts),
                process_wall_s=dict(mean=round(sum(walls) / len(walls), 2), min=min(walls),
                                    max=max(walls)) if walls else None,
                trial_wall_s=dict(mean=round(sum(trial) / len(trial), 2), min=min(trial),
                                  max=max(trial)) if trial else None,
                wall_s_all_segments=round(seg_wall, 1),
                throughput_faults_per_h=round(3600 * seg_run / seg_wall, 1) if seg_wall else None)
    with open(os.path.join(out, "campaign.json"), "w") as fh:
        json.dump(meta, fh, indent=1, default=str)
    return meta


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
    ap.add_argument("--retries", type=int, default=1,
                    help="re-runs of a fault whose process left no trial record")
    ap.add_argument("--expect-faults-sha256", default=None,
                    help="refuse to run unless the fault list has this SHA-256")
    ap.add_argument("--collect", action="store_true",
                    help="only rebuild results.csv / campaign.json from raw/")
    args = ap.parse_args(argv)

    args.out = os.path.abspath(args.out)   # the trial runs in its own work directory
    runner = os.path.abspath(args.runner)
    runfiles = runner + ".runfiles"
    faults_sha = _sha(args.faults)
    if args.expect_faults_sha256 and faults_sha != args.expect_faults_sha256:
        sys.exit(f"{args.faults}: SHA-256 {faults_sha}, expected {args.expect_faults_sha256}")
    with open(args.faults) as fh:
        rows = list(csv.DictReader(fh))
    if args.ids:
        want = set(args.ids.split(","))
        rows = [r for r in rows if r["fault_id"] in want]
    ids = [r["fault_id"] for r in rows]
    assert len(ids) == len(set(ids)), "duplicate fault ids in the list"
    for d in ("raw", "logs"):
        os.makedirs(os.path.join(args.out, d), exist_ok=True)
    lock = open(os.path.join(args.out, ".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(f"{args.out} is locked by another driver")

    meta = dict(runner=runner, faults=os.path.abspath(args.faults), faults_sha256=faults_sha,
                n=len(rows), jobs=args.jobs, pythonpath=_pythonpath(runfiles) if os.path.isdir(
                    runfiles) else None,
                git=_git(os.path.dirname(os.path.abspath(__file__))),
                host=socket.gethostname(), nproc=os.cpu_count(), python=sys.version.split()[0])
    old = os.path.join(args.out, "campaign.json")
    if os.path.exists(old):
        with open(old) as fh:
            prev = json.load(fh)
        for k in ("start", "preflight", "preflights"):
            if k in prev:
                meta[k] = prev[k]
    if args.collect:
        print(json.dumps(_write_results(args.out, rows, meta), indent=1, default=str))
        return

    assert os.path.isdir(os.path.join(runfiles, "_main")), runfiles
    _check_runfiles(runfiles)
    tmp_root = args.tmp or os.path.join(args.out, "work")
    os.makedirs(tmp_root, exist_ok=True)
    meta.setdefault("start", time.strftime("%Y-%m-%d %H:%M:%S"))
    seg_start = time.strftime("%Y-%m-%d %H:%M:%S")

    # resume: final records are kept; anything else of a listed id is archived
    todo = []
    for r in rows:
        fid = r["fault_id"]
        rp = os.path.join(args.out, "raw", f"{fid}.json")
        if _final(rp):
            continue
        if any(os.path.exists(p) for p in (rp, rp + ".tmp", os.path.join(args.out, "logs",
                                                                          f"{fid}.log"))):
            _archive(args.out, fid, "incomplete record from an interrupted segment")
        todo.append(r)
    _jsonl(os.path.join(args.out, "segments.jsonl"),
           dict(event="start", t=seg_start, pid=os.getpid(), todo=len(todo), listed=len(rows),
                jobs=args.jobs, git=meta["git"], faults_sha256=faults_sha))
    print(f"segment start {seg_start}: {len(rows) - len(todo)} final, {len(todo)} to run",
          flush=True)

    # preflight: one fault-free trial through the same path must reproduce
    # the fault-free run the list was drawn against (every segment)
    if todo and not args.no_preflight:
        r0 = rows[0]
        wl = r0.get("workload") or ""
        pre = dict(fault_id=f"preflight-{wl + '-' if wl else ''}{r0['netlist']}",
                   netlist=r0["netlist"], fault_model="NONE", cycle=0,
                   window_cycles=r0.get("window_cycles", ""))
        if wl:
            pre["workload"] = wl
        prp = os.path.join(args.out, "raw", pre["fault_id"] + ".json")
        if os.path.exists(prp) or os.path.exists(prp + ".tmp"):
            _archive(args.out, pre["fault_id"], "preflight of an earlier segment")
        rec = run_one(pre, runner, runfiles, args.out, args.keep_work, tmp_root)
        ok = (rec.get("category") == "masked" and rec.get("output_match") is True
              and (rec.get("status_final") or {}).get("raw") == 1
              and str(rec.get("cycles_run")) == str(r0.get("window_cycles")))
        pf = {k: rec.get(k) for k in (
            "category", "cycles_run", "output_match", "status_final", "corr_vme", "corr_rvv",
            "clock_period_ps", "sim_precision_ps", "trial_wall_s", "process_wall_s", "sim_error")}
        meta["preflight"] = pf
        meta.setdefault("preflights", []).append(dict(t=seg_start, ok=ok, **pf))
        print(f"preflight: {pf}", flush=True)
        if not ok:
            _jsonl(os.path.join(args.out, "segments.jsonl"),
                   dict(event="abort", t=time.strftime("%Y-%m-%d %H:%M:%S"), reason="preflight"))
            sys.exit(f"preflight failed (see {rec.get('log')}): {pf}")

    def job(r):
        tries = 0
        while True:
            rec = run_one(r, runner, runfiles, args.out, args.keep_work, tmp_root)
            if not rec.get("driver_no_record") or tries >= args.retries:
                return rec, tries
            tries += 1
            _archive(args.out, r["fault_id"],
                     f"no trial record (returncode {rec.get('returncode')}); retry {tries}")

    t0 = time.time()
    ndone = [0]
    lk = threading.Lock()
    prog = os.path.join(args.out, "progress.jsonl")
    with ThreadPoolExecutor(max_workers=args.jobs) as ex:
        futs = {ex.submit(job, r): r for r in todo}
        for f in as_completed(futs):
            r = futs[f]
            try:
                rec, tries = f.result()
            except Exception as e:  # noqa: BLE001 -- driver error: record it, keep going
                rec, tries = dict(r, category="sim_fail",
                                  sim_error=f"campaign driver: {e!r}"), None
                _jsonl(os.path.join(args.out, "driver_errors.jsonl"),
                       dict(t=time.strftime("%Y-%m-%d %H:%M:%S"), fault_id=r["fault_id"],
                            error=repr(e)))
            with lk:
                ndone[0] += 1
                _jsonl(prog, dict(t=time.strftime("%Y-%m-%d %H:%M:%S"), fault_id=r["fault_id"],
                                  category=rec.get("category"), retries=tries,
                                  wall=rec.get("process_wall_s"),
                                  stratum=r.get("stratum"), model=r.get("fault_model")))
                print(f"[{ndone[0]}/{len(todo)}] {r['fault_id']} {r.get('fault_model')} "
                      f"{r.get('domain')} -> {rec.get('category')} "
                      f"({rec.get('process_wall_s')} s)", flush=True)
    wall = round(time.time() - t0, 1)
    _jsonl(os.path.join(args.out, "segments.jsonl"),
           dict(event="end", t=time.strftime("%Y-%m-%d %H:%M:%S"), pid=os.getpid(),
                ran=len(todo), wall_s=wall))
    meta["wall_s"] = wall
    meta["end"] = time.strftime("%Y-%m-%d %H:%M:%S")
    meta = _write_results(args.out, rows, meta)
    print(json.dumps(meta, indent=1, default=str))
    if meta["missing"]:
        sys.exit(f"{len(meta['missing'])} faults without a final record")


if __name__ == "__main__":
    main()
