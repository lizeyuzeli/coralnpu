// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.
//
// VME FT directed program: two or three matmuls issued back to back with
// all operands already in vector registers, so the second one is ready in
// the VME RS while the first is still being checked (05 M5, overlap).
//
//   ov_pair_diff    vtmmu mt0 (A0) ; vtmmu mt4 (A1)          different tiles
//   ov_pair_same    vtmmu mt0 (A0) ; vtmmu mt0 (A1)          same tile (RAW)
//   ov_triple       vtmmu mt0 (A0) ; vtmmu mt4 (A1) ; vtmmu mt8 (A2)
//   ov_fp_pair      vtfmm mt0 (A0) ; vtfmm mt4 (A1)          fp32, fflags
//   ov_trap_fe      vtmmu mt0 (A0) ; divu ; illegal vector op  trap order
//   ov_trap_rvv     vtmmu mt0 (A0) ; divu ; vadd.vx            two FT traps
//
// Int8 rows: A0 at v8/v10/v12/v14, A1 at v24/v26/v28/v30, A2 at v0/v2/v4/v6
// (8/KMAX row spacing), B at v16/v18/v20/v22. fp32: one row each, A0 v8,
// A1 v24, B v16. Accumulators are preloaded from ov_c_init with vtmv.t.v
// and read back into ov_out with vtmv.v.t (staging v4..v7, outside the
// matmul window).

#include <cstdint>

#include "vme_test_utils.h"

#define TE 16

static constexpr uint32_t kVtypeSew8Lmul1  = 0xC0;
static constexpr uint32_t kVtypeSew32Lmul4 = 0xD2;

// Harness-visible state.
uint8_t ov_a[3][4 * TE] __attribute__((section(".data"), aligned(16)));
uint8_t ov_b[4 * TE] __attribute__((section(".data"), aligned(16)));
uint32_t ov_c_init[3][TE * TE] __attribute__((section(".data"), aligned(16)));
uint32_t ov_out[3][TE * TE] __attribute__((section(".data"), aligned(16)));
volatile uint32_t ov_tm __attribute__((section(".data")))     = TE;
volatile uint32_t ov_tn __attribute__((section(".data")))     = TE;
volatile uint32_t ov_tk __attribute__((section(".data")))     = 4;
volatile uint32_t ov_fflags __attribute__((section(".data"))) = 0;
volatile uint32_t ov_fe_num __attribute__((section(".data")))  = 0xFFFFFFFFu;

static inline uint32_t Tss(uint32_t tile, uint32_t row) { return (tile << 27) | row; }

static inline __attribute__((always_inline)) void VtmvTV(uint32_t tss) {
  register uint32_t a0_arg asm("a0") = tss;
  asm volatile(".word %0" : : "i"(kZvtVtmvTVWord), "r"(a0_arg) : "memory");
}

static inline __attribute__((always_inline)) void VtmvVT(uint32_t tss) {
  register uint32_t a0_arg asm("a0") = tss;
  asm volatile(".word %0" : : "i"(kZvtVtmvVTWord), "r"(a0_arg) : "v4", "v5", "v6", "v7", "memory");
}

static inline __attribute__((always_inline)) void ConfigureTileMoves() {
  vme_msetmtype(MtypeValue(/*tm=*/TE, /*tk=*/1, /*mtwiden=*/1), kVtypeSew32Lmul4);
  (void)vme_msettn(TE);
}

__attribute__((noinline)) static void Preload(uint32_t tile, uint32_t k) {
  for (uint32_t i = 0; i < TE; i++) {
    const uint32_t *row = &ov_c_init[k][i * TE];
    asm volatile("vle32.v v4, (%0)" : : "r"(row) : "v4", "v5", "v6", "v7", "memory");
    VtmvTV(Tss(tile, i));
  }
}

__attribute__((noinline)) static void Readback(uint32_t tile, uint32_t k) {
  for (uint32_t i = 0; i < TE; i++) {
    uint32_t *row = &ov_out[k][i * TE];
    VtmvVT(Tss(tile, i));
    asm volatile("vse32.v v4, (%0)" : : "r"(row) : "memory");
  }
}

__attribute__((noinline)) static void LoadInt(uint32_t nsets) {
  vme_msetmtype(MtypeValue(/*tm=*/TE, ov_tk, /*mtwiden=*/3), kVtypeSew8Lmul1);
  (void)vme_msettm(ov_tm);
  (void)vme_msettn(TE);
  asm volatile(
      "vle8.v v16, (%0)\n"
      "vle8.v v18, (%1)\n"
      "vle8.v v20, (%2)\n"
      "vle8.v v22, (%3)\n"
      :
      : "r"(&ov_b[0]), "r"(&ov_b[TE]), "r"(&ov_b[2 * TE]), "r"(&ov_b[3 * TE])
      : "v16", "v18", "v20", "v22", "memory");
  asm volatile(
      "vle8.v v8,  (%0)\n"
      "vle8.v v10, (%1)\n"
      "vle8.v v12, (%2)\n"
      "vle8.v v14, (%3)\n"
      :
      : "r"(&ov_a[0][0]), "r"(&ov_a[0][TE]), "r"(&ov_a[0][2 * TE]), "r"(&ov_a[0][3 * TE])
      : "v8", "v10", "v12", "v14", "memory");
  asm volatile(
      "vle8.v v24, (%0)\n"
      "vle8.v v26, (%1)\n"
      "vle8.v v28, (%2)\n"
      "vle8.v v30, (%3)\n"
      :
      : "r"(&ov_a[1][0]), "r"(&ov_a[1][TE]), "r"(&ov_a[1][2 * TE]), "r"(&ov_a[1][3 * TE])
      : "v24", "v26", "v28", "v30", "memory");
  if (nsets > 2) {
    asm volatile(
        "vle8.v v0, (%0)\n"
        "vle8.v v2, (%1)\n"
        "vle8.v v4, (%2)\n"
        "vle8.v v6, (%3)\n"
        :
        : "r"(&ov_a[2][0]), "r"(&ov_a[2][TE]), "r"(&ov_a[2][2 * TE]), "r"(&ov_a[2][3 * TE])
        : "v0", "v2", "v4", "v6", "memory");
  }
  (void)vme_msettn(ov_tn);
}

// vtmmu.tvv mt<tile>, v<vs2>, v16
static constexpr uint32_t Mmu(uint32_t tile, uint32_t vs2) {
  return ZvtWord(0x3C, vs2, 16, 0, tile << 1, kZvtOpcodeOpVe);
}
// vtfmm.tvv mt<tile>, v<vs2>, v16
static constexpr uint32_t Fmm(uint32_t tile, uint32_t vs2) {
  return ZvtWord(0x3C, vs2, 16, 1, tile << 1, kZvtOpcodeOpVe);
}

extern "C" {

__attribute__((used, retain)) void ov_pair_diff() {
  ConfigureTileMoves();
  Preload(0, 0);
  Preload(4, 1);
  LoadInt(2);
  asm volatile(
      ".word %0\n"
      ".word %1\n"
      :
      : "i"(Mmu(0, 8)), "i"(Mmu(4, 24))
      : "memory");
  ConfigureTileMoves();
  Readback(0, 0);
  Readback(4, 1);
}

__attribute__((used, retain)) void ov_pair_same() {
  ConfigureTileMoves();
  Preload(0, 0);
  LoadInt(2);
  asm volatile(
      ".word %0\n"
      ".word %1\n"
      :
      : "i"(Mmu(0, 8)), "i"(Mmu(0, 24))
      : "memory");
  ConfigureTileMoves();
  Readback(0, 0);
}

__attribute__((used, retain)) void ov_triple() {
  ConfigureTileMoves();
  Preload(0, 0);
  Preload(4, 1);
  Preload(8, 2);
  LoadInt(3);
  asm volatile(
      ".word %0\n"
      ".word %1\n"
      ".word %2\n"
      :
      : "i"(Mmu(0, 8)), "i"(Mmu(4, 24)), "i"(Mmu(8, 0))
      : "memory");
  ConfigureTileMoves();
  Readback(0, 0);
  Readback(4, 1);
  Readback(8, 2);
}

__attribute__((used, retain)) void ov_fp_pair() {
  ConfigureTileMoves();
  Preload(0, 0);
  Preload(4, 1);
  asm volatile("fsflags zero, zero");
  vme_msetmtype(MtypeValue(ov_tm, /*tk=*/1, /*mtwiden=*/1), kVtypeSew32Lmul4);
  (void)vme_msettn(TE);
  asm volatile(
      "vle32.v v8,  (%0)\n"
      "vle32.v v24, (%1)\n"
      "vle32.v v16, (%2)\n"
      :
      : "r"(&ov_a[0][0]), "r"(&ov_a[1][0]), "r"(&ov_b[0])
      : "v8", "v9", "v10", "v11", "v16", "v17", "v18", "v19", "v24", "v25", "v26", "v27",
        "memory");
  (void)vme_msettn(ov_tn);
  asm volatile(
      ".word %0\n"
      ".word %1\n"
      :
      : "i"(Fmm(0, 8)), "i"(Fmm(4, 24))
      : "memory");
  ConfigureTileMoves();
  Readback(0, 0);
  Readback(4, 1);
  uint32_t fflags;
  asm volatile("frflags %0" : "=r"(fflags));
  ov_fflags = fflags;
}

// vwaddu.vx v3, v12, a1: the widened destination (EMUL=2 at e8/m1) must be
// even, so v3 is reserved. Scalar decode lets it through (it only checks
// vill, vstart and mstatus.MS); RvvFrontEnd's dynamic legality check traps.
static constexpr uint32_t kIllegalVwadduVx = 0xC2C5E1D7u;

// vtmmu mt0 (A0), then, about one divide later, a younger vector
// instruction that the RVV frontend rejects. The divide result feeds the
// illegal instruction's rs1, so it reaches the frontend only after the
// divide (~32 cycles), while the matmul is in its rollback / retry window.
// Nothing after the illegal instruction is reached: either trap flushes it.
__attribute__((used, retain)) void ov_trap_fe() {
  ConfigureTileMoves();
  Preload(0, 0);
  LoadInt(2);
  register uint32_t num asm("a1") = ov_fe_num;
  register uint32_t den asm("a2") = 3;
  asm volatile(
      ".word %1\n"
      "divu a1, a1, a2\n"
      ".word %2\n"
      : "+r"(num)
      : "i"(Mmu(0, 8)), "i"(kIllegalVwadduVx), "r"(den)
      : "memory");
  ConfigureTileMoves();
  Readback(0, 0);
}

// vadd.vx v1, v2, a1 (e8/m1 from LoadInt): one RVV ALU uop, so with
// +RVV_FT_INJ_PERSIST every DMR comparison of it fails and RVV FT traps.
static constexpr uint32_t kVaddVxV1V2A1 = 0x0225C0D7u;

// Same shape as ov_trap_fe, with a legal younger RVV instruction instead of
// the illegal one: with both VME and RVV injection on, the matmul (older)
// and the vadd (younger) each raise their own FT trap before the flush, so
// the host sees which one came first.
__attribute__((used, retain)) void ov_trap_rvv() {
  ConfigureTileMoves();
  Preload(0, 0);
  LoadInt(2);
  register uint32_t num asm("a1") = ov_fe_num;
  register uint32_t den asm("a2") = 3;
  asm volatile(
      ".word %1\n"
      "divu a1, a1, a2\n"
      ".word %2\n"
      : "+r"(num)
      : "i"(Mmu(0, 8)), "i"(kVaddVxV1V2A1), "r"(den)
      : "v1", "memory");
  ConfigureTileMoves();
  Readback(0, 0);
}

}  // extern "C"

void (*volatile ov_impl)() __attribute__((section(".data"))) = nullptr;

int main(int argc, char **argv) {
  if (ov_impl != nullptr) ov_impl();
  return 0;
}
