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
#
# 06 M4 fault injection (see the section below and fi_trial.py):
#   bazel test --config=vcs --test_timeout=36000 //tests/cocotb/fi:fi_golden_{base,ftprod}_vcs
#   bazel test --config=vcs --test_timeout=36000 //tests/cocotb/fi:fi_entry_{base,ftprod}_vcs
#   bazel test --config=vcs --test_timeout=36000 //tests/cocotb/fi:fi_case_<name>_vcs
#   bazel test //tests/cocotb/fi:fi_classify_test
#   bazel build //tests/cocotb/fi:fi_pilot_faults_{base,ftprod}
#   bazel build --config=vcs //tests/cocotb/fi:fi_trial_{base,ftprod}_vcs
#   python3 tests/cocotb/fi/fi_campaign.py \
#       --runner bazel-bin/tests/cocotb/fi/fi_trial_base_vcs_cocotb_runner.sh \
#       --faults bazel-bin/tests/cocotb/fi/fi_pilot_faults_base.csv \
#       --out OUT --jobs 8 --tmp /dev/shm/fi_work

load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")
load("@rules_python//python:defs.bzl", "py_binary", "py_test")
load("//rules:coco_tb.bzl", "vcs_cocotb_model")
load("//rules:coralflow_test.bzl", "coralflow_test")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")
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

# ---------------------------------------------------------------------------
# 06 M4: gate-level fault-injection framework (pilot)
# ---------------------------------------------------------------------------
# fi_trial.py + fi_lib.py: one fault per simulator process, on the same two
# models as above (compiled once by Bazel, reused by every fault).
#   fi_golden_<cfg>   fault-free trial of the pilot workload (entry check 1)
#   fi_trial_<cfg>    one fault from $FI_FAULT (JSON row of a fault list);
#                     fi_campaign.py runs this target's runner once per fault
# Fault lists come from fault_sampler.py (netlist + Liberty area, 06 domains).
FI_DATA = GLS_DATA + [
    "fi_classify.py",
    "fi_lib.py",
    "fi_workloads.py",
]

# 06 M5 workloads (fi_workloads.py).
# vme_gemm: VME INT8 GEMM built from the official vme_matmul_test.cc
# instructions (vme_gemm_int8.cc). rvv_mm: the official RVV INT8 matmul
# program (//tests/cocotb/rvv/ml_ops:rvv_matmul, default 8 KB ITCM / 32 KB
# DTCM, the memory of VmeCoreMiniAxi).
coralnpu_v2_binary(
    name = "vme_gemm_int8",
    srcs = ["vme_gemm_int8.cc"],
    hdrs = ["//tests/cocotb/vme_test:vme_test_utils.h"],
)

M5_WORKLOAD_DATA = [
    ":vme_gemm_int8",
    "//tests/cocotb/rvv/ml_ops:rvv_matmul",
]

[coralflow_test(
    name = "fi_{}_{}".format(kind, cfg),
    size = "enormous",
    srcs = ["fi_trial.py"],
    data = FI_DATA,
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["vcs"],
    test_args = GLS_TEST_ARGS + ["+FI_NETLIST=" + cfg],
    testcases = [testcase],
    vcs_model = ":vme_gls_{}_model".format(cfg),
    deps = GLS_DEPS,
) for cfg in ("base", "ftprod") for kind, testcase in (
    ("golden", "fi_golden_test"),
    ("trial", "fi_trial_test"),
)]

# Entry checks 2-4: SEU stored-state flip, SET release and phase/width pair.
[coralflow_test(
    name = "fi_entry_" + cfg,
    size = "enormous",
    srcs = ["fi_trial.py"],
    data = FI_DATA,
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["vcs"],
    test_args = GLS_TEST_ARGS + ["+FI_NETLIST=" + cfg],
    testcases = [
        "fi_seu_entry_test",
        "fi_set_pair_test",
    ],
    vcs_model = ":vme_gls_{}_model".format(cfg),
    deps = GLS_DEPS,
) for cfg in ("base", "ftprod")]

# Directed classifier cases (fi_trial.py DIRECTED), one simulator process
# each; every target passes only if the trial lands in the expected category.
FI_CASES = {
    # case: (netlist, workload)
    "inject_fail_noop": ("base", "vme_m4"),
    "masked_seu_hold": ("base", "vme_m4"),
    "masked_set_between": ("base", "vme_m4"),
    "sdc_set_cover": ("base", "vme_m4"),
    "corrected_set_cover": ("ftprod", "vme_m4"),
    "detected_rs_tag": ("ftprod", "vme_m4"),
    "timeout_budget": ("base", "vme_m4"),
    "sim_fail_no_instance": ("base", "vme_m4"),
    # 06 M5: RVV DMR mismatch and replay (fi_rvv_corrected_test's fault)
    "corrected_rvv_mac": ("ftprod", "rvv_mm"),
}

[coralflow_test(
    name = "fi_case_" + case,
    size = "enormous",
    srcs = ["fi_trial.py"],
    data = FI_DATA + M5_WORKLOAD_DATA,
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["vcs"],
    test_args = GLS_TEST_ARGS + [
        "+FI_CASE=" + case,
        "+FI_NETLIST=" + cfg,
        "+FI_WORKLOAD=" + wl,
    ],
    testcases = ["fi_trial_test"],
    vcs_model = ":vme_gls_{}_model".format(cfg),
    deps = GLS_DEPS,
) for case, (cfg, wl) in FI_CASES.items()]

# The classification rules on constructed records (no simulator).
py_test(
    name = "fi_classify_test",
    srcs = [
        "fi_classify.py",
        "fi_classify_test.py",
    ],
    imports = ["."],
)

# 06 M5 accounting rules of fi_report.py on constructed batches.
py_test(
    name = "fi_report_test",
    srcs = [
        "fi_report.py",
        "fi_report_test.py",
    ],
    imports = ["."],
)

# Fault lists: netlist (SHA-256 checked by the genrule it comes from) +
# Liberty area -> 06 domains -> area-weighted, domain-stratified sample.
py_binary(
    name = "fault_sampler",
    srcs = ["fault_sampler.py"],
    deps = [requirement("numpy")],
)

TSMC12_STD_CELLS_LIB = "/home/tools/tech_lib/tsmc12/std/tcbn12ffcllbwp6t16p96cpd_120a/TSMCHOME/digital/Front_End/timing_power_noise/NLDM/tcbn12ffcllbwp6t16p96cpd_120a/tcbn12ffcllbwp6t16p96cpdffgnp0p88v0c.lib"

# M4 pilot lists. window = fault-free cycles of the trial workload
# (fi_golden_<cfg>), clock = the 1250 ps measured in the testbench.
FI_PILOT = {
    # cfg: (seed, faults per (domain, model) stratum, window cycles)
    "base": (604, 3, 414),
    "ftprod": (604, 3, 420),
}

[genrule(
    name = "fi_pilot_faults_" + cfg,
    srcs = ["//synthesis/vme_core_mini/tsmc12_ft:frozen/VmeCoreMiniAxi_{}_b2f62229.v".format(cfg)],
    outs = [
        "fi_pilot_faults_{}.csv".format(cfg),
        "fi_pilot_universe_{}.csv".format(cfg),
        "fi_pilot_summary_{}.json".format(cfg),
    ],
    cmd = ("$(location :fault_sampler) --netlist $< --liberty {lib} --cfg {cfg} " +
           "--seed {seed} --per-stratum {n} --window-cycles {w} --clock-ps 1250 " +
           "--set-width-ps 100,500 --out-faults $(location fi_pilot_faults_{cfg}.csv) " +
           "--out-universe $(location fi_pilot_universe_{cfg}.csv) " +
           "> $(location fi_pilot_summary_{cfg}.json)").format(
        cfg = cfg,
        lib = TSMC12_STD_CELLS_LIB,
        n = n,
        seed = seed,
        w = w,
    ),
    tags = ["manual"],
    tools = [":fault_sampler"],
) for cfg, (seed, n, w) in FI_PILOT.items()]

# ---------------------------------------------------------------------------
# 06 M5: golden, trial runners and sizing of the two workloads
# ---------------------------------------------------------------------------
M5_WORKLOADS = ("vme_gemm", "rvv_mm")

# fi_golden_<wl>_<cfg>: fault-free run with execution-unit activity counters;
# fi_trial_<wl>_<cfg>: one fault from $FI_FAULT (fi_campaign.py runner).
# Same VCS models as M4 (compiled once, not rebuilt for new programs).
[coralflow_test(
    name = "fi_{}_{}_{}".format(kind, wl, cfg),
    size = "enormous",
    srcs = ["fi_trial.py"],
    data = FI_DATA + M5_WORKLOAD_DATA,
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["vcs"],
    test_args = GLS_TEST_ARGS + [
        "+FI_NETLIST=" + cfg,
        "+FI_WORKLOAD=" + wl,
    ],
    testcases = [testcase],
    vcs_model = ":vme_gls_{}_model".format(cfg),
    deps = GLS_DEPS,
) for wl in M5_WORKLOADS for cfg in ("base", "ftprod") for kind, testcase in (
    ("golden", "fi_golden_test"),
    ("trial", "fi_trial_test"),
)]

# RTL sizing: every candidate shape on the RTL models (plain / production
# FT), compared with the numpy reference; prints cycles and the ELF map.
[coralflow_test(
    name = "fi_workload_scan_" + cfg,
    size = "large",
    srcs = ["fi_workload_scan.py"],
    data = M5_WORKLOAD_DATA + ["fi_workloads.py"],
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["verilator"],
    testcases = ["fi_workload_scan_test"],
    verilator_model = model,
    deps = GLS_DEPS + [requirement("pyelftools")],
) for cfg, model in (
    ("base", "//tests/cocotb:vme_core_mini_axi_model"),
    ("ftprod", "//tests/cocotb:vme_core_mini_axi_ft_prod_model"),
)]

# RVV correction path, directed positive control on the production FT
# netlist (fi_trial.py fi_rvv_corrected_test): a real SEU in an ALU result
# register -> DMR mismatch -> both copies replayed -> corrected.
coralflow_test(
    name = "fi_rvvcorr_ftprod",
    size = "enormous",
    srcs = ["fi_trial.py"],
    data = FI_DATA + M5_WORKLOAD_DATA,
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["vcs"],
    test_args = GLS_TEST_ARGS + [
        "+FI_NETLIST=ftprod",
        "+FI_WORKLOAD=rvv_mm",
    ],
    testcases = ["fi_rvv_corrected_test"],
    vcs_model = ":vme_gls_ftprod_model",
    deps = GLS_DEPS,
)

# M5 trial lists (fixed seed, a few per stratum): batch entry, classification
# and throughput of both workloads on both netlists. --strata m5: the M4
# domains, with other and ft_self drawn as sub-strata (fault_sampler.py).
# window = fault-free cycles of fi_golden_<wl>_<cfg>.
FI_M5_TRIAL = {
    # (workload, cfg): (seed, faults per stratum, window cycles)
    ("vme_gemm", "base"): (605, 2, 1288),
    ("vme_gemm", "ftprod"): (605, 2, 1400),
    ("rvv_mm", "base"): (605, 2, 940),
    ("rvv_mm", "ftprod"): (605, 2, 1053),
}

[genrule(
    name = "fi_m5trial_faults_{}_{}".format(wl, cfg),
    srcs = ["//synthesis/vme_core_mini/tsmc12_ft:frozen/VmeCoreMiniAxi_{}_b2f62229.v".format(cfg)],
    outs = [
        "fi_m5trial_faults_{}_{}.csv".format(wl, cfg),
        "fi_m5trial_universe_{}_{}.csv".format(wl, cfg),
        "fi_m5trial_summary_{}_{}.json".format(wl, cfg),
    ],
    cmd = ("$(location :fault_sampler) --netlist $< --liberty {lib} --cfg {cfg} " +
           "--workload {wl} --strata m5 --seed {seed} --per-stratum {n} " +
           "--window-cycles {w} --clock-ps 1250 --set-width-ps 100,500 " +
           "--out-faults $(location fi_m5trial_faults_{wl}_{cfg}.csv) " +
           "--out-universe $(location fi_m5trial_universe_{wl}_{cfg}.csv) " +
           "> $(location fi_m5trial_summary_{wl}_{cfg}.json)").format(
        cfg = cfg,
        lib = TSMC12_STD_CELLS_LIB,
        n = n,
        seed = seed,
        w = w,
        wl = wl,
    ),
    tags = ["manual"],
    tools = [":fault_sampler"],
) for (wl, cfg), (seed, n, w) in FI_M5_TRIAL.items()]

# M5 round 1, tier B (06 M5-prep section 6, approved by the user): one fixed
# seed per batch, distinct from the trial seed 605. Protected strata 200
# faults per netlist, the FT-self strata that belong to the workload 100,
# every other selected stratum 50. The RVV matmul lists draw only the
# RVV-related strata (default 0, i.e. left out). Same sampler, window
# definition and SET parameters as the trial.
FI_M5_R1_VME = {
    "vme_pe:SEU": 200,
    "vme_pe:SET": 200,
    "vme_read_net:SET": 200,
    "vme_rs:SEU": 200,
    "vme_rs:SET": 200,
    "ft_self/vme:SEU": 100,
    "ft_self/vme:SET": 100,
    "ft_self/rvv:SEU": 100,
    "ft_self/rvv:SET": 100,
}

FI_M5_R1_RVV = {
    "rvv_veu:SEU": 200,
    "rvv_veu:SET": 200,
    "rvv_vrf:SEU": 50,
    "rvv_vrf:SET": 50,
    "other/rest:SEU": 50,
    "other/rest:SET": 50,
}

FI_M5_R1_RVV_FT = dict(FI_M5_R1_RVV)

FI_M5_R1_RVV_FT.update({
    "ft_self/rvv:SEU": 100,
    "ft_self/rvv:SET": 100,
})

FI_M5_R1 = {
    # (workload, cfg): (seed, default per stratum, per-stratum overrides, window)
    ("vme_gemm", "base"): (701, 50, {k: v for k, v in FI_M5_R1_VME.items() if not k.startswith("ft_self")}, 1288),
    ("vme_gemm", "ftprod"): (702, 50, FI_M5_R1_VME, 1400),
    ("rvv_mm", "base"): (703, 0, FI_M5_R1_RVV, 940),
    ("rvv_mm", "ftprod"): (704, 0, FI_M5_R1_RVV_FT, 1053),
}

[genrule(
    name = "fi_m5r1_faults_{}_{}".format(wl, cfg),
    srcs = ["//synthesis/vme_core_mini/tsmc12_ft:frozen/VmeCoreMiniAxi_{}_b2f62229.v".format(cfg)],
    outs = [
        "fi_m5r1_faults_{}_{}.csv".format(wl, cfg),
        "fi_m5r1_universe_{}_{}.csv".format(wl, cfg),
        "fi_m5r1_summary_{}_{}.json".format(wl, cfg),
    ],
    cmd = ("$(location :fault_sampler) --netlist $< --liberty {lib} --cfg {cfg} " +
           "--workload {wl} --strata m5 --seed {seed} --per-stratum {n} " +
           "--window-cycles {w} --clock-ps 1250 --set-width-ps 100,500 " +
           "--out-faults $(location fi_m5r1_faults_{wl}_{cfg}.csv) " +
           "--out-universe $(location fi_m5r1_universe_{wl}_{cfg}.csv) ").format(
        cfg = cfg,
        lib = TSMC12_STD_CELLS_LIB,
        n = n,
        seed = seed,
        w = w,
        wl = wl,
    ) + "--n-per-stratum '" + json.encode(over) + "' " +
          "> $(location fi_m5r1_summary_{}_{}.json)".format(wl, cfg),
    tags = ["manual"],
    tools = [":fault_sampler"],
) for (wl, cfg), (seed, n, over, w) in FI_M5_R1.items()]
