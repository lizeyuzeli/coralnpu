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
"""RVV FT retries exhausted, as seen by the host (06 M1).

Same model, binary and plusargs as rvv_arithmetic_ft_trap_cocotb_test
(+RVV_FT_INJ_N=5 +RVV_FT_INJ_PERSIST=1: every comparison from the 5th on is
corrupted), but instead of the arithmetic check it reads the host status
word (CSR +0x8 over AXI): bits 3:2 must be 1 (RVV retries exhausted) after
the trap, whether or not the handler gets to ebreak, then 0 after the host's
core reset, and a run with fewer than 5 comparisons must finish normally.
"""

import cocotb
from cocotb.triggers import ClockCycles
from cocotb.utils import get_sim_time
import numpy as np
from bazel_tools.tools.python.runfiles import runfiles
from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test

CSR_STATUS = 0x8


def info(fmt, *args):
    print("[rvv_ft_host] " + (fmt % args if args else fmt), flush=True)


async def _status(fixture, what):
    core = fixture.core_mini_axi
    raw = await core.read_csr(CSR_STATUS)
    v = int(np.asarray(raw, dtype=np.uint8).view(np.uint32)[0])
    st = dict(raw=v, halted=v & 1, fault=(v >> 1) & 1, ft_cause=(v >> 2) & 3)
    info("[HOST_STATUS] %.1fns %s: 0x%x=0x%08x halted=%d fault=%d ft_cause=%d io_halted=%d "
         "io_fault=%d", get_sim_time("ns"), what, core.csr_base_addr + CSR_STATUS, v,
         st["halted"], st["fault"], st["ft_cause"], int(core.dut.io_halted.value),
         int(core.dut.io_fault.value))
    return st


async def _start(fixture, rng, fn, vl):
    vs1 = rng.integers(-128, 128, size=vl, dtype=np.int8)
    xs2 = rng.integers(-128, 128, size=1, dtype=np.int8)
    await fixture.write("vl", np.array([vl], dtype=np.uint32))
    await fixture.write("vs1", vs1)
    await fixture.write("xs2", xs2.astype(np.uint32))
    await fixture.write("vd", np.zeros(128, dtype=np.uint8))
    await fixture.write_ptr("impl", fn)
    await fixture.core_mini_axi.execute_from(fixture.entry_point)
    return (vs1 + xs2[0]).astype(np.int8)


async def _wait_halted(core, cycles):
    for _ in range(cycles // 100):
        if int(core.dut.io_halted.value):
            return True
        await ClockCycles(core.dut.io_aclk, 100)
    return bool(int(core.dut.io_halted.value))


@coralflow_test
async def rvv_ft_cause_host_test(fixture):
    r = runfiles.Create()
    rng = np.random.default_rng(5)
    elf = r.Rlocation("coralnpu_hw/tests/cocotb/rvv/arithmetics/vadd_vx_test.elf")
    await fixture.load_elf_and_lookup_symbols(
        elf, ["vl", "vs1", "xs2", "vd", "impl", "test_i8_m8", "test_i8_mf4"])
    core = fixture.core_mini_axi

    # Run 1: vadd.vx at e8/m8, vl=128: 8 uops, so comparisons 5.. fail on
    # every retry and RVV FT traps.
    st = await _status(fixture, "before run 1")
    assert st["ft_cause"] == 0, st
    await _start(fixture, rng, "test_i8_m8", 128)
    halted = await _wait_halted(core, 20000)
    st = await _status(fixture, "run 1 (m8, persistent fault), 20000 cycles")
    assert st["ft_cause"] == 1, st
    info("run 1: handler %s", "reached ebreak (halted, fault)" if halted else
         "stuck (not halted after 20000 cycles)")
    await ClockCycles(core.dut.io_aclk, 2000)
    st2 = await _status(fixture, "run 1, 2000 cycles later")
    assert st2["ft_cause"] == 1 and st2["halted"] == st["halted"], st2

    # The host's core reset (CSR +0x0 bit 0) clears it.
    await core.write_word(core.csr_base_addr, 1)
    await ClockCycles(core.dut.io_aclk, 10)
    st = await _status(fixture, "core reset held")
    assert st["raw"] == 0, st

    # Run 2, same load: e8/mf4, vl=1: one uop, below the 5th comparison, so
    # nothing is injected; the result must be right and ft_cause 0.
    want = await _start(fixture, rng, "test_i8_mf4", 1)
    assert await _wait_halted(core, 20000), "run 2 did not halt"
    st = await _status(fixture, "run 2 (mf4, vl=1) halted")
    assert st["halted"] == 1 and st["fault"] == 0 and st["ft_cause"] == 0, st
    got = (await fixture.read("vd", 1)).view(np.int8)
    assert got[0] == want[0], f"run 2 vd {got[0]} != {want[0]}"
    info("run 2: vd[0]=%d as expected, ft_cause=0", got[0])


if __name__ == "__main__":
    coralflow_main()
