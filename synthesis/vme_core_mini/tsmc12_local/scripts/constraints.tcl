# 1 GHz on the AXI clock. Timing is reported for reference only: the
# netlists are for zero-delay fault-injection simulation.
create_clock -name clk -period 1.0 [get_ports io_aclk]
set_max_area 0
