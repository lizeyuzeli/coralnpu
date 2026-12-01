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
"""06 M5 workload sizing on RTL: run each candidate shape of the two M5
workloads once on the plain or production-FT VmeCoreMiniAxi RTL model,
compare with the numpy reference element by element and print the cycles
from the start of execution to io_halted, plus the ELF memory map.

  fi_workload_scan_test   all candidate shapes of both workloads
"""

import json

from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test

import fi_workloads as wl

SCAN = [
    ("vme_gemm", dict(k=4)),
    ("vme_gemm", dict(k=16)),
    ("vme_gemm", dict(k=32)),
    ("vme_gemm", dict(k=64)),
    ("rvv_mm", dict(rows=16, cols=16, inner=48)),   # the official test's shape
    ("rvv_mm", dict(rows=8, cols=8, inner=48)),
    ("rvv_mm", dict(rows=4, cols=8, inner=48)),
    ("rvv_mm", dict(rows=4, cols=4, inner=48)),
    ("rvv_mm", dict(rows=8, cols=8, inner=32)),
]


@coralflow_test
async def fi_workload_scan_test(fixture):
    core = fixture.core_mini_axi
    maps = {}
    rows = []
    for name, shape in SCAN:
        w = wl.make(name, **shape)
        await w.load(fixture)
        if name not in maps:
            maps[name] = wl.elf_memory_map(w.elf_path())
            print("[scan] ELF %s: %s" % (name, json.dumps(maps[name])), flush=True)
        await core.execute_from(fixture.entry_point)
        cycles = await core.wait_for_halted(timeout_cycles=400000)
        actual = await w.read_output(fixture)
        cmp = wl.compare(actual, w.expected)
        row = dict(w.describe(), cycles=cycles, macs=w.macs(), **cmp)
        rows.append(row)
        print("[scan] %s" % json.dumps(row), flush=True)
    bad = [r for r in rows if not r["output_match"]]
    assert not bad, bad


if __name__ == "__main__":
    coralflow_main()
