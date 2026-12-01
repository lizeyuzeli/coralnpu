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
"""Fault-list sampler for the 06 gate-level FI (M4 pilot, M5 campaign).

Reads one frozen DC netlist and the Liberty file of its standard cells, puts
every leaf standard cell into exactly one 06 fault domain by its instance
path, and draws an area-weighted, domain-stratified sample:

  sequential cells (Liberty ff group)   -> SEU: flip the stored state
  combinational cells                   -> SET: force one output pin for a
                                           pulse, then release

Within a (domain, class) stratum a cell is drawn with probability
proportional to its Liberty area (with replacement); a SET picks one of the
cell's output pins uniformly. The fault time is uniform over the workload
window (cycles from the start of execution to the fault-free halt); a SET
also gets a start offset within the cycle and a pulse width, both in ps,
and never starts or ends on a clock edge.

The same rules, window definition and weights are applied to both netlists.
Cells left out of the universe: SRAM macros (not standard cells) and the
integrated clock gates (clock_gating_integrated_cell), listed in the
universe summary.

  fault_sampler --netlist N.v --liberty L.lib --cfg base --seed 1 \\
      --per-stratum 2 --window-cycles 415 --clock-ps 1250 \\
      --out-faults faults.csv --out-universe universe.csv
"""

import argparse
import csv
import hashlib
import json
import re
import sys
import time
from collections import defaultdict

import numpy as np

TOP = "VmeCoreMiniAxi"
RVV = "core/rvvCore/rvvCoreWrapper/core"
BE = RVV + "/backend"

# 06 M5 domains (02 §5). Order matters: the first matching rule wins.
DOMAINS = [
    ("ft_self", "FT 自身"),
    ("vme_pe", "VME PE"),
    ("vme_read_net", "VME 读网络"),
    ("vme_rs", "VME RS"),
    ("vme_mt_store", "VME MT 存储"),
    ("vme_write_net", "VME 写网络"),
    ("rvv_veu", "RVV VEU"),
    ("rvv_vrf", "RVV VRF"),
    ("other", "其他"),
]
DOMAIN_KEYS = [d for d, _ in DOMAINS]

# Path rules: (domain, subdomain, prefix). A cell belongs to the first
# prefix its path starts with. Applied identically to both netlists.
#  * FT-only logic (cells the baseline netlist does not have) is its own
#    domain (06 M5): zvt_ft (comparison/commit/rollback, dupBuf), the RVV FT
#    unit, the cause latch, and the RS parity storage par_mem.
#  * zvtMt's own cells (outside mtReg) are split by structure into the read
#    network (fan-in cone of readData) and the write network (the rest).
PATH_RULES = [
    ("ft_self", "zvt_ft", BE + "/vme/u_zvt_ft/"),
    ("ft_self", "rvv_backend_ft", BE + "/u_ft/"),
    ("ft_self", "ft_cause", RVV + "/u_ft_cause/"),
    ("ft_self", "zvt_rs_par_mem", BE + "/u_zvt_rs/par_mem_reg"),
    ("vme_rs", "zvt_rs", BE + "/u_zvt_rs/"),
    ("vme_pe", "zvtPeArray", BE + "/vme/zvtPeArray/"),
    ("vme_mt_store", "mtReg", BE + "/vme/zvtMt/mtReg/"),
    ("vme_mt_local", "zvtMt", BE + "/vme/zvtMt/"),   # split below
    ("other", "vme_ctrl", BE + "/vme/"),
    ("rvv_veu", "u_alu", BE + "/u_alu/"),
    ("rvv_veu", "u_mulmac", BE + "/u_mulmac/"),
    ("rvv_veu", "u_div", BE + "/u_div/"),
    ("rvv_veu", "u_pmtrdt", BE + "/u_pmtrdt/"),
    ("rvv_veu", "u_falu", BE + "/u_falu/"),
    ("rvv_vrf", "u_vrf", BE + "/u_vrf/"),
    ("other", "rvv_ctrl", BE + "/"),
    ("other", "rvv_core", RVV + "/"),
    ("other", "scalar_core", "core/score/"),
    ("other", "rest", ""),
]
ZVTMT = BE + "/vme/zvtMt"


# ---------------------------------------------------------------------------
# Liberty
# ---------------------------------------------------------------------------
class LibCell:
    __slots__ = ("name", "area", "outputs", "inputs", "kind")

    def __init__(self, name):
        self.name = name
        self.area = None
        self.outputs = {}   # pin -> function string (or None)
        self.inputs = []
        self.kind = "comb"  # comb | ff | latch | icg


_RE_CELL = re.compile(r'^\s*cell\s*\(\s*"?([\w]+)"?\s*\)\s*\{')
_RE_PIN = re.compile(r'^\s*pin\s*\(\s*"?([\w\[\]]+)"?\s*\)\s*\{')
_RE_AREA = re.compile(r'^\s*area\s*:\s*([0-9.eE+-]+)\s*;')
_RE_DIR = re.compile(r'^\s*direction\s*:\s*"?(\w+)"?\s*;')
_RE_FUNC = re.compile(r'^\s*function\s*:\s*"([^"]*)"\s*;')
_RE_GROUP = re.compile(r'^\s*(ff|latch|ff_bank|latch_bank|statetable)\s*\(')
_RE_ICG = re.compile(r'^\s*clock_gating_integrated_cell\s*:')


def parse_liberty(path, wanted):
    """Cells named in `wanted`: area, pin directions, output functions, kind."""
    cells = {}
    cur = None
    pin = None
    pin_depth = None
    cell_depth = None
    depth = 0
    with open(path, "r", errors="replace") as fh:
        for line in fh:
            if cur is None:
                m = _RE_CELL.match(line)
                if m and m.group(1) in wanted:
                    cur = LibCell(m.group(1))
                    cell_depth = depth
                depth += line.count("{") - line.count("}")
                continue
            if pin is None:
                m = _RE_PIN.match(line)
                if m and depth == cell_depth + 1:
                    pin = [m.group(1), None, None]
                    pin_depth = depth
                elif depth == cell_depth + 1:
                    m = _RE_AREA.match(line)
                    if m:
                        cur.area = float(m.group(1))
                    m = _RE_GROUP.match(line)
                    if m:
                        g = m.group(1)
                        if g.startswith("ff"):
                            cur.kind = "ff"
                        elif g.startswith("latch") and cur.kind != "icg":
                            cur.kind = "latch"
                    if _RE_ICG.match(line):
                        cur.kind = "icg"
            elif depth == pin_depth + 1:
                m = _RE_DIR.match(line)
                if m:
                    pin[1] = m.group(1)
                m = _RE_FUNC.match(line)
                if m:
                    pin[2] = m.group(1)
            depth += line.count("{") - line.count("}")
            if pin is not None and depth <= pin_depth:
                if pin[1] == "output":
                    cur.outputs[pin[0]] = pin[2]
                elif pin[1] == "input":
                    cur.inputs.append(pin[0])
                pin = None
            if depth <= cell_depth:
                cells[cur.name] = cur
                cur = None
    return cells


# ---------------------------------------------------------------------------
# Netlist
# ---------------------------------------------------------------------------
_RE_MODULE = re.compile(r"^\s*module\s+(\w+)\s*\(", re.M)
_RE_INST = re.compile(r"^(\w+)\s+(\S+)\s*\((.*)\)$", re.S)
_RE_CONN = re.compile(r"\.(\w+)\(\s*([^()]*?)\s*\)")


class Module:
    __slots__ = ("name", "insts", "decls")

    def __init__(self, name):
        self.name = name
        self.insts = []   # (ref, inst, conn_text)
        self.decls = []   # (kind, text) input/output/wire


def parse_netlist(text):
    mods = {}
    pos = 0
    while True:
        m = _RE_MODULE.search(text, pos)
        if not m:
            break
        end = text.index("endmodule", m.end())
        body = text[m.end():end]
        mod = Module(m.group(1))
        # the header "( ports );" is the first statement
        stmts = body.split(";")
        for st in stmts[1:]:
            st = " ".join(st.split())
            if not st:
                continue
            head = st.split(" ", 1)[0]
            if head in ("input", "output", "inout", "wire"):
                mod.decls.append((head, st))
                continue
            mi = _RE_INST.match(st)
            if mi:
                mod.insts.append((mi.group(1), mi.group(2), mi.group(3)))
            else:
                raise ValueError(f"module {mod.name}: cannot parse statement {st[:120]!r}")
        mods[mod.name] = mod
        pos = end
    return mods


def conns(conn_text):
    return {p: n for p, n in _RE_CONN.findall(conn_text)}


def walk_leaves(mods, top=TOP):
    """Yield (path, ref, parent_path, inst, conn_text) for every leaf cell."""
    stack = [("", top)]
    while stack:
        prefix, mname = stack.pop()
        for ref, inst, ct in mods[mname].insts:
            path = prefix + inst
            if ref in mods:
                stack.append((path + "/", ref))
            else:
                yield path, ref, prefix[:-1], inst, ct


def _decl_names(decl):
    """Signal names of an input/output/wire declaration (bit-blasted)."""
    kind, st = decl
    rest = st[len(kind):].strip()
    rng = None
    m = re.match(r"\[(\d+):(\d+)\]\s*(.*)", rest)
    if m:
        rng = (int(m.group(1)), int(m.group(2)))
        rest = m.group(3)
    out = []
    for name in rest.split(","):
        name = name.strip()
        if not name:
            continue
        if rng:
            hi, lo = rng
            for i in range(min(hi, lo), max(hi, lo) + 1):
                out.append(f"{name}[{i}]")
        else:
            out.append(name)
    return out


def split_zvt_mt(mods, lib):
    """Cells of zvt_mt's own level: read network or write network.

    Read network: every combinational cell in the backward cone of the
    readData output bits, stopping at mtReg's outputs and the module inputs.
    Write network: every other own-level cell of zvt_mt.
    """
    m = mods["zvt_mt"]
    out_bits = set()
    for d in m.decls:
        if d[0] == "output":
            out_bits.update(n for n in _decl_names(d) if n.startswith("readData"))
    driver = {}   # net -> inst
    inputs_of = {}
    for ref, inst, ct in m.insts:
        if ref not in lib:
            continue
        c = conns(ct)
        cell = lib[ref]
        for p in cell.outputs:
            if p in c:
                driver[c[p]] = inst
        inputs_of[inst] = [c[p] for p in cell.inputs if p in c]
    read = set()
    todo = [n for n in out_bits]
    seen = set()
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        inst = driver.get(n)
        if inst is None or inst in read:
            continue
        read.add(inst)
        todo.extend(inputs_of[inst])
    own = [inst for ref, inst, ct in m.insts if ref in lib]
    return read, set(own) - read, len(out_bits)


# Sampling strata (06 M5 option --strata m5). The domain of every cell is
# unchanged; two domains are drawn as sub-strata so the VME and RVV totals can
# be composed with their own sample counts:
#   other    -> other/vme_ctrl (VME control under B/vme outside zvtPeArray and
#               zvtMt) and other/rest
#   ft_self  -> ft_self/vme (zvt_ft, RS parity storage) and ft_self/rvv
#               (rvv_backend_ft, the ft_cause latch)
# --strata domain (M4) draws per domain.
M5_SUBSTRATA = {
    ("other", "vme_ctrl"): "other/vme_ctrl",
    ("ft_self", "zvt_ft"): "ft_self/vme",
    ("ft_self", "zvt_rs_par_mem"): "ft_self/vme",
    ("ft_self", "rvv_backend_ft"): "ft_self/rvv",
    ("ft_self", "ft_cause"): "ft_self/rvv",
}


def stratum_of(dom, sub, mode):
    if mode == "domain":
        return dom
    if (dom, sub) in M5_SUBSTRATA:
        return M5_SUBSTRATA[(dom, sub)]
    return dom + "/rest" if dom in ("other",) else dom


def domain_of(path, zvt_read):
    for dom, sub, prefix in PATH_RULES:
        if path.startswith(prefix):
            if dom == "vme_mt_local":
                inst = path[len(ZVTMT) + 1:]
                return ("vme_read_net", "zvtMt_read") if inst in zvt_read else (
                    "vme_write_net", "zvtMt_write")
            return dom, sub
    raise AssertionError(path)


# ---------------------------------------------------------------------------
# Sampling
# ---------------------------------------------------------------------------
def _edge_free(t, half):
    return t % half != 0


def draw_set_timing(rng, clock_ps, wmin, wmax):
    """Start offset in [1, clock-1] ps and width in [wmin, wmax] ps; neither
    the start nor the end may fall on a clock edge (multiple of half a
    period), so force/release never share a time step with an edge."""
    half = clock_ps // 2
    while True:
        off = int(rng.integers(1, clock_ps))
        w = int(rng.integers(wmin, wmax + 1))
        if _edge_free(off, half) and _edge_free(off + w, half):
            return off, w


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--netlist", required=True)
    ap.add_argument("--liberty", required=True)
    ap.add_argument("--cfg", required=True, help="netlist label (base / ftprod)")
    ap.add_argument("--expect-sha256", default=None)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--per-stratum", type=int, default=1,
                    help="faults per (stratum, fault model) stratum")
    ap.add_argument("--n-per-stratum", default=None,
                    help='JSON {"<stratum>:<SEU|SET>": n} overriding --per-stratum for '
                         'those strata; n = 0 leaves a stratum out of the list')
    ap.add_argument("--window-cycles", type=int, required=True,
                    help="fault-free cycles from start of execution to halt")
    ap.add_argument("--clock-ps", type=int, required=True,
                    help="simulation clock period measured in the testbench")
    ap.add_argument("--set-width-ps", default="100,500", help="min,max SET width")
    ap.add_argument("--workload", default="vme_m4",
                    help="workload the window belongs to (vme_m4, vme_gemm, rvv_mm)")
    ap.add_argument("--strata", choices=("domain", "m5"), default="domain",
                    help="sampling strata: per domain (M4) or the M5 sub-strata")
    ap.add_argument("--candidates-tsv", default=None,
                    help="DC FI candidate table, for a cross-check only")
    ap.add_argument("--out-faults", required=True)
    ap.add_argument("--out-universe", required=True)
    args = ap.parse_args(argv)
    t0 = time.time()

    with open(args.netlist, "rb") as fh:
        raw = fh.read()
    sha = hashlib.sha256(raw).hexdigest()
    if args.expect_sha256 and sha != args.expect_sha256:
        sys.exit(f"{args.netlist}: SHA-256 {sha}, expected {args.expect_sha256}")
    mods = parse_netlist(raw.decode())
    del raw
    t_parse = time.time() - t0

    refs = {ref for m in mods.values() for ref, _, _ in m.insts if ref not in mods}
    lib = parse_liberty(args.liberty, refs)
    nonlib = sorted(refs - set(lib))
    zvt_read, zvt_write, n_rd_bits = split_zvt_mt(mods, lib)

    # universe
    strata = defaultdict(list)    # (stratum, class) -> [(path, ref, area)]
    excluded = defaultdict(lambda: [0, 0.0])
    sub_area = defaultdict(lambda: [0, 0.0])
    for path, ref, parent, inst, ct in walk_leaves(mods):
        cell = lib.get(ref)
        if cell is None:
            excluded["non_standard:" + ref][0] += 1
            continue
        if cell.kind in ("icg", "latch"):
            excluded[cell.kind + ":" + ref][0] += 1
            excluded[cell.kind + ":" + ref][1] += cell.area
            continue
        cls = "seq" if cell.kind == "ff" else "comb"
        dom, sub = domain_of(path, zvt_read)
        strata[(stratum_of(dom, sub, args.strata), cls)].append((path, ref, cell.area))
        sub_area[(dom, sub, cls)][0] += 1
        sub_area[(dom, sub, cls)][1] += cell.area
    for k in strata:
        strata[k].sort()

    # cross-check with DC's own table (counts and area per class)
    xcheck = None
    if args.candidates_tsv:
        dc = defaultdict(lambda: [set(), 0.0])
        with open(args.candidates_tsv) as fh:
            rd = csv.DictReader(fh, delimiter="\t")
            for r in rd:
                cls = {"sequential": "seq", "combinational": "comb"}.get(r["cell_class"])
                if cls is None or r["cell_path"] in dc[cls][0]:
                    continue
                if r["reference"].startswith("CKLNQD"):
                    cls = "icg"
                dc[cls][0].add(r["cell_path"])
                dc[cls][1] += float(r["cell_area"])
        ours = {c: (sum(len(v) for (d, cc), v in strata.items() if cc == c),
                    sum(a for (d, cc), v in strata.items() if cc == c for _, _, a in v))
                for c in ("seq", "comb")}
        xcheck = {c: dict(dc_cells=len(dc[c][0]), dc_area=round(dc[c][1], 3),
                          sampler_cells=ours[c][0] if c in ours else None,
                          sampler_area=round(ours[c][1], 3) if c in ours else None)
                  for c in ("seq", "comb", "icg")}

    # sample
    rng = np.random.default_rng(args.seed)
    wmin, wmax = (int(x) for x in args.set_width_ps.split(","))
    n_over = json.loads(args.n_per_stratum) if args.n_per_stratum else {}
    known = {f"{k}:{'SEU' if c == 'seq' else 'SET'}" for k, c in strata}
    bad = sorted(set(n_over) - known)
    if bad:
        sys.exit(f"--n-per-stratum: unknown strata {bad}; known {sorted(known)}")
    faults = []
    keys = sorted({k for k, _ in strata}, key=lambda k: (DOMAIN_KEYS.index(k.split("/")[0]), k))
    for stratum in keys:
        for cls, model in (("seq", "SEU"), ("comb", "SET")):
            cells = strata.get((stratum, cls))
            if not cells:
                continue
            n_h = int(n_over.get(f"{stratum}:{model}", args.per_stratum))
            if n_h <= 0:
                continue
            area = np.array([a for _, _, a in cells])
            pick = rng.choice(len(cells), size=n_h, replace=True, p=area / area.sum())
            for k in pick:
                path, ref, a = cells[int(k)]
                u = float(rng.random())
                cyc = int(u * args.window_cycles)
                if model == "SEU":
                    pin, off, w, func = "Q_buf", "", "", ""
                else:
                    outs = sorted(lib[ref].outputs)
                    pin = outs[int(rng.integers(len(outs)))]
                    off, w = draw_set_timing(rng, args.clock_ps, wmin, wmax)
                    func = lib[ref].outputs[pin] or ""
                dom, sub = domain_of(path, zvt_read)
                row = dict(
                    fault_id=(f"{args.cfg}-s{args.seed}-{len(faults):04d}"
                              if args.workload == "vme_m4" else
                              f"{args.workload}-{args.cfg}-s{args.seed}-{len(faults):04d}"),
                    netlist=args.cfg, netlist_sha256=sha, seed=args.seed,
                    domain=dom, subdomain=sub,
                    cell_class=cls, fault_model=model, instance=path, cell_ref=ref,
                    cell_area=a, pin=pin, pin_function=func, u_time=f"{u:.6f}", cycle=cyc,
                    window_cycles=args.window_cycles, clock_ps=args.clock_ps,
                    set_offset_ps=off, set_width_ps=w)
                if args.strata != "domain" or args.workload != "vme_m4":
                    # M5 columns; M4 lists keep their original columns
                    row.update(workload=args.workload, stratum=stratum,
                               stratum_cells=len(cells), stratum_area=round(float(area.sum()), 3))
                faults.append(row)

    fields = list(faults[0].keys()) if faults else []
    with open(args.out_faults, "w", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=fields)
        wr.writeheader()
        wr.writerows(faults)

    with open(args.out_universe, "w", newline="") as fh:
        wr = csv.writer(fh)
        wr.writerow(["netlist", "domain", "subdomain", "cell_class", "cells", "area_um2"])
        for (dom, sub, cls), (n, a) in sorted(sub_area.items()):
            wr.writerow([args.cfg, dom, sub, cls, n, f"{a:.3f}"])
        for k, (n, a) in sorted(excluded.items()):
            wr.writerow([args.cfg, "excluded", k, "-", n, f"{a:.3f}"])

    summary = dict(
        netlist=args.netlist, cfg=args.cfg, sha256=sha, liberty=args.liberty,
        seed=args.seed, per_stratum=args.per_stratum, n_per_stratum=n_over,
        window_cycles=args.window_cycles,
        workload=args.workload, strata_mode=args.strata,
        clock_ps=args.clock_ps, set_width_ps=[wmin, wmax], n_faults=len(faults),
        modules=len(mods), lib_cells=len(lib), non_liberty_refs=nonlib,
        zvt_mt_split=dict(read_cells=len(zvt_read), write_cells=len(zvt_write),
                          readData_bits=n_rd_bits),
        strata={f"{d}/{c}": dict(cells=len(v), area=round(sum(a for _, _, a in v), 3))
                for (d, c), v in sorted(strata.items())},
        dc_crosscheck=xcheck, parse_s=round(t_parse, 1), total_s=round(time.time() - t0, 1))
    print(json.dumps(summary, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
