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

# DC synthesis of VmeCoreMiniAxi with the local TSMC12 libraries, for the
# 06 gate-level fault-injection netlists (not a signoff flow).
#
#   run_dc.sh base     no FT macros
#   run_dc.sh ftprod   VME_FT_ON + VME_FT_RSPAR_ON + RVV_FT_ON, no injection
#   ELAB_ONLY=1 run_dc.sh <cfg>   analyze/elaborate/link only (quick check)
#
# Same RTL file, library, top and constraints for both; only the defines
# differ. Output: runs/<config>-<commit>/ (out/, rpt/, run_info.txt).
# The two configs can run at the same time in separate shells.

set -euo pipefail

CFG="${1:-}"
COMMON="VLEN_128 ZVE32F_ON ZVT_ON ZVTBF16FMM_ON ZVTI16I32MM_ON TB_SUPPORT USE_TSMC12_FT"
case "${CFG}" in
  base) DEFINES="${COMMON}" ;;
  ftprod) DEFINES="${COMMON} VME_FT_ON VME_FT_RSPAR_ON RVV_FT_ON" ;;
  *)
    echo "usage: $0 base|ftprod" >&2
    exit 2
    ;;
esac

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(git -C "${HERE}" rev-parse --show-toplevel)"
cd "${REPO}"

SHA="$(git rev-parse --short=8 HEAD)"
DIRTY=""
if [[ -n "$(git status --porcelain -- hdl)" ]]; then
  DIRTY="-dirty"
  echo "warning: uncommitted changes under hdl/; run marked ${SHA}${DIRTY}" >&2
fi

TARGET="//hdl/chisel/src/coralnpu:VmeCoreMiniAxi.sv"
bazel build "${TARGET}"
RTL_SRC="${REPO}/bazel-bin/hdl/chisel/src/coralnpu/VmeCoreMiniAxi.sv"

SUFFIX=""
if [[ "${ELAB_ONLY:-0}" == "1" ]]; then SUFFIX="-elab"; fi
RUN="${HERE}/runs/${CFG}-${SHA}${DIRTY}${SUFFIX}"
if [[ -e "${RUN}/out/VmeCoreMiniAxi_mapped.v" ]]; then
  echo "error: ${RUN} already has a netlist; move it away first" >&2
  exit 1
fi
mkdir -p "${RUN}/rtl" "${RUN}/rpt" "${RUN}/out"
cp -L "${RTL_SRC}" "${RUN}/rtl/VmeCoreMiniAxi.sv"
chmod u+w "${RUN}/rtl/VmeCoreMiniAxi.sv"

{
  echo "config        ${CFG}"
  echo "commit        $(git rev-parse HEAD)${DIRTY}"
  echo "bazel target  ${TARGET}"
  echo "rtl sha256    $(sha256sum "${RUN}/rtl/VmeCoreMiniAxi.sv" | cut -d' ' -f1)"
  echo "defines       ${DEFINES}"
  echo "corner        ffgnp0p88v0c (std cells + SRAM)"
  echo "clock         io_aclk 1.0 ns"
  echo "dc            $(command -v dc_shell)"
  echo "host          $(hostname)"
  echo "start         $(date -Iseconds)"
} > "${RUN}/run_info.txt"
git status --short -- hdl > "${RUN}/git_status_hdl.txt"

cd "${RUN}"
set +e
ELAB_ONLY="${ELAB_ONLY:-0}" FT_CONFIG="${CFG}" RTL_FILE="${RUN}/rtl/VmeCoreMiniAxi.sv" RTL_DEFINES="${DEFINES}" \
  SCRIPTS="${HERE}/scripts" dc_shell -f "${HERE}/scripts/rundc.tcl" 2>&1 | tee rpt/dc_run.log
rc=${PIPESTATUS[0]}
set -e

{
  echo "end           $(date -Iseconds)"
  echo "dc exit       ${rc}"
  if [[ -f out/VmeCoreMiniAxi_mapped.v ]]; then
    echo "netlist sha256 $(sha256sum out/VmeCoreMiniAxi_mapped.v | cut -d' ' -f1)"
  fi
} >> run_info.txt
cat run_info.txt
exit "${rc}"
