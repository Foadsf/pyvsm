/* Self test for the FPU and the DSP instructions of the Cortex-M4 core: the same image runs on real parts,
 * in QEMU and in PyVSM. It prints a checksum per instruction on USART1. GPL-3.0-or-later. */
#include <stdint.h>
#define REG(a) (*(volatile uint32_t *)(a))
#define USART(o) REG(0x40011000u + (o))
#ifndef DETAIL
#define DETAIL -1                                       /* number of an instruction: print each result */
#endif
extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss;
struct state { uint32_t s[4], r[4], fpscr, apsr; };
struct probe { void (*run)(struct state *); const char *name; uint32_t fpscr; };
extern const struct probe probes[], probes_end[];
static volatile uint32_t ticks;
static volatile float disturbed = 1.5f;

void *memcpy(void *d, const void *s, unsigned n) { uint8_t *a = d; const uint8_t *b = s; while (n--) *a++ = *b++; return d; }
static void put(char c) { while (!(USART(0) & 0x80)) {} USART(4) = (uint8_t)c; }
static void text(const char *s) { while (*s) put(*s++); }
static void hex(uint32_t v) { for (int i = 28; i >= 0; i -= 4) put("0123456789abcdef"[v >> i & 15]); }
static uint32_t lfsr(uint32_t *s) { *s ^= *s << 13; *s ^= *s >> 17; *s ^= *s << 5; return *s; }

static const uint32_t special[] = {
    0x00000000, 0x80000000, 0x3f800000, 0xbf800000, 0x3f000000, 0x40200000, 0xc0200000, 0x3fffffff, 0x7f7fffff, 0xff7fffff, 0x7f800000,
    0xff800000, 0x7fc12345, 0x7f812345, 0xffc00001, 0x00000001, 0x807fffff, 0x00800000, 0x4f000000, 0x4effffff, 0xcf000000, 0x4f800000,
    0x7fffffff, 0x80008000, 0x7fff7fff, 0x477fefff, 0x477ff000, 0x33000000, 0x38800000, 0x387fffff, 0xffffffff, 0x4b000001, 0x33800000 };

void SysTick_Handler(void) {                            /* uses the registers that the interrupted code uses */
    ++ticks;
    float a = disturbed;
    for (int i = 0; i < 6; ++i) a = a * 1.25f + 0.5f / a;
    disturbed = a > 100.0f ? 1.5f : a;
}
static void hang(void) { text("fault="); hex(REG(0xE000ED28)); put('\n'); for (;;) {} }

__attribute__((noinline)) static float series(float x, int n) {
    float sum = 0, term = 1;
    for (int i = 1; i <= n; ++i) { sum += term; term = term * x / (float)i; }
    return sum;
}

static void test(void) {
    uint32_t seed = 0x2468ace1;
    int number = 0;
    for (const struct probe *p = probes; p < probes_end; ++p, ++number) {
        uint32_t sum = 0;
        for (int k = 0; k < 96; ++k) {
            struct state in, x;
            for (int i = 0; i < 4; ++i) {
                uint32_t a = lfsr(&seed), b = lfsr(&seed);
                in.s[i] = a & 3 ? special[(a >> 8) % (sizeof special / 4)] : b & 0x807fffff | (120 + (a >> 20 & 15)) << 23;
                in.r[i] = lfsr(&seed) & 1 ? special[(b >> 8) % (sizeof special / 4)] : b;
            }
            in.fpscr = p->fpscr; in.apsr = 0;
            x = in;
            p->run(&x);
            x.fpscr &= 0xf7c00007;                      /* without the flags for inexact results and underflow */
            const uint32_t *w = (const uint32_t *)&x;
            for (unsigned i = 0; i < sizeof x / 4; ++i) sum = (sum << 5 | sum >> 27) + (w[i] ^ 0x9e3779b9u);
            if (number == DETAIL) {
                const uint32_t *v = (const uint32_t *)&in;
                for (int i = 0; i < 9; ++i) hex(v[i]), put(' ');
                text("-> ");
                for (int i = 0; i < 10; ++i) hex(w[i]), put(i == 9 ? '\n' : ' ');
            }
        }
        text(p->name); put('='); hex(sum); put('\n');
    }
    REG(0xE000E014) = 397; REG(0xE000E018) = 0; REG(0xE000E010) = 7;
    uint32_t sum = 0;
    for (int i = 0; i < 60 || ticks < 20; ++i) {        /* the reference decides how often it is interrupted */
        union { float f; uint32_t u; } y = { series(0.25f * (float)(i % 60) - 5.0f, 20) };
        if (i < 60) sum = (sum << 5 | sum >> 27) ^ y.u;
    }
    REG(0xE000E010) = 0;
    text("interrupted="); hex(sum); put('\n');
    text("done\n");
}
void Reset_Handler(void) {
    for (uint32_t *s = &_sidata, *d = &_sdata; d < &_edata;) *d++ = *s++;
    for (uint32_t *d = &_sbss; d < &_ebss;) *d++ = 0;
    REG(0xE000ED88) |= 0xFu << 20; __asm volatile("dsb\nisb");
    REG(0x40023844) |= 1u << 4; REG(0x40023830) |= 1; REG(0x40020000) = REG(0x40020000) & ~(3u << 18) | 2u << 18; REG(0x40020024) = 7u << 4;
    USART(8) = 16; USART(12) = 0x200C;
    test();
    for (;;) __asm volatile("wfi");
}
__attribute__((section(".vectors"), used)) void *const vectors[64] = {
    &_estack, Reset_Handler, hang, hang, hang, hang, hang, 0, 0, 0, 0, hang, 0, 0, hang, SysTick_Handler };
