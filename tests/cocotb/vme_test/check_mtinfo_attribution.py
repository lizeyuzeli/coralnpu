#!/usr/bin/env python3
"""验证 mtInfo 归属：每次退休消费的 4 份记录必须属于同一条指令的成功尝试"""

import sys
import re
from collections import defaultdict

def parse_log(log_file):
    """解析日志，提取关键事件"""
    events = []

    with open(log_file, 'r') as f:
        for line in f:
            # mtInfo push
            m = re.search(r'\[VME_MTINFO_PUSH\] (\d+) blk=(\d+) PC=(0x[0-9a-f]+)', line)
            if m:
                events.append({
                    'type': 'mtinfo_push',
                    'time': int(m.group(1)),
                    'block': int(m.group(2)),
                    'pc': m.group(3)
                })

            # 退休握手
            m = re.search(r'\[VME_RT_HANDSHAKE\] (\d+) PC=(0x[0-9a-f]+) rob_tag=(\d+)', line)
            if m:
                events.append({
                    'type': 'retire',
                    'time': int(m.group(1)),
                    'pc': m.group(2),
                    'rob_tag': int(m.group(3))
                })

            # mtInfo clear + 检查此时的 vmeRtVld 状态
            if '[VME_FT_MTINFO_CLEAR]' in line:
                m = re.search(r'\[VME_FT_MTINFO_CLEAR\] (\d+)', line)
                if m:
                    events.append({
                        'type': 'mtinfo_clear',
                        'time': int(m.group(1))
                    })

            # VME_RT_STATE：检查退休就绪状态（在 clear 时刻）
            m = re.search(r'\[VME_RT_STATE\] (\d+) vmeRtCmdVldD1=1 PC=(0x[0-9a-f]+) tag=(\d+) mtVld=([01]{4}) vmeRtVld=([01])', line)
            if m:
                events.append({
                    'type': 'rt_state',
                    'time': int(m.group(1)),
                    'pc': m.group(2),
                    'tag': int(m.group(3)),
                    'mtVld': m.group(4),
                    'vmeRtVld': int(m.group(5))
                })

    return events

def check_mtinfo_attribution(events):
    """检查 mtInfo 归属的完整性"""
    errors = []
    mtinfo_queue = {0: [], 1: [], 2: [], 3: []}
    retire_count = defaultdict(int)
    pending_clear_check = None  # 记录 clear 时刻，用于检查相邻的 rt_state

    for i, event in enumerate(events):
        if event['type'] == 'mtinfo_push':
            blk = event['block']
            pc = event['pc']
            mtinfo_queue[blk].append({'pc': pc, 'time': event['time']})

        elif event['type'] == 'mtinfo_clear':
            pending_clear_check = event['time']
            # 清空队列
            for blk in range(4):
                mtinfo_queue[blk].clear()

        elif event['type'] == 'rt_state':
            # 如果这是 clear 时刻的 rt_state，检查是否有准备退休但被误删的指令
            if pending_clear_check is not None and event['time'] == pending_clear_check:
                if event['vmeRtVld'] == 1 and event['mtVld'] == '1111':
                    # 此时有指令准备退休（vmeRtVld=1, mtVld=1111），但 clear 会删除它的 mtInfo
                    errors.append(
                        f"时间 {event['time']} ps: mtInfo clear 误删准备退休的指令 "
                        f"PC={event['pc']} tag={event['tag']}（vmeRtVld=1, mtVld=1111）"
                    )
            # 重置pending状态（只检查同一时刻的第一个rt_state）
            if pending_clear_check is not None and event['time'] > pending_clear_check:
                pending_clear_check = None

        elif event['type'] == 'retire':
            # 检查队列是否有足够的 mtInfo
            if any(len(mtinfo_queue[blk]) == 0 for blk in range(4)):
                errors.append(
                    f"时间 {event['time']} ps: 退休 PC={event['pc']} (tag={event['rob_tag']}) 时，"
                    f"某些 block 的 mtInfo 队列为空"
                )
                continue

            # 检查 PC 匹配
            pcs = [mtinfo_queue[blk][0]['pc'] for blk in range(4)]
            retire_pc = event['pc']

            mismatches = []
            for blk in range(4):
                blk_pc = pcs[blk]
                if blk_pc != retire_pc and blk_pc != '0x0':
                    mismatches.append(f"blk={blk} expect={retire_pc} got={blk_pc}")

            if mismatches:
                errors.append(
                    f"时间 {event['time']} ps: 退休 PC={retire_pc} (tag={event['rob_tag']}) 时，"
                    f"mtInfo PC 不匹配: {', '.join(mismatches)}"
                )

            # 消费 mtInfo 并记录退休
            for blk in range(4):
                if mtinfo_queue[blk]:
                    mtinfo_queue[blk].pop(0)

            retire_count[retire_pc] += 1

    # 检查残留
    for blk in range(4):
        if mtinfo_queue[blk]:
            errors.append(
                f"结束时 blk={blk} 有 {len(mtinfo_queue[blk])} 个未消费的 mtInfo: "
                f"{[item['pc'] for item in mtinfo_queue[blk]]}"
            )

    # 检查是否有退休事件
    if not retire_count:
        errors.append("日志中没有任何退休事件")

    return errors, retire_count

def main():
    if len(sys.argv) != 2:
        print("用法: python3 check_mtinfo_attribution.py <log_file>")
        sys.exit(1)

    log_file = sys.argv[1]

    try:
        events = parse_log(log_file)
    except FileNotFoundError:
        print(f"❌ 文件不存在: {log_file}")
        sys.exit(1)
    except Exception as e:
        print(f"❌ 解析日志失败: {e}")
        sys.exit(1)

    errors, retire_count = check_mtinfo_attribution(events)

    if errors:
        print(f"❌ mtInfo 归属检查失败（{log_file}）：")
        for err in errors:
            print(f"  {err}")
        print(f"\n退休统计：")
        for pc, count in sorted(retire_count.items()):
            print(f"  PC={pc}: {count} 次")
        sys.exit(1)
    else:
        print(f"✅ mtInfo 归属检查通过（{log_file}）")
        print(f"退休统计：")
        for pc, count in sorted(retire_count.items()):
            print(f"  PC={pc}: {count} 次")
        sys.exit(0)

if __name__ == '__main__':
    main()
