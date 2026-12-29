/* Compiled accelerator of the built-in processor cores, see docs/NATIVE_CORE.md. GPL-3.0-or-later.
 *
 * The Python cores are the reference. A run function executes instructions while the cycle counter is
 * below the limit and hands back before anything it does not do itself; that instruction has then had
 * no effect at all. Firmware is untrusted: every access to a buffer is checked against its length. */
#ifndef PVCORE_H
#define PVCORE_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#if defined(__BYTE_ORDER__) && __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "only little-endian processors are supported"
#endif

#if defined(_WIN32)
#define PV_API __declspec(dllexport)
#else
#define PV_API __attribute__((visibility("default")))
#endif

#if defined(_MSC_VER) && !defined(__clang__)
#define PV_NOINLINE __declspec(noinline)
#else
#define PV_NOINLINE __attribute__((noinline))
#endif

#define PV_ABI 1

/* Why a run function returned. */
enum {
    PV_LIMIT = 0,       /* the cycle limit is reached */
    PV_BAIL = 1,        /* the next instruction is for Python */
    PV_BREAK = 2,       /* the next instruction is at a marked address */
    PV_LOAD = 3,        /* Python reads from a peripheral, then the instruction is finished */
    PV_STORE = 4        /* Python writes to a peripheral, then the instruction is finished */
};

/* 1, 2 or 4 bytes. With a constant in each copy the compiler makes one load or store of it, not a call. */
static inline uint32_t pv_load(const uint8_t *p, unsigned size)
{
    uint32_t value = 0;
    uint16_t half;
    if (size == 4) {
        memcpy(&value, p, 4);
    } else if (size == 2) {
        memcpy(&half, p, 2);
        value = half;
    } else {
        value = *p;
    }
    return value;
}

/* Returns whether the memory changed. */
static inline int pv_store(uint8_t *p, uint32_t value, unsigned size)
{
    uint32_t mask = size == 4 ? 0xFFFFFFFFu : size == 2 ? 0xFFFFu : 0xFFu;
    if (pv_load(p, size) == (value & mask))
        return 0;
    if (size == 4) {
        memcpy(p, &value, 4);
    } else if (size == 2) {
        uint16_t half = (uint16_t)value;
        memcpy(p, &half, 2);
    } else {
        *p = (uint8_t)value;
    }
    return 1;
}

#endif
