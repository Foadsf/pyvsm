/* ADC, USART, SPI, I2C and a timer, all by DMA, on the STM32F103 (-DF1) or the STM32F405 (-DF4).
 *
 * Written from RM0008 and RM0090, in the order of operations of ST's HAL: a stream is set up disabled, its flags are
 * cleared and its interrupts enabled before it is switched on; the peripheral asks last.
 *
 * PA0, PA1: analog inputs. PA9, PA10: USART1. PA4, PA5, PA7: MAX7219. PB6, PB7: LM75 and SSD1306. PB0: a square wave
 * that a timer writes by DMA.
 */
#include "chip.h"

#define SAMPLES 64                              /* conversions in the buffer, two channels */
static volatile uint16_t adc_buffer[SAMPLES];
static volatile uint32_t half_average[2], halves, completes, errors;
static volatile uint8_t rx_ring[32], line[96], rx_idle, tx_busy, spi_busy, i2c_tx_done, i2c_rx_done;
static volatile uint32_t rx_old, rx_length;
static char out[128];
static uint32_t wave[2] = {1u << 0, 1u << 16};  /* BSRR: PB0 high, PB0 low */

/* ------------------------------------------------------------------------------------------------ interrupts */
static void average(int first) {
    uint32_t a = 0, b = 0;
    for (int i = first; i < first + SAMPLES / 2; i += 2) { a += adc_buffer[i]; b += adc_buffer[i + 1]; }
    half_average[0] = a / (SAMPLES / 4);
    half_average[1] = b / (SAMPLES / 4);
}

void ADC_DMA_IRQHandler(void) {
    uint32_t flags = dma_flags(&adc_dma);
    dma_clear(&adc_dma, flags);
    if (flags & FLAG_TE) errors++;
    if (flags & FLAG_HT) { halves++; average(0); }
    if (flags & FLAG_TC) { completes++; average(SAMPLES / 2); }
}

static void take_received(void) {
    uint32_t at = sizeof rx_ring - dma_left(&rx_dma);
    while (rx_old != at % sizeof rx_ring) {
        if (rx_length < sizeof line) line[rx_length++] = rx_ring[rx_old];
        rx_old = (rx_old + 1) % sizeof rx_ring;
    }
}

void RX_DMA_IRQHandler(void) {
    dma_clear(&rx_dma, dma_flags(&rx_dma));
    take_received();
}

void USART1_IRQHandler(void) {
    uint32_t sr = USART1_SR;
    if (sr & 1u << 4 && USART1_CR1 & 1u << 4) {  /* IDLE: read SR, then DR */
        (void)USART1_DR;
        take_received();
        rx_idle = 1;
    }
    if (sr & 1u << 6 && USART1_CR1 & 1u << 6) { /* TC after a DMA transfer */
        USART1_CR1 &= ~(1u << 6);
        tx_busy = 0;
    }
}

void TX_DMA_IRQHandler(void) {
    dma_clear(&tx_dma, dma_flags(&tx_dma));
    USART1_CR3 &= ~(1u << 7);                   /* DMAT off, then wait for the last frame */
    USART1_CR1 |= 1u << 6;
}

void SPI_DMA_IRQHandler(void) {
    dma_clear(&spi_dma, dma_flags(&spi_dma));
    SPI1_CR2 &= ~2u;
    while (!(SPI1_SR & 2)) { }
    while (SPI1_SR & 0x80) { }
    cs_high();
    spi_busy = 0;
}

void I2CTX_DMA_IRQHandler(void) {
    dma_clear(&i2ctx_dma, dma_flags(&i2ctx_dma));
    I2C1_CR2 &= ~(1u << 11);
    i2c_tx_done = 1;
}

void I2CRX_DMA_IRQHandler(void) {
    dma_clear(&i2crx_dma, dma_flags(&i2crx_dma));
    I2C1_CR2 &= ~(3u << 11);
    I2C1_CR1 |= 1u << 9;                        /* STOP */
    i2c_rx_done = 1;
}

/* ------------------------------------------------------------------------------------------------ USART */
static void send(int length) {
    while (tx_busy) { }
    tx_busy = 1;
    USART1_SR = ~(1u << 6);
    dma_start(&tx_dma, &USART1_DR, out, length, DMA_FROM_MEMORY | DMA_MINC, DMA_TCIE);
    USART1_CR3 |= 1u << 7;                      /* DMAT */
}

static int put_text(int n, const char *s) { while (*s) out[n++] = *s++; return n; }
static int put_number(int n, uint32_t v) {
    char digits[10];
    int k = 0;
    do digits[k++] = '0' + v % 10; while (v /= 10);
    while (k) out[n++] = digits[--k];
    return n;
}
static int put_hex(int n, uint32_t v) { out[n++] = "0123456789ABCDEF"[v >> 4 & 15]; out[n++] = "0123456789ABCDEF"[v & 15]; return n; }

/* ------------------------------------------------------------------------------------------------ SPI display */
static uint16_t spi_word;
static void max7219(uint8_t reg, uint8_t value) {
    while (spi_busy) { }
    spi_busy = 1;
    spi_word = (uint16_t)(reg << 8 | value);
    cs_low();
    dma_start(&spi_dma, &SPI1_DR, &spi_word, 1, DMA_FROM_MEMORY | DMA_MINC | DMA_HALF, DMA_TCIE);
    SPI1_CR2 |= 2;                              /* TXDMAEN */
    while (spi_busy) { }
}

/* ------------------------------------------------------------------------------------------------ I2C */
static void i2c_address(uint8_t address) {
    I2C1_CR1 |= 1u << 8;                        /* START */
    while (!(I2C1_SR1 & 1)) { }
    I2C1_DR = address;
    while (!(I2C1_SR1 & 2)) { if (I2C1_SR1 & 1u << 10) { errors++; return; } }
    (void)I2C1_SR1;
    (void)I2C1_SR2;
}

static void oled_write(uint8_t control, const uint8_t *data, int n) {
    while (I2C1_SR2 & 2) { }
    i2c_address(0x3C << 1);
    while (!(I2C1_SR1 & 0x80)) { }
    I2C1_DR = control;
    i2c_tx_done = 0;
    dma_start(&i2ctx_dma, &I2C1_DR, data, n, DMA_FROM_MEMORY | DMA_MINC, DMA_TCIE);
    I2C1_CR2 |= 1u << 11;                       /* DMAEN */
    while (!i2c_tx_done) { }
    while (!(I2C1_SR1 & 4)) { }                 /* BTF */
    I2C1_CR1 |= 1u << 9;
}

static void lm75_read(uint8_t *data) {
    while (I2C1_SR2 & 2) { }
    i2c_address(0x49 << 1);
    while (!(I2C1_SR1 & 0x80)) { }
    I2C1_DR = 0;
    while (!(I2C1_SR1 & 4)) { }
    I2C1_CR1 |= 1u << 10;                       /* ACK */
    i2c_rx_done = 0;
    dma_start(&i2crx_dma, &I2C1_DR, data, 2, DMA_MINC, DMA_TCIE);
    I2C1_CR2 |= 1u << 12;                       /* LAST */
    I2C1_CR1 |= 1u << 8;
    while (!(I2C1_SR1 & 1)) { }
    I2C1_DR = 0x49 << 1 | 1;
    while (!(I2C1_SR1 & 2)) { }
    I2C1_CR2 |= 1u << 11;
    (void)I2C1_SR1;
    (void)I2C1_SR2;
    while (!i2c_rx_done) { }
}

/* ------------------------------------------------------------------------------------------------ main */
static const uint8_t oled_setup[] = {0xAE, 0x20, 0x00, 0x8D, 0x14, 0xAF, 0x21, 0, 127, 0x22, 0, 7};
static const uint8_t oled_stripes[16] = {0xFF, 0x00, 0xFF, 0x00, 0xFF, 0x00, 0xFF, 0x00, 0xAA, 0x55, 0xAA, 0x55, 0xAA, 0x55, 0xAA, 0x55};

int main(void) {
    board_init();                               /* clocks, pins, USART1 at 115200, SPI1, I2C1, ADC1 scanning PA0 and PA1 */

    /* HAL_ADC_Start_DMA: the stream first, then the converter is told to ask, then the start */
    dma_start(&adc_dma, &ADC1_DR, (const void *)adc_buffer, SAMPLES, DMA_MINC | DMA_CIRC | DMA_HALF, DMA_TCIE | DMA_HTIE | DMA_TEIE);
    adc_start();

    /* HAL_UARTEx_ReceiveToIdle_DMA */
    dma_start(&rx_dma, &USART1_DR, (const void *)rx_ring, sizeof rx_ring, DMA_MINC | DMA_CIRC, DMA_TCIE | DMA_HTIE);
    (void)USART1_SR;
    (void)USART1_DR;
    USART1_CR3 |= 1u << 6;                      /* DMAR */
    USART1_CR1 |= 1u << 4;                      /* IDLEIE */

    max7219(0x0C, 1);                           /* on */
    max7219(0x09, 0);                           /* no decoding */
    max7219(0x0B, 7);                           /* all rows */
    max7219(0x0F, 0);
    for (int row = 0; row < 8; row++) max7219((uint8_t)(1 + row), (uint8_t)(1 << row));

    oled_write(0x00, oled_setup, sizeof oled_setup);
    oled_write(0x40, oled_stripes, sizeof oled_stripes);
    static uint8_t temperature[2];
    lm75_read(temperature);

    /* a square wave: every update of the timer moves one word to the port, memory to peripheral by DMA */
    dma_start(&wave_dma, &GPIOB_BSRR, wave, 2, DMA_FROM_MEMORY | DMA_MINC | DMA_CIRC | DMA_WORD, 0);
    timer_start();

    int n = put_text(0, "lm75 ");
    n = put_hex(n, temperature[0]);
    n = put_text(n, " ");
    n = put_hex(n, temperature[1]);
    n = put_text(n, "\n");
    send(n);

    uint32_t reported = 0;
    for (;;) {
        if (rx_idle) {
            rx_idle = 0;
            uint32_t length = rx_length;
            n = put_text(0, "rx ");
            n = put_number(n, length);
            n = put_text(n, " ");
            for (uint32_t i = 0; i < length; i++) out[n++] = (char)line[i];
            n = put_text(n, "\n");
            rx_length = 0;
            send(n);
        }
        if (completes - reported >= REPORT) {
            reported = completes;
            n = put_text(0, "adc ");
            n = put_number(n, half_average[0]);
            n = put_text(n, " ");
            n = put_number(n, half_average[1]);
            n = put_text(n, " errors ");
            n = put_number(n, errors);
            n = put_text(n, "\n");
            send(n);
        }
    }
}
