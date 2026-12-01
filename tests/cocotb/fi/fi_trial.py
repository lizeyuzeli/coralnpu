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
"""06 M4/M5 gate-level fault-injection tests (frozen b2f62229 netlists).

+FI_WORKLOAD selects the program: vme_m4 (default, the M4 pilot: first case
of the official vme_matmul_int8_test) or an M5 workload of fi_workloads.py.

  fi_golden_test     fault-free trial of the workload, output equal to the
                     numpy reference, status 0x1, no FT correction event;
                     prints the measured clock period, simulator precision
                     and execution-unit activity
  fi_trial_test      one fault, then classify. The fault comes from
                     $FI_FAULT (a JSON fault-list row, set by fi_campaign.py)
                     or +FI_CASE=<name> (a directed case below, which also
                     names the expected category)
  fi_seu_entry_test  SEU entry check against a fault-free run (06 M4 item 2),
                     incl. the Q_buf-net-write negative control
  fi_set_pair_test   SET release and phase/width check (06 M4 items 3, 4)
  fi_rvv_corrected_test  RVV DMR positive control on the production FT
                     netlist (06 M5): a real SEU -> mismatch -> replay ->
                     corrected, with the event trace of the ROB entry

Each fault in a campaign is its own simulator process (fi_campaign.py), so
every sample starts from the time-0 state of the compiled model.
"""

import json
import os

os.environ["COCOTB_USE_FRONTDOOR"] = "1"   # programs over AXI: netlist SRAM macros

import cocotb
from coralnpu_test_utils.coralflow.runner import coralflow_main, coralflow_test

import fi_lib
from fi_lib import info, run_trial, write_result

# +FI_NETLIST=<cfg> from the BUILD target (same model label as vcs_model)
NETLIST = cocotb.plusargs.get("FI_NETLIST", "")
assert NETLIST in ("base", "ftprod"), f"+FI_NETLIST={NETLIST!r}"
# +FI_WORKLOAD=<name>: vme_m4 (06 M4 pilot, default) or a 06 M5 workload of
# fi_workloads.py (vme_gemm, rvv_mm)
WORKLOAD = cocotb.plusargs.get("FI_WORKLOAD", "vme_m4")

# Fault-free cycles of each workload from the start of execution to
# io_halted, measured by fi_golden_test on each netlist (06 M4/M5 records).
# The fault window and the timeout budget derive from these.
GOLDEN_CYCLES = {
    ("vme_m4", "base"): 414,
    ("vme_m4", "ftprod"): 420,
    ("vme_gemm", "base"): 1288,
    ("vme_gemm", "ftprod"): 1400,
    ("rvv_mm", "base"): 940,
    ("rvv_mm", "ftprod"): 1053,
}


def _golden(netlist, workload=None):
    g = GOLDEN_CYCLES[(workload or WORKLOAD, netlist)]
    assert g, f"GOLDEN_CYCLES[{workload or WORKLOAD}, {netlist}] not set"
    return g


# ---------------------------------------------------------------------------
@coralflow_test
async def fi_golden_test(fixture):
    tag = NETLIST if WORKLOAD == "vme_m4" else f"{WORKLOAD}-{NETLIST}"
    rec, _ = await run_trial(fixture, dict(fault_id=f"golden-{tag}", netlist=NETLIST,
                                           fault_model="NONE", cycle=0),
                             workload=WORKLOAD, activity=True)
    write_result(rec)
    info("golden %s %s: halt after %s cycles (%d run), clock period %s ps (max deviation %s ps), "
         "simulator precision %s ps, execution start %.3f ns, status %s, polls %d, "
         "output mismatches %s, trial wall %.2f s", WORKLOAD, NETLIST, rec["halt_cycle"],
         rec["cycles_run"], rec["clock_period_ps"], rec["clock_period_ps_max_dev"],
         rec["sim_precision_ps"], rec["exec_start_ns"], rec["status_final"], rec["polls"],
         rec.get("output_mismatch"), rec["trial_wall_s"])
    info("golden %s %s wall: load+setup %.2f s, run %.2f s, rest (status, output read) %.2f s",
         WORKLOAD, NETLIST, rec["wall_to_exec_s"], rec["wall_run_s"],
         rec["trial_wall_s"] - rec["wall_to_exec_s"] - rec["wall_run_s"])
    if rec.get("activity"):
        for k, v in rec["activity"].items():
            info("activity %s %s: %s", WORKLOAD, k, json.dumps(v))
    assert rec["category"] == "masked", rec
    assert rec["halted"] and rec["output_match"] and rec["output_mismatch"] == 0, rec
    assert rec["status_final"] == dict(raw=1, halted=1, fault=0, ft_cause=0), rec
    assert rec["first_detect"] is None, rec
    assert rec["corr_vme"] == 0 and rec["corr_rvv"] == 0, rec
    assert rec["corr_monitor"] == (NETLIST == "ftprod"), rec
    if GOLDEN_CYCLES[(WORKLOAD, NETLIST)] is not None:
        assert rec["cycles_run"] == GOLDEN_CYCLES[(WORKLOAD, NETLIST)], (rec["cycles_run"],
                                                                         GOLDEN_CYCLES)


# ---------------------------------------------------------------------------
# Directed classifier cases, one simulator process each (fi_case_<name>).
# name: (netlist, fault spec, expected category, expected
#        detected_and_timeout, {simulate: ..., budget: ...})
# Real faults where one is known to land in the category; simulated
# conditions (marked) for the categories a real fault cannot be made to hit
# on demand. The nodes are the adder output register of the entry checks
# below and the VME RS payload of 06 M3.
_ADDER = ("core/rvvCore/rvvCoreWrapper/core/backend/vme/zvtPeArray/peBlkID_0__peBlock/"
          "adderRow_0__adderCol_0__genblk1_peAdder/genblk3_0__output_reg")
_SEU_HOLD = dict(fault_model="SEU", instance=f"{_ADDER}/q_reg_result__0_", pin="Q_buf",
                 cycle=103)
DIRECTED = {
    # simulated: the SEU writes the value the flop already holds
    "inject_fail_noop": ("base", _SEU_HOLD, "inject_fail", False, dict(simulate="noop")),
    # real: flipped while holding, replaced by the next load (entry check 2)
    "masked_seu_hold": ("base", _SEU_HOLD, "masked", False, {}),
    # real: SET pulse between edges on the D driver of result bit 1 (entry check 4)
    "masked_set_between": ("base", dict(fault_model="SET", instance=f"{_ADDER}/U38", pin="Z",
                                        pin_function="((A1 A2) + (B1 B2))", cycle=205,
                                        set_offset_ps=700, set_width_ps=500),
                           "masked", False, {}),
    # real: same node and cycle, pulse spans the edge; no FT on base
    "sdc_set_cover": ("base", dict(fault_model="SET", instance=f"{_ADDER}/U38", pin="Z",
                                   pin_function="((A1 A2) + (B1 B2))", cycle=205,
                                   set_offset_ps=1000, set_width_ps=500),
                      "sdc", False, {}),
    # real: the same pulse on the production FT netlist (driver U33 there):
    # the VME check fails, zvt_ft rolls back, the retry passes
    "corrected_set_cover": ("ftprod", dict(fault_model="SET", instance=f"{_ADDER}/U33", pin="Z",
                                           pin_function="((A1 A2) + (B1 B2))", cycle=205,
                                           set_offset_ps=1000, set_width_ps=500),
                            "corrected", False, {}),
    # real: rob_tag bit of RS entry 0 flipped while the entry waits (06 M3
    # mechanism): parity blocks it, ft_cause=11, the core never halts
    "detected_rs_tag": ("ftprod", dict(fault_model="SEU", pin="Q_buf", cycle=310,
                                       instance="core/rvvCore/rvvCoreWrapper/core/backend/"
                                       "u_zvt_rs/mem_reg_0__rob_tag__0_"),
                        "detected", True, {}),
    # simulated: the masked fault above with a budget of 200 cycles (< 414)
    "timeout_budget": ("base", _SEU_HOLD, "timeout", False, dict(budget=200)),
    # real (06 M5, rvv_mm workload): the RVV DMR positive control found by
    # fi_rvv_corrected_test -- the registered partial product of MAC 0 holds
    # one copy of ROB entry 13; the copies disagree, both are replayed
    "corrected_rvv_mac": ("ftprod", dict(fault_model="SEU", pin="Q_buf", cycle=281,
                                         instance="core/rvvCore/rvvCoreWrapper/core/backend/"
                                         "u_mulmac/INST_MAC_0__u_mac/cnt_tiles_0__cnt_src0_axis_0"
                                         "__cnt_src1_axis_0__u_mul8_delay/q_reg_0_",
                                         workload="rvv_mm"),
                          "corrected", False, {}),
    # simulated: an instance that does not exist (handle lookup fails)
    "sim_fail_no_instance": ("base", dict(_SEU_HOLD, instance=f"{_ADDER}/no_such_cell"),
                             "sim_fail", False, {}),
}


@coralflow_test
async def fi_trial_test(fixture):
    case = cocotb.plusargs.get("FI_CASE")
    expect = None
    simulate = None
    budget = None
    if case:
        netlist, spec, expect, expect_both, extra = DIRECTED[case]
        assert netlist == NETLIST, f"{case} is a {netlist} case, this is {NETLIST}"
        assert spec.get("workload", "vme_m4") == WORKLOAD, (case, WORKLOAD)
        spec = dict(spec, fault_id=f"directed-{case}", netlist=NETLIST)
        simulate = extra.get("simulate")
        budget = extra.get("budget")
    else:
        spec = json.loads(os.environ["FI_FAULT"])
        assert spec["netlist"] == NETLIST, (spec["netlist"], NETLIST)
        assert (spec.get("workload") or "vme_m4") == WORKLOAD, (spec.get("workload"), WORKLOAD)
    golden = int(spec.get("window_cycles") or _golden(NETLIST))
    if spec.get("window_cycles"):
        assert golden == _golden(NETLIST), (golden, GOLDEN_CYCLES)
    rec, _ = await run_trial(fixture, spec, golden_cycles=golden, budget=budget,
                             simulate=simulate, workload=WORKLOAD)
    rec["directed_case"] = case
    rec["simulate"] = simulate
    write_result(rec)
    info("TRIAL %s", json.dumps({k: rec.get(k) for k in (
        "fault_id", "category", "detected_and_timeout", "inject_effective", "inj_pre",
        "inj_post", "seu_natural", "set_window_ps", "set_edges_covered", "set_release_ok",
        "halted", "halt_cycle", "timeout", "status_final", "first_detect", "corr_vme",
        "corr_rvv", "output_match", "output_mismatch", "sim_error")}, default=str))
    if expect is not None:
        assert rec["category"] == expect, f"{case}: {rec['category']}, expected {expect}"
        assert rec["detected_and_timeout"] == expect_both, rec


# ---------------------------------------------------------------------------
# Entry checks (06 M4 items 2-4) on one PE adder output register
# ---------------------------------------------------------------------------
# peBlock 0, adder (row 0, col 0), output register bits 0..7. Each flop's D
# is the Z output of one AO22 cell, Z = (A1 A2) + (B1 B2) with A1 = e
# (load enable), A2 = d[k] (new result bit), B1 = ~e, B2 = q[k] (the flop's
# own output: the hold path). Driver cell names differ per netlist (found
# from the netlist with the fault_sampler parser).
ADDER_OUT = ("core/rvvCore/rvvCoreWrapper/core/backend/vme/zvtPeArray/peBlkID_0__peBlock/"
             "adderRow_0__adderCol_0__genblk1_peAdder/genblk3_0__output_reg")
ADDER_DRIVER = {"base": {b: f"U{39 - b}" for b in range(8)},
                "ftprod": {b: f"U{34 - b}" for b in range(8)}}
AO22_Z = "((A1 A2) + (B1 B2))"


def _adder_probes(dut):
    """Per bit: driver Z (the SET node), its A1 (= e), flop D, flop Q_buf, flop Q."""
    names, handles = [], []
    for b in range(8):
        drv = fi_lib.hpath(dut, f"{ADDER_OUT}/{ADDER_DRIVER[NETLIST][b]}")
        ff = fi_lib.hpath(dut, f"{ADDER_OUT}/q_reg_result__{b}_")
        for n, h in (("Z", drv.Z), ("e", drv.A1), ("D", ff.D), ("Qb", ff.Q_buf), ("Q", ff.Q)):
            names.append((b, n))
            handles.append(h)
    return names, handles


def _col(trace, names, b, n):
    i = names.index((b, n))
    return [row[i] for row in trace]


def _same_prefix(a, b, upto):
    return all(x == y for x, y in zip(a[:upto + 1], b[:upto + 1]))


@coralflow_test
async def fi_seu_entry_test(fixture):
    """SEU = the flop's stored state changes once and then evolves with the
    circuit. Run 1 fault-free; run 2 flips Q_buf of an adder output flop that
    is holding (e=0) for several cycles and is loaded (e=1) later.
    Checks: identical trajectory up to the flip; Q_buf and Q inverted right
    after it; while holding, D (= the hold path B1&B2) carries the flipped Q
    and the flop re-latches it at every edge; at the next load the flop
    takes the new d like any other cycle."""
    dut = fixture.core_mini_axi.dut
    g = _golden(NETLIST)
    names, probes = _adder_probes(dut)
    ref, rt = await run_trial(fixture, dict(fault_id=f"seu-entry-ref-{NETLIST}", netlist=NETLIST,
                                            fault_model="NONE", cycle=0), probes=probes)
    assert ref["category"] == "masked" and ref["cycles_run"] == g, ref
    tr = rt["trace"]
    pick = None
    for c in range(g // 4, 3 * g // 4):
        for b in range(8):
            e, q = _col(tr, names, b, "e"), _col(tr, names, b, "Q")
            # hold at samples c..c+3 (no load at edges c+1..c+4), a load later
            if all(e[s] == 0 for s in range(c, c + 4)) and q[c] in (0, 1):
                load = next((s for s in range(c + 4, g - 1) if e[s] == 1), None)
                if load is not None:
                    pick = (b, c, load)
                    break
        if pick:
            break
    assert pick, "no holding adder output bit in the middle of the window"
    b, c, load = pick
    inst = f"{ADDER_OUT}/q_reg_result__{b}_"
    info("SEU entry: %s (bit %d), flip at the falling edge of cycle %d; fault-free: e=0 at "
         "samples %d..%d, next load (e=1) at sample %d", inst, b, c, c, load - 1, load)
    spec = dict(fault_id=f"seu-entry-{NETLIST}", netlist=NETLIST, fault_model="SEU",
                instance=inst, pin="Q_buf", cycle=c, window_cycles=g)
    inj, it = await run_trial(fixture, spec, golden_cycles=g, probes=probes)
    write_result(dict(inj, ref_cycles=ref["cycles_run"], pick=pick), f"seu-entry-{NETLIST}")
    ti = it["trace"]
    for n in ("Z", "e", "D", "Qb", "Q"):
        for bb in range(8):
            assert _same_prefix(_col(tr, names, bb, n), _col(ti, names, bb, n), c), (
                f"bit {bb} {n}: trajectory differs before the flip")
    info("SEU entry: all 40 probes identical to the fault-free run at samples 0..%d", c)
    assert inj["inject_effective"], inj
    pre, post = inj["inj_pre"], inj["inj_post"]
    info("SEU entry: at %.3f ns Q_buf %s -> %s, Q %s -> %s", inj["inj_ns"], pre["q_buf"],
         post["q_buf"], pre["out"], post["out"])
    rq, iq = _col(tr, names, b, "Q"), _col(ti, names, b, "Q")
    iqb, idd, ie = _col(ti, names, b, "Qb"), _col(ti, names, b, "D"), _col(ti, names, b, "e")
    for s in range(c + 1, load + 1):
        assert ie[s - 1] == 0 and iq[s] == iqb[s] == 1 - rq[s], (s, ie[s - 1], iq[s], rq[s])
        if s < load:   # at sample `load` e=1 and D is already the new d
            assert idd[s] == iq[s], (s, idd[s], iq[s])
    info("SEU entry: samples %d..%d: e=0 before each edge, Q_buf=Q=%d (fault-free %d), and "
         "D=Q at samples %d..%d -- the flop re-latched the flipped value through its hold "
         "path at %d edges, nothing forced", c + 1, load, iq[c + 1], rq[c + 1], c + 1,
         load - 1, load - c)
    assert ie[load] == 1, (load, ie[load])
    assert iq[load + 1] == idd[load], (iq[load + 1], idd[load])
    info("SEU entry: sample %d e=1, D=%d (new d); sample %d Q=%d (fault-free %d): the next "
         "load replaced the flipped value with the circuit's d", load, idd[load], load + 1,
         iq[load + 1], rq[load + 1])
    assert inj["seu_natural_ok"], inj["seu_natural"]
    info("SEU entry: injected run %s, output_match=%s, status %s, method: %s", inj["category"],
         inj["output_match"], inj["status_final"], inj["inj_method"])

    # Part 2: a flip the next edge must undo. A cycle s where the flop loads
    # (e=1) a d equal to its current value: flipped at the falling edge of
    # s, the flop must take D (= the fault-free value) at edge s+1. A write
    # of the Q_buf net alone (the M3 injection) fails this: the UDP state is
    # unchanged, its output does not change, the net keeps the flipped value.
    pick2 = None
    for s in range(g // 4, 3 * g // 4):
        for bb in range(8):
            e, q, d = (_col(tr, names, bb, n) for n in ("e", "Q", "D"))
            if e[s] == 1 and q[s] in (0, 1) and d[s] == q[s] and q[s + 1] == q[s]:
                pick2 = (bb, s)
                break
        if pick2:
            break
    assert pick2, "no load of an unchanged value in the middle of the window"
    b2, s2 = pick2
    inst2 = f"{ADDER_OUT}/q_reg_result__{b2}_"
    rq2 = _col(tr, names, b2, "Q")
    info("SEU entry part 2: %s, fault-free sample %d e=1 D=Q=%d, sample %d Q=%d", inst2, s2,
         rq2[s2], s2 + 1, rq2[s2 + 1])
    res = {}
    for tag, sim in (("deposit_only", "deposit_only"), ("udp_state", None)):
        spec2 = dict(fault_id=f"seu-entry2-{tag}-{NETLIST}", netlist=NETLIST, fault_model="SEU",
                     instance=inst2, pin="Q_buf", cycle=s2, window_cycles=g)
        r2, t2 = await run_trial(fixture, spec2, golden_cycles=g, probes=probes, simulate=sim)
        write_result(dict(r2, pick=pick2), f"seu-entry2-{tag}-{NETLIST}")
        ti2 = t2["trace"]
        for n in ("Z", "e", "D", "Qb", "Q"):
            for bb in range(8):
                assert _same_prefix(_col(tr, names, bb, n), _col(ti2, names, bb, n), s2), (
                    f"{tag}: bit {bb} {n}: trajectory differs before the flip")
        iq2 = _col(ti2, names, b2, "Q")
        n0 = r2["seu_natural"][0]
        info("SEU entry part 2 [%s]: %s; Q_buf %s -> %s; edge %d: CP rose=%s, D=%d, Q_buf "
             "%d -> %d (flop rule expects %d); probe Q at sample %d = %d (fault-free %d); "
             "natural check %s; category %s", tag, r2["inj_method"], r2["inj_pre"]["q_buf"],
             r2["inj_post"]["q_buf"], s2 + 1, n0["cp_rose"], n0["d"], n0["q_before"],
             n0["q_after"], n0["d"] if n0["cp_rose"] else n0["q_before"], s2 + 1, iq2[s2 + 1],
             rq2[s2 + 1], r2["seu_natural_ok"], r2["category"])
        assert r2["inject_effective"], r2
        res[tag] = (r2, iq2)
    r_old, q_old = res["deposit_only"]
    assert not r_old["seu_natural_ok"] and q_old[s2 + 1] == 1 - rq2[s2 + 1], (
        "negative control: the Q_buf net write was expected to stick")
    r_new, q_new = res["udp_state"]
    assert r_new["seu_natural_ok"] and q_new[s2 + 1] == rq2[s2 + 1], r_new["seu_natural"]
    info("SEU entry part 2: the Q_buf net write keeps the flipped value past a loading edge "
         "(UDP state unchanged); setting the UDP state lets the edge load D like any cycle")


SET_COVER = (1000, 500)     # offset, width (ps): [t+1000, t+1500], covers the edge at t+1250
SET_BETWEEN = (700, 500)    # [t+700, t+1200]: after the falling edge, ends before the next edge


@coralflow_test
async def fi_set_pair_test(fixture):
    """SET = force a combinational output for a pulse, then release.
    Node: the AO22 Z that is the D input of an adder output flop. Cycle c:
    a cycle where the fault-free flop changes value at edge c+1. Same node,
    same cycle, same width, two offsets:
      between: pulse after the falling edge, ends before edge c+1 -> the flop
               samples the circuit value, the whole probe trajectory equals
               the fault-free run
      cover:   pulse spans edge c+1 -> the flop samples the forced value
    Both: the node is forced while the pulse lasts and is back at the AO22
    function of its inputs after release."""
    dut = fixture.core_mini_axi.dut
    g = _golden(NETLIST)
    names, probes = _adder_probes(dut)
    ref, rt = await run_trial(fixture, dict(fault_id=f"set-pair-ref-{NETLIST}", netlist=NETLIST,
                                            fault_model="NONE", cycle=0), probes=probes)
    assert ref["category"] == "masked" and ref["cycles_run"] == g, ref
    period = ref["clock_period_ps"]
    assert period == 1250 and ref["sim_precision_ps"] == 1.0, (period, ref["sim_precision_ps"])
    for off, w in (SET_COVER, SET_BETWEEN):
        assert 0 < off < period and off % (period // 2) and (off + w) % (period // 2)
    tr = rt["trace"]
    pick = None
    for c in range(g // 4, 3 * g // 4):
        for b in range(8):
            q, z = _col(tr, names, b, "Q"), _col(tr, names, b, "Z")
            if q[c] in (0, 1) and q[c + 1] == 1 - q[c] and z[c] == q[c + 1]:
                pick = (b, c)
                break
        if pick:
            break
    assert pick, "no toggling adder output bit in the middle of the window"
    b, c = pick
    drv = f"{ADDER_OUT}/{ADDER_DRIVER[NETLIST][b]}"
    rq = _col(tr, names, b, "Q")
    info("SET pair: node %s/Z (AO22D1, D of q_reg_result__%d_); cycle %d; fault-free Q %d -> %d "
         "at edge %d; clock %d ps, precision %s ps", drv, b, c, rq[c], rq[c + 1], c + 1, period,
         ref["sim_precision_ps"])
    out = {}
    for tag, (off, w) in (("between", SET_BETWEEN), ("cover", SET_COVER)):
        spec = dict(fault_id=f"set-{tag}-{NETLIST}", netlist=NETLIST, fault_model="SET",
                    instance=drv, pin="Z", pin_function=AO22_Z, cycle=c, set_offset_ps=off,
                    set_width_ps=w, window_cycles=g)
        rec, t = await run_trial(fixture, spec, golden_cycles=g, probes=probes)
        write_result(dict(rec, pick=pick), f"set-{tag}-{NETLIST}")
        ti = t["trace"]
        for n in ("Z", "e", "D", "Qb", "Q"):
            for bb in range(8):
                assert _same_prefix(_col(tr, names, bb, n), _col(ti, names, bb, n), c), (
                    f"{tag}: bit {bb} {n}: trajectory differs before the pulse")
        assert rec["inject_effective"], rec
        assert rec["set_f_pre_ok"] and rec["set_release_ok"], rec
        t0, t1 = rec["set_window_ps"]
        iq = _col(ti, names, b, "Q")
        info("SET %s: pulse [%d, %d] ps = edge(c) + [%d, %d]; edges inside: %d; node %s -> "
             "forced %s (still %s at release), after release %s = AO22(inputs) %s; flop Q at "
             "sample %d: %s (fault-free %s); output_match=%s, category %s", tag, t0, t1, off,
             off + w, rec["set_edges_covered"], rec["inj_pre"]["node"],
             rec["inj_post"]["node_forced"], rec["inj_post"]["node_before_release"],
             rec["inj_post"]["node_after_release"], rec["inj_post"]["f_after"], c + 1,
             iq[c + 1], rq[c + 1], rec["output_match"], rec["category"])
        out[tag] = (rec, ti)
    rb, tb = out["between"]
    assert rb["set_edges_covered"] == 0
    assert _col(tb, names, b, "Q")[c + 1] == rq[c + 1]
    assert tb == tr, "between: probe trajectory differs from the fault-free run"
    info("SET between: all 40 probes equal to the fault-free run at all %d samples", len(tr))
    rc, tc = out["cover"]
    assert rc["set_edges_covered"] == 1
    assert _col(tc, names, b, "Q")[c + 1] == 1 - rq[c + 1]
    assert _col(tc, names, b, "D")[c + 1] == 1 - rq[c + 1]   # sampled while forced
    info("SET cover: flop captured the forced value at edge %d", c + 1)


# ---------------------------------------------------------------------------
# 06 M5: RVV correction path, directed positive control (production FT)
# ---------------------------------------------------------------------------
# rvv_backend_ft keeps the first result of a DMR entry, compares the second
# with it and, on mismatch, re-issues both copies (RTL directed design:
# RVV_FT_INJECT_ON corrupts one compared result at the u_ft input). Here the
# corruption is a real SEU in the MUL/MAC unit (vwmacc is on the DMR
# whitelist): bit 0 of the registered 8x8 partial product of byte 0 x byte 0
# (u_mul8_delay of tile 0), flipped while the stage register holds a valid
# uop (u_valid_delay). Only one copy is in the register at that time, so the
# two copies disagree. (The ALU's stage-1 register is never loaded by this
# program: its vwadd/vmv results leave the unit from stage 0.)
MAC_UNITS = ("INST_MAC_0__u_mac", "INST_MAC_1__u_mac")
MAC_BIT = "cnt_tiles_0__cnt_src0_axis_0__cnt_src1_axis_0__u_mul8_delay/q_reg_0_"
FT_PORTS, FT_PW = 4, 261          # res_arb2ft: NUM_SMPORT x $bits(PU2ROB_t) (TB_SUPPORT)
FT_WDATA0, FT_ROB = 97, 225       # PU2ROB_t bit offsets of w_data[0] and rob_entry[3:0]


def _mac_probes(dut):
    names, handles = [], []
    for u in MAC_UNITS:
        base = f"{fi_lib.BE}/u_mulmac/{u}"
        for n, path in (("valid", "u_valid_delay/q_reg"), ("wd0", MAC_BIT),
                        *((f"rob{i}", f"u_rob_entry_delay/q_reg_{i}_") for i in range(4))):
            names.append((u, n))
            handles.append(fi_lib.hpath(dut, f"{base}/{path}").Q_buf)
    ft = fi_lib.hpath(dut, f"{fi_lib.BE}/u_ft")
    for n in ("res_valid_arb2ft", "res_arb2ft", "res_valid_ft2rob", "res_ft2rob"):
        names.append(("u_ft", n))
        handles.append(ft._id(n, extended=False))
    return names, handles


def _ft_entry_probes(dut, e):
    names, handles = [], []
    ft = fi_lib.hpath(dut, f"{fi_lib.BE}/u_ft")
    for n, cells in (("vld", [f"vld_reg_{e}_"]), ("have", [f"have_reg_{e}_"]),
                     ("pend", [f"pend_reg_{e}__{b}_" for b in range(2)]),
                     ("retry", [f"retry_reg_{e}__{b}_" for b in range(2)])):
        for b, c in enumerate(cells):
            names.append((f"e{e}", f"{n}{b}"))
            handles.append(ft._id(c, extended=False).Q_buf)
    return names, handles


def _vec_bit(s, i):
    """Bit i (LSB = 0) of a vector value string (MSB first)."""
    return s[len(s) - 1 - i] if isinstance(s, str) and len(s) > i else "?"


def _ft_port_events(s_valid, s_data):
    """(port, rob_entry, w_data[0]) of every valid result on a u_ft port bus."""
    out = []
    for j in range(FT_PORTS):
        if _vec_bit(s_valid, j) == "1":
            rob = "".join(_vec_bit(s_data, j * FT_PW + FT_ROB + i) for i in range(3, -1, -1))
            out.append((j, int(rob, 2) if set(rob) <= {"0", "1"} else rob,
                        _vec_bit(s_data, j * FT_PW + FT_WDATA0)))
    return out


@coralflow_test
async def fi_rvv_corrected_test(fixture):
    """RVV DMR correction on the frozen production FT netlist, rvv_mm
    workload: one real SEU in a MUL/MAC pipeline register, a mismatch at the
    u_ft compare, both copies replayed, output equal to the reference,
    category corrected. Prints the event trace of the hit ROB entry.

    Candidates: cycles in the middle of the window where a MAC stage
    register holds a valid uop; tried in order (at most MAX_TRIES)
    until one is corrected. For a candidate that is not, the record says
    which step failed: the corrupted copy never reached the u_ft compare
    (the bit was masked inside the unit, e.g. a tail element), no replay
    (retry did not count up), or the monitor missed a replay it should
    have seen."""
    assert NETLIST == "ftprod" and WORKLOAD == "rvv_mm", (NETLIST, WORKLOAD)
    MAX_TRIES = 6
    dut = fixture.core_mini_axi.dut
    g = _golden(NETLIST)
    names, probes = _mac_probes(dut)
    for e in range(fi_lib.RVV_ROB):
        en, eh = _ft_entry_probes(dut, e)
        names += en
        probes += eh
    ref, rt = await run_trial(fixture, dict(fault_id="rvvcorr-ref", netlist=NETLIST,
                                            fault_model="NONE", cycle=0, workload=WORKLOAD),
                              golden_cycles=g, probes=probes, workload=WORKLOAD)
    assert ref["category"] == "masked" and ref["cycles_run"] == g, ref
    tr = rt["trace"]

    def col(t, key):
        i = names.index(key)
        return [row[i] for row in t]

    def val2(t, e, n, k):
        b0, b1 = col(t, (f"e{e}", f"{n}0"))[k], col(t, (f"e{e}", f"{n}1"))[k]
        return b0 + 2 * b1 if b0 in (0, 1) and b1 in (0, 1) else "x"

    def to_ft(t, k, e):
        return [x for x in _ft_port_events(col(t, ("u_ft", "res_valid_arb2ft"))[k],
                                           col(t, ("u_ft", "res_arb2ft"))[k]) if x[1] == e]

    for key in names[:len(MAC_UNITS) * 6]:
        v = col(tr, key)
        info("RVV corrected probe %s: ones %d, zeros %d, other %d", key, v.count(1), v.count(0),
             len(v) - v.count(1) - v.count(0))
    cands = []
    for c in range(g // 4, 3 * g // 4):
        for u in MAC_UNITS:
            if col(tr, (u, "valid"))[c] == 1:
                rob = [col(tr, (u, f"rob{i}"))[c] for i in range(4)]
                if all(b in (0, 1) for b in rob):
                    cands.append((u, c, sum(b << i for i, b in enumerate(rob))))
    info("RVV corrected: %d candidate (unit, cycle, rob_entry) in cycles %d..%d; first %s",
         len(cands), g // 4, 3 * g // 4, cands[:MAX_TRIES])
    assert cands, "no valid MAC stage uop in the middle of the window"
    tries = []
    for n, (u, c, e) in enumerate(cands[:MAX_TRIES]):
        inst = f"{fi_lib.BE}/u_mulmac/{u}/{MAC_BIT}"
        spec = dict(fault_id=f"rvvcorr-seu-{n}", netlist=NETLIST, fault_model="SEU",
                    instance=inst, pin="Q_buf", cycle=c, window_cycles=g, workload=WORKLOAD)
        rec, it = await run_trial(fixture, spec, golden_cycles=g, probes=probes,
                                  workload=WORKLOAD)
        ti = it["trace"]
        span = range(max(c - 1, 0), min(len(ti), len(tr), c + 80))
        # step 1: did the u_ft input for entry e carry a different w_data[0]?
        diff_in = [k for k in span if to_ft(ti, k, e) != to_ft(tr, k, e)]
        # step 2: did entry e's retry count up (mismatch -> replay)?
        retry_up = [k for k in span if k > 0 and val2(ti, e, "retry", k) not in ("x",)
                    and val2(ti, e, "retry", k - 1) not in ("x",)
                    and val2(ti, e, "retry", k) == val2(ti, e, "retry", k - 1) + 1]
        diag = dict(candidate=n, unit=u, cycle=c, rob_entry=e, category=rec["category"],
                    corrupted_result_at_u_ft=diff_in[:4], retry_up_cycles=retry_up,
                    monitor_rvv=rec["corr_events"]["rvv"], output_match=rec["output_match"],
                    status=rec["status_final"], halt_cycle=rec["halt_cycle"])
        diag["step_failed"] = (None if rec["category"] == "corrected" else
                               "fault did not reach the u_ft compare" if not diff_in else
                               "no replay (retry did not count up)" if not retry_up else
                               "monitor missed the replay" if not rec["corr_rvv"] else
                               "other: " + rec["category"])
        info("RVV corrected try %d: %s", n, json.dumps(diag, default=str))
        tries.append(diag)
        write_result(dict(rec, diag=diag), f"rvvcorr-seu-{n}")
        if rec["category"] != "corrected":
            continue
        events = []
        for k in span:
            row = dict(cycle=k, vld=col(ti, (f"e{e}", "vld0"))[k],
                       have=col(ti, (f"e{e}", "have0"))[k], pend=val2(ti, e, "pend", k),
                       retry=val2(ti, e, "retry", k), mac_bit=col(ti, (u, "wd0"))[k],
                       mac_bit_ref=col(tr, (u, "wd0"))[k], to_ft=to_ft(ti, k, e),
                       to_ft_ref=to_ft(tr, k, e),
                       to_rob=[x for x in _ft_port_events(
                           col(ti, ("u_ft", "res_valid_ft2rob"))[k],
                           col(ti, ("u_ft", "res_ft2rob"))[k]) if x[1] == e])
            events.append(row)
            if k > c + 1 and row["vld"] == 0 and events[-2]["vld"] == 1:
                break
        for row in events:
            info("RVV corrected trace: %s", json.dumps(row))
        write_result(dict(rec, diag=diag, event_trace=events, tries=tries), "rvvcorr-seu")
        info("RVV corrected: injected %s at cycle %d (%s), Q_buf %s -> %s; category %s, "
             "corr_rvv %s %s, output_match %s, status %s, halt cycle %s (fault-free %s)", inst,
             c, rec.get("inj_method"), rec["inj_pre"]["q_buf"], rec["inj_post"]["q_buf"],
             rec["category"], rec["corr_rvv"], rec["corr_events"]["rvv"], rec["output_match"],
             rec["status_final"], rec["halt_cycle"], ref["halt_cycle"])
        assert rec["inject_effective"] and rec["seu_natural_ok"], rec
        assert any(ev[1] == e for ev in rec["corr_events"]["rvv"]), rec["corr_events"]
        assert rec["output_match"] and rec["first_detect"] is None, rec
        return
    raise AssertionError(f"no candidate corrected in {MAX_TRIES} tries: {tries}")


if __name__ == "__main__":
    coralflow_main()
