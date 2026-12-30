/* STM32F103C8 "Blue Pill": the LED on PC13 blinks, the voltage on PA0 is sent over USART1 (PA9, 9600 baud).
 * 72 MHz from the 8 MHz crystal. Register level, no libraries. GPL-3.0-or-later. */
#include <stdint.h>
#define REG(a) (*(volatile uint32_t *)(a))
#define RCC_CR REG(0x40021000)
#define RCC_CFGR REG(0x40021004)
#define RCC_APB2ENR REG(0x40021018)
#define FLASH_ACR REG(0x40022000)
#define GPIOA_CRL REG(0x40010800)
#define GPIOA_CRH REG(0x40010804)
#define GPIOC_CRH REG(0x40011004)
#define GPIOC_BSRR REG(0x40011010)
#define ADC1_SR REG(0x40012400)
#define ADC1_CR2 REG(0x40012408)
#define ADC1_SMPR2 REG(0x40012410)
#define ADC1_SQR3 REG(0x40012434)
#define ADC1_DR REG(0x4001244C)
#define USART1_SR REG(0x40013800)
#define USART1_DR REG(0x40013804)
#define USART1_BRR REG(0x40013808)
#define USART1_CR1 REG(0x4001380C)
#define SYST_CSR REG(0xE000E010)
#define SYST_RVR REG(0xE000E014)

static volatile uint32_t milliseconds;

void SysTick_Handler(void) { ++milliseconds; }

static void delay(uint32_t ms)
{
    uint32_t start = milliseconds;
    while (milliseconds - start < ms)
        __asm volatile("wfi");
}

static void clocks(void)
{
    FLASH_ACR = 0x12;                                   /* two wait states, prefetch */
    RCC_CR |= 1u << 16;                                 /* crystal */
    while (!(RCC_CR & 1u << 17)) {}
    RCC_CFGR = 7u << 18 | 1u << 16 | 2u << 14 | 4u << 8;        /* PLL x9, ADC /6, APB1 /2 */
    RCC_CR |= 1u << 24;
    while (!(RCC_CR & 1u << 25)) {}
    RCC_CFGR |= 2;
    while ((RCC_CFGR & 0xC) != 0x8) {}
}

static void put(char c)
{
    while (!(USART1_SR & 0x80)) {}
    USART1_DR = (uint8_t)c;
}

static unsigned read_adc(void)
{
    ADC1_CR2 |= 1u << 22;                               /* SWSTART */
    while (!(ADC1_SR & 2)) {}
    return ADC1_DR;
}

static void report(unsigned value)
{
    const unsigned millivolts = value * 3300 / 4095;
    for (const char *s = "PA0 "; *s; ++s)
        put(*s);
    put((char)('0' + millivolts / 1000));
    put('.');
    put((char)('0' + millivolts / 100 % 10));
    put((char)('0' + millivolts / 10 % 10));
    for (const char *s = " V\r\n"; *s; ++s)
        put(*s);
}

void Reset_Handler(void)
{
    clocks();
    RCC_APB2ENR = 1u << 14 | 1u << 9 | 1u << 4 | 1u << 2;       /* USART1, ADC1, GPIOC, GPIOA */
    GPIOC_CRH = (GPIOC_CRH & ~(0xFu << 20)) | 0x2u << 20;       /* PC13: push-pull output */
    GPIOA_CRL &= ~0xFu;                                         /* PA0: analog */
    GPIOA_CRH = (GPIOA_CRH & ~(0xFu << 4)) | 0xBu << 4;         /* PA9: USART1 TX */
    USART1_BRR = 72000000 / 9600;
    USART1_CR1 = 1u << 13 | 1u << 3;
    ADC1_SMPR2 = 7;
    ADC1_SQR3 = 0;
    ADC1_CR2 = 1u << 20 | 7u << 17 | 1;                         /* software trigger, on */
    delay(0);
    ADC1_CR2 |= 1u << 2;                                        /* calibrate */
    while (ADC1_CR2 & 1u << 2) {}
    SYST_RVR = 72000 - 1;
    SYST_CSR = 7;
    for (unsigned on = 0;; on = !on) {
        GPIOC_BSRR = on ? 1u << 29 : 1u << 13;                  /* the LED is on while PC13 is low */
        report(read_adc());
        delay(250);
    }
}

extern uint32_t _estack;
__attribute__((section(".vectors"), used)) void *const vectors[16] = {
    &_estack, Reset_Handler, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, SysTick_Handler};
