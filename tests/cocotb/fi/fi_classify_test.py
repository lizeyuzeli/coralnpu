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
"""Classifier unit test on constructed raw records (06 M4)."""

import unittest

from fi_classify import CATEGORIES, classify

# a fault-free-looking finished run: halted, output equal, nothing detected
OK = dict(inject_effective=True, halted=True, timeout=False, det_fault=0, det_ft_cause=0,
          output_read=True, output_match=True, corr_vme=0, corr_rvv=0)


def rec(**kw):
    r = dict(OK)
    r.update(kw)
    return r


class ClassifyTest(unittest.TestCase):

    def check(self, r, cat, both=False):
        self.assertIn(cat, CATEGORIES)
        self.assertEqual(classify(r), (cat, both), r)

    def test_masked(self):
        self.check(rec(), "masked")

    def test_corrected_needs_an_event(self):
        self.check(rec(corr_vme=1), "corrected")
        self.check(rec(corr_rvv=2), "corrected")
        self.check(rec(corr_vme=0, corr_rvv=0), "masked")

    def test_correction_event_does_not_hide_wrong_output(self):
        self.check(rec(corr_vme=1, output_match=False), "sdc")

    def test_sdc(self):
        self.check(rec(output_match=False), "sdc")

    def test_detected_by_ft_cause_or_fault(self):
        for c in (1, 2, 3):
            self.check(rec(det_ft_cause=c), "detected")
        self.check(rec(det_fault=1), "detected")
        # detection outranks a wrong output and does not need halted
        self.check(rec(det_ft_cause=3, output_match=False), "detected")
        self.check(rec(det_ft_cause=2, halted=False, timeout=False), "detected")

    def test_detected_and_timeout_kept_apart(self):
        self.check(rec(det_ft_cause=3, halted=False, timeout=True, output_read=False,
                       output_match=None), "detected", True)
        self.check(rec(det_fault=1, halted=False, timeout=True), "detected", True)

    def test_timeout(self):
        self.check(rec(halted=False, timeout=True, output_read=False, output_match=None),
                   "timeout")
        # halted, but the host could not read the output back
        self.check(rec(output_read=False, output_match=None), "timeout")

    def test_inject_fail_is_never_masked(self):
        self.check(rec(inject_effective=False), "inject_fail")
        self.check(rec(inject_effective=False, output_match=False, det_ft_cause=3), "inject_fail")
        self.check(rec(inject_effective=None), "inject_fail")

    def test_sim_fail(self):
        self.check(rec(sim_error="ValueError: X in status"), "sim_fail")
        self.check(rec(sim_error="injector: AttributeError", inject_effective=False,
                       det_ft_cause=3), "sim_fail")
        self.check(rec(halted=False, timeout=False), "sim_fail")   # run cut short


if __name__ == "__main__":
    unittest.main()
