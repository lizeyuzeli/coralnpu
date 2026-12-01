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
"""Result classification of one fault trial (06 M5 categories).

A pure function of the raw trial record, so it can be tested without a
simulator (fi_classify_test.py) and re-applied to stored records.

Raw criteria used:
  sim_error         the trial did not complete (tool error, exception, X)
  inject_effective  the node/state actually changed when injected
  det_fault         the host read fault=1 in the status word (any poll or
                    the final read)
  det_ft_cause      nonzero ft_cause read by the host (any poll or final)
  timeout           io_halted not seen within the cycle budget
  halted            io_halted seen
  output_read       mm_out could be read over AXI after the run
  output_match      mm_out equals the numpy reference
  corr_vme/corr_rvv observed successful-correction precursors (VME
                    rollback after a failed check, RVV replay)
"""

CATEGORIES = ("inject_fail", "masked", "corrected", "detected", "sdc", "timeout", "sim_fail")


def classify(r):
    """Return (category, detected_and_timeout).

    Order: a run that did not complete is sim_fail; an injection that did
    not change the node is inject_fail (never masked); a host-visible fault
    or nonzero ft_cause is detected whether or not the core halted, and a
    timeout seen as well is kept as its own flag; then timeout; then an
    output mismatch is SDC; a matching output is corrected only with an
    observed correction event, else masked.
    """
    if r.get("sim_error"):
        return "sim_fail", False
    if not r.get("inject_effective"):
        return "inject_fail", False
    detected = bool(r.get("det_fault")) or bool(r.get("det_ft_cause"))
    timeout = bool(r.get("timeout"))
    if detected:
        return "detected", timeout
    if timeout:
        return "timeout", False
    if not r.get("halted"):
        return "sim_fail", False        # neither halted nor timed out: run cut short
    if r.get("output_read") is False:
        return "timeout", False         # halted, but the host read of mm_out hung
    if r.get("output_match") is not True:
        return "sdc", False
    if (r.get("corr_vme") or 0) + (r.get("corr_rvv") or 0) > 0:
        return "corrected", False
    return "masked", False
