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

load("@coralnpu_hw//third_party/python:requirements.bzl", "requirement")
load("@rules_python//python:defs.bzl", "py_test")
load("//rules:coco_tb.bzl", "cocotb_test_suite", "verilator_cocotb_model")
load("//rules:coralflow_test.bzl", "coralflow_test")
load("//rules:coralnpu_v2.bzl", "coralnpu_v2_binary")
load(
    "//tests/cocotb:build_defs.bzl",
    "VERILATOR_BUILD_ARGS",
)

py_test(
    name = "check_commit_uniqueness_test",
    size = "small",
    srcs = [
        "check_commit_uniqueness.py",
        "check_commit_uniqueness_test.py",
    ],
    data = [
        "testdata/buggy_tag15_duplicate.log",
        "testdata/legal_5x7_and_dual_macc.log",
    ],
    env = {
        "COMMIT_UNIQUENESS_CHECKER": "$(rlocationpath :check_commit_uniqueness.py)",
        "BUGGY_TAG15_LOG": "$(rlocationpath :testdata/buggy_tag15_duplicate.log)",
        "LEGAL_5X7_DUAL_LOG": "$(rlocationpath :testdata/legal_5x7_and_dual_macc.log)",
    },
    main = "check_commit_uniqueness_test.py",
    deps = [
        "@bazel_tools//tools/python/runfiles",
    ],
)

VME_TEST_TESTCASES = [
    "vme_mset_csr_test",
    "vme_matmul_int8_test",
    "vme_matmul_int16_test",
    "vme_matmul_bf16_test",
    "vme_matmul_fp32_test",
    "vme_decode_test",
    "vme_mtwiden_test",
    "vme_load_store_test",
    "vme_transpose_test",
    "vme_msettk_clamp_test",
    "vme_msettm_clamp_test",
    "vme_msettm_matmul_test",
    "vme_altfmt_test",
    "vme_vset_mtype_reset_test",
    "vme_mset_retire_test",
    "vme_mset_vtmmu_sequence_test",
    "vme_mstatus_ms_test",
    "vme_msettn_msettype_test",
]

coralflow_test(
    name = "vme_test",
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_altfmt_test",
        ":vme_decode_test",
        ":vme_load_store_test",
        ":vme_matmul_test",
        ":vme_mset_test",
        ":vme_mset_vtmmu_sequence_test",
        ":vme_mstatus_ms_test",
        ":vme_mtwiden_test",
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
        ":vme_transpose_test",
        ":vme_vset_mtype_reset_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    shard_count = 4,
    targets = [
        "verilator",
        "vcs",
        "uvm",
    ],
    uvm_batch = True,
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# VME FT stage 1 (05 M1): the 20 official cases on the dedicated RS, wired
# pass-through so the result must match the upstream run.
coralflow_test(
    name = "vme_test_ft",
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_altfmt_test",
        ":vme_decode_test",
        ":vme_load_store_test",
        ":vme_matmul_test",
        ":vme_mset_test",
        ":vme_mset_vtmmu_sequence_test",
        ":vme_mstatus_ms_test",
        ":vme_mtwiden_test",
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
        ":vme_transpose_test",
        ":vme_vset_mtype_reset_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    shard_count = 4,
    targets = ["verilator"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# FT + injection hooks, nothing injected: same results as vme_test_ft.
coralflow_test(
    name = "vme_test_ft_inject",
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_altfmt_test",
        ":vme_decode_test",
        ":vme_load_store_test",
        ":vme_matmul_test",
        ":vme_mset_test",
        ":vme_mset_vtmmu_sequence_test",
        ":vme_mstatus_ms_test",
        ":vme_mtwiden_test",
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
        ":vme_transpose_test",
        ":vme_vset_mtype_reset_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    shard_count = 4,
    targets = ["verilator"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_inject_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# Detection self-test (M2, no retry yet): flip one bit of the first copy of
# the 3rd block-0 write. Expected: the test FAILS with a large mismatch, the
# log shows inject followed by mismatch. Manual only; inspect the log.
coralflow_test(
    name = "vme_test_ft_inj_p0",
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_altfmt_test",
        ":vme_decode_test",
        ":vme_load_store_test",
        ":vme_matmul_test",
        ":vme_mset_test",
        ":vme_mset_vtmmu_sequence_test",
        ":vme_mstatus_ms_test",
        ":vme_mtwiden_test",
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
        ":vme_transpose_test",
        ":vme_vset_mtype_reset_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    test_args = ["+VME_FT_INJ_SITE=p0", "+VME_FT_INJ_N=3"],
    testcases = ["vme_matmul_int8_test"],
    targets = ["verilator"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_inject_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# Same at the second copy.
coralflow_test(
    name = "vme_test_ft_inj_p1",
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_altfmt_test",
        ":vme_decode_test",
        ":vme_load_store_test",
        ":vme_matmul_test",
        ":vme_mset_test",
        ":vme_mset_vtmmu_sequence_test",
        ":vme_mstatus_ms_test",
        ":vme_mtwiden_test",
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
        ":vme_transpose_test",
        ":vme_vset_mtype_reset_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    test_args = ["+VME_FT_INJ_SITE=p1", "+VME_FT_INJ_N=3"],
    testcases = ["vme_matmul_int8_test"],
    targets = ["verilator"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_inject_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# M4: directed test for rollback/retry with vme_mset_vtmmu_sequence_test.
# Inject once at p1 N=1 (first valid write of first instruction).
coralflow_test(
    name = "vme_test_ft_inj_mset_seq",
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_mset_vtmmu_sequence_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    test_args = ["+VME_FT_INJ_SITE=p1", "+VME_FT_INJ_N=1"],
    testcases = ["vme_mset_vtmmu_sequence_test"],
    targets = ["verilator"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_inject_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# M4: backpressure test - inject on second instruction, trigger backpressure on first ft_rel
coralflow_test(
    name = "vme_test_ft_inj_mset_seq_bp",
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_mset_vtmmu_sequence_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    test_args = ["+VME_FT_INJ_SITE=p1", "+VME_FT_INJ_N=3", "+VME_FT_BP_START=1", "+VME_FT_BP_DURATION=25"],
    testcases = ["vme_mset_vtmmu_sequence_test"],
    targets = ["verilator"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_inject_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# Same on the depth-8 RS.
coralflow_test(
    name = "vme_test_ft_d8",
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_altfmt_test",
        ":vme_decode_test",
        ":vme_load_store_test",
        ":vme_matmul_test",
        ":vme_mset_test",
        ":vme_mset_vtmmu_sequence_test",
        ":vme_mstatus_ms_test",
        ":vme_mtwiden_test",
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
        ":vme_transpose_test",
        ":vme_vset_mtype_reset_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    shard_count = 4,
    tags = ["manual"],
    targets = ["verilator"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_d8_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

coralflow_test(
    name = "vme_rvvi_retire_test",
    size = "medium",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_rvvi_mtype_retire_test",
        ":vme_rvvi_v0_writeback_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    targets = [
        "verilator",
        "vcs",
        "uvm",
    ],
    testcases = [
        "vme_rvvi_mtype_retire_test",
        "vme_rvvi_v0_writeback_test",
    ],
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

coralnpu_v2_binary(
    name = "vme_rvvi_mtype_retire_test",
    srcs = ["vme_rvvi_mtype_retire_test.S"],
)

coralnpu_v2_binary(
    name = "vme_rvvi_v0_writeback_test",
    srcs = ["vme_rvvi_v0_writeback_test.S"],
)

coralnpu_v2_binary(
    name = "vme_altfmt_test",
    srcs = ["vme_altfmt_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_mset_test",
    srcs = ["vme_mset_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_matmul_test",
    srcs = ["vme_matmul_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_decode_test",
    srcs = ["vme_decode_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_mtwiden_test",
    srcs = ["vme_mtwiden_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_load_store_test",
    srcs = ["vme_load_store_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_transpose_test",
    srcs = ["vme_transpose_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_vset_mtype_reset_test",
    srcs = ["vme_vset_mtype_reset_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_mset_vtmmu_sequence_test",
    srcs = ["vme_mset_vtmmu_sequence_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_mstatus_ms_test",
    srcs = ["vme_mstatus_ms_test.cc"],
    hdrs = ["vme_test_utils.h"],
)

coralnpu_v2_binary(
    name = "vme_scalar_tile_stall_test",
    srcs = ["vme_scalar_tile_stall_test.S"],
    crt = False,
)

# zvt module-level retire backpressure test
verilator_cocotb_model(
    name = "zvt_retire_backpressure_model",
    cflags = VERILATOR_BUILD_ARGS + [
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
        "-DVME_FT_ON",
        "-DTB_SUPPORT",
    ],
    hdl_toplevel = "zvt_retire_backpressure_wrapper",
    trace = False,
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:VmeCoreMiniAxi.sv",
        ":zvt_uop_driver.sv",
        ":zvt_retire_backpressure_wrapper.sv",
    ],
    vlt_tpl = ":zvt_backpressure.vlt",
    deps = [],
)

# zvt model with fault injection enabled
verilator_cocotb_model(
    name = "zvt_retire_backpressure_inject_model",
    cflags = VERILATOR_BUILD_ARGS + [
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
        "-DVME_FT_ON",
        "-DVME_FT_INJECT_ON",
        "-DTB_SUPPORT",
    ],
    hdl_toplevel = "zvt_retire_backpressure_wrapper",
    trace = False,
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:VmeCoreMiniAxi.sv",
        ":zvt_uop_driver.sv",
        ":zvt_retire_backpressure_wrapper.sv",
    ],
    vlt_tpl = ":zvt_backpressure.vlt",
    deps = [],
)

# BEGIN_TESTCASES_FOR_zvt_retire_backpressure_test
ZVT_RETIRE_BACKPRESSURE_TESTCASES = [
    "zvt_retire_backpressure_single_vtmmu",
]
# END_TESTCASES_FOR_zvt_retire_backpressure_test

cocotb_test_suite(
    name = "zvt_retire_backpressure_test",
    simulators = ["verilator"],
    testcases = ZVT_RETIRE_BACKPRESSURE_TESTCASES,
    testcases_vname = "ZVT_RETIRE_BACKPRESSURE_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "zvt_retire_backpressure_wrapper",
        "waves": False,
        "seed": "42",
        "test_module": ["zvt_retire_backpressure_test.py"],
        "deps": [
            "@bazel_tools//tools/python/runfiles",
        ],
        "size": "medium",
    },
    verilator_model = ":zvt_retire_backpressure_model",
)

# BEGIN_TESTCASES_FOR_zvt_dual_insn_test
ZVT_DUAL_INSN_TESTCASES = [
    "zvt_dual_insn_mismatch_test",
]
# END_TESTCASES_FOR_zvt_dual_insn_test

cocotb_test_suite(
    name = "zvt_dual_insn_test",
    simulators = ["verilator"],
    testcases = ZVT_DUAL_INSN_TESTCASES,
    testcases_vname = "ZVT_DUAL_INSN_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "zvt_retire_backpressure_wrapper",
        "waves": False,
        "seed": "42",
        "test_module": ["zvt_dual_insn_refmodel_test.py"],
        "test_args": [
            "+VME_FT_INJ_SITE=p1",
            "+VME_FT_INJ_N=3",
        ],
        "deps": [
            "@bazel_tools//tools/python/runfiles",
        ],
        "size": "large",
    },
    verilator_model = ":zvt_retire_backpressure_inject_model",
)

# Negative test: N=1 hits first instruction
cocotb_test_suite(
    name = "zvt_dual_insn_test_negative",
    simulators = ["verilator"],
    testcases = ZVT_DUAL_INSN_TESTCASES,
    testcases_vname = "ZVT_DUAL_INSN_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "zvt_retire_backpressure_wrapper",
        "waves": False,
        "seed": "42",
        "test_module": ["zvt_dual_insn_refmodel_test.py"],
        "test_args": [
            "+VME_FT_INJ_SITE=p1",
            "+VME_FT_INJ_N=1",
        ],
        "deps": [
            "@bazel_tools//tools/python/runfiles",
        ],
        "size": "large",
    },
    verilator_model = ":zvt_retire_backpressure_inject_model",
)

# Dispatch interval measurement: no injection, no backpressure
# BEGIN_TESTCASES_FOR_zvt_dispatch_interval_test
ZVT_DISPATCH_INTERVAL_TESTCASES = [
    "zvt_dispatch_interval_test",
]
# END_TESTCASES_FOR_zvt_dispatch_interval_test

cocotb_test_suite(
    name = "zvt_dispatch_interval_test",
    simulators = ["verilator"],
    testcases = ZVT_DISPATCH_INTERVAL_TESTCASES,
    testcases_vname = "ZVT_DISPATCH_INTERVAL_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "zvt_retire_backpressure_wrapper",
        "waves": False,
        "seed": "42",
        "test_module": ["zvt_dispatch_interval_test.py"],
        "deps": [
            "@bazel_tools//tools/python/runfiles",
        ],
        "size": "medium",
    },
    verilator_model = ":zvt_retire_backpressure_model",  # NO injection model
)

# Dispatch interval measurement with full-core program (no injection, no backpressure)
coralflow_test(
    name = "vme_test_ft_dispatch_interval",
    size = "medium",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_mset_vtmmu_sequence_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    testcases = ["vme_mset_vtmmu_sequence_test"],
    targets = ["verilator"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# Minimum dispatch interval: module-level test with second instruction sent ASAP
# BEGIN_TESTCASES_FOR_zvt_min_dispatch_test
ZVT_MIN_DISPATCH_TESTCASES = [
    "zvt_min_dispatch_interval_test",
]
# END_TESTCASES_FOR_zvt_min_dispatch_test

cocotb_test_suite(
    name = "zvt_min_dispatch_test",
    simulators = ["verilator"],
    testcases = ZVT_MIN_DISPATCH_TESTCASES,
    testcases_vname = "ZVT_MIN_DISPATCH_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "zvt_retire_backpressure_wrapper",
        "waves": False,
        "seed": "42",
        "test_module": ["zvt_min_dispatch_test.py"],
        "deps": [
            "@bazel_tools//tools/python/runfiles",
        ],
        "size": "medium",
    },
    verilator_model = ":zvt_retire_backpressure_model",
)

# zvt_ft precise completion test - verifies completion waits for all expected groups
verilator_cocotb_model(
    name = "zvt_ft_precise_completion_model",
    cflags = VERILATOR_BUILD_ARGS + [
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
        "-DVME_FT_ON",
        "-DTB_SUPPORT",
    ],
    hdl_toplevel = "zvt_ft_precise_completion_wrapper",
    trace = False,
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:VmeCoreMiniAxi.sv",
        ":zvt_ft_precise_completion_wrapper.sv",
    ],
    vlt_tpl = ":zvt_ft_precise_completion.vlt",
    deps = [],
)

# BEGIN_TESTCASES_FOR_zvt_precise_completion_test
ZVT_PRECISE_COMPLETION_TESTCASES = [
    "zvt_precise_completion_tm11_tn11_test",
    "zvt_precise_completion_multiblock_4_4_2_2_test",
]
# END_TESTCASES_FOR_zvt_precise_completion_test

cocotb_test_suite(
    name = "zvt_precise_completion_test",
    simulators = ["verilator"],
    testcases = ZVT_PRECISE_COMPLETION_TESTCASES,
    testcases_vname = "ZVT_PRECISE_COMPLETION_TESTCASES",
    tests_kwargs = {
        "hdl_toplevel": "zvt_ft_precise_completion_wrapper",
        "waves": False,
        "seed": "42",
        "test_module": ["zvt_precise_completion_test.py"],
        "deps": [
            "@bazel_tools//tools/python/runfiles",
        ],
        "size": "medium",
    },
    verilator_model = ":zvt_ft_precise_completion_model",
)


