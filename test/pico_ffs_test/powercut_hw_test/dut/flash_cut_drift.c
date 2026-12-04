/*
 * Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
 *
 * SPDX-License-Identifier: BSD-3-Clause
 */

// Does a power cut during an erase or program leave cells that read 1 but later read 0? At each
// boot, checks 16 spare sectors for bits that change between reads, programs every page that looks
// erased (as ffs would) and watches it for drift; then erases and programs until the power is cut.

#include <stdio.h>
#include <string.h>

#include "pico/stdlib.h"
#include "hardware/flash.h"
#include "hardware/sync.h"
#include "hardware/uart.h"

#ifdef PICO_RP2040
#define FLASH_READ_BASE     XIP_NOCACHE_NOALLOC_BASE
#define AREA_OFFSET         0x1D0000u
#else
#define FLASH_READ_BASE     XIP_NOCACHE_NOALLOC_NOTRANSLATE_BASE
#define AREA_OFFSET         0x390000u
#endif
#define NUM_SECTORS         16u
#define AREA_SIZE           (NUM_SECTORS * FLASH_SECTOR_SIZE)
#define NUM_PAGES           (AREA_SIZE / FLASH_PAGE_SIZE)
#define SCAN_PASSES         20
#define WATCH_READS         50
#define MAX_REPORTS         50

static uint8_t ref[AREA_SIZE];
static uint8_t page[FLASH_PAGE_SIZE];
static int reports;

static const volatile uint8_t *area(void) {
    return (const volatile uint8_t *)(FLASH_READ_BASE + AREA_OFFSET);
}

static void flush_uart(void) {
    fflush(stdout);
    uart_tx_wait_blocking(uart_default);
}

// The pattern for a page: varies with the page and the boot, so it isn't what was there before
static void make_page(uint32_t p, uint32_t salt) {
    uint32_t x = (p + 1) * 2654435761u ^ salt;
    for (uint32_t i = 0; i < FLASH_PAGE_SIZE; i++) {
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
        page[i] = (uint8_t)x;
    }
}

static void program_page(uint32_t p) {
    printf("FP %06lx\n", (unsigned long)(AREA_OFFSET + p * FLASH_PAGE_SIZE));
    flush_uart();
    uint32_t irq = save_and_disable_interrupts();
    flash_range_program(AREA_OFFSET + p * FLASH_PAGE_SIZE, page, FLASH_PAGE_SIZE);
    restore_interrupts(irq);
    printf("FD\n");
}

static void erase_sector(uint32_t s) {
    printf("FE %06lx\n", (unsigned long)(AREA_OFFSET + s * FLASH_SECTOR_SIZE));
    flush_uart();
    uint32_t irq = save_and_disable_interrupts();
    flash_range_erase(AREA_OFFSET + s * FLASH_SECTOR_SIZE, FLASH_SECTOR_SIZE);
    restore_interrupts(irq);
    printf("FD\n");
}

static void report(const char *what, uint32_t i, uint8_t got, uint8_t want, int read_no) {
    if (reports++ < MAX_REPORTS) {
        printf("%s offset 0x%06lx read 0x%02x want 0x%02x on read %d\n", what,
               (unsigned long)(AREA_OFFSET + i), got, want, read_no);
    }
}

// Bits that read differently from one pass to the next, with nothing written
static uint32_t scan_for_flicker(void) {
    uint32_t bad = 0;
    for (uint32_t i = 0; i < AREA_SIZE; i++) {
        ref[i] = area()[i];
    }
    for (int pass = 1; pass < SCAN_PASSES; pass++) {
        for (uint32_t i = 0; i < AREA_SIZE; i++) {
            uint8_t b = area()[i];
            if (b != ref[i]) {
                bad++;
                report("FLICKER", i, b, ref[i], pass);
            }
        }
    }
    return bad;
}

static bool page_looks_erased(uint32_t p) {
    for (uint32_t i = 0; i < FLASH_PAGE_SIZE; i++) {
        if (ref[p * FLASH_PAGE_SIZE + i] != 0xff) {
            return false;
        }
    }
    return true;
}

// Programs every page that reads erased, as ffs would, and checks it stays as programmed
static uint32_t program_and_watch(uint32_t salt, uint32_t *tested) {
    uint32_t bad = 0;
    for (uint32_t p = 0; p < NUM_PAGES; p++) {
        if (!page_looks_erased(p)) {
            continue;
        }
        make_page(p, salt);
        program_page(p);
        (*tested)++;
        const volatile uint8_t *f = area() + p * FLASH_PAGE_SIZE;
        for (int r = 0; r < WATCH_READS; r++) {
            for (uint32_t i = 0; i < FLASH_PAGE_SIZE; i++) {
                if (f[i] != page[i]) {
                    bad++;
                    report(r == 0 ? "BADPROG" : "DRIFT", p * FLASH_PAGE_SIZE + i, f[i], page[i], r);
                }
            }
        }
    }
    return bad;
}

//----------------------------------------------------------------------------

int main(void) {
    stdio_init_all();
    printf("\nBOOT %s cut-drift: %u sectors at 0x%06x\n", PICO_BOARD, NUM_SECTORS, AREA_OFFSET);
    flush_uart();

    uint32_t flicker = scan_for_flicker();
    uint32_t salt = (uint32_t)time_us_64() * 2246822519u ^ ref[0] ^ (ref[AREA_SIZE / 2] << 8);
    uint32_t tested = 0;
    uint32_t drift = program_and_watch(salt, &tested);
    // After the watch, a last look at the whole area for anything that moved since
    uint32_t late = 0;
    for (uint32_t p = 0; p < NUM_PAGES; p++) {
        if (page_looks_erased(p)) {
            make_page(p, salt);
            for (uint32_t i = 0; i < FLASH_PAGE_SIZE; i++) {
                uint8_t b = area()[p * FLASH_PAGE_SIZE + i];
                if (b != page[i]) {
                    late++;
                    report("LATEDRIFT", p * FLASH_PAGE_SIZE + i, b, page[i], 0);
                }
            }
        }
    }
    printf("SCAN flicker %lu, erased-looking pages programmed %lu, bad at once or drifted %lu, drifted later %lu\n",
           (unsigned long)flicker, (unsigned long)tested, (unsigned long)drift, (unsigned long)late);
    printf("WORK\n");
    flush_uart();

    // Erase and program until the power is cut
    uint32_t s = salt % NUM_SECTORS;
    while (true) {
        erase_sector(s);
        for (uint32_t p = 0; p < FLASH_SECTOR_SIZE / FLASH_PAGE_SIZE; p++) {
            uint32_t pg = s * (FLASH_SECTOR_SIZE / FLASH_PAGE_SIZE) + p;
            make_page(pg, salt ^ 0x5a5a5a5a);
            program_page(pg);
        }
        s = (s + 1) % NUM_SECTORS;
    }
}
