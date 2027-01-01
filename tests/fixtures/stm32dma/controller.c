/* I2C1 and SPI1 as master, polled, in the order of HAL_I2C_Mem_Write / Mem_Read and HAL_SPI_TransmitReceive.
 *
 * The other controller answers I2C address 0x24 with a small register file and echoes SPI bytes plus one. */
#include "bus.h"

void I2C1_EV_IRQHandler(void) { }
void I2C1_ER_IRQHandler(void) { }
void SPI1_IRQHandler(void) { }

static int start(uint8_t address) {                     /* 0: no acknowledge */
    I2C1(CR1) |= 1u << 8;
    while (!(I2C1(SR1) & SB)) { }
    I2C1(DR) = address;
    while (!(I2C1(SR1) & (ADDR | AF))) { }
    if (I2C1(SR1) & AF) { I2C1(SR1) = ~(uint32_t)AF; I2C1(CR1) |= 1u << 9; return 0; }
    return 1;
}
static void send(const uint8_t *data, int n) {
    (void)I2C1(SR2);
    while (n--) { while (!(I2C1(SR1) & TXE)) { } I2C1(DR) = *data++; }
    while (!(I2C1(SR1) & BTF)) { }
}
static int write(const uint8_t *data, int n) {
    while (I2C1(SR2) & 2) { }
    if (!start(0x24 << 1)) return 0;
    send(data, n);
    I2C1(CR1) |= 1u << 9;
    return 1;
}
static void read(uint8_t reg, uint8_t *data, int n) {   /* three bytes or more */
    while (I2C1(SR2) & 2) { }
    I2C1(CR1) |= 1u << 10;
    start(0x24 << 1);
    send(&reg, 1);
    start(0x24 << 1 | 1);                               /* repeated start */
    (void)I2C1(SR2);
    for (; n > 3; n--) { while (!(I2C1(SR1) & RXNE)) { } *data++ = I2C1(DR); }
    while (!(I2C1(SR1) & BTF)) { }
    I2C1(CR1) &= ~(1u << 10);
    *data++ = I2C1(DR);
    I2C1(CR1) |= 1u << 9;
    *data++ = I2C1(DR);
    while (!(I2C1(SR1) & RXNE)) { }
    *data = I2C1(DR);
}
static uint8_t spi(uint8_t v) {
    while (!(SPI1(8) & 2)) { }
    SPI1(0x0C) = v;
    while (!(SPI1(8) & 1)) { }
    return (uint8_t)SPI1(0x0C);
}

int main(void) {
    clocks_and_uart();
#ifdef F1
    REG(GPIOA) = 0xB4B24444u;                           /* PA4 output, PA5 and PA7 alternate */
    I2C1(CR2) = 8; I2C1(CCR) = 40; I2C1(TRISE) = 9;     /* 100 kHz */
#else
    REG(GPIOA + 0x20) = 0x55500000u;
    REG(GPIOA) = 0xA8000000u | 1u << 8 | 2u << 10 | 2u << 12 | 2u << 14 | 2u << 18;
    I2C1(CR2) = 16; I2C1(CCR) = 80; I2C1(TRISE) = 17;
#endif
    REG(GPIOA + BSRR) = 1u << 4;
    I2C1(CR1) = 1;
    pause(4000);                                        /* the other one sets itself up */

    static const uint8_t bytes[] = {0x02, 0x11, 0x22, 0x33};
    text("write "); put('0' + write(bytes, sizeof bytes)); put('\n');
    uint8_t got[5];
    read(0x01, got, 5);
    show("read", got, 5);
    I2C1(CR1) |= 1u << 8;                               /* nobody has this address */
    while (!(I2C1(SR1) & SB)) { }
    I2C1(DR) = 0x55 << 1;
    while (!(I2C1(SR1) & (ADDR | AF))) { }
    text("absent "); put(I2C1(SR1) & AF ? '0' : '1'); put('\n');
    I2C1(SR1) = ~(uint32_t)AF;
    I2C1(CR1) |= 1u << 9;
    read(0x02, got, 3);
    show("again", got, 3);

    /* SPI: mode 0 and mode 3, at PCLK / 16, / 4 and / 2 */
    static const uint8_t rates[] = {3, 1, 0};
    for (int mode = 0; mode < 4; mode += 3)
        for (int r = 0; r < 3; r++) {
            SPI1(0) = 0;
            SPI1(0) = 0x344u | (uint32_t)rates[r] << 3 | (uint32_t)mode;
            pause(200);
            REG(GPIOA + BSRR) = 1u << 20;
            pause(200);
            uint8_t reply[6];
            for (int i = 0; i < 6; i++) {
                reply[i] = spi((uint8_t)(0x40 + 16 * r + i));
                pause(100);                             /* time for the other one to answer */
            }
            while (SPI1(8) & 0x80) { }
            REG(GPIOA + BSRR) = 1u << 4;
            show("spi", reply, 6);
            pause(1000);
        }
    text("done\n");
    for (;;) { }
}
