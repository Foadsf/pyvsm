/* STM32F407: I2C1 on PB6 / PB7 and SPI1 on PA5..PA7, with the sequences of the reference manual RM0090. */
#include <stdint.h>
#define REG(a) (*(volatile uint32_t *)(a))
#define RCC(o) REG(0x40023800u + (o))
#define GPIOA(o) REG(0x40020000u + (o))
#define GPIOB(o) REG(0x40020400u + (o))
#define I2C1(o) REG(0x40005400u + (o))
#define SPI1(o) REG(0x40013000u + (o))
#define USART1(o) REG(0x40011000u + (o))
enum { PE = 1, START = 1 << 8, STOP = 1 << 9, ACK = 1 << 10, POS = 1 << 11 };
enum { SB = 1, ADDR = 2, BTF = 4, RXNE = 0x40, TXE = 0x80, AF = 0x400 };

extern uint32_t _estack, _sidata, _sdata, _edata, _sbss, _ebss;
static volatile uint32_t interrupts, received;

void SPI1_IRQHandler(void) { interrupts++; received = SPI1(0x0C); }

static void put(char c) { while (!(USART1(0) & 0x80)) { } USART1(4) = (uint8_t)c; }
static void text(const char *s) { while (*s) put(*s++); }
static void hex(uint32_t v, int digits) { while (digits--) put("0123456789ABCDEF"[v >> 4 * digits & 15]); }

static int start(uint8_t address) {                     /* 0: no acknowledge */
    I2C1(0) |= START;
    while (!(I2C1(0x14) & SB)) { }
    I2C1(0x10) = address;
    while (!(I2C1(0x14) & (ADDR | AF))) { }
    if (I2C1(0x14) & AF) { I2C1(0x14) = ~(uint32_t)AF; I2C1(0) |= STOP; return 0; }
    return 1;
}
static void send(const uint8_t *data, int n) {
    (void)I2C1(0x18);
    while (n--) { while (!(I2C1(0x14) & TXE)) { } I2C1(0x10) = *data++; }
    while (!(I2C1(0x14) & BTF)) { }
}
static int write(uint8_t a, const uint8_t *data, int n) {
    if (!start(a << 1)) return 0;
    send(data, n);
    I2C1(0) |= STOP;
    return 1;
}
static void read(uint8_t a, uint8_t reg, uint8_t *data, int n) {
    start(a << 1);
    send(&reg, 1);
    I2C1(0) = PE | ACK | (n == 2 ? POS : 0);
    start(a << 1 | 1);
    if (n == 1) { I2C1(0) &= ~ACK; (void)I2C1(0x18); I2C1(0) |= STOP; while (!(I2C1(0x14) & RXNE)) { } *data = I2C1(0x10); return; }
    if (n == 2) (void)I2C1(0x18), I2C1(0) &= ~ACK;
    else {
        (void)I2C1(0x18);
        for (; n > 3; n--) { while (!(I2C1(0x14) & RXNE)) { } *data++ = I2C1(0x10); }
        while (!(I2C1(0x14) & BTF)) { }
        I2C1(0) &= ~ACK;
        *data++ = I2C1(0x10);
    }
    while (!(I2C1(0x14) & BTF)) { }
    I2C1(0) |= STOP;
    *data++ = I2C1(0x10);
    *data = I2C1(0x10);
}
static uint32_t spi(uint32_t v) {
    while (!(SPI1(8) & 2)) { }
    SPI1(0x0C) = v;
    while (!(SPI1(8) & 1)) { }
    v = SPI1(0x0C);
    while (SPI1(8) & 0x80) { }
    return v;
}
static void show(const char *name, const uint8_t *d, int n) { text(name); while (n--) { put(' '); hex(*d++, 2); } put('\n'); }

int main(void) {
    uint8_t d[8];
    RCC(0x30) |= 3; RCC(0x40) |= 1u << 21; RCC(0x44) |= 1u << 12 | 1u << 4;
    RCC(8) = 4u << 10 | 5u << 13;                       /* APB1 = 16 MHz / 2, APB2 = 16 MHz / 4 */
    USART1(8) = 35; USART1(0x0C) = 0x2008;
    GPIOB(0x20) = 0x44000000; GPIOB(4) = 0xC0; GPIOB(0) = 0xA000;        /* PB6, PB7: AF4, open drain, no pull-up */
    I2C1(4) = 8; I2C1(0x1C) = 0x8000 | 7; I2C1(0x20) = 3; I2C1(0) = PE;  /* 381 kHz */
    GPIOA(0x18) = 0x18; GPIOA(0x20) = 0x55500000; GPIOA(0) = 2u << 10 | 2u << 12 | 2u << 14 | 1u << 6 | 1u << 8;

    text("absent "); put('0' + write(0x33, d, 1)); put('\n');
    read(0x49, 0, d, 2); show("lm75", d, 2);
    static const uint8_t limit[] = {3, 0x12, 0x80};
    write(0x49, limit, 3);
    read(0x49, 3, d, 2); show("limit", d, 2);
    read(0x49, 1, d, 1); show("config", d, 1);
    read(0x68, 0, d, 7); show("ds3231", d, 7);
    read(0x68, 4, d, 3); show("date", d, 3);

    SPI1(0) = 0x347; SPI1(0) |= 0;                      /* mode 3, master, PCLK / 2, software chip select */
    GPIOA(0x18) = 1u << 19;
    spi(0x9F); d[0] = spi(0); d[1] = spi(0); d[2] = spi(0);
    GPIOA(0x18) = 1u << 3;
    show("flash", d, 3);
    SPI1(0) = 0; SPI1(0) = 0x344 | 0x800;               /* mode 0, 16 bits */
    REG(0xE000E104) = 1u << 3; SPI1(4) = 0x40;          /* interrupt 35 at the end of the word */
    GPIOA(0x18) = 1u << 20;
    SPI1(0x0C) = 0x3000 | 2048;
    while (!interrupts) { }
    while (SPI1(8) & 0x80) { }
    GPIOA(0x18) = 1u << 4;
    text("interrupts "); put('0' + interrupts); text("\ndone\n");
    for (;;) { }
}

void Reset_Handler(void) {
    for (uint32_t *from = &_sidata, *to = &_sdata; to < &_edata; ) *to++ = *from++;
    for (uint32_t *to = &_sbss; to < &_ebss; ) *to++ = 0;
    main();
    for (;;) { }
}
static void fault(void) { for (;;) { } }
__attribute__((section(".vectors"), used)) void (*const vectors[52])(void) =
    {(void (*)(void))&_estack, Reset_Handler, fault, fault, [16 + 35] = SPI1_IRQHandler};