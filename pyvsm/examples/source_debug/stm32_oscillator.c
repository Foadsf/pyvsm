/* Relaxation oscillator for the STM32F407, an example for source-level debugging in PyVSM.
 * PA1 charges and discharges a capacitor through a resistor, PA0 measures its voltage, and
 * PA5 shows the direction on an LED. GPL-3.0-or-later. */
#include <stdint.h>
#define REG(address) (*(volatile uint32_t *)(address))
#define RCC(offset) REG(0x40023800u + (offset))
#define GPIOA(offset) REG(0x40020000u + (offset))
#define ADC1(offset) REG(0x40012000u + (offset))
#define SYSTICK(offset) REG(0xE000E010u + (offset))

enum direction { DISCHARGING, CHARGING };
struct limits { uint16_t low_mv, high_mv; };

static const struct limits limits = {1000, 2000};
static enum direction direction = CHARGING;
static volatile uint32_t ticks;
uint32_t periods;
static int16_t history[4];

extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss;

void SysTick_Handler(void) {
    ++ticks;
}

static int read_millivolts(void) {
    ADC1(0x08) = 1u << 30 | 1;
    while (!(ADC1(0x00) & 2)) {}
    int raw = (int)ADC1(0x4C);
    return raw * 3300 / 4095;
}

static void drive(enum direction next) {
    direction = next;
    GPIOA(0x18) = next == CHARGING ? 1u << 1 | 1u << 5 : 1u << 17 | 1u << 21;
}

static void remember(int millivolts) {
    for (int i = 3; i > 0; --i)
        history[i] = history[i - 1];
    history[0] = (int16_t)millivolts;
}

static void control(int millivolts) {
    if (direction == CHARGING && millivolts > limits.high_mv) {
        drive(DISCHARGING);
        ++periods;
    } else if (direction == DISCHARGING && millivolts < limits.low_mv) {
        drive(CHARGING);
    }
}

int main(void) {
    RCC(0x30) |= 1;                         /* clock of port A */
    RCC(0x44) |= 1u << 8;                   /* clock of ADC1 */
    GPIOA(0x00) = 3u | 1u << 2 | 1u << 10;  /* PA0 analog, PA1 and PA5 outputs */
    ADC1(0x34) = 0;
    ADC1(0x08) = 1;
    SYSTICK(4) = 1599;                      /* 0.1 ms at 16 MHz */
    SYSTICK(8) = 0;
    SYSTICK(0) = 7;
    drive(CHARGING);
    for (;;) {
        uint32_t now = ticks;
        while (ticks == now)
            __asm volatile("wfi");
        int millivolts = read_millivolts();
        remember(millivolts);
        control(millivolts);
    }
}

void Reset_Handler(void) {
    for (uint32_t *from = &_sidata, *to = &_sdata; to < &_edata;)
        *to++ = *from++;
    for (uint32_t *to = &_sbss; to < &_ebss;)
        *to++ = 0;
    main();
}

__attribute__((section(".vectors"), used)) void *const vectors[16] = {
    &_estack, Reset_Handler, [15] = SysTick_Handler};
