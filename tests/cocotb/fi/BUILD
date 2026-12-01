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

# Gate-level simulation of the frozen 06 netlists (06 M2/M3).
#
# Zero-delay VCS on the DC netlists of plain VmeCoreMiniAxi, linked against
# the local TSMC12 standard-cell and SRAM Verilog models; the same cocotb
# host interface and coralflow fixture as the RTL runs. The netlists,
# libraries and simulation logs stay on this machine (see
# synthesis/vme_core_mini/tsmc12_ft/BUILD).
#
#   bazel test --config=vcs --test_timeout=36000 //tests/cocotb/fi:vme_gls_base_vcs
#   bazel test --config=vcs --test_timeout=36000 //tests/cocotb/fi:vme_gls_ftprod_vcs
#   bazel test --config=vcs --test_timeout=36000 //tests/cocotb/fi:vme_gls_ftprod_rspar_vcs

load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")
load("//rules:coco_tb.bzl", "vcs_cocotb_model")
load("//rules:coralflow_test.bzl", "coralflow_test")
load("//tests/cocotb:build_defs.bzl", "VCS_BUILD_ARGS")

TSMC12_STD_CELLS_V = "/home/tools/tech_lib/tsmc12/std/tcbn12ffcllbwp6t16p96cpd_120a/tcbn12ffcllbwp6t16p96cpd_120a_vlg/TSMCHOME/digital/Front_End/verilog/tcbn12ffcllbwp6t16p96cpd_120a/tcbn12ffcllbwp6t16p96cpd.v"

# The only SRAM macro in plain VmeCoreMiniAxi (5 instances: ITCM, DTCM).
TSMC12_SRAM_512X128_V = "/home/tools/tech_lib/tsmc12/mc/tsn12ffcllspsram_20131200_130b/ts1n12ffcllulvta512x128m2swbsho_130b/VERILOG/ts1n12ffcllulvta512x128m2swbsho_130b.v"

# Zero-delay simulation (+nospecify +notimingcheck from VCS_BUILD_ARGS).
# -kdb is dropped: a Verdi database of a 2.6M-cell netlist is not needed.
# +vcs+initreg+random (compile) with +vcs+initreg+0 (run) starts flops that
# have no reset at 0, as the upstream netlist flow does.
# -debug_region=cell+lib gives VPI access inside the library cells, so a
# flip-flop's stored state (the output of its UDP) can be read and changed.
GLS_BUILD_ARGS = [a for a in VCS_BUILD_ARGS if a != "-kdb"] + [
    "+vcs+initreg+random",
    "-debug_region=cell+lib",
    "-v",
    TSMC12_STD_CELLS_V,
    "-v",
    TSMC12_SRAM_512X128_V,
]

GLS_TEST_ARGS = ["+vcs+initreg+0"]

# TSMC_CM_UNIT_DELAY: the SRAM model's functional mode (1 ps clock-to-Q), so
# read data never races the flops that sample it. The models' RTSEL/WTSEL
# checks stay on: TSMC_NO_TESTPINS_DEFAULT_VALUE_CHECK is NOT defined.
GLS_DEFINES = {"TSMC_CM_UNIT_DELAY": ""}

[vcs_cocotb_model(
    name = "vme_gls_{}_model".format(cfg),
    build_args = GLS_BUILD_ARGS,
    defines = GLS_DEFINES,
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = [
        "manual",
        "vcs",
    ],
    # the genrule's output file: copied only if its SHA-256 is the frozen one
    verilog_sources = ["//synthesis/vme_core_mini/tsmc12_ft:frozen/VmeCoreMiniAxi_{}_b2f62229.v".format(cfg)],
) for cfg in ("base", "ftprod")]

GLS_DATA = [
    "//tests/cocotb/vme_test:check_commit_uniqueness.py",
    "//tests/cocotb/vme_test:vme_ft_overlap_bench.py",
    "//tests/cocotb/vme_test:vme_ft_overlap_test",
    "//tests/cocotb/vme_test:vme_matmul_test",
    "//tests/cocotb/vme_test:vme_test_bench.py",
]

GLS_DEPS = [
    requirement("tqdm"),
    "@bazel_tools//tools/python/runfiles",
]

# Fault-free: host read/write of every SRAM macro, then the official
# vme_matmul_int8_test with the host status word read after every case.
[coralflow_test(
    name = "vme_gls_" + cfg,
    size = "enormous",
    srcs = ["vme_gls_bench.py"],
    data = GLS_DATA,
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["vcs"],
    test_args = GLS_TEST_ARGS,
    testcases = [
        "gls_host_rw_test",
        "gls_vme_matmul_int8_test",
    ],
    vcs_model = ":vme_gls_{}_model".format(cfg),
    deps = GLS_DEPS,
) for cfg in ("base", "ftprod")]

# 06 M3: a stored rob_tag bit of a VME RS entry flipped on the production
# FT netlist, after a fault-free run of the same program.
coralflow_test(
    name = "vme_gls_ftprod_rspar",
    size = "enormous",
    srcs = ["vme_gls_bench.py"],
    data = GLS_DATA,
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["vcs"],
    test_args = GLS_TEST_ARGS,
    testcases = ["gls_rspar_rob_tag_flip_test"],
    vcs_model = ":vme_gls_ftprod_model",
    deps = GLS_DEPS,
)
