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
"""Read-only progress of an fi_campaign.py round (06 M5).

  python3 fi_progress.py ROUND_DIR

ROUND_DIR holds one directory per batch (each with plan/*faults*.csv and the
driver's raw/, progress.jsonl, attempts.jsonl); prints, per batch, final
records / listed, categories, archived attempts, the rate over the last
30 minutes and the age of the last result, plus the simulator processes
running now. Reads files only.
"""

import collections
import glob
import json
import os
import subprocess
import sys
import time


def _jsonl(p):
    if not os.path.exists(p):
        return []
    out = []
    with open(p) as fh:
        for x in fh:
            try:
                out.append(json.loads(x))
            except ValueError:
                pass   # a line being written
    return out


def batch(d):
    lst = glob.glob(os.path.join(d, "plan", "*faults*.csv"))
    listed = sum(1 for _ in open(lst[0])) - 1 if lst else None
    raw = os.path.join(d, "raw")
    final = 0
    cats = collections.Counter()
    for p in glob.glob(os.path.join(raw, "*.json")):
        if os.path.basename(p).startswith("preflight"):
            continue
        try:
            with open(p) as fh:
                r = json.load(fh)
        except ValueError:
            continue
        if "returncode" in r:
            final += 1
            cats[r.get("category")] += 1
    prog = _jsonl(os.path.join(d, "progress.jsonl"))
    now = time.time()
    ts = [time.mktime(time.strptime(x["t"], "%Y-%m-%d %H:%M:%S")) for x in prog]
    recent = sum(1 for t in ts if now - t <= 1800)
    last = (now - max(ts)) if ts else None
    segs = _jsonl(os.path.join(d, "segments.jsonl"))
    return dict(listed=listed, final=final, cats=dict(cats),
                attempts=len(_jsonl(os.path.join(d, "attempts.jsonl"))),
                driver_errors=len(_jsonl(os.path.join(d, "driver_errors.jsonl"))),
                per_h_30min=recent * 2, last_result_s=last,
                segments=[s.get("event") for s in segs],
                done=os.path.exists(os.path.join(d, "results.csv")) and bool(
                    segs and segs[-1].get("event") == "end"))


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else "."
    tot_l = tot_f = 0
    for d in sorted(glob.glob(os.path.join(root, "b*_*"))):
        if not os.path.isdir(d):
            continue
        b = batch(d)
        tot_l += b["listed"] or 0
        tot_f += b["final"]
        last = "-" if b["last_result_s"] is None else f"{b['last_result_s']:.0f}s ago"
        print(f"{os.path.basename(d):22s} {b['final']:5d}/{b['listed']}  "
              f"{'DONE' if b['done'] else '    '} last {last:>9s}  {b['per_h_30min']}/h(30min)  "
              f"attempts {b['attempts']} drv_err {b['driver_errors']}  {b['cats']}")
    print(f"{'total':22s} {tot_f:5d}/{tot_l}")
    for f in ("run.log",):
        p = os.path.join(root, f)
        if os.path.exists(p):
            print("--- tail", f)
            with open(p) as fh:
                print("".join(fh.readlines()[-4:]).rstrip())
    n = subprocess.run(["pgrep", "-fc", "[s]im_build/simv"], capture_output=True, text=True).stdout
    print(f"simv processes running (pgrep): {n.strip() or 0}")


if __name__ == "__main__":
    main()
