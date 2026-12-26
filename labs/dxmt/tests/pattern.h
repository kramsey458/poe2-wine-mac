/* Test pattern and readback checker. Portable C: shared by the Windows test and the host self-test. */
#ifndef PATTERN_H
#define PATTERN_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define TEST_WIDTH 3016u
#define TEST_HEIGHT 1702u
#define BYTES_PER_PIXEL 4u

/*
 * One definition of the pattern, used both as C and (stringified) as HLSL, on uint x, y.
 * R, G and B together hold the full pixel coordinate, so a wrong pixel says where it came from.
 * A mixes both coordinates and exercises xor/add.
 */
#define PATTERN_R (x & 255)
#define PATTERN_G (y & 255)
#define PATTERN_B (((x >> 8) & 15) | (((y >> 8) & 15) << 4))
#define PATTERN_A (((x ^ (y << 1)) + 90) & 255)

/* Pattern blue never exceeds 0x6B at this size, so neither value below can be a correct pixel. */
#define CLEAR_PIXEL 0xFFFF0000u /* RGBA 00 00 FF FF: target was cleared, but the draw did not land */
#define SENTINEL_BYTE 0xCD      /* readback was never written by the GPU copy */
#define SENTINEL_PIXEL 0xCDCDCDCDu

#define MAX_SAMPLES 8

typedef struct {
    uint32_t x, y, expected, got;
} pixel_sample;

typedef struct {
    uint64_t checked, mismatched;
    /* Every mismatch falls in exactly one of these. */
    uint64_t unwritten, clear_color, displaced, off_by_one, other;
    uint64_t last_column, last_row;
    uint32_t min_x, min_y, max_x, max_y;
    unsigned sample_count;
    pixel_sample samples[MAX_SAMPLES];
} pixel_report;

/* Little-endian R8G8B8A8 as it sits in memory. */
static uint32_t expected_pixel(uint32_t x, uint32_t y)
{
    return (uint32_t)PATTERN_R | (uint32_t)PATTERN_G << 8 | (uint32_t)PATTERN_B << 16 | (uint32_t)PATTERN_A << 24;
}

/* Reads the coordinate encoded in a pixel. Returns 0 if it is not a valid pattern pixel. */
static int decode_pixel(uint32_t pixel, uint32_t *x, uint32_t *y)
{
    uint32_t b = pixel >> 16 & 255;
    *x = (pixel & 255) | (b & 15) << 8;
    *y = (pixel >> 8 & 255) | (b >> 4) << 8;
    return *x < TEST_WIDTH && *y < TEST_HEIGHT && expected_pixel(*x, *y) == pixel;
}

static int within_one(uint32_t a, uint32_t b)
{
    for (int shift = 0; shift < 32; shift += 8) {
        int delta = (int)(a >> shift & 255) - (int)(b >> shift & 255);
        if (delta < -1 || delta > 1)
            return 0;
    }
    return 1;
}

/* Exact comparison of every pixel, stepping rows by row_pitch. */
static void check_pixels(const uint8_t *data, size_t row_pitch, pixel_report *report)
{
    memset(report, 0, sizeof(*report));
    report->min_x = report->min_y = UINT32_MAX;

    for (uint32_t y = 0; y < TEST_HEIGHT; y++) {
        const uint8_t *row = data + (size_t)y * row_pitch;
        for (uint32_t x = 0; x < TEST_WIDTH; x++) {
            uint32_t expected = expected_pixel(x, y), got, from_x, from_y;
            memcpy(&got, row + (size_t)x * BYTES_PER_PIXEL, sizeof(got));
            report->checked++;
            if (got == expected)
                continue;

            report->mismatched++;
            if (got == SENTINEL_PIXEL)
                report->unwritten++;
            else if (got == CLEAR_PIXEL)
                report->clear_color++;
            else if (decode_pixel(got, &from_x, &from_y))
                report->displaced++;
            else if (within_one(got, expected))
                report->off_by_one++;
            else
                report->other++;

            report->last_column += x == TEST_WIDTH - 1;
            report->last_row += y == TEST_HEIGHT - 1;
            if (x < report->min_x) report->min_x = x;
            if (y < report->min_y) report->min_y = y;
            if (x > report->max_x) report->max_x = x;
            if (y > report->max_y) report->max_y = y;
            if (report->sample_count < MAX_SAMPLES)
                report->samples[report->sample_count++] = (pixel_sample){x, y, expected, got};
        }
    }
}

static uint64_t count_changed_bytes(const uint8_t *data, size_t size)
{
    uint64_t changed = 0;
    for (size_t i = 0; i < size; i++)
        changed += data[i] != SENTINEL_BYTE;
    return changed;
}

#endif
