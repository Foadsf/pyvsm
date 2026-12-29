/* MSP430G2553: USCI_B0 as I2C master on P1.6 / P1.7, then as SPI master on P1.5..P1.7 (compiled twice), after the user's guide SLAU144.
 * The results go to the UART at 9600 baud. */
#include <stdint.h>
#define REG8(a) (*(volatile uint8_t *)(a))
#define REG16(a) (*(volatile uint16_t *)(a))
#define P1OUT REG8(0x21)
#define P1DIR REG8(0x22)
#define P1SEL REG8(0x26)
#define P1SEL2 REG8(0x41)
#define P2OUT REG8(0x29)
#define P2DIR REG8(0x2A)
#define IFG2 REG8(0x03)
#define UCB0CTL0 REG8(0x68)
#define UCB0CTL1 REG8(0x69)
#define UCB0BR0 REG8(0x6A)
#define UCB0STAT REG8(0x6D)
#define UCB0RXBUF REG8(0x6E)
#define UCB0TXBUF REG8(0x6F)
#define UCB0I2CSA REG16(0x11A)
enum { SWRST = 1, STT = 2, STP = 4, TR = 0x10, SMCLK = 0x80, NACK = 8, RXIFG = 4, TXIFG = 8 };

static void put(char c) { while (!(IFG2 & 2)) { } REG8(0x67) = (uint8_t)c; }
static void text(const char *s) { while (*s) put(*s++); }
static void hex(uint8_t v) { for (int i = 4; i >= 0; i -= 4) { uint8_t n = v >> i & 15; put(n < 10 ? '0' + n : 'A' - 10 + n); } put(' '); }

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
static void read(uint8_t a, uint8_t reg, uint8_t *data, uint8_t n) {
    write(a, &reg, 1, 0);
    UCB0CTL1 &= (uint8_t)~TR;
    UCB0CTL1 |= STT;
    while (UCB0CTL1 & STT) { }
    while (n--) {
        if (!n) UCB0CTL1 |= STP;                        /* during the last byte */
        while (!(IFG2 & RXIFG)) { }
        *data++ = UCB0RXBUF;
    }
    while (UCB0CTL1 & STP) { }
}
#endif

int main(void) {
    uint8_t d[7];
    P1SEL = 0xC6; P1SEL2 = 0xC6;                        /* UART on P1.1 / P1.2, B0 on P1.6 / P1.7 */
    REG8(0x61) = SMCLK | SWRST; REG8(0x62) = 104; REG8(0x63) = 0; REG8(0x61) = SMCLK;
#ifndef SPI_MODE
    UCB0CTL1 = SMCLK | SWRST; UCB0CTL0 = 0x0F; UCB0BR0 = 10; REG8(0x6B) = 0; UCB0CTL1 = SMCLK;
    d[0] = 0; text("absent "); hex(write(0x33, d, 1, 1));
    read(0x49, 0, d, 2); text("\nlm75 "); hex(d[0]); hex(d[1]);
    static const uint8_t limit[] = {3, 0x12, 0x80};
    write(0x49, limit, 3, 1);
    read(0x49, 3, d, 2); text("\nlimit "); hex(d[0]); hex(d[1]);
    read(0x49, 1, d, 1); text("\nconfig "); hex(d[0]);
    read(0x68, 0, d, 7); text("\nds3231 "); for (uint8_t i = 0; i < 7; i++) hex(d[i]);
#else
    P1SEL |= 0x20; P1SEL2 |= 0x20; P2OUT = 3; P2DIR = 3;
    UCB0CTL1 = SMCLK | SWRST; UCB0CTL0 = 0xA9; UCB0BR0 = 2; REG8(0x6B) = 0; UCB0CTL1 = SMCLK;     /* mode 0, highest bit first */
    P2OUT = 2;
    static const uint8_t ask[] = {0x9F, 0, 0, 0};
    for (uint8_t i = 0; i < 4; i++) { while (!(IFG2 & TXIFG)) { } UCB0TXBUF = ask[i]; while (!(IFG2 & RXIFG)) { } d[i] = UCB0RXBUF; }
    P2OUT = 3; text("flash "); hex(d[1]); hex(d[2]); hex(d[3]);
    P2OUT = 1; UCB0TXBUF = 0x38; while (!(IFG2 & TXIFG)) { } UCB0TXBUF = 0x00; while (UCB0STAT & 1) { } P2OUT = 3;
#endif
    text("\ndone\n");
    for (;;) { }
}

__attribute__((naked, section(".reset"), used)) void reset(void) {
    __asm__("mov #0x0400, r1\n mov #0x5A80, &0x0120\n call #main");
}
__attribute__((section(".resetvec"), used)) void (*const reset_vector)(void) = reset;