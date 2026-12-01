# VmeCoreMiniAxi on the local TSMC12 libraries (06 FI netlists)

Gate-level netlists for fault-injection experiments, not a signoff flow.
Standard cells `tcbn12ffcllbwp6t16p96cpd_120a` and SRAMs
`tsn12ffcllspsram_20131200_130b`, both at `ffgnp0p88v0c`, 1 GHz on `io_aclk`.
`USE_TSMC12_FT` selects these cells in `hdl/verilog/Sram.v` and
`hdl/verilog/ClockGate.sv`; the upstream `USE_TSMC12FFC` branch is unchanged.

| Config | Defines (besides VLEN_128 ZVE32F_ON ZVT_ON ZVTBF16FMM_ON ZVTI16I32MM_ON TB_SUPPORT USE_TSMC12_FT) |
|---|---|
| `base` | none |
| `ftprod` | `VME_FT_ON VME_FT_RSPAR_ON RVV_FT_ON` |

```bash
# library models: SRAM read/write with pin checks on, clock gate (VCS, ~1 min)
./sram_check/run_sram_check.sh
# quick check: analyze, elaborate, link, hierarchy (no compile)
ELAB_ONLY=1 ./run_dc.sh base
# full synthesis (hours); the two configs can run in parallel
./run_dc.sh base
./run_dc.sh ftprod
```

Each run writes `runs/<config>-<commit>/` (ignored by git): `run_info.txt`
(commit, RTL and netlist SHA256, defines, corner, times), `out/`
(`_mapped.v`, `.ddc`, `.svf`, `.sdc`, `.sdf`, `_fi_candidates.tsv`) and
`rpt/` (area, timing, power, QoR, hierarchy, DC log).

## Gate-level simulation

`BUILD` here exposes the frozen netlists (`runs/{base,ftprod}-b2f62229`) to
Bazel; each is copied only if its SHA-256 is the frozen value. The VCS
models and tests are in `tests/cocotb/fi/` (zero delay, local standard-cell
and SRAM Verilog models, SRAM pin checks on):

```bash
bazel test --config=vcs --test_timeout=36000 //tests/cocotb/fi:vme_gls_base_vcs
bazel test --config=vcs --test_timeout=36000 //tests/cocotb/fi:vme_gls_ftprod_vcs
bazel test --config=vcs --test_timeout=36000 //tests/cocotb/fi:vme_gls_ftprod_rspar_vcs
```
