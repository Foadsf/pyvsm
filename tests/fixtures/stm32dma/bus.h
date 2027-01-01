/* Registers of I2C1, SPI1 and USART1 of the STM32F103 (-DF1) and F405, for the controller and target programs. */
#include <stdint.h>
#define REG(a) (*(volatile uint32_t *)(a))
#ifdef F1
#define RCC 0x40021000u
#define GPIOA 0x40010800u
#define GPIOB 0x40010C00u
#define BSRR 0x10
#define USART1 0x40013800u
#else
#define RCC 0x40023800u
#define GPIOA 0x40020000u
#define GPIOB 0x40020400u
#define BSRR 0x18
#define USART1 0x40011000u
#endif
#define SPI1(o) REG(0x40013000u + (o))
#define I2C1(o) REG(0x40005400u + (o))
#define NVIC_ISER(n) REG(0xE000E100u + 4 * (n))
enum { CR1 = 0, CR2 = 4, OAR1 = 8, DR = 0x10, SR1 = 0x14, SR2 = 0x18, CCR = 0x1C, TRISE = 0x20 };
enum { SB = 1, ADDR = 2, BTF = 4, STOPF = 0x10, RXNE = 0x40, TXE = 0x80, AF = 0x400 };

static void nvic(int irq) { NVIC_ISER(irq / 32) = 1u << (irq % 32); }
static void put(char c) { while (!(REG(USART1) & 0x80)) { } REG(USART1 + 4) = (uint8_t)c; }
static void text(const char *s) { while (*s) put(*s++); }
static void hex(uint32_t v) { put("0123456789ABCDEF"[v >> 4 & 15]); put("0123456789ABCDEF"[v & 15]); }
static void show(const char *name, const uint8_t *d, int n) { text(name); while (n--) { put(' '); hex(*d++); } put('\n'); }
static void pause(uint32_t loops) { while (loops--) __asm volatile("nop"); }

/* PA5..PA7 SPI1, PA4 its select, PB6 and PB7 I2C1, PA9 the transmitter of USART1. */
static void clocks_and_uart(void) {
#ifdef F1
    REG(RCC + 0x18) |= 1u << 0 | 1u << 2 | 1u << 3 | 1u << 12 | 1u << 14;
    REG(RCC + 0x1C) |= 1u << 21;
    REG(GPIOA + 4) = 0x444444B4u;
    REG(GPIOB) = 0xFF444444u;
    REG(USART1 + 8) = 69;
#else
    REG(RCC + 0x30) |= 3u;
    REG(RCC + 0x40) |= 1u << 21;
    REG(RCC + 0x44) |= 1u << 4 | 1u << 12;
    REG(GPIOA + 0x24) = 0x00000070u;
    REG(GPIOB + 0x20) = 0x44000000u;
    REG(GPIOB + 0x04) = 0xC0;
    REG(GPIOB) = 0x280u | 2u << 12 | 2u << 14;
    REG(USART1 + 8) = 139;
#endif
    REG(USART1 + 0x0C) = 0x2008;
}

extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss;
int main(void);
void Reset_Handler(void) {
    for (uint32_t *from = &_sidata, *to = &_sdata; to < &_edata; ) *to++ = *from++;
    for (uint32_t *to = &_sbss; to < &_ebss; ) *to++ = 0;
    main();
    for (;;) { }
}
static void fault(void) { for (;;) { } }
void I2C1_EV_IRQHandler(void);
void I2C1_ER_IRQHandler(void);
void SPI1_IRQHandler(void);
__attribute__((section(".vectors"), used)) void (*const vectors[64])(void) = {
    (void (*)(void))&_estack, Reset_Handler, fault, fault,
    [16 + 31] = I2C1_EV_IRQHandler, [16 + 32] = I2C1_ER_IRQHandler, [16 + 35] = SPI1_IRQHandler};
