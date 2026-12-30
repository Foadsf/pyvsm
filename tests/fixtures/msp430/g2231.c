/* MSP430G2231: P1.0 toggles on every Timer_A period, P1.6 is high while A1 (P1.1) is above half the supply.
 * Build: python tests/fixtures/msp430/build.py. GPL-3.0-or-later. */
#include <stdint.h>
#define REG8(address) (*(volatile uint8_t *)(address))
#define REG16(address) (*(volatile uint16_t *)(address))
#define P1OUT REG8(0x21)
#define P1DIR REG8(0x22)
#define WDTCTL REG16(0x120)
#define TACTL REG16(0x160)
#define TACCTL0 REG16(0x162)
#define TACCR0 REG16(0x172)
#define ADC10CTL0 REG16(0x1B0)
#define ADC10CTL1 REG16(0x1B2)
#define ADC10MEM REG16(0x1B4)

__attribute__((interrupt(9))) void timer_tick(void) {
    P1OUT ^= 1;
}

__attribute__((used, noinline)) static void run(void) {
    WDTCTL = 0x5A80;
    P1DIR = 0x41;
    ADC10CTL1 = 1u << 12;                       /* A1 */
    TACCR0 = 999;
    TACCTL0 = 0x10;
    TACTL = 0x0210;                             /* SMCLK, up */
    __asm volatile("eint");
    for (;;) {
        ADC10CTL0 = 0x0013;                     /* ADC10ON, ENC, ADC10SC */
        while (ADC10CTL0 & 0x0001) {}
        while (!(ADC10CTL0 & 0x0004)) {}
        ADC10CTL0 = 0;
        P1OUT = (P1OUT & ~0x40) | (ADC10MEM > 511 ? 0x40 : 0);
    }
}

__attribute__((naked, section(".reset"))) void reset(void) {
    __asm volatile("mov #0x0280, r1\n\tbr #run");
}

__attribute__((used, section(".resetvec"))) static void *const reset_vector = (void *)reset;
