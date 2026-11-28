#!/bin/bash
# 运行测试并自动执行归属检查

set -e

# 运行测试
"$@"

# 获取测试日志位置
TEST_LOG="${TEST_UNDECLARED_OUTPUTS_DIR}/test.log"
if [ ! -f "$TEST_LOG" ]; then
    # 尝试从标准位置
    TEST_LOG="test.log"
fi

# 运行归属检查
if [ -f "$TEST_LOG" ]; then
    echo "=== Running mtInfo attribution check ==="
    python3 "$(dirname "$0")/check_mtinfo_attribution.py" "$TEST_LOG"
else
    echo "Warning: Test log not found at $TEST_LOG"
fi
