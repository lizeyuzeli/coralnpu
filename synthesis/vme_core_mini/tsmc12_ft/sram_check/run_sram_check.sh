#!/usr/bin/env bash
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

# VCS checks of the USE_TSMC12_FT branches on the local library models:
#   Sram.v      read/write on every depth, models' test-pin checks on; fails
#               on any read mismatch or any "Error" line from the models
#   ClockGate   gating on the std-cell model
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(git -C "${HERE}" rev-parse --show-toplevel)"
SRAM_ROOT=/home/tools/tech_lib/tsmc12/mc/tsn12ffcllspsram_20131200_130b
MODELS=()
for m in 512x128m2 2048x128m4 4096x128m4; do
  MODELS+=("${SRAM_ROOT}/ts1n12ffcllulvta${m}swbsho_130b/VERILOG/ts1n12ffcllulvta${m}swbsho_130b.v")
done
WORK="${HERE}/work"
rm -rf "${WORK}"
mkdir -p "${WORK}"
cd "${WORK}"
vcs -full64 -sverilog -timescale=1ns/1ps +define+USE_TSMC12_FT \
  "${MODELS[@]}" "${REPO}/hdl/verilog/Sram.v" "${HERE}/sram_check_tb.sv" \
  -top sram_check_tb -o simv -l compile.log > /dev/null
./simv -l sim.log > /dev/null || true
grep -E "depth=|SRAM_CHECK" sim.log || true
echo "model or bench errors: $(grep -cE "Error|ERROR" sim.log || true)"
if grep -q "SRAM_CHECK PASS" sim.log && ! grep -qE "Error|ERROR" sim.log; then
  echo "sram_check: PASS (log: ${WORK}/sim.log)"
else
  echo "sram_check: FAIL (log: ${WORK}/sim.log)"
  exit 1
fi

STD_V=/home/tools/tech_lib/tsmc12/std/tcbn12ffcllbwp6t16p96cpd_120a/tcbn12ffcllbwp6t16p96cpd_120a_vlg/TSMCHOME/digital/Front_End/verilog/tcbn12ffcllbwp6t16p96cpd_120a/tcbn12ffcllbwp6t16p96cpd.v
vcs -full64 -sverilog -timescale=1ns/1ps +define+USE_TSMC12_FT -v "${STD_V}" \
  "${REPO}/hdl/verilog/ClockGate.sv" "${HERE}/cg_check_tb.sv" -top cg_tb -o simv_cg \
  -l compile_cg.log > /dev/null
./simv_cg -l sim_cg.log > /dev/null || true
grep -E "^CG " sim_cg.log || true
if grep -q "CG_PASS" sim_cg.log; then
  echo "cg_check: PASS"
else
  echo "cg_check: FAIL (log: ${WORK}/sim_cg.log)"
  exit 1
fi
