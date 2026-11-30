# RTL: one emitted VmeCoreMiniAxi.sv; the FT config only changes the defines.
set TOP_LEVEL VmeCoreMiniAxi
if {![analyze -f sverilog -define $RTL_DEFINES $RTL_FILE]} {
    error "RTL analysis failed"
}
redirect -file ./rpt/elaborate.log {
    set elaborated [elaborate $TOP_LEVEL]
}
if {!$elaborated} {
    error "Elaboration of $TOP_LEVEL failed"
}
current_design $TOP_LEVEL
if {![link]} {
    error "Link of $TOP_LEVEL failed"
}
uniquify
set_fix_multiple_port_nets -all -buffer_constants
check_design > ./rpt/check_design.log
