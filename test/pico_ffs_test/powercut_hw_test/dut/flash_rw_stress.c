/*
 * Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
 *
 * SPDX-License-Identifier: BSD-3-Clause
 */

// Programs a page at a time, as ffs does, then at once reads the sector back through the uncached
// alias and reports every byte that isn't what flash should now hold: are reads after a program
// wrong? Rotates over 16 spare sectors to spread the wear.

#include <stdio.h>
#include <string.h>

#include "pico/stdlib.h"
#include "hardware/flash.h"
#include "hardware/sync.h"

#ifdef PICO_RP2040
#define FLASH_READ_BASE     XIP_NOCACHE_NOALLOC_BASE
#define AREA_OFFSET         0x1E0000u
#else
#define FLASH_READ_BASE     XIP_NOCACHE_NOALLOC_NOTRANSLATE_BASE
#define AREA_OFFSET         0x380000u
#endif
#define NUM_SECTORS         16u

static uint8_t expect[FLASH_SECTOR_SIZE];
static uint8_t page[FLASH_PAGE_SIZE];
static uint32_t rng = 1;

static uint32_t next_rand(void) {
    rng ^= rng << 13;
    rng ^= rng >> 17;
    rng ^= rng << 5;
    return rng;
}

// Returns the number of bytes that differ from expect[] (reporting the first few)
static uint32_t check_sector(uint32_t offset, const char *after, uint32_t *reported) {
    const volatile uint8_t *flash = (const volatile uint8_t *)(FLASH_READ_BASE + offset);
    uint32_t bad = 0;
    for (uint32_t i = 0; i < FLASH_SECTOR_SIZE; i++) {
        uint8_t b = flash[i];
        if (b != expect[i]) {
            uint8_t again = flash[i];
            bad++;
            if (*reported < 200) {
                (*reported)++;
                printf("BADREAD after %s: offset 0x%06lx read 0x%02x want 0x%02x reread 0x%02x\n",
                       after, (unsigned long)(offset + i), b, expect[i], again);
            }
        }
    }
    return bad;
}

//----------------------------------------------------------------------------

int main(void) {
    stdio_init_all();
    printf("\nBOOT %s rw stress: %u sectors at 0x%06x\n", PICO_BOARD, NUM_SECTORS, AREA_OFFSET);
    uint32_t sector = 0, cycles = 0, programs = 0, bad = 0, reported = 0;
    absolute_time_t next = make_timeout_time_ms(10000);
    while (true) {
        uint32_t offset = AREA_OFFSET + sector * FLASH_SECTOR_SIZE;
        uint32_t irq = save_and_disable_interrupts();
        flash_range_erase(offset, FLASH_SECTOR_SIZE);
        restore_interrupts(irq);
        memset(expect, 0xff, sizeof(expect));
        bad += check_sector(offset, "erase", &reported);
        for (uint32_t p = 0; p < FLASH_SECTOR_SIZE / FLASH_PAGE_SIZE; p++) {
            for (uint32_t i = 0; i < FLASH_PAGE_SIZE; i++) {
                page[i] = (uint8_t)next_rand();
            }
            irq = save_and_disable_interrupts();
            flash_range_program(offset + p * FLASH_PAGE_SIZE, page, FLASH_PAGE_SIZE);
            restore_interrupts(irq);
            memcpy(expect + p * FLASH_PAGE_SIZE, page, FLASH_PAGE_SIZE);
            programs++;
            bad += check_sector(offset, "program", &reported);
        }
        sector = (sector + 1) % NUM_SECTORS;
        cycles++;
        if (absolute_time_diff_us(next, get_absolute_time()) >= 0) {
            printf("STATS %lu erases, %lu programs, %lu bad bytes\n", (unsigned long)cycles,
                   (unsigned long)programs, (unsigned long)bad);
            next = make_timeout_time_ms(10000);
        }
    }
}
