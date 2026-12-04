/*
 * Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
 *
 * SPDX-License-Identifier: BSD-3-Clause
 */

// Board under test for the ffs power-cut rig: an endless ffs workload, reported over UART so
// the host can check every file after each power cut (see ../README.md)

#include <stdio.h>
#include <string.h>

#include "pico/stdlib.h"
#include "pico/ffs.h"
#include "pico/rand.h"
#include "hardware/flash.h"
#include "hardware/uart.h"

#ifdef PICO_RP2040
#define FLASH_READ_BASE     XIP_NOCACHE_NOALLOC_BASE
#else
#define FLASH_READ_BASE     XIP_NOCACHE_NOALLOC_NOTRANSLATE_BASE
#endif

// The ffs area, set by CMake (RIG_FFS_OFFSET); on RP2350 also through the partition table
#define FFS_AREA_OFFSET     RIG_FFS_OFFSET
#define FFS_AREA_SIZE       0x2000
#define FFS_AREA_READ_ADDR  (FLASH_READ_BASE + FFS_AREA_OFFSET)

#define NUM_FILES       4
#define MAX_LEN         700
#define CONTENT_MAGIC   0x5a

static const uint8_t file_ids[NUM_FILES] = { 0x20, 0x21, 0x22, 0x23 };
static uint8_t buf[MAX_LEN];

// The first flash operation that didn't take, found by the wrappers below
static struct {
    bool     found;
    bool     erase;
    bool     too_big;   ///< a program too big for the wrapper to check
    uint32_t offset;
    uint8_t  read, wanted;
} flash_fault;

// Make the line reach the host before carrying on, so a power cut can't swallow it
static void flush_uart(void) {
    fflush(stdout);
    uart_tx_wait_blocking(uart_default);
}

void __real_flash_range_program(uint32_t flash_offs, const uint8_t *data, size_t count);
void __real_flash_range_erase(uint32_t flash_offs, size_t count);

static uint8_t pre_program[FFS_AREA_SIZE];

// Linked in place of the SDK's (-Wl,--wrap): FP/FD tell the host what a cut interrupted.
// Afterwards flash must read exactly (before & data), or the program went wrong.
void __wrap_flash_range_program(uint32_t flash_offs, const uint8_t *data, size_t count) {
    const uint8_t *flash = (const uint8_t *)(FLASH_READ_BASE + flash_offs);
    if (count > sizeof(pre_program)) {
        flash_fault = (typeof(flash_fault)){ true, false, true, flash_offs, 0, 0 };
        __real_flash_range_program(flash_offs, data, count);
        return;
    }
    memcpy(pre_program, flash, count);
    printf("FP %06lx\n", (unsigned long)flash_offs);
    flush_uart();
    __real_flash_range_program(flash_offs, data, count);
    printf("FD\n");
    for (size_t i = 0; i < count && !flash_fault.found; i++) {
        uint8_t wanted = pre_program[i] & data[i];
        if (flash[i] != wanted) {
            flash_fault = (typeof(flash_fault)){ true, false, false, flash_offs + (uint32_t)i, flash[i], wanted };
        }
    }
}

// As above: FE/FD around the erase, then every byte must read 0xff
void __wrap_flash_range_erase(uint32_t flash_offs, size_t count) {
    printf("FE %06lx\n", (unsigned long)flash_offs);
    flush_uart();
    __real_flash_range_erase(flash_offs, count);
    printf("FD\n");
    const uint8_t *flash = (const uint8_t *)(FLASH_READ_BASE + flash_offs);
    for (size_t i = 0; i < count && !flash_fault.found; i++) {
        if (flash[i] != 0xff) {
            flash_fault = (typeof(flash_fault)){ true, true, false, flash_offs + (uint32_t)i, flash[i], 0xff };
        }
    }
}

// Content: seq (4 bytes), len (2), id, magic, then bytes derived from them
static void make_content(uint8_t *p, uint8_t id, uint32_t seq, uint16_t len) {
    uint32_t x = seq * 2654435761u ^ id ^ ((uint32_t)len << 16);
    for (uint16_t i = 0; i < len; i++) {
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
        p[i] = (uint8_t)x;
    }
    if (len >= 8) {
        memcpy(p, &seq, 4);
        memcpy(p + 4, &len, 2);
        p[6] = id;
        p[7] = CONTENT_MAGIC;
    }
}

// Returns the sequence number the file's content was made with, or -1 if it is not one of ours
static int64_t check_content(uint8_t id, const char *data, int len) {
    uint32_t seq;
    uint16_t stored_len;
    if (len < 8 || len > MAX_LEN || (uint8_t)data[6] != id || (uint8_t)data[7] != CONTENT_MAGIC) {
        return -1;
    }
    memcpy(&seq, data, 4);
    memcpy(&stored_len, data + 4, 2);
    if (stored_len != len) {
        return -1;
    }
    make_content(buf, id, seq, (uint16_t)len);
    return memcmp(buf, data, len) == 0 ? (int64_t)seq : -1;
}

// Reports one file as "<prefix> id ..."; returns its sequence number, 0 if absent, -1 if bad
static int64_t report_file(const char *prefix, uint8_t id) {
    const char *data;
    int r = ffs_read(id, &data);
    if (r == PICO_ERROR_NOT_FOUND) {
        printf("%s %u none\n", prefix, id);
        return 0;
    }
    if (r < 0) {
        printf("%s %u err %d\n", prefix, id, r);
        return -1;
    }
    int64_t seq = check_content(id, data, r);
    if (seq < 0) {
        printf("%s %u corrupt %d\n", prefix, id, r);
        return -1;
    }
    printf("%s %u %lu %d\n", prefix, id, (unsigned long)seq, r);
    return seq;
}

static void halt_with_report(void);

// Halts if a flash operation since the last check didn't take
static void check_flash_fault(const char *during) {
    if (flash_fault.found && flash_fault.too_big) {
        printf("ERROR rig: a flash program at 0x%06lx during %s was too big to check\n",
               (unsigned long)flash_fault.offset, during);
        halt_with_report();
    }
    // ffs is meant to cope (W9), so note it and carry on; the file checks decide pass or fail
    if (flash_fault.found) {
        printf("NOTE flash %s went wrong during %s: offset 0x%06lx reads 0x%02x, wanted 0x%02x\n",
               flash_fault.erase ? "erase" : "program", during, (unsigned long)flash_fault.offset,
               flash_fault.read, flash_fault.wanted);
        flash_fault.found = false;
    }
}

// Stop for good, leaving the flash exactly as the failure left it, for the host to read
static void halt_with_report(void) {
    for (int i = 0; i < NUM_FILES; i++) {
        report_file("DIAG", file_ids[i]);
    }
    // The whole ffs area, for the host to decode
    const uint8_t *area = (const uint8_t *)FFS_AREA_READ_ADDR;
    for (uint32_t o = 0; o < FFS_AREA_SIZE; o += 32) {
        printf("DUMP %06lx ", (unsigned long)(FFS_AREA_OFFSET + o));
        for (int i = 0; i < 32; i++) {
            printf("%02x", area[o + i]);
        }
        printf("\n");
    }
    printf("HALTED\n");
    flush_uart();
    while (true) {
        tight_loop_contents();
    }
}

//----------------------------------------------------------------------------

int main(void) {
    stdio_init_all();
    printf("\nBOOT %s ffs 0x%06x delay %u\n", PICO_BOARD, FFS_AREA_OFFSET, RIG_OP_DELAY_MS);
    flush_uart();

    int rc = ffs_initialise();
    printf("INIT %d\n", rc);
    check_flash_fault("ffs_initialise()");
    if (rc != PICO_OK) {
        flush_uart();
        while (true) {
            tight_loop_contents();
        }
    }

    uint32_t seq = 0;
    bool bad = false;
    for (int i = 0; i < NUM_FILES; i++) {
        int64_t s = report_file("FILE", file_ids[i]);
        if (s < 0) {
            bad = true;
        } else if (s > seq) {
            seq = (uint32_t)s;
        }
    }
    if (bad) {
        printf("ERROR a file is unreadable or corrupt after start-up\n");
        halt_with_report();
    }
    printf("READY\n");
    flush_uart();

    while (true) {
        uint8_t id = file_ids[get_rand_32() % NUM_FILES];
        if (get_rand_32() % 10 == 0) {
            printf("START d %u\n", id);
            flush_uart();
            rc = ffs_delete(id);
            printf("DONE %d\n", rc == PICO_ERROR_NOT_FOUND ? PICO_OK : rc);
            check_flash_fault("ffs_delete()");
            if (rc != PICO_OK && rc != PICO_ERROR_NOT_FOUND) {
                printf("ERROR ffs_delete(%u) returned %d\n", id, rc);
                halt_with_report();
            }
            if (RIG_OP_DELAY_MS > 0) {
                sleep_ms(RIG_OP_DELAY_MS);
            }
            continue;
        }

        uint16_t len = (uint16_t)(8 + get_rand_32() % (MAX_LEN - 7));
        seq++;
        make_content(buf, id, seq, len);
        printf("START w %u %lu %u\n", id, (unsigned long)seq, len);
        flush_uart();
        rc = ffs_write(id, (const char *)buf, len);
        printf("DONE %d\n", rc);
        check_flash_fault("ffs_write()");
        if (rc != PICO_OK) {
            printf("ERROR ffs_write(%u) returned %d\n", id, rc);
            halt_with_report();
        }

        // Read it straight back
        const char *data;
        int r = ffs_read(id, &data);
#ifdef RIG_SELF_TEST
        // Self-test of the failure report: pretend a read-back failed
        static int ops;
        if (++ops == 300) {
            r = PICO_ERROR_NOT_FOUND;
        }
#endif
        if (r != len || check_content(id, data, r) != (int64_t)seq) {
            printf("ERROR read-back of file %u gave %d bytes, not seq %lu len %u\n", id, r, (unsigned long)seq, len);
            halt_with_report();
        }
        if (RIG_OP_DELAY_MS > 0) {
            sleep_ms(RIG_OP_DELAY_MS);
        }
    }
}
