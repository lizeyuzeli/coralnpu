# DC flow for one config. Run from the run directory (run_dc.sh sets it up):
#   FT_CONFIG    base | ftprod
#   RTL_FILE     emitted VmeCoreMiniAxi.sv
#   RTL_DEFINES  analyze defines for this config
if {[catch {
    set more off
    set FT_CONFIG   $::env(FT_CONFIG)
    set RTL_FILE    $::env(RTL_FILE)
    set RTL_DEFINES $::env(RTL_DEFINES)
    set SCRIPTS     $::env(SCRIPTS)
    source $SCRIPTS/setup.tcl
    file mkdir ./rpt ./out ./work
    if {![set_svf ./out/VmeCoreMiniAxi.svf]} {
        error "Cannot open the Formality SVF"
    }

    echo "*** Reading design ($FT_CONFIG): $RTL_DEFINES ***"
    source $SCRIPTS/read_rtl.tcl
    source $SCRIPTS/export_fi.tcl
    write_fi_hierarchy ./rpt/rtl_hierarchy.tsv
    check_fi_partitions "before compile"
    if {[info exists ::env(ELAB_ONLY)] && $::env(ELAB_ONLY) eq "1"} {
        report_reference -hierarchy > ./rpt/reference_elab.rpt
        echo "*** ELAB_ONLY: analyze, elaborate, link and hierarchy check passed ***"
        exit 0
    }

    echo "*** Constraining design ***"
    source -echo -v $SCRIPTS/constraints.tcl > ./rpt/constraints.log
    check_timing > ./rpt/check_timing_pre.rpt

    # Normal compile, hierarchy kept for the fault domains. No dont_touch or
    # register-merging overrides here: M3 checks the netlist for merged FT
    # storage first.
    if {![compile_ultra -no_autoungroup]} {
        error "compile_ultra -no_autoungroup failed"
    }

    source $SCRIPTS/report.tcl
} message]} {
    puts stderr "FI synthesis failed: $message"
    exit 1
}
exit 0
