/* MSP430G2553 on the bus of two controllers, after the user's guide SLAU144, polled.
 *
 * -DTARGET: USCI_B0 as I2C slave at address 0x24 and USCI_A0 as 4-pin SPI slave, answering as ../target.c does.
 * -DSPI_MODE without it: USCI_B0 as SPI master. Neither: USCI_B0 as I2C master. The masters report on the UART. */
#include <stdint.h>
#define REG8(a) (*(volatile uint8_t *)(a))
#define REG16(a) (*(volatile uint16_t *)(a))
#define IFG2 REG8(0x03)
#define P1IN REG8(0x20)
#define P1OUT REG8(0x21)
#define P1DIR REG8(0x22)
#define P1SEL REG8(0x26)
#define P1SEL2 REG8(0x41)
#define UCA0CTL0 REG8(0x60)
#define UCA0CTL1 REG8(0x61)
#define UCA0BR0 REG8(0x62)
#define UCA0RXBUF REG8(0x66)
#define UCA0TXBUF REG8(0x67)
#define UCB0CTL0 REG8(0x68)
#define UCB0CTL1 REG8(0x69)
#define UCB0BR0 REG8(0x6A)
#define UCB0STAT REG8(0x6D)
#define UCB0RXBUF REG8(0x6E)
#define UCB0TXBUF REG8(0x6F)
#define UCB0I2COA REG16(0x118)
#define UCB0I2CSA REG16(0x11A)
enum { SWRST = 1, STT = 2, STP = 4, TR = 0x10, SMCLK = 0x80, NACK = 8, STTIFG = 2, STPIFG = 4, RXIFG = 4, TXIFG = 8 };

static void pause(uint16_t loops) { while (loops--) __asm volatile("nop"); }

#ifdef TARGET
static uint8_t memory[16];

int main(void) {
    static uint8_t pointer, first, reading, waited, count, mode;
    REG16(0x120) = 0x5A80;
    for (uint8_t i = 0; i < 16; i++) memory[i] = i < 8 ? 0xA0 + i : 0;
    pointer = count = mode = reading = 0;
    P1SEL = P1SEL2 = 0xF6;                          /* P1.1, P1.2, P1.4, P1.5: A0; P1.6, P1.7: B0 */
    UCB0CTL1 = SWRST;
    UCB0CTL0 = 0x07;                                /* I2C slave */
    UCB0I2COA = 0x24;
    UCB0CTL1 = 0;
    UCA0CTL1 = SWRST;
    UCA0CTL0 = 0x80 | 0x20 | 0x04 | 0x01;           /* mode 0, MSB first, STE active low */
    UCA0CTL1 = 0;
    UCA0TXBUF = 0x5A;
    for (;;) {
        if (UCB0STAT & STTIFG) {
            UCB0STAT &= (uint8_t)~STTIFG;
            reading = UCB0CTL1 & TR;
            first = !reading;
            waited = 0;
        }
        if (IFG2 & RXIFG) {
            uint8_t v = UCB0RXBUF;
            if (first) { pointer = v & 15; first = 0; }
            else memory[pointer++ & 15] = v;
        }
        if (reading && IFG2 & TXIFG) {
            if (!waited) { pause(300); waited = 1; }    /* SCL is held meanwhile */
            UCB0TXBUF = memory[pointer++ & 15];
        }
        if (UCB0STAT & STPIFG) {
            UCB0STAT &= (uint8_t)~STPIFG;
            if (reading) pointer--;                     /* one byte was written ahead */
            reading = 0;
        }
        if (IFG2 & 1) {
            uint8_t v = UCA0RXBUF;
            UCA0TXBUF = (uint8_t)(v + 1);
            count++;
        }
        if (!mode && count >= 18 && P1IN & 0x20) {      /* on to mode 3 while not selected */
            mode = 3;
            UCA0CTL1 = SWRST;
            UCA0CTL0 = 0x40 | 0x20 | 0x04 | 0x01;
            UCA0CTL1 = 0;
            UCA0TXBUF = 0x5A;
        }
    }
}
#else
static void put(char c) { while (!(IFG2 & 2)) { } UCA0TXBUF = (uint8_t)c; }
static void text(const char *s) { while (*s) put(*s++); }
static void hex(uint8_t v) { for (int i = 4; i >= 0; i -= 4) { uint8_t n = v >> i & 15; put(n < 10 ? '0' + n : 'A' - 10 + n); } }
static void show(const char *name, const uint8_t *d, uint8_t n) { text(name); while (n--) { put(' '); hex(*d++); } put('\n'); }

#ifndef SPI_MODE
static uint8_t write(uint8_t a, const uint8_t *data, uint8_t n, uint8_t stop) {
    UCB0I2CSA = a;
    UCB0CTL1 |= TR | STT;
    while (!(IFG2 & TXIFG)) { }
    UCB0TXBUF = *data++;
    while (UCB0CTL1 & STT) { }
    if (UCB0STAT & NACK) { UCB0CTL1 |= STP; while (UCB0CTL1 & STP) { } UCB0STAT &= (uint8_t)~NACK; return 0; }
    while (--n) { while (!(IFG2 & TXIFG)) { } UCB0TXBUF = *data++; }
    while (!(IFG2 & TXIFG)) { }
    if (stop) { UCB0CTL1 |= STP; while (UCB0CTL1 & STP) { } }
    return 1;
}
static void read(uint8_t reg, uint8_t *data, uint8_t n) {
    write(0x24, &reg, 1, 0);
    UCB0CTL1 &= (uint8_t)~TR;
    UCB0CTL1 |= STT;                                    /* repeated start */
    while (UCB0CTL1 & STT) { }
    while (n--) {
        if (!n) UCB0CTL1 |= STP;
        while (!(IFG2 & RXIFG)) { }
        *data++ = UCB0RXBUF;
    }
    while (UCB0CTL1 & STP) { }
}
#endif

int main(void) {
    REG16(0x120) = 0x5A80;
    UCA0CTL1 = SWRST | SMCLK;
    UCA0BR0 = 104;                                      /* 9600 baud at 1 MHz */
    UCA0CTL1 = SMCLK;
    P1OUT = 1;
    P1DIR = 1;                                          /* P1.0 is the chip select */
    pause(600);                                         /* the other one sets itself up */
#ifndef SPI_MODE
    P1SEL = P1SEL2 = 0x04 | 0xC0;
    UCB0CTL1 = SWRST | SMCLK;
    UCB0CTL0 = 0x08 | 0x07;                             /* I2C master */
    UCB0BR0 = 10;                                       /* 100 kHz */
    UCB0CTL1 = SMCLK;
    static const uint8_t bytes[] = {0x02, 0x11, 0x22, 0x33};
    uint8_t got[5], none = 0;
    text("write "); put('0' + write(0x24, bytes, sizeof bytes, 1)); put('\n');
    read(0x01, got, 5);
    show("read", got, 5);
    text("absent "); put('0' + write(0x55, &none, 1, 1)); put('\n');
    read(0x02, got, 3);
    show("again", got, 3);
#else
    P1SEL = P1SEL2 = 0x04 | 0xE0;
    static const uint8_t rates[] = {16, 4, 2};
    for (uint8_t mode = 0; mode < 2; mode++)
        for (uint8_t r = 0; r < 3; r++) {
            UCB0CTL1 = SWRST | SMCLK;
            UCB0CTL0 = (uint8_t)(0x08 | 0x01 | 0x20 | (mode ? 0x40 : 0x80));
            UCB0BR0 = rates[r];
            UCB0CTL1 = SMCLK;
            pause(30);
            P1OUT = 0;
            pause(30);
            uint8_t reply[6];
            for (uint8_t i = 0; i < 6; i++) {
                UCB0TXBUF = (uint8_t)(0x40 + 16 * r + i);
                while (!(IFG2 & RXIFG)) { }
                reply[i] = UCB0RXBUF;
                pause(60);                              /* time for the other one to answer */
            }
            P1OUT = 1;
            show("spi", reply, 6);
            pause(300);
        }
#endif
    text("done\n");
    for (;;) { }
}
#endif

__attribute__((naked, section(".reset"), used)) void reset(void) {
    __asm volatile("mov.w #0x0400, r1\n call #main\n");
}
__attribute__((section(".resetvec"), used)) static void (*const vector)(void) = reset;
