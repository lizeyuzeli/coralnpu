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
"""06 M5 fault-injection workloads: one program run per trial.

  vme_gemm  VME INT8 GEMM (vme_gemm_int8.cc): C[32x32] int32 =
            int8(A[K x 32]).T @ uint8(B[K x 32]), four accumulator tiles,
            K/4 steps of four vtmms
  rvv_mm    the official RVV INT8 matmul (tests/cocotb/rvv/ml_ops:rvv_matmul,
            the program of rvv_ml_ops_cocotb_test's core_mini_rvv_matmul_c_test):
            C[R x C] int32 = int8 lhs[R x K] @ int8 rhs[K x C], one
            vwmacc dot product + vredsum per output element

Operands come from a fixed numpy seed, so every trial of a workload runs
the same program on the same data; the golden output is the numpy
reference (int32 wraparound, compared element by element).

A workload: load the ELF over AXI, write the operands and the shape words,
clear the output buffer (stale data cannot pass), then the trial runs the
core from the entry point to io_halted; afterwards the output is read over
AXI and compared.
"""

import json
import os

import numpy as np
from bazel_tools.tools.python.runfiles import runfiles

SEED = 0x06D5   # operand seed of every M5 workload


class Workload:
    name = None
    elf = None             # runfiles path
    symbols = ()
    out_symbol = None
    out_shape = None
    out_dtype = np.uint32

    def __init__(self, **shape):
        self.shape = shape
        self.rng = np.random.default_rng(SEED)

    def describe(self):
        return dict(workload=self.name, seed=SEED, **self.shape)

    def elf_path(self):
        p = runfiles.Create().Rlocation(self.elf)
        assert p and os.path.exists(p), f"{self.elf} not in runfiles"
        return p

    async def load(self, fixture):
        await fixture.load_elf_and_lookup_symbols(self.elf_path(), list(self.symbols))
        await self.write_inputs(fixture)
        n = int(np.prod(self.out_shape))
        await fixture.write(self.out_symbol, np.zeros(n, dtype=np.uint32))

    async def read_output(self, fixture):
        n = int(np.prod(self.out_shape))
        raw = await fixture.read(self.out_symbol, n * 4)
        return np.frombuffer(np.asarray(raw, dtype=np.uint8).tobytes(),
                             dtype=self.out_dtype).reshape(self.out_shape)


class VmeGemm(Workload):
    name = "vme_gemm"
    elf = "coralnpu_hw/tests/cocotb/fi/vme_gemm_int8.elf"
    symbols = ("gemm_a", "gemm_b", "gemm_c", "gemm_k")
    out_symbol = "gemm_c"
    M = N = 32
    K_MAX = 64

    def __init__(self, k=32):
        assert k % 4 == 0 and 0 < k <= self.K_MAX, k
        super().__init__(m=self.M, n=self.N, k=k)
        self.k = k
        self.a = self.rng.integers(-128, 128, (k, self.M), dtype=np.int8)
        self.b = self.rng.integers(0, 256, (k, self.N), dtype=np.uint8)
        self.out_shape = (self.M, self.N)
        ref = self.a.astype(np.int64).T @ self.b.astype(np.int64)
        self.expected = (ref & 0xFFFFFFFF).astype(np.uint32)

    async def write_inputs(self, fixture):
        await fixture.write("gemm_a", self.a.view(np.uint8).flatten())
        await fixture.write("gemm_b", self.b.flatten())
        await fixture.write_word("gemm_k", self.k)

    def macs(self):
        return self.M * self.N * self.k


class RvvMatmul(Workload):
    name = "rvv_mm"
    elf = "coralnpu_hw/tests/cocotb/rvv/ml_ops/rvv_matmul.elf"
    symbols = ("lhs_input", "rhs_input", "result_output", "lhs_rows", "rhs_cols", "inner",
               "csr_cycle_count")
    out_symbol = "result_output"
    out_dtype = np.int32

    def __init__(self, rows=4, cols=4, inner=48):
        super().__init__(rows=rows, cols=cols, inner=inner)
        self.rows, self.cols, self.inner = rows, cols, inner
        self.lhs = self.rng.integers(-128, 128, (rows, inner), dtype=np.int8)
        self.rhs = self.rng.integers(-128, 128, (inner, cols), dtype=np.int8)
        self.out_shape = (rows, cols)
        self.expected = self.lhs.astype(np.int32) @ self.rhs.astype(np.int32)

    async def write_inputs(self, fixture):
        # as the official test: lhs row-major, rhs column-major (transposed)
        await fixture.write_word("lhs_rows", self.rows)
        await fixture.write_word("rhs_cols", self.cols)
        await fixture.write_word("inner", self.inner)
        await fixture.write("lhs_input", self.lhs.flatten())
        await fixture.write("rhs_input", self.rhs.transpose().flatten())

    def macs(self):
        return self.rows * self.cols * self.inner


# The M5 shapes (chosen in the 06 M5 record from the RTL/GLS measurements).
M5_SHAPES = {
    "vme_gemm": dict(k=32),
    "rvv_mm": dict(rows=4, cols=4, inner=48),
}
KINDS = {"vme_gemm": VmeGemm, "rvv_mm": RvvMatmul}


def make(name, **override):
    """The M5 shape of a workload. $FI_WORKLOAD_SHAPE (JSON) overrides it
    for sizing runs only; describe() records the shape actually run, and a
    campaign's preflight rejects a window that differs from its list."""
    kw = dict(M5_SHAPES[name])
    kw.update(json.loads(os.environ.get("FI_WORKLOAD_SHAPE") or "{}"))
    kw.update(override)
    return KINDS[name](**kw)


def compare(actual, expected):
    bad = np.argwhere(actual != expected)
    return dict(output_read=True, output_mismatch=int(len(bad)), output_match=len(bad) == 0,
                output_first_bad=[[*(int(i) for i in idx), int(expected[tuple(idx)]),
                                   int(actual[tuple(idx)])] for idx in bad[:4]])


def elf_memory_map(path):
    """Sections and symbols of an ELF: what lives in ITCM and DTCM."""
    from elftools.elf.elffile import ELFFile
    out = dict(sections=[], symbols={})
    with open(path, "rb") as fh:
        elf = ELFFile(fh)
        for s in elf.iter_sections():
            if s["sh_flags"] & 0x2 and s["sh_size"]:     # SHF_ALLOC
                out["sections"].append(dict(name=s.name, addr=s["sh_addr"], size=s["sh_size"]))
        st = elf.get_section_by_name(".symtab")
        if st:
            for sym in st.iter_symbols():
                if sym.name and sym["st_info"]["type"] in ("STT_OBJECT", "STT_NOTYPE"):
                    out["symbols"][sym.name] = dict(addr=sym["st_value"], size=sym["st_size"])
    return out
