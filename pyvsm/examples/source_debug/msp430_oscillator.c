/* Relaxation oscillator for the MSP430G2553, an example for source-level debugging in PyVSM.
 * P1.1 charges and discharges a capacitor through a resistor, A0 (P1.0) measures its voltage,
 * and P1.5 shows the direction on an LED. GPL-3.0-or-later. */
#include <stdint.h>
#define REG8(address) (*(volatile uint8_t *)(address))
#define REG16(address) (*(volatile uint16_t *)(address))
#define P1OUT REG8(0x21)
#define P1DIR REG8(0x22)
#define WDTCTL REG16(0x120)
#define TA0CTL REG16(0x160)
#define TA0CCTL0 REG16(0x162)
#define TA0CCR0 REG16(0x172)
#define ADC10CTL0 REG16(0x1B0)
#define ADC10MEM REG16(0x1B4)

enum direction { DISCHARGING, CHARGING };
struct limits { uint16_t low, high; };

static const struct limits limits = {310, 620};     /* 1 V and 2 V of 3.3 V in ADC steps */
static enum direction direction;
static volatile uint16_t ticks;
uint16_t periods;
static int16_t history[4];

extern uint16_t _sbss, _ebss;

__attribute__((interrupt(9))) void timer_tick(void) {
    ++ticks;
}

static int read_adc(void) {
    ADC10CTL0 = 0x0013;                             /* ADC10ON, ENC, ADC10SC */
    while (!(ADC10CTL0 & 4)) {}
    ADC10CTL0 = 0x0010;
    return (int)ADC10MEM;
}

static void drive(enum direction next) {
    direction = next;
    P1OUT = next == CHARGING ? 0x22 : 0x00;
}

static void remember(int steps) {
    for (int i = 3; i > 0; --i)
        history[i] = history[i - 1];
    history[0] = (int16_t)steps;
}

static void control(int steps) {
    if (direction == CHARGING && steps > (int)limits.high) {
        drive(DISCHARGING);
        ++periods;
    } else if (direction == DISCHARGING && steps < (int)limits.low) {
        drive(CHARGING);
    }
}

int main(void) {
    P1DIR = 0x22;                                   /* P1.1 and P1.5 are outputs */
    TA0CCR0 = 199;                                  /* 0.2 ms at 1 MHz */
    TA0CCTL0 = 0x0010;
    TA0CTL = 0x0210;
    drive(CHARGING);
    __asm volatile("bis #8, r2");                   /* enable interrupts */
    for (;;) {
        uint16_t now = ticks;
        while (ticks == now) {}
        int steps = read_adc();
        remember(steps);
        control(steps);
    }
}

__attribute__((naked, section(".reset"))) void reset(void) {
    __asm volatile("mov #0x0400, r1\n mov #0x5A80, &0x0120\n br #start");
}

void start(void) {
    for (uint16_t *to = &_sbss; to < &_ebss;)
        *to++ = 0;
    main();
}

extern void (*const reset_vector)(void);
__attribute__((section(".resetvec"), used)) void (*const reset_vector)(void) = reset;
