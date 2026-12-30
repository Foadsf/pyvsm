/* Self test for the Cortex-M core: the same image runs on real parts, in QEMU and in PyVSM.
 * It prints checksums of integer code and of exception behaviour on USART1. GPL-3.0-or-later. */
#include <stdint.h>
#define REG(a) (*(volatile uint32_t *)(a))
#ifdef STM32F1
#define USART(o) REG(0x40013800u + (o))
#else
#define RCC(o) REG(0x40023800u + (o))
#define USART(o) REG(0x40011000u + (o))
#endif
#define NI __attribute__((noinline))
extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss;
void random_block(uint32_t *state);
static volatile uint32_t ticks, order, pend, svc_arg;
static uint32_t table[64] = {1, 2, 3, 5, 8, 13};
static uint8_t bytes[97];

void *memcpy(void *d, const void *s, unsigned n) { uint8_t *a = d; const uint8_t *b = s; while (n--) *a++ = *b++; return d; }
void *memset(void *d, int c, unsigned n) { uint8_t *a = d; while (n--) *a++ = (uint8_t)c; return d; }
static void put(char c) { while (!(USART(0) & 0x80)) {} USART(4) = (uint8_t)c; }
static void text(const char *s) { while (*s) put(*s++); }
static void hex(uint32_t v) { for (int i = 28; i >= 0; i -= 4) put("0123456789abcdef"[v >> i & 15]); }
static void report(const char *name, uint32_t v) { text(name); put('='); hex(v); put('\n'); }

NI static uint32_t crc32(const uint8_t *p, unsigned n) {
    uint32_t c = ~0u;
    while (n--) { c ^= *p++; for (int k = 0; k < 8; ++k) c = c >> 1 ^ (0xEDB88320u & -(c & 1)); }
    return ~c;
}
NI static uint32_t lfsr(uint32_t *s) { *s ^= *s << 13; *s ^= *s >> 17; *s ^= *s << 5; return *s; }
NI static uint32_t fib(uint32_t n) { return n < 2 ? n : fib(n - 1) + fib(n - 2); }
NI static int64_t mix64(int64_t a, int32_t b) { return a * b + (a >> 7) - ((int64_t)b << 9); }
NI static uint32_t sw(uint32_t x) {
    switch (x % 11) { case 0: return x + 1; case 1: return x * 3; case 2: return x ^ 0x55; case 3: return x / 7;
        case 4: return x << 3; case 5: return ~x; case 6: return x - 99; case 7: return x >> 2; case 8: return 42;
        case 9: return x * x; default: return x | 0x80; }
}
struct packed { unsigned a : 3, b : 11, c : 7; int d : 9; };
NI static uint32_t fields(struct packed *p, uint32_t v) { p->a = v; p->b = v >> 3; p->c += v; p->d = (int)v >> 5; return (uint32_t)p->d + p->b * 7 + p->c; }
NI static void sort(int32_t *v, int n) { for (int i = 1; i < n; ++i) { int32_t x = v[i]; int j = i; for (; j && v[j - 1] > x; --j) v[j] = v[j - 1]; v[j] = x; } }

void SysTick_Handler(void) { ++ticks; }
void PendSV_Handler(void) { pend = pend * 10 + 1; order = order * 10 + 3; }
void SVC_Handler(void) { svc_arg += 5; order = order * 10 + 2; }
void EXTI0_Handler(void) { order = order * 10 + 4; REG(0xE000E200) = 1u << 7; __asm volatile("dsb\nisb"); order = order * 10 + 6; }
void EXTI1_Handler(void) { order = order * 10 + 5; }
static void hang(void) { report("fault", REG(0xE000ED28)); for (;;) {} }

static void test(void) {
    uint32_t seed = 0x1234567, acc = 0;
    for (unsigned i = 0; i < sizeof bytes; ++i) bytes[i] = (uint8_t)lfsr(&seed);
    report("crc", crc32(bytes, sizeof bytes));
    report("data", crc32((const uint8_t *)table, sizeof table));
    report("fib", fib(12));
    int64_t m = 1; for (int i = 0; i < 60; ++i) m = mix64(m, (int32_t)lfsr(&seed));
    report("mul64", (uint32_t)m ^ (uint32_t)(m >> 32));
    for (int i = 0; i < 200; ++i) acc = acc * 31 + sw(lfsr(&seed));
    report("switch", acc);
    for (int i = 0; i < 200; ++i) { int32_t a = (int32_t)lfsr(&seed), b = (int32_t)lfsr(&seed) >> (i & 31); acc += (uint32_t)(b ? a / b ^ a % b : a); acc ^= (uint32_t)a / ((uint32_t)b | 1); }
    report("divide", acc);
    struct packed p = {0}; for (int i = 0; i < 100; ++i) acc += fields(&p, lfsr(&seed));
    report("fields", acc);
    int32_t v[40]; for (int i = 0; i < 40; ++i) v[i] = (int32_t)lfsr(&seed); sort(v, 40);
    report("sort", crc32((uint8_t *)v, sizeof v));
    int16_t h[16]; int8_t q[16]; for (int i = 0; i < 16; ++i) { h[i] = (int16_t)lfsr(&seed); q[i] = (int8_t)lfsr(&seed); }
    int32_t sum = 0; for (int i = 0; i < 16; ++i) sum += h[i] * q[15 - i] + (h[i] < q[i]);
    report("narrow", (uint32_t)sum);
    uint32_t state[13]; for (int i = 0; i < 13; ++i) state[i] = lfsr(&seed);
    random_block(state);
    report("random", crc32((uint8_t *)state, sizeof state));
    for (int i = 0; i < 13; ++i) hex(state[i]), put(i == 12 ? '\n' : ' ');
    REG(0xE000ED20) = 0x40F00000;                       /* PendSV lowest, SysTick 0x40 */
    __asm volatile("svc 0"); report("svc", svc_arg);
    __asm volatile("cpsid i"); REG(0xE000ED04) = 1u << 28; __asm volatile("dsb\nisb"); report("masked", pend);
    __asm volatile("cpsie i\nisb"); report("pendsv", pend);
    REG(0xE000E404) = 0x20000000u; REG(0xE000E404) |= 0; *(volatile uint8_t *)0xE000E406 = 0x80; *(volatile uint8_t *)0xE000E407 = 0x20;
    REG(0xE000E100) = 3u << 6; order = 0; REG(0xE000E200) = 1u << 6; __asm volatile("dsb\nisb"); report("nesting", order);
    REG(0xE000E014) = 1599; REG(0xE000E018) = 0; REG(0xE000E010) = 7; while (ticks < 5) __asm volatile("wfi"); REG(0xE000E010) = 0;
    report("systick", ticks >= 5);
#ifdef STM32F1
    uint32_t special;                                   /* a Cortex-M3 has no FPCA, no GE flags and no coprocessors */
    __asm volatile("msr control, %1\nisb\nmrs %0, control" : "=r"(special) : "r"(4u));
    report("control", special);
    __asm volatile(".inst.w 0xf3808400\nmrs %0, apsr" : "=r"(special) : "r"(0x000F0000u) : "cc");
    report("ge", special & 0x000F0000u);
#endif
    text("done\n");
}
void Reset_Handler(void) {
    for (uint32_t *s = &_sidata, *d = &_sdata; d < &_edata;) *d++ = *s++;
    for (uint32_t *d = &_sbss; d < &_ebss;) *d++ = 0;
#ifdef STM32F1
    REG(0x40021018) |= 1u << 14 | 1u << 2; REG(0x40010804) = (REG(0x40010804) & ~0xF0u) | 0xB0u;       /* PA9: USART1 */
#else
    RCC(0x44) |= 1u << 4; RCC(0x30) |= 1; REG(0x40020000) = REG(0x40020000) & ~(3u << 18) | 2u << 18; REG(0x40020024) = 7u << 4;
#endif
    USART(8) = 16; USART(12) = 0x200C;
    test();
    for (;;) __asm volatile("wfi");
}
#define H(n) (uint32_t)(n)
__attribute__((section(".vectors"), used)) void *const vectors[64] = {
    &_estack, Reset_Handler, hang, hang, hang, hang, hang, 0, 0, 0, 0, SVC_Handler, 0, 0, PendSV_Handler, SysTick_Handler,
    [16 + 6] = EXTI0_Handler, [16 + 7] = EXTI1_Handler };
