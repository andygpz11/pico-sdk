/*
 * Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
 *
 * SPDX-License-Identifier: BSD-3-Clause
 */

// Reads the same flash over and over through the uncached alias (as ffs does on RP2350) and
// reports every byte that differs from a reference copy: are flash reads ever wrong?

#include <stdio.h>
#include <string.h>

#include "pico/stdlib.h"
#include "hardware/uart.h"

#ifdef PICO_RP2040
#define FLASH_READ_BASE     XIP_NOCACHE_NOALLOC_BASE
#else
#define FLASH_READ_BASE     XIP_NOCACHE_NOALLOC_NOTRANSLATE_BASE
#endif

// Default: the firmware itself (varied, non-0xff data); CMake can choose another region
#ifndef REGION_OFFSET
#define REGION_OFFSET   0x2000u
#endif
#ifndef REGION_SIZE
#define REGION_SIZE     0x10000u
#endif
#define MAX_TALLIES     16

static uint8_t ref[REGION_SIZE];

// Bad reads per offset, so one flickering byte can't hide the others
static struct {
    uint32_t offset;
    uint32_t count;
} tally[MAX_TALLIES];
static uint32_t num_tallies;

static void count_bad_read(uint32_t offset) {
    for (uint32_t t = 0; t < num_tallies; t++) {
        if (tally[t].offset == offset) {
            tally[t].count++;
            return;
        }
    }
    if (num_tallies < MAX_TALLIES) {
        tally[num_tallies].offset = offset;
        tally[num_tallies].count = 1;
        num_tallies++;
    }
}

//----------------------------------------------------------------------------

int main(void) {
    stdio_init_all();
    printf("\nBOOT %s read stress: 0x%06x+0x%x, uncached\n", PICO_BOARD, REGION_OFFSET, REGION_SIZE);
    const volatile uint8_t *flash = (const volatile uint8_t *)(FLASH_READ_BASE + REGION_OFFSET);
    for (uint32_t i = 0; i < REGION_SIZE; i++) {
        ref[i] = flash[i];
    }
    uint64_t bytes = 0;
    uint32_t errors = 0;
    absolute_time_t next = make_timeout_time_ms(10000);
    while (true) {
        for (uint32_t i = 0; i < REGION_SIZE; i++) {
            uint8_t b = flash[i];
            if (b != ref[i]) {
                uint8_t again = flash[i];
                errors++;
                count_bad_read(REGION_OFFSET + i);
                if (errors <= 200) {
                    printf("BADREAD offset 0x%06lx read 0x%02x ref 0x%02x reread 0x%02x\n",
                           (unsigned long)(REGION_OFFSET + i), b, ref[i], again);
                }
            }
        }
        bytes += REGION_SIZE;
        if (absolute_time_diff_us(next, get_absolute_time()) >= 0) {
            printf("STATS %llu MB read, %lu bad reads\n", (unsigned long long)(bytes >> 20), (unsigned long)errors);
            for (uint32_t t = 0; t < num_tallies; t++) {
                printf("  TALLY 0x%06lx ref 0x%02x: %lu bad\n", (unsigned long)tally[t].offset,
                       ref[tally[t].offset - REGION_OFFSET], (unsigned long)tally[t].count);
            }
            next = make_timeout_time_ms(10000);
        }
    }
}
