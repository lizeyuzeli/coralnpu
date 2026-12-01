# FI exports (adapted from the pre-FT project VmeCoreMiniAxi_fi):
#   write_fi_hierarchy   every hierarchical instance and its module
#   write_fi_candidates  every output pin of every mapped leaf cell, with
#                        cell area and class (sequential / combinational /
#                        nonstandard = SRAM etc.), the fault-list universe
#   check_fi_partitions  the hierarchies the fault domains are cut from exist
proc check_fi_partitions {stage} {
    set backend core/rvvCore/rvvCoreWrapper/core/backend
    set missing {}
    set relatives {
        u_dispatch u_rob u_vrf u_lsu_rs vme
        vme/zvtCtrl vme/zvtMt vme/zvtPeArray
        vme/u_vmelsu_rs vme/u_vmelsures_rs
    }
    # production FT: the FT units must survive as their own hierarchy
    if {$::FT_CONFIG eq "ftprod"} {
        lappend relatives u_zvt_rs vme/u_zvt_ft u_ft
    }
    foreach relative $relatives {
        set path $backend/$relative
        set cell [get_cells -quiet -exact -filter {is_hierarchical == true} [list $path]]
        if {[sizeof_collection $cell] != 1} {
            lappend missing $path
        }
    }
    if {[llength $missing] > 0} {
        error "Missing FI hierarchy $stage: [join $missing {, }]"
    }
}

proc write_fi_hierarchy {path} {
    set cells [get_cells -hierarchical -filter {is_hierarchical == true}]
    set output [open $path w]
    puts $output "instance_path\treference"
    foreach instance [get_attribute $cells full_name] reference [get_attribute $cells ref_name] {
        puts $output "$instance\t$reference"
    }
    close $output
}

proc write_fi_candidates {path target_library} {
    set standard_cells [dict create]
    foreach db $target_library {
        set library [file rootname [file tail $db]]
        foreach name [get_object_name [get_lib_cells -quiet $library/*]] {
            dict set standard_cells [lindex [split $name /] end] 1
        }
    }
    if {[dict size $standard_cells] == 0} {
        error "No standard cells found in target library $target_library"
    }

    set registers [dict create]
    foreach name [get_attribute [all_registers -cells] full_name] {
        dict set registers $name 1
    }

    set leaves [get_cells -hierarchical -filter {is_hierarchical == false}]
    set count [sizeof_collection $leaves]
    set stage_path $path.tmp
    set output [open $stage_path w]
    puts $output "pin_path\tcell_path\tparent_module_path\treference\tcell_area\tcell_class"
    set written 0

    # Bound the size of each pin query and the temporary Tcl attribute lists.
    set batch_size 4096
    for {set first 0} {$first < $count} {incr first $batch_size} {
        set last [expr {min($first + $batch_size - 1, $count - 1)}]
        set batch [index_collection $leaves $first $last]
        set metadata [dict create]
        foreach instance [get_attribute $batch full_name] \
                reference [get_attribute $batch ref_name] \
                area [get_attribute $batch area -return_null_values] {
            if {![dict exists $standard_cells $reference]} {
                set class nonstandard
            } elseif {[dict exists $registers $instance]} {
                set class sequential
            } else {
                set class combinational
            }
            set parent [string range $instance 0 [expr {[string last / $instance] - 1}]]
            dict set metadata $instance "$instance\t$parent\t$reference\t$area\t$class"
        }

        set pins [get_pins -quiet -of_objects $batch -filter {direction == out}]
        if {[sizeof_collection $pins] == 0} {
            continue
        }
        foreach pin [get_attribute $pins full_name] {
            set instance [string range $pin 0 [expr {[string last / $pin] - 1}]]
            puts $output "$pin\t[dict get $metadata $instance]"
            incr written
        }
    }
    close $output
    if {$written == 0} {
        error "No mapped output pins found"
    }
    file rename -force $stage_path $path
    puts "Exported $written output pins from $count mapped leaf cells to $path"
}
