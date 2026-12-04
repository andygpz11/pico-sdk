/*
 * Copyright (c) 2026 Raspberry Pi (Trading) Ltd.
 *
 * SPDX-License-Identifier: BSD-3-Clause
 */

// Times pico_ffs chunk swaps: writes FILES files, then updates them until SWAPS_PER_PHASE swaps
// have been timed per phase. A swap is a write during which the flash was erased.

#include <stdio.h>
#include <string.h>

#include "pico/stdlib.h"
#include "pico/ffs.h"
#include "hardware/flash.h"

#define FILES               50
#define FILE_LEN            32
#define CHURN_FILES         5
#define SWAPS_PER_PHASE     12
#define MAX_STEPS           5000

// File i has ID i * ID_STRIDE, so a larger stride spreads the files over more ID windows
#ifndef ID_STRIDE
#define ID_STRIDE           1
#endif
#define FILE_ID(_i)         ((_i) * ID_STRIDE)

static volatile uint32_t erase_count;
static volatile uint64_t erase_time_us;

static uint8_t expected[FILES][FILE_LEN];
static bool present[FILES];

typedef struct {
    uint32_t swaps;
    uint64_t total_us;
    uint64_t erase_us;
    uint32_t max_us;
    uint32_t max_cpu_us;
    uint32_t writes;
    uint64_t write_us;
} phase_stats_t;

void __real_flash_range_erase(uint32_t flash_offs, size_t count);

// Linked in place of the SDK's (-Wl,--wrap): counts and times every erase
void __wrap_flash_range_erase(uint32_t flash_offs, size_t count) {
    uint64_t start = time_us_64();
    __real_flash_range_erase(flash_offs, count);
    erase_time_us += time_us_64() - start;
    erase_count++;
}

static void fail(const char *what, uint id, int rc) {
    printf("FAIL %s file %u returned %d\n", what, id, rc);
    while (true) {
        tight_loop_contents();
    }
}

static void fill(uint id, uint32_t step) {
    for (uint i = 0; i < FILE_LEN; i++) {
        expected[id][i] = (uint8_t)(id * 7 + step * 13 + i);
    }
}

// Writes a file; if the write swapped chunks, adds its time to the phase's swap figures
static void timed_write(uint id, uint32_t step, phase_stats_t *stats) {
    fill(id, step);
    uint32_t erases_before = erase_count;
    uint64_t erase_us_before = erase_time_us;
    uint64_t start = time_us_64();
    int rc = ffs_write(FILE_ID(id), (const char *)expected[id], FILE_LEN);
    uint32_t took = (uint32_t)(time_us_64() - start);
    if (rc != PICO_OK) {
        fail("ffs_write", id, rc);
    }
    present[id] = true;

    if (erase_count == erases_before) {
        stats->writes++;
        stats->write_us += took;
        return;
    }
    uint32_t erasing = (uint32_t)(erase_time_us - erase_us_before);
    stats->swaps++;
    stats->total_us += took;
    stats->erase_us += erasing;
    stats->max_us = MAX(stats->max_us, took);
    stats->max_cpu_us = MAX(stats->max_cpu_us, took - erasing);
    printf("SWAP step %lu file %u: %lu us, of which erase %lu us (%lu erases)\n", (unsigned long)step, id,
           (unsigned long)took, (unsigned long)erasing, (unsigned long)(erase_count - erases_before));
}

static void report(const char *phase, const phase_stats_t *stats) {
    if (stats->swaps == 0 || stats->writes == 0) {
        printf("FAIL %s: %lu swaps and %lu plain writes timed\n", phase, (unsigned long)stats->swaps,
               (unsigned long)stats->writes);
        return;
    }
    printf("RESULT %s %s: %lu swaps, mean %lu us (erase %lu us, rest %lu us), max %lu us, max rest %lu us; "
           "plain write mean %lu us\n", FFS_VARIANT, phase, (unsigned long)stats->swaps,
           (unsigned long)(stats->total_us / stats->swaps), (unsigned long)(stats->erase_us / stats->swaps),
           (unsigned long)((stats->total_us - stats->erase_us) / stats->swaps), (unsigned long)stats->max_us,
           (unsigned long)stats->max_cpu_us, (unsigned long)(stats->write_us / stats->writes));
}

static void check_all_files(void) {
    for (uint id = 0; id < FILES; id++) {
        const char *data;
        int len = ffs_read(FILE_ID(id), &data);
        if (!present[id]) {
            if (len != PICO_ERROR_NOT_FOUND) {
                fail("ffs_read of a deleted file", id, len);
            }
            continue;
        }
        if (len != FILE_LEN || memcmp(data, expected[id], FILE_LEN) != 0) {
            fail("ffs_read", id, len);
        }
    }
}

int main(void) {
    stdio_init_all();
    sleep_ms(3000);
    printf("\nTIMING %s: %u files of %u bytes, IDs 0 to %u, %u swaps per phase\n", FFS_VARIANT, FILES, FILE_LEN,
           FILE_ID(FILES - 1), SWAPS_PER_PHASE);

    uint64_t start = time_us_64();
    int rc = ffs_initialise();
    printf("INIT empty ffs: %lu us, rc %d\n", (unsigned long)(time_us_64() - start), rc);
    if (rc != PICO_OK) {
        fail("ffs_initialise", 0, rc);
    }

    phase_stats_t fill_stats = { 0 };
    for (uint id = 0; id < FILES; id++) {
        timed_write(id, 0, &fill_stats);
    }

    // Phase A: updates only, so no file's last record is deprecated at a swap
    phase_stats_t updates = { 0 };
    uint32_t step = 1;
    for (uint next = CHURN_FILES; updates.swaps < SWAPS_PER_PHASE && step < MAX_STEPS; step++) {
        timed_write(next, step, &updates);
        next = next + 1 < FILES ? next + 1 : CHURN_FILES;
    }

    // Phase B: a churn file is deleted, then written again, so swaps also find deprecated last records
    phase_stats_t churn = { 0 };
    for (uint c = 0; churn.swaps < SWAPS_PER_PHASE && step < MAX_STEPS; step++) {
        if (step % 2 == 0) {
            rc = ffs_delete(FILE_ID(c));
            if (rc != PICO_OK) {
                fail("ffs_delete", c, rc);
            }
            present[c] = false;
        } else {
            timed_write(c, step, &churn);
            c = (c + 1) % CHURN_FILES;
        }
    }

    check_all_files();

    start = time_us_64();
    rc = ffs_initialise();
    printf("INIT %u files: %lu us, rc %d\n", FILES, (unsigned long)(time_us_64() - start), rc);
    if (rc != PICO_OK) {
        fail("ffs_initialise", 0, rc);
    }
    check_all_files();

    report("updates", &updates);
    report("deletes", &churn);
    printf("DONE %s after %lu steps\n", FFS_VARIANT, (unsigned long)step);
    while (true) {
        sleep_ms(1000);
    }
}
