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

# Frozen 06 netlists for gate-level simulation (tests/cocotb/fi).
#
# The netlists come from ./run_dc.sh and stay local (runs/ is ignored by
# git). Each target copies one netlist into bazel-bin only if its SHA-256 is
# the frozen value, so a model can never be built from a different netlist.
# A new netlist means a new entry here, not an edited hash.

package(default_visibility = ["//visibility:public"])

FROZEN_NETLISTS = {
    # config: (netlist under runs/, SHA-256)
    "base": (
        "runs/base-b2f62229/out/VmeCoreMiniAxi_mapped.v",
        "ea2fc8171102d8ada09dbc4cf97869685ef115d5dceeb1bf7b5de4454e6a7c62",
    ),
    "ftprod": (
        "runs/ftprod-b2f62229/out/VmeCoreMiniAxi_mapped.v",
        "e63c7942637bdf94bbdb598fc4e757cc20fa6d41809804edaf417609d23d938b",
    ),
}

[genrule(
    name = "netlist_" + cfg,
    srcs = [path],
    outs = ["frozen/VmeCoreMiniAxi_{}_b2f62229.v".format(cfg)],
    cmd = """
got=$$(sha256sum $< | cut -d' ' -f1)
if [ "$$got" != "{sha}" ]; then
  echo "netlist_{cfg}: $< has SHA-256 $$got, frozen value is {sha}" >&2
  exit 1
fi
cp $< $@
""".format(
        cfg = cfg,
        sha = sha,
    ),
    tags = ["manual"],
) for cfg, (path, sha) in FROZEN_NETLISTS.items()]
