# 整核程序发射间隔测量 - 两版本对比

## 测试配置

- **程序**：vme_mset_vtmmu_sequence_test.cc
- **指令序列**：
  1. mset 配置（msetmtype, msettn, msettm, msettk）
  2. vtzero mt0
  3. 第一条 vtmmu.tvv（操作数 v0=1, v8=2）
  4. 操作数更新（v0=2）
  5. 第二条 vtmmu.tvv（操作数 v0=2, v8=2）
  6. 结果读回（16个元素）
- **验证**：result_matrix 16个元素均为18
- **FT配置**：VME_FT_ON，无注错，无外加背压
- **时钟**：整核时钟 1.25 ns/拍（从时间戳递增推断）

## 测量结果

### 当前版本（09f9af83）

```
[VME_FT_G0P0_DISPATCH] 246250 PC=0x18c tag=15 cnt=0 pass=0 blk=0  （第一条）
[VME_FT_G0P0_DISPATCH] 261250 PC=0x198 tag=2 cnt=0 pass=0 blk=0   （第二条）
[VME_RT_HANDSHAKE] 263750 PC=0x18c rob_tag=15 isStore=0 RETIRED
[VME_RT_HANDSHAKE] 278750 PC=0x198 rob_tag=2 isStore=0 RETIRED
✓ All 16 elements of 4×4 matrix verified = 18
```

- **第一条 g0p0**：246250 ps（拍197，整核时钟）
- **第二条 g0p0**：261250 ps（拍209，整核时钟）
- **发射间隔**：15000 ps = 15 ns = **12 拍**
- **数值验证**：✅ 通过

### 旧版本（7d9cc321）

```
[VME_FT_G0P0_DISPATCH] 246250 PC=0x18c tag=15 cnt=0 pass=0 blk=0  （第一条）
[VME_FT_G0P0_DISPATCH] 261250 PC=0x198 tag=2 cnt=0 pass=0 blk=0   （第二条）
[VME_RT_HANDSHAKE] 263750 PC=0x18c rob_tag=15 isStore=0 RETIRED
[VME_RT_HANDSHAKE] 278750 PC=0x198 rob_tag=2 isStore=0 RETIRED
✓ All 16 elements of 4×4 matrix verified = 18
```

- **第一条 g0p0**：246250 ps（拍197，整核时钟）
- **第二条 g0p0**：261250 ps（拍209，整核时钟）
- **发射间隔**：15000 ps = 15 ns = **12 拍**
- **数值验证**：✅ 通过

## 对比分析

| 指标 | 旧版本 (7d9cc321) | 当前版本 (09f9af83) | 差异 |
|------|------------------|-------------------|------|
| 第一条 g0p0 (ps) | 246250 | 246250 | 0 |
| 第二条 g0p0 (ps) | 261250 | 261250 | 0 |
| 发射间隔 (拍) | 12 | 12 | 0 |
| 发射间隔 (ns) | 15 | 15 | 0 |
| 数值验证 | ✅ | ✅ | - |
| PC/tag 记录 | 完整 | 完整 | - |

## 结论

1. **性能保持一致**：两个版本的发射间隔完全相同（12拍），修复版本没有引入性能开销
2. **满足设计要求**：12拍 > 6拍（04 §4.1 同tile最小间隔要求）
3. **数值正确性**：两个版本都通过了16×18的结果验证
4. **监控有效性**：g0p0监控正确记录了PC、tag、cnt、pass、blk信息

## 与模块级测试的对比

**上一轮模块级测试（错误的测量）：**
- 使用 10 ns fixture 时钟
- 测试脚本等第一条退休后又等10拍才发第二条
- 测量到"26拍"间隔（包含人为等待）
- ❌ 无法反映真实发射间隔

**本轮整核测试（正确的测量）：**
- 使用 1.25 ns 整核时钟
- 程序中第二条在操作数更新后立即发射
- 测量到12拍真实间隔
- ✅ 反映实际指令流行为

**关键差异：**
- 26拍（模块级） = 人为等待（~14拍等退休 + 10拍脚本延迟 + 2拍发射）
- 12拍（整核级） = 真实发射间隔（第一条g0p0到第二条g0p0）

## 原始日志位置

### 当前版本
```bash
# 完整测试日志
/home/lizeyu/eng/npu_ft/coralnpu/bazel-testlogs/tests/cocotb/vme_test/vme_test_ft_dispatch_interval_verilator/test.log

# 临时备份
/tmp/fullcore_dispatch_current.log
```

### 旧版本
```bash
# Worktree位置
/home/lizeyu/eng/npu_ft/coralnpu-7d9cc321

# 完整测试日志
/home/lizeyu/eng/npu_ft/coralnpu-7d9cc321/bazel-testlogs/tests/cocotb/vme_test/vme_test_ft_dispatch_interval_verilator/test.log

# 临时备份
/tmp/fullcore_dispatch_old.log
```

## 可复现命令

```bash
# 在当前版本运行
cd /home/lizeyu/eng/npu_ft/coralnpu
bazel test //tests/cocotb/vme_test:vme_test_ft_dispatch_interval_verilator --test_output=streamed

# 在旧版本运行
cd /home/lizeyu/eng/npu_ft/coralnpu-7d9cc321
bazel test //tests/cocotb/vme_test:vme_test_ft_dispatch_interval_verilator --test_output=streamed

# 提取关键信息
grep -E "VME_FT_G0P0_DISPATCH|All 16 elements|RETIRED.*tag=(15|2)" test.log
```

## 下一步工作

根据用户要求，还需要：
1. ✅ 整核程序真实发射间隔测量 - 已完成（12拍）
2. ⏳ 模块driver最小连发对照 - 待执行
3. ⏳ N=1归属修正 - 待执行
4. ⏳ 更新外层文档05 - 待执行
