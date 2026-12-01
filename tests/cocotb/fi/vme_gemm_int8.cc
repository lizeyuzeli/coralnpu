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
// VME INT8 GEMM workload of the 06 M5 gate-level fault injection.
//
//   C[m][n] = sum_k int8(A[k][m]) * uint8(B[k][n])   (int32, wraparound)
//   M = N = 32, K = gemm_k (a multiple of 4, at most GEMM_K_MAX)
//
// A is stored as K rows of M bytes, B as K rows of N bytes, C row-major as
// M x N int32: the operand layout of the official vme_matmul_test.cc (one
// vector register per K row, the tile accumulates the outer products), with
// the same instructions and the same staging - vtzero, vle8 row loads at the
// 8/KMAX register spacing, vtmms, vtmv.v.t + vse32 readback - put in the
// output-stationary loop a GEMM runs on this engine:
//
//   four int32 accumulator tiles mt0/mt4/mt8/mt12 hold the 2 x 2 blocks of
//   the 32 x 32 output (TE = 16); every K step of 4 rows loads the two A
//   blocks and the two B blocks once and issues four vtmms, each operand
//   block feeding two of them; after the last K step the four tiles are read
//   back into gemm_c.
//
// Register use (the layout of vme_ft_overlap_test.cc): A block 0 at
// v8/v10/v12/v14, A block 1 at v24/v26/v28/v30, B block 0 at v16/v18/v20/v22,
// B block 1 at v0/v2/v4/v6. The readback stages through v4..v7 after the
// last vtmms, as the official program's ReadbackTile does.

#include <cstdint>

#include "tests/cocotb/vme_test/vme_test_utils.h"

#define TE 16
#define GEMM_M 32
#define GEMM_N 32
#define GEMM_K_MAX 64
#define KSTEP 4  // K rows per vtmms (KMAX at SEW8)

static constexpr uint32_t kVtypeSew8Lmul1  = 0xC0;  // ta/ma, SEW8,  LMUL1
static constexpr uint32_t kVtypeSew32Lmul4 = 0xD2;  // ta/ma, SEW32, LMUL4

// Harness-visible state (.data, written and read over AXI).
int8_t gemm_a[GEMM_K_MAX * GEMM_M] __attribute__((section(".data"), aligned(16)));
uint8_t gemm_b[GEMM_K_MAX * GEMM_N] __attribute__((section(".data"), aligned(16)));
uint32_t gemm_c[GEMM_M * GEMM_N] __attribute__((section(".data"), aligned(16)));
volatile uint32_t gemm_k __attribute__((section(".data"))) = 32;

static inline uint32_t Tss(uint32_t tile, uint32_t row) { return (tile << 27) | row; }

template <uint32_t TILE>
static inline __attribute__((always_inline)) void Vtzero() {
  asm volatile(".word %0" : : "i"(ZvtVtzeroWord(TILE)) : "memory");
}

// vtmms mt<TILE>: signed A at v<VS2>.., unsigned B at v<VS1>..
template <uint32_t TILE, uint32_t VS2, uint32_t VS1>
static inline __attribute__((always_inline)) void Vtmms() {
  asm volatile(".word %0" : : "i"(ZvtWord(0x3C, VS2, VS1, 0, (TILE << 1) | 1u, kZvtOpcodeOpVe))
               : "memory");
}

static inline __attribute__((always_inline)) void VtmvVT(uint32_t tss) {
  register uint32_t a0_arg asm("a0") = tss;
  asm volatile(".word %0" : : "i"(kZvtVtmvVTWord), "r"(a0_arg) : "v4", "v5", "v6", "v7", "memory");
}

// SEW32/LMUL4, full tile: the shape of vtzero and of the tile-row moves.
static inline __attribute__((always_inline)) void ConfigureTileMoves() {
  vme_msetmtype(MtypeValue(/*tm=*/TE, /*tk=*/1, /*mtwiden=*/1), kVtypeSew32Lmul4);
  (void)vme_msettn(TE);
}

__attribute__((noinline)) static void ReadbackTile(uint32_t tile, uint32_t mb, uint32_t nb) {
  for (uint32_t i = 0; i < TE; i++) {
    uint32_t *row = &gemm_c[(mb * TE + i) * GEMM_N + nb * TE];
    VtmvVT(Tss(tile, i));
    asm volatile("vse32.v v4, (%0)" : : "r"(row) : "memory");
  }
}

// One K step: rows k..k+3 of both A blocks and both B blocks, four vtmms.
__attribute__((noinline)) static void KStep(uint32_t k) {
  const int8_t *a  = &gemm_a[k * GEMM_M];
  const uint8_t *b = &gemm_b[k * GEMM_N];
  asm volatile(
      "vle8.v v8,  (%0)\n"
      "vle8.v v10, (%1)\n"
      "vle8.v v12, (%2)\n"
      "vle8.v v14, (%3)\n"
      :
      : "r"(a), "r"(a + GEMM_M), "r"(a + 2 * GEMM_M), "r"(a + 3 * GEMM_M)
      : "v8", "v10", "v12", "v14", "memory");
  asm volatile(
      "vle8.v v24, (%0)\n"
      "vle8.v v26, (%1)\n"
      "vle8.v v28, (%2)\n"
      "vle8.v v30, (%3)\n"
      :
      : "r"(a + TE), "r"(a + GEMM_M + TE), "r"(a + 2 * GEMM_M + TE), "r"(a + 3 * GEMM_M + TE)
      : "v24", "v26", "v28", "v30", "memory");
  asm volatile(
      "vle8.v v16, (%0)\n"
      "vle8.v v18, (%1)\n"
      "vle8.v v20, (%2)\n"
      "vle8.v v22, (%3)\n"
      :
      : "r"(b), "r"(b + GEMM_N), "r"(b + 2 * GEMM_N), "r"(b + 3 * GEMM_N)
      : "v16", "v18", "v20", "v22", "memory");
  asm volatile(
      "vle8.v v0, (%0)\n"
      "vle8.v v2, (%1)\n"
      "vle8.v v4, (%2)\n"
      "vle8.v v6, (%3)\n"
      :
      : "r"(b + TE), "r"(b + GEMM_N + TE), "r"(b + 2 * GEMM_N + TE), "r"(b + 3 * GEMM_N + TE)
      : "v0", "v2", "v4", "v6", "memory");
  Vtmms<0, 8, 16>();   // C[0:16, 0:16]
  Vtmms<4, 8, 0>();    // C[0:16, 16:32]
  Vtmms<8, 24, 16>();  // C[16:32, 0:16]
  Vtmms<12, 24, 0>();  // C[16:32, 16:32]
}

int main() {
  const uint32_t k_end = gemm_k;
  ConfigureTileMoves();
  Vtzero<0>();
  Vtzero<4>();
  Vtzero<8>();
  Vtzero<12>();
  // int8 matmul shape (the official LoadIntOperands): mtwiden=3, tk=KMAX,
  // tm = tn = TE, vl = TE for the row loads.
  vme_msetmtype(MtypeValue(/*tm=*/TE, /*tk=*/KSTEP, /*mtwiden=*/3), kVtypeSew8Lmul1);
  (void)vme_msettm(TE);
  (void)vme_msettn(TE);
  for (uint32_t k = 0; k < k_end; k += KSTEP) {
    KStep(k);
  }
  ConfigureTileMoves();
  ReadbackTile(0, 0, 0);
  ReadbackTile(4, 0, 1);
  ReadbackTile(8, 1, 0);
  ReadbackTile(12, 1, 1);
  return 0;
}
