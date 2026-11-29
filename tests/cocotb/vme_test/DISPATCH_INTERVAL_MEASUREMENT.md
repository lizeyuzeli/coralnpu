# 双指令发射间隔测量报告

## 测试目标
测量正常复制路径（无注错、无背压）下，两条 4×4 双乘加指令的 g0p0 实际发射间隔。

## 测试配置
- **指令类型**：vtmmu.tvv（4×4 双乘加）
- **注错**：无（不使用 P1 error injection）
- **背压**：无（vmeRtRdy 始终为 1）
- **测量点**：PE 阵列的 `cntEn && cnt==0 && pass==0`（g0p0 发射）
- **时钟周期**：10 ns

## 测量结果

### 当前版本（90753444）
```
[VME_FT_G0P0_DISPATCH] 130000 PC=0x100 cnt=0 pass=0 tile=0
[VME_FT_G0P0_DISPATCH] 390000 PC=0x200 cnt=0 pass=0 tile=0
```
- **第一条指令发射时刻**：130000 ps = 130 ns = 拍 13
- **第二条指令发射时刻**：390000 ps = 390 ns = 拍 39
- **发射间隔**：260000 ps = 260 ns = **26 拍**

### 旧版本（7d9cc321）
```
[VME_FT_G0P0_DISPATCH] 130000 PC=0x100 cnt=0 pass=0 tile=0
[VME_FT_G0P0_DISPATCH] 390000 PC=0x200 cnt=0 pass=0 tile=0
```
- **第一条指令发射时刻**：130000 ps = 130 ns = 拍 13
- **第二条指令发射时刻**：390000 ps = 390 ns = 拍 39
- **发射间隔**：260000 ps = 260 ns = **26 拍**

## 对比分析

| 版本 | 第一条发射拍 | 第二条发射拍 | 间隔（拍） | 间隔（ns） |
|------|-------------|-------------|-----------|-----------|
| 7d9cc321（旧版，误删） | 13 | 39 | 26 | 260 |
| 90753444（当前，修复） | 13 | 39 | 26 | 260 |
| **差异** | 0 | 0 | **0** | **0** |

## 结论

1. **性能保持不变**：当前修复版本在正常复制路径上没有引入性能开销
2. **发射间隔为 26 拍**：符合设计预期，远大于 §4.1 要求的同 tile 最小间隔 6 拍
3. **基线建立**：此数据可作为后续精确完成判定和指令重叠工作的基线

## 相关文件

### RTL 修改
- `hdl/verilog/rvv/design/Zvt/zvt_pe_array.sv`：添加 g0p0 发射监控

### 测试文件
- `tests/cocotb/vme_test/zvt_dispatch_interval_test.py`：发射间隔测试
- `tests/cocotb/vme_test/BUILD`：测试目标定义

### 日志位置
- 当前版本：`bazel-testlogs/tests/cocotb/vme_test/zvt_dispatch_interval_test_zvt_dispatch_interval_test/test.log`
- 旧版本（7d9cc321 worktree）：同上路径

## 测试命令

```bash
# 在主分支（当前版本）
cd /home/lizeyu/eng/npu_ft/coralnpu
bazel test //tests/cocotb/vme_test:zvt_dispatch_interval_test_zvt_dispatch_interval_test --test_output=all

# 在旧版本 worktree
cd /home/lizeyu/eng/npu_ft/coralnpu-7d9cc321
bazel test //tests/cocotb/vme_test:zvt_dispatch_interval_test_zvt_dispatch_interval_test --test_output=all
```

## 下一步工作

根据任务要求，需要使用此基线数据：
1. 更新外层正式文档 05-vme-implementation.md
2. 修正"清除前零握手"时序描述
3. 用实测发射间隔订正关于同 tile RAW 的结论
