# ffs power-cut rig: firmware for the boards under test.
# Configure once per board: cmake -B build-pico -DPICO_BOARD=pico, and -B build-pico2 -DPICO_BOARD=pico2
cmake_minimum_required(VERSION 3.13)

include(pico_sdk_import.cmake)
project(ffs_power_rig C CXX ASM)
pico_sdk_init()

# Where the 8 KB ffs area goes; move it to fresh sectors for long soaks (README: wear ledger)
if (PICO_RP2040)
    set(RIG_FFS_OFFSET 0x1FE000 CACHE STRING "Flash offset of the ffs area")
else()
    set(RIG_FFS_OFFSET 0x200000 CACHE STRING "Flash offset of the ffs area")
endif()
# Pause after each operation: fewer erases per hour, so a long soak doesn't wear the flash out
set(RIG_OP_DELAY_MS 0 CACHE STRING "Pause in ms after each ffs operation")
math(EXPR RIG_FFS_END "${RIG_FFS_OFFSET} + 0x2000" OUTPUT_FORMAT HEXADECIMAL)
math(EXPR RIG_FFS_START_K "${RIG_FFS_OFFSET} / 1024")
message(STATUS "ffs rig: ffs area ${RIG_FFS_OFFSET}-${RIG_FFS_END}, ${RIG_OP_DELAY_MS} ms pause per operation")

# Build ffs from a copy of its sources (e.g. commits not yet in the SDK clone) instead of the SDK's pico_ffs
set(RIG_FFS_SRC_DIR "" CACHE PATH "ffs sources to build in place of the SDK's pico_ffs; empty for the SDK's")

function(rig_dut name)
    add_executable(${name} dut/ffs_rig_dut.c)
    if (RIG_FFS_SRC_DIR)
        target_sources(${name} PRIVATE ${RIG_FFS_SRC_DIR}/ffs.c ${RIG_FFS_SRC_DIR}/ffs_internal.c)
        target_include_directories(${name} PRIVATE ${RIG_FFS_SRC_DIR} ${RIG_FFS_SRC_DIR}/include)
        target_link_libraries(${name} pico_stdlib pico_rand boot_picobin_headers hardware_flash pico_bootrom pico_flash)
    else()
        target_link_libraries(${name} pico_stdlib pico_ffs pico_rand)
    endif()
    target_compile_definitions(${name} PRIVATE RIG_FFS_OFFSET=${RIG_FFS_OFFSET}u RIG_OP_DELAY_MS=${RIG_OP_DELAY_MS}u)
    if (PICO_RP2040)
        target_compile_definitions(${name} PRIVATE
            FFS_RP2040_FLASH_START_OFFSET=${RIG_FFS_OFFSET} FFS_RP2040_FLASH_END_OFFSET=${RIG_FFS_END})
    endif()
    # Check every flash program and erase (see the wrappers in dut/ffs_rig_dut.c)
    target_link_options(${name} PRIVATE -Wl,--wrap=flash_range_program -Wl,--wrap=flash_range_erase)
    # Output only on the UART, so it reaches the Debug Probe while USB is unplugged
    pico_enable_stdio_uart(${name} 1)
    pico_enable_stdio_usb(${name} 0)
    pico_add_extra_outputs(${name})
endfunction()

rig_dut(ffs_rig_dut)
# Self-test of the rig's failure report: fakes a read-back error after 300 operations
rig_dut(ffs_rig_dut_selftest)
target_compile_definitions(ffs_rig_dut_selftest PRIVATE RIG_SELF_TEST=1)

# Are flash reads ever wrong? Reads the same flash over and over, without ffs
add_executable(flash_read_stress dut/flash_read_stress.c)
target_link_libraries(flash_read_stress pico_stdlib)
pico_enable_stdio_uart(flash_read_stress 1)
pico_enable_stdio_usb(flash_read_stress 0)
pico_add_extra_outputs(flash_read_stress)
# The same, over the ffs area (RIG_FFS_OFFSET), to look for weak cells left in it
add_executable(flash_read_stress_ffs dut/flash_read_stress.c)
target_link_libraries(flash_read_stress_ffs pico_stdlib)
target_compile_definitions(flash_read_stress_ffs PRIVATE REGION_OFFSET=${RIG_FFS_OFFSET} REGION_SIZE=0x2000u)
pico_enable_stdio_uart(flash_read_stress_ffs 1)
pico_enable_stdio_usb(flash_read_stress_ffs 0)
pico_add_extra_outputs(flash_read_stress_ffs)

# Are reads straight after a program or erase ever wrong? (programs spare sectors, see the source)
add_executable(flash_rw_stress dut/flash_rw_stress.c)
target_link_libraries(flash_rw_stress pico_stdlib hardware_flash)
pico_enable_stdio_uart(flash_rw_stress 1)
pico_enable_stdio_usb(flash_rw_stress 0)
pico_add_extra_outputs(flash_rw_stress)

# Do power cuts during erases and programs leave cells that drift? (see the source; host: cut_drift.py)
add_executable(flash_cut_drift dut/flash_cut_drift.c)
target_link_libraries(flash_cut_drift pico_stdlib hardware_flash)
pico_enable_stdio_uart(flash_cut_drift 1)
pico_enable_stdio_usb(flash_cut_drift 0)
pico_add_extra_outputs(flash_cut_drift)

# RP2350 finds the ffs area through the partition table
if (NOT PICO_RP2040)
    configure_file(dut_pt.json.in ${CMAKE_CURRENT_BINARY_DIR}/dut_pt.json @ONLY)
    pico_create_partition_table_uf2(ffs_rig_pt ${CMAKE_CURRENT_BINARY_DIR}/dut_pt.json)
endif()

# Chunk-swap timing (dut/ffs_swap_timing.c), built against two copies of the ffs sources
set(RIG_FFS_OLD_DIR "${PICO_SDK_PATH}/src/rp2_common/pico_ffs" CACHE PATH "ffs sources for ffs_timing_old")
set(RIG_FFS_NEW_DIR "" CACHE PATH "ffs sources for ffs_timing_new; empty to skip both timing builds")
function(rig_timing name ffs_dir)
    add_executable(${name} dut/ffs_swap_timing.c ${ffs_dir}/ffs.c ${ffs_dir}/ffs_internal.c)
    target_include_directories(${name} PRIVATE ${ffs_dir} ${ffs_dir}/include)
    target_link_libraries(${name} pico_stdlib boot_picobin_headers hardware_flash pico_bootrom pico_flash)
    target_compile_definitions(${name} PRIVATE FFS_VARIANT="${name}")
    if (PICO_RP2040)
        target_compile_definitions(${name} PRIVATE
            FFS_RP2040_FLASH_START_OFFSET=${RIG_FFS_OFFSET} FFS_RP2040_FLASH_END_OFFSET=${RIG_FFS_END})
    endif()
    target_link_options(${name} PRIVATE -Wl,--wrap=flash_range_erase)
    pico_enable_stdio_uart(${name} 1)
    pico_enable_stdio_usb(${name} 0)
    pico_add_extra_outputs(${name})
endfunction()
if (RIG_FFS_NEW_DIR)
    rig_timing(ffs_timing_old ${RIG_FFS_OLD_DIR})
    rig_timing(ffs_timing_new ${RIG_FFS_NEW_DIR})
    rig_timing(ffs_timing_spread ${RIG_FFS_NEW_DIR})
    target_compile_definitions(ffs_timing_spread PRIVATE ID_STRIDE=5)
endif()
