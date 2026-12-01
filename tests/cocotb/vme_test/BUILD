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

# Reused by the gate-level benches (06 M2/M3).
exports_files(
    [
        "check_commit_uniqueness.py",
        "vme_ft_overlap_bench.py",
        "vme_test_bench.py",
        "vme_test_utils.h",
    ],
    visibility = ["//tests/cocotb/fi:__pkg__"],
)

py_test(
    name = "check_commit_uniqueness_test",
    size = "small",
    srcs = [
        "check_commit_uniqueness.py",
        "check_commit_uniqueness_test.py",
    ],
    data = [
        "testdata/legal_inj_old_young.log",
        "testdata/legal_overlap_5x7.log",
        "testdata/legal_overlap_diff_tile.log",
    ],
    env = {
        "COMMIT_UNIQUENESS_CHECKER": "$(rlocationpath :check_commit_uniqueness.py)",
        "LEGAL_OVERLAP_LOG": "$(rlocationpath :testdata/legal_overlap_diff_tile.log)",
        "LEGAL_5X7_LOG": "$(rlocationpath :testdata/legal_overlap_5x7.log)",
        "LEGAL_OLD_YOUNG_LOG": "$(rlocationpath :testdata/legal_inj_old_young.log)",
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
    visibility = ["//tests/cocotb/fi:__pkg__"],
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

# Same-tile back-to-back on the full core (vme_mset_vtmmu_sequence_test, two
# vtmmu on mt0, tm=4 -> 2 groups). Measured 12 cycles between the two g0p0 at
# 84028c04 (single PE in flight); the RAW bound is 6.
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



# --- VME FT stage 1 acceptance (05 M5): overlap, rollback, retry, trap ---
# Directed program: 2-3 matmuls back to back with operands already in vregs.
coralnpu_v2_binary(
    name = "vme_ft_overlap_test",
    srcs = ["vme_ft_overlap_test.cc"],
    hdrs = ["vme_test_utils.h"],
    visibility = ["//tests/cocotb/fi:__pkg__"],
)

VME_FT_TRACE_ARGS = ["+VME_FT_TRACE=vme_ft_trace.log"]

# No injection: real overlap on different tiles, the same-tile RAW gap,
# three in flight, all shapes, fp32 flags.
coralflow_test(
    name = "vme_ft_overlap",
    size = "large",
    srcs = ["vme_ft_overlap_bench.py"],
    data = [
        ":check_commit_uniqueness.py",
        ":vme_ft_overlap_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    shard_count = 5,
    targets = ["verilator"],
    test_args = VME_FT_TRACE_ARGS,
    testcases = [
        "vme_ft_overlap_diff_tile_test",
        "vme_ft_overlap_same_tile_test",
        "vme_ft_overlap_triple_test",
        "vme_ft_overlap_shapes_test",
        "vme_ft_overlap_fp_test",
    ],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# Injection cases: (target suffix, testcase, plusargs). One case per target,
# since the plusargs pick the fault.
VME_FT_INJ_CASES = [
    ("old_young", "vme_ft_inj_old_young_test", [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_BLK=3",
        "+VME_FT_INJ_GRP=3",
    ]),
    # RETRY_MAX=3 (04 §4.1, §5.2): two failures roll back, the 3rd attempt
    # passes; three failures trap.
    ("retry_ok", "vme_ft_inj_retry_ok_test", [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_ATT=2",
    ]),
    ("trap", "vme_ft_inj_trap_test", [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_ATT=3",
    ]),
    # a younger frontend trap reaches L1 while insn0 is retrying; insn0's
    # own trap must still follow with its rob_tag
    ("trap_fe", "vme_ft_inj_trap_fe_test", [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_ATT=3",
    ]),
    ("young", "vme_ft_inj_young_test", [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=2",
        "+VME_FT_INJ_BLK=0",
        "+VME_FT_INJ_GRP=0",
    ]),
    ("bskew", "vme_ft_inj_bskew_test", [
        "+VME_FT_INJ_SITE=bskew",
        "+VME_FT_INJ_BLK=1",
        "+VME_FT_INJ_N=3",
        "+VME_FT_INJ_BIT=5",
    ]),
    ("dupbuf", "vme_ft_inj_dupbuf_test", [
        "+VME_FT_INJ_SITE=dupbuf",
        "+VME_FT_INJ_BLK=2",
        "+VME_FT_INJ_N=2",
        "+VME_FT_INJ_BIT=200",
    ]),
    # bit 512 + 64 = first subtile-address bit of port 0
    ("dupbuf_addr", "vme_ft_inj_dupbuf_addr_test", [
        "+VME_FT_INJ_SITE=dupbuf",
        "+VME_FT_INJ_BLK=0",
        "+VME_FT_INJ_N=2",
        "+VME_FT_INJ_BIT=576",
    ]),
    ("done", "vme_ft_inj_done_test", [
        "+VME_FT_INJ_SITE=done",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_BLK=0",
        "+VME_FT_INJ_GRP=2",
        "+VME_FT_INJ_BIT=0",
    ]),
    ("rs", "vme_ft_inj_rs_test", [
        "+VME_FT_INJ_SITE=rs",
        "+VME_FT_INJ_N=1",
        "+VME_FT_INJ_BIT=0",
    ]),
    ("rs_mid", "vme_ft_inj_rs_mid_test", [
        "+VME_FT_INJ_SITE=rs_mid",
        "+VME_FT_INJ_N=1",
        "+VME_FT_INJ_BIT=0",
    ]),
    ("fp_replay", "vme_ft_inj_fp_replay_test", [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_BLK=0",
        "+VME_FT_INJ_GRP=1",
    ]),
]

[coralflow_test(
    name = "vme_ft_inj_" + suffix,
    size = "large",
    srcs = ["vme_ft_overlap_bench.py"],
    data = [
        ":check_commit_uniqueness.py",
        ":vme_ft_overlap_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    targets = ["verilator"],
    test_args = VME_FT_TRACE_ARGS + args,
    testcases = [testcase],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_inject_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
) for suffix, testcase, args in VME_FT_INJ_CASES]

test_suite(
    name = "vme_ft_stage1",
    tests = [":vme_ft_overlap_verilator"] + [
        ":vme_ft_inj_" + suffix + "_verilator"
        for suffix, _, _ in VME_FT_INJ_CASES
    ],
)

# Module level: the real RS + zvt (05 M5). External flush in a rollback
# drain, and retire backpressure across a younger rollback.
verilator_cocotb_model(
    name = "zvt_ft_unit_model",
    cflags = VERILATOR_BUILD_ARGS + [
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
        "-DZVTI16I32MM_ON",
        "-DVME_FT_ON",
        "-DVME_FT_INJECT_ON",
        "-DTB_SUPPORT",
    ],
    hdl_toplevel = "zvt_ft_unit_wrapper",
    trace = False,
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:VmeCoreMiniAxi.sv",
        ":zvt_ft_unit_wrapper.sv",
    ],
    vlt_tpl = ":zvt_ft_unit.vlt",
    deps = [],
)

[cocotb_test_suite(
    name = "zvt_ft_unit_" + suffix,
    simulators = ["verilator"],
    testcases = testcase,
    testcases_vname = "",
    tests_kwargs = {
        "hdl_toplevel": "zvt_ft_unit_wrapper",
        "waves": False,
        "seed": "42",
        "test_module": ["zvt_ft_unit_test.py"],
        "test_args": ["+VME_FT_TRACE=zvt_ft_unit_trace.log"] + args,
        "data": [":check_commit_uniqueness.py"],
        "deps": [
            "@bazel_tools//tools/python/runfiles",
        ],
        "size": "medium",
    },
    verilator_model = ":zvt_ft_unit_model",
) for suffix, testcase, args in [
    ("flush", ["zvt_ft_unit_flush_in_drain_test"], [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_BLK=3",
        "+VME_FT_INJ_GRP=3",
    ]),
    # internal rollback must keep the old record (backpressure) and an
    # external flush must drop it (sweep): one simulation, run together
    ("backpressure", [
        "zvt_ft_unit_backpressure_test",
        "zvt_ft_unit_flush_retire_sweep_test",
    ], [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=2",
    ]),
]]

# RVV FT + VME FT in one build: official cases, and the VME trap case (the
# VME trap must still reach trap_valid_o with the RVV FT trap path present).
coralflow_test(
    name = "vme_test_ft_rvvft",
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
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_rvvft_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

coralflow_test(
    name = "vme_ft_inj_trap_rvvft",
    size = "large",
    srcs = ["vme_ft_overlap_bench.py"],
    data = [
        ":check_commit_uniqueness.py",
        ":vme_ft_overlap_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["verilator"],
    test_args = VME_FT_TRACE_ARGS + [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_ATT=3",
    ],
    testcases = ["vme_ft_inj_trap_test"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_rvvft_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

coralflow_test(
    name = "vme_ft_inj_trap_fe_rvvft",
    size = "large",
    srcs = ["vme_ft_overlap_bench.py"],
    data = [
        ":check_commit_uniqueness.py",
        ":vme_ft_overlap_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["verilator"],
    test_args = VME_FT_TRACE_ARGS + [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_ATT=3",
    ],
    testcases = ["vme_ft_inj_trap_fe_test"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_rvvft_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# VME_FT_RETRY_MAX=0 (04 §4.3: detect only): the first failure traps, no
# attempt is reissued. Separate build.
[coralflow_test(
    name = "vme_ft_inj_" + suffix + "_max0",
    size = "large",
    srcs = ["vme_ft_overlap_bench.py"],
    data = [
        ":check_commit_uniqueness.py",
        ":vme_ft_overlap_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["verilator"],
    test_args = VME_FT_TRACE_ARGS + [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_ATT=1",
    ],
    testcases = [testcase],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_max0_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
) for suffix, testcase in [
    ("trap", "vme_ft_inj_trap_test"),
]]

# RvvCore's FT cause latch at module level (rvv_core_ft_cause): which source
# wins a same-cycle collision, the code of each source, that the first cause
# is held and that only reset clears it, directed and random, checked every
# cycle.
verilator_cocotb_model(
    name = "rvv_core_ft_cause_model",
    cflags = VERILATOR_BUILD_ARGS + [
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
        "-DZVTI16I32MM_ON",
        "-DVME_FT_ON",
        "-DRVV_FT_ON",
    ],
    hdl_toplevel = "rvv_core_ft_cause_wrapper",
    trace = False,
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:VmeCoreMiniAxi.sv",
        ":rvv_core_ft_cause_wrapper.sv",
    ],
    vlt_tpl = ":rvv_core_ft_cause.vlt",
    deps = [],
)

cocotb_test_suite(
    name = "rvv_core_ft_cause_test",
    simulators = ["verilator"],
    testcases = [
        "ft_cause_directed_test",
        "ft_cause_random_test",
    ],
    testcases_vname = "",
    tests_kwargs = {
        "hdl_toplevel": "rvv_core_ft_cause_wrapper",
        "waves": False,
        "seed": "42",
        "test_module": ["rvv_core_ft_cause_test.py"],
        "deps": [
            "@bazel_tools//tools/python/runfiles",
        ],
        "size": "medium",
    },
    verilator_model = ":rvv_core_ft_cause_model",
)

# rvv_backend_ft's retry exhaustion, module level: the decision must be made
# per ROB entry and merged only at the single report bit. Two different
# entries that reach the limit in the same cycle must both be abandoned;
# merging earlier replays the later entry after its last retry (and wraps its
# counter), which no check on the host's ft_cause can see.
verilator_cocotb_model(
    name = "rvv_backend_ft_dup_err_model",
    cflags = VERILATOR_BUILD_ARGS + [
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
        "-DZVTI16I32MM_ON",
        "-DVME_FT_ON",
        "-DRVV_FT_ON",
    ],
    hdl_toplevel = "rvv_backend_ft_dup_err_wrapper",
    trace = False,
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:VmeCoreMiniAxi.sv",
        ":rvv_backend_ft_dup_err_wrapper.sv",
    ],
    vlt_tpl = ":rvv_backend_ft_dup_err.vlt",
    deps = [],
)

cocotb_test_suite(
    name = "rvv_backend_ft_dup_err_test",
    simulators = ["verilator"],
    testcases = [
        "ft_dup_exhaust_same_cycle_test",
        "ft_exhaust_single_and_pair_test",
    ],
    testcases_vname = "",
    tests_kwargs = {
        "hdl_toplevel": "rvv_backend_ft_dup_err_wrapper",
        "waves": False,
        "seed": "42",
        "test_module": ["rvv_backend_ft_dup_err_test.py"],
        "deps": [
            "@bazel_tools//tools/python/runfiles",
        ],
        "size": "medium",
    },
    verilator_model = ":rvv_backend_ft_dup_err_model",
)

# --- 05 M7: RS payload parity (VME_FT_RSPAR_ON, 04 §4.2 part 2) ---
VME_DATA = [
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
]

# No injection: the 20 official cases with parity on (no false trap), with
# the injection hooks compiled in, at RS depth 8, and with RVV FT.
[coralflow_test(
    name = name,
    size = "large",
    srcs = ["vme_test_bench.py"],
    data = VME_DATA,
    hdl_toplevel = "VmeCoreMiniAxi",
    shard_count = 4,
    tags = tags,
    targets = ["verilator"],
    verilator_model = model,
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
) for name, model, tags in [
    ("vme_test_ft_rspar", "//tests/cocotb:vme_core_mini_axi_ft_rspar_model", []),
    ("vme_test_ft_rspar_inject", "//tests/cocotb:vme_core_mini_axi_ft_rspar_inject_model", []),
    ("vme_test_ft_rspar_d8", "//tests/cocotb:vme_core_mini_axi_ft_rspar_d8_model", ["manual"]),
    ("vme_test_ft_rspar_rvvft", "//tests/cocotb:vme_core_mini_axi_ft_rspar_rvvft_model", ["manual"]),
]]

coralflow_test(
    name = "vme_test_ft_rspar_dispatch_interval",
    size = "medium",
    srcs = ["vme_test_bench.py"],
    data = [
        ":vme_mset_vtmmu_sequence_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    testcases = ["vme_mset_vtmmu_sequence_test"],
    targets = ["verilator"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_rspar_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# Overlap, same-tile RAW gap, three in flight, shapes, fp flags: parity on
# must not change a cycle of the fault-free schedule.
coralflow_test(
    name = "vme_ft_rspar_overlap",
    size = "large",
    srcs = ["vme_ft_overlap_bench.py"],
    data = [
        ":check_commit_uniqueness.py",
        ":vme_ft_overlap_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    shard_count = 5,
    targets = ["verilator"],
    test_args = VME_FT_TRACE_ARGS,
    testcases = [
        "vme_ft_overlap_diff_tile_test",
        "vme_ft_overlap_same_tile_test",
        "vme_ft_overlap_triple_test",
        "vme_ft_overlap_shapes_test",
        "vme_ft_overlap_fp_test",
    ],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_rspar_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# RS faults with parity on: each traps at L1 with the right tag. The
# parity-off contrasts are vme_ft_inj_rs / vme_ft_inj_rs_mid above (SDC).
VME_FT_RSPAR_CASES = [
    ("rs_par", "vme_ft_inj_rs_par_test", [
        "+VME_FT_INJ_SITE=rs",
        "+VME_FT_INJ_N=1",
        "+VME_FT_INJ_BIT=0",
    ]),
    ("rs_mid_par", "vme_ft_inj_rs_mid_par_test", [
        "+VME_FT_INJ_SITE=rs_mid",
        "+VME_FT_INJ_N=1",
        "+VME_FT_INJ_BIT=0",
    ]),
    ("rs_tag_par", "vme_ft_inj_rs_tag_par_test", [
        "+VME_FT_INJ_SITE=rs",
        "+VME_FT_INJ_N=1",
        "+VME_FT_INJ_FIELD=tag",
        "+VME_FT_INJ_BIT=0",
    ]),
    ("rs_young_par", "vme_ft_inj_rs_young_par_test", [
        "+VME_FT_INJ_SITE=rs",
        "+VME_FT_INJ_N=2",
        "+VME_FT_INJ_LANE=2",
        "+VME_FT_INJ_FIELD=vs1",
        "+VME_FT_INJ_BIT=5",
    ]),
]

# The stage-1 recovery cases (all but the two RS contrasts) on the parity
# build: same expectations, no RS trap.
VME_FT_RSPAR_STAGE1_CASES = [
    c
    for c in VME_FT_INJ_CASES
    if c[0] not in ("rs", "rs_mid")
]

[coralflow_test(
    name = "vme_ft_rspar_inj_" + suffix,
    size = "large",
    srcs = ["vme_ft_overlap_bench.py"],
    data = [
        ":check_commit_uniqueness.py",
        ":vme_ft_overlap_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    targets = ["verilator"],
    test_args = VME_FT_TRACE_ARGS + args,
    testcases = [testcase],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_rspar_inject_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
) for suffix, testcase, args in VME_FT_RSPAR_CASES + VME_FT_RSPAR_STAGE1_CASES]

# RVV FT on as well: the RS trap and a retry trap reach trap_valid_o.
[coralflow_test(
    name = "vme_ft_rspar_inj_" + suffix + "_rvvft",
    size = "large",
    srcs = ["vme_ft_overlap_bench.py"],
    data = [
        ":check_commit_uniqueness.py",
        ":vme_ft_overlap_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    tags = ["manual"],
    targets = ["verilator"],
    test_args = VME_FT_TRACE_ARGS + args,
    testcases = [testcase],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_rspar_rvvft_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
) for suffix, testcase, args in VME_FT_RSPAR_CASES + [
    c
    for c in VME_FT_INJ_CASES
    if c[0] in ("trap", "trap_fe")
]]

test_suite(
    name = "vme_ft_rspar",
    tests = [":vme_ft_rspar_overlap_verilator"] + [
        ":vme_ft_rspar_inj_" + suffix + "_verilator"
        for suffix, _, _ in VME_FT_RSPAR_CASES + VME_FT_RSPAR_STAGE1_CASES
    ],
)

# Module level (05 M7): the real RS + zvt with RS parity on. Replay, misc
# and decode-field reads, a bad entry next to the read, wrap with push
# compaction, external flush and reuse, rob_tag / copy / parity-bit faults.
verilator_cocotb_model(
    name = "zvt_ft_unit_rspar_model",
    cflags = VERILATOR_BUILD_ARGS + [
        "-DZVT_ON",
        "-DZVTBF16FMM_ON",
        "-DZVTI16I32MM_ON",
        "-DVME_FT_ON",
        "-DVME_FT_RSPAR_ON",
        "-DVME_FT_INJECT_ON",
        "-DTB_SUPPORT",
    ],
    hdl_toplevel = "zvt_ft_unit_wrapper",
    trace = False,
    verilog_sources = [
        "//hdl/chisel/src/coralnpu:VmeCoreMiniAxi.sv",
        ":zvt_ft_unit_wrapper.sv",
    ],
    vlt_tpl = ":zvt_ft_unit.vlt",
    deps = [],
)

[cocotb_test_suite(
    name = "zvt_ft_rspar_unit" + suffix,
    simulators = ["verilator"],
    testcases = testcase,
    testcases_vname = "",
    tests_kwargs = {
        "hdl_toplevel": "zvt_ft_unit_wrapper",
        "waves": False,
        "seed": "42",
        "test_module": ["zvt_ft_rspar_unit_test.py"],
        "test_args": ["+VME_FT_TRACE=zvt_ft_unit_trace.log"] + args,
        "data": [":check_commit_uniqueness.py"],
        "deps": [
            "@bazel_tools//tools/python/runfiles",
        ],
        "size": "medium",
    },
    verilator_model = ":zvt_ft_unit_rspar_model",
) for suffix, testcase, args in [
    ("", [
        "rspar_unit_no_false_alarm_test",
        "rspar_unit_misc_read_test",
        "rspar_unit_decode_fields_test",
        "rspar_unit_adjacent_lanes_test",
        "rspar_unit_wrap_sparse_test",
        "rspar_unit_flush_reuse_test",
        "rspar_unit_tag_test",
    ], []),
    # A's last compare fails (attempt 0 only), so A is replayed
    ("_replay", ["rspar_unit_replay_read_test"], [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_BLK=3",
        "+VME_FT_INJ_GRP=3",
    ]),
]]

# Official VME cases on the production FT config (no injection macros).
coralflow_test(
    name = "vme_test_ft_prod",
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
    targets = ["verilator", "vcs"],
    vcs_model = "//tests/cocotb:vme_core_mini_axi_ft_prod_vcs_model",
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_prod_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

# --- 06 M1: host-visible ft_cause (status word +0x8 bits 3:2) ---
# Every vme_ft_overlap_bench run checks the host status word against the
# first FT trap at L1. Two cases need their own build or plusargs:
# a frontend trap alone on the production config (ft_cause stays 0), and an
# RVV FT trap plus a VME FT trap in one task (the first cause is kept).
coralflow_test(
    name = "vme_ft_host_fe_trap",
    size = "large",
    srcs = ["vme_ft_overlap_bench.py"],
    data = [
        ":check_commit_uniqueness.py",
        ":vme_ft_overlap_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    targets = ["verilator"],
    test_args = VME_FT_TRACE_ARGS,
    testcases = ["vme_ft_host_fe_trap_test"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_prod_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)

coralflow_test(
    name = "vme_ft_inj_two_traps_rvvft",
    size = "large",
    srcs = ["vme_ft_overlap_bench.py"],
    data = [
        ":check_commit_uniqueness.py",
        ":vme_ft_overlap_test",
    ],
    hdl_toplevel = "VmeCoreMiniAxi",
    targets = ["verilator"],
    test_args = VME_FT_TRACE_ARGS + [
        "+VME_FT_INJ_SITE=p1",
        "+VME_FT_INJ_INSN=1",
        "+VME_FT_INJ_ATT=3",
        "+RVV_FT_INJ_N=1",
        "+RVV_FT_INJ_PERSIST=1",
    ],
    testcases = ["vme_ft_inj_two_traps_test"],
    verilator_model = "//tests/cocotb:vme_core_mini_axi_ft_rvvft_model",
    deps = [
        requirement("tqdm"),
        "@bazel_tools//tools/python/runfiles",
    ],
)
