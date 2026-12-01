# Local TSMC12 libraries for the 06 FI netlists (not a signoff flow).
# One corner for standard cells and SRAMs: ffgnp 0.88 V 0 C, the only corner
# with a ready .db for both (also the corner of the 04 area numbers).
set CORNER         ffgnp0p88v0c
set STD_DB_DIR     /home/tools/tech_lib/tsmc12/std/tcbn12ffcllbwp6t16p96cpd_120a/TSMCHOME/digital/Front_End/timing_power_noise/NLDM/tcbn12ffcllbwp6t16p96cpd_120a
set SRAM_ROOT      /home/tools/tech_lib/tsmc12/mc/tsn12ffcllspsram_20131200_130b
set SRAM_MACROS    {ts1n12ffcllulvta512x128m2swbsho ts1n12ffcllulvta2048x128m4swbsho ts1n12ffcllulvta4096x128m4swbsho}
set DW_LIB         /home/tools/synopsys/2024/syn/W-2024.09-SP1/libraries/syn

set sram_dirs {}
set sram_dbs  {}
foreach m $SRAM_MACROS {
    lappend sram_dirs $SRAM_ROOT/${m}_130b/NLDM
    lappend sram_dbs  ${m}_130b_${CORNER}.db
}

set search_path       [concat $search_path $STD_DB_DIR $DW_LIB $sram_dirs]
set target_library    "tcbn12ffcllbwp6t16p96cpd${CORNER}.db"
set synthetic_library "standard.sldb dw_foundation.sldb"
set link_library      [concat * $target_library $synthetic_library $sram_dbs]

set verilogout_show_unconnected_pins
set enable_recovery_removal_arcs true
suppress_message [list VER-130 VER-129 VER-318 VER-936 ELAB-311]

define_design_lib WORK -path ./work
