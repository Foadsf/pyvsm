/* I2C1 and SPI1 as target, by interrupts, in the order of HAL_I2C_Slave_* and HAL_SPI_TransmitReceive_IT.
 *
 * I2C address 0x24: the first byte written is a register number, then come its contents; reading goes on from there.
 * It takes its time over a read address, so the clock is stretched. SPI: every byte comes back plus one, in the
 * next transfer. SPI mode 0 until the controller changes it: the target follows the idle level of SCK. */
#include "bus.h"

static volatile uint8_t memory[16] = {0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0xA6, 0xA7};
static volatile uint32_t pointer, first, stops, refused, spi_count;

void I2C1_EV_IRQHandler(void) {
    uint32_t sr1 = I2C1(SR1);
    if (sr1 & ADDR) {
        if (I2C1(SR2) & 4) pause(1500);                 /* a read: prepare the data while SCL is held */
        else first = 1;
        return;
    }
    if (sr1 & RXNE) {
        uint8_t v = (uint8_t)I2C1(DR);
        if (first) { pointer = v & 15; first = 0; }
        else memory[pointer++ & 15] = v;
    } else if (sr1 & TXE && I2C1(SR2) & 4) {
        I2C1(DR) = memory[pointer++ & 15];
    }
    if (sr1 & STOPF) { stops++; I2C1(CR1) |= 1; }
}
void I2C1_ER_IRQHandler(void) {
    if (I2C1(SR1) & AF) { I2C1(SR1) = ~(uint32_t)AF; refused++; pointer--; }
}
void SPI1_IRQHandler(void) {
    if (SPI1(8) & 1) {
        uint8_t v = (uint8_t)SPI1(0x0C);
        SPI1(0x0C) = (uint8_t)(v + 1);
        spi_count++;
    }
}

int main(void) {
    clocks_and_uart();
#ifdef F1
    REG(GPIOA) = 0x4B444444u;                           /* PA4, PA5, PA7 inputs, PA6 alternate */
    I2C1(CR2) = 8;
#else
    REG(GPIOA + 0x20) = 0x55550000u;
    REG(GPIOA) = 0xA8000000u | 2u << 8 | 2u << 10 | 2u << 12 | 2u << 14 | 2u << 18;
    I2C1(CR2) = 16;
#endif
    I2C1(OAR1) = 0x4000 | 0x24 << 1;
    I2C1(CR1) = 1;
    I2C1(CR1) = 1 | 1u << 10;                           /* ACK */
    I2C1(CR2) |= 7u << 8;                               /* ITERREN, ITEVTEN, ITBUFEN */
    nvic(31); nvic(32); nvic(35);

    SPI1(0) = 0x40;                                     /* slave, hardware NSS, mode 0 */
    SPI1(4) = 1u << 6;                                  /* RXNEIE */
    SPI1(0x0C) = 0x5A;

    uint32_t told = 0, mode = 0;
    for (;;) {
        /* The controller goes from mode 0 to mode 3: SCK then idles high while we are not selected. */
        if (REG(GPIOA + (BSRR == 0x10 ? 8 : 0x10)) & 1u << 4 && !mode && spi_count >= 18) {
            mode = 3;
            SPI1(0) = 0;
            SPI1(0) = 0x43;
            SPI1(0x0C) = 0x5A;
        }
        if (stops + spi_count != told && spi_count >= 36) {
            told = stops + spi_count;
            text("stops "); hex(stops); text(" refused "); hex(refused); text(" spi "); hex(spi_count); put('\n');
            show("memory", (const uint8_t *)memory, 6);
        }
    }
}
