# 模块级最小连发对照测试结果

## 测试配置
- **第二条送入时机**：第一条被接受后立即提供（Cycle 10）
- **fixture时钟**：10 ns/拍
- **背压**：无（vmeRtRdy=1）
- **注错**：无

## 关键时序（单位：Cycle，10ns时钟）

```
First accepted:        Cycle 10  (第一条四路输入被接受)
Second available:      Cycle 10  (第二条立即提供，delta: 0 cycles)
First FT pass:         Cycle 17  (第一条校验通过 ftRel=1，delta: 7 cycles)
First retired:         Cycle 21  (第一条退休)
Second retired:        Cycle 33  (第二条退休)
```

## g0p0 发射记录

```
[VME_FT_G0P0_DISPATCH] 130000 PC=0x100 tag=5 cnt=0 pass=0 blk=0  (第一条，Cycle 13)
[VME_FT_G0P0_DISPATCH] 250000 PC=0x200 tag=7 cnt=0 pass=0 blk=0  (第二条，Cycle 25)
```

**发射间隔**：250000 - 130000 = 120000 ps = 120 ns = **12 拍**（10ns时钟）

## 阻挡分析

### 阻挡时段识别

根据时序：
- **Cycle 10-12**：第二条已可用，但第一条尚未发射g0p0
  - Cycle 13：第一条g0p0发射
  - 阻挡原因：第一条自身还在处理中（从接受到发射需要3拍）

- **Cycle 13-17**：第一条已发射g0p0，第二条等待
  - Cycle 17：第一条ftRel=1（校验通过）
  - 阻挡原因：第一条在校验中（4拍校验时间）

- **Cycle 17-21**：第一条校验通过但尚未退休
  - Cycle 21：第一条退休
  - 阻挡原因：**!ftInFlight 门控**（从日志看到"Cycle 22: ftInFlight - First instruction still in-flight"）

- **Cycle 21-25**：第一条已退休，第二条准备发射
  - Cycle 25：第二条g0p0发射
  - 间隔：4拍（从第一条退休到第二条发射）

### 关键发现

**从 Cycle 17（第一条 ft_pass）到 Cycle 25（第二条 g0p0）= 8 拍**

分解：
1. **Cycle 17-21（4拍）**：第一条校验通过后等待退休
   - 阻挡者：!ftInFlight 门控（zvt_ctrl.sv:152）
   - 第一条 ftInFlight=1，阻止第二条 peCmdVld 生成

2. **Cycle 21-25（4拍）**：第一条退休后到第二条发射
   - Cycle 21：第一条退休，ftInFlight 变为 0
   - Cycle 22-24：第二条从输入到阵列的流水
   - Cycle 25：第二条 g0p0 发射

### hitRaw 状态

**重要**：测试期间未观察到 hitRaw 阻挡的直接证据。

原因分析：
- 第一条从 Cycle 13 发射到 Cycle 21 退休，持续 8 拍
- 第二条在 Cycle 25 才发射 g0p0
- 间隔 25-13=12 拍，远大于 mulbulk 流水深度
- 第一条的写操作在第二条到达阵列时已完成
- **!ftInFlight 门控已经挡住了第二条**，使得第二条到达阵列时不会触发 hitRaw

## 对比：整核 vs 模块

| 指标 | 整核程序 | 模块最小连发 | 说明 |
|------|---------|-------------|------|
| 时钟 | 1.25 ns/拍 | 10 ns/拍 | 整核更快 |
| g0p0间隔 | 12拍 | 12拍 | **相同** |
| 间隔(ns) | 15 ns | 120 ns | 时钟差异 |
| 第二条可用时机 | 操作数更新后 | 第一条接受后立即 | 模块更早 |
| 主要阻挡 | !ftInFlight | !ftInFlight | **相同** |
| hitRaw触发 | 未验证 | 未验证 | 两者都被门控挡住 |

## 结论

1. **12拍间隔来源**：
   - 第一条从接受到g0p0：~3拍
   - 第一条校验：4拍
   - !ftInFlight 门控延迟：~4拍
   - 第二条流水：~1拍
   - 总计：~12拍

2. **阻挡责任**：
   - **主要阻挡者**：!ftInFlight 门控（zvt_ctrl.sv:152）
   - 该门控阻止第二条在第一条在飞期间生成 peCmdVld
   - hitRaw 机制**未被实际触发验证**

3. **RAW 验证状态**：
   - ✅ 间隔12拍 > 6拍最小要求（满足设计规范）
   - ❌ hitRaw 阻挡**未被单独验证**（被 !ftInFlight 提前挡住）
   - ⚠️ 不能声称"RAW 门控已验证"

4. **性能开销来源**：
   - 12拍主要由单PE在飞门控（!ftInFlight）引起
   - 该门控是 M4 单条在飞模式的简化实现
   - M5 恢复指令重叠需要去除此门控，届时才能真正测试 hitRaw

## 原始日志位置

```
/tmp/min_dispatch_test.log
bazel-testlogs/tests/cocotb/vme_test/zvt_min_dispatch_test_zvt_min_dispatch_interval_test/test.log
```

## 验收结论

根据用户要求：
- ✅ 第二条尽早送入：Cycle 10（第一条接受后立即）
- ✅ 记录关键时序：接受、ft_pass、g0p0、退休
- ✅ 识别阻挡原因：!ftInFlight 门控
- ✅ 间隔≥6拍：12拍满足要求
- ❌ RAW单独验证：未触发（被门控提前挡住）

**下一步建议**：
如需单独验证 hitRaw，需要临时去除 !ftInFlight 门控，或等 M5 恢复指令重叠后再测试。
