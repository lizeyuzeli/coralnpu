set_app_var verilogout_no_tri true
file delete -force ./rpt/change_names.log
if {![change_names -rules verilog -hierarchy -log_changes ./rpt/change_names.log]} {
    error "Verilog name conversion failed"
}
set_svf -off

if {![write -f ddc -hier -output ./out/${TOP_LEVEL}_mapped.ddc]} {
    error "Mapped DDC export failed"
}
if {![write -f verilog -hier -output ./out/${TOP_LEVEL}_mapped.v]} {
    error "Mapped Verilog export failed"
}
write_sdc ./out/${TOP_LEVEL}.sdc
write_sdf ./out/${TOP_LEVEL}.sdf

report_constraint -all_violator > ./rpt/con_violate.rpt
report_timing -nworst 10 -max_paths 10 > ./rpt/timing.rpt
report_area > ./rpt/area.rpt
report_area -hierarchy > ./rpt/area_hierarchy.rpt
report_power > ./rpt/power.rpt
report_reference -hierarchy > ./rpt/reference.rpt
check_design > ./rpt/check_design_post.rpt
check_timing > ./rpt/check_timing_post.rpt
report_qor > ./rpt/qor_post.rpt

write_fi_hierarchy ./rpt/mapped_hierarchy.tsv
check_fi_partitions "after Verilog renaming"
write_fi_candidates ./out/${TOP_LEVEL}_fi_candidates.tsv $target_library
