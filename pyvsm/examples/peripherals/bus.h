/* Small drivers of the ATmega328P for the board tests: TWI, SPI, UART output. Written after the data sheets. */
#ifndef F_CPU
#define F_CPU 16000000UL
#endif
#include <avr/interrupt.h>
#include <avr/io.h>
#include <avr/pgmspace.h>
#include <stdint.h>
#include <stdio.h>
#include <util/delay.h>
#include <util/twi.h>

static int uart_put(char c, FILE *f) {
    while (!(UCSR0A & (1 << UDRE0))) { }
    UDR0 = c;
    return 0;
}
static FILE uart_out = FDEV_SETUP_STREAM(uart_put, NULL, _FDEV_SETUP_WRITE);
static void uart_begin(uint16_t ubrr, uint8_t receive) {
    UBRR0 = ubrr;
    UCSR0A = 1 << U2X0;
    UCSR0B = (1 << TXEN0) | (receive ? 1 << RXEN0 : 0);
    stdout = &uart_out;
}
#define SAY(text, ...) printf_P(PSTR(text "\n"), ##__VA_ARGS__)

/* ---- TWI, 400 kHz at 16 MHz ---- */
static void twi_begin(uint8_t twbr) { TWSR = 0; TWBR = twbr; TWCR = 1 << TWEN; }
static uint8_t twi_wait(void) { while (!(TWCR & (1 << TWINT))) { } return TW_STATUS; }
static uint8_t twi_start(uint8_t address_rw) {
    TWCR = (1 << TWINT) | (1 << TWSTA) | (1 << TWEN);
    uint8_t s = twi_wait();
    if (s != TW_START && s != TW_REP_START) return 0;
    TWDR = address_rw;
    TWCR = (1 << TWINT) | (1 << TWEN);
    s = twi_wait();
    return s == TW_MT_SLA_ACK || s == TW_MR_SLA_ACK;
}
static uint8_t twi_put(uint8_t v) { TWDR = v; TWCR = (1 << TWINT) | (1 << TWEN); return twi_wait() == TW_MT_DATA_ACK; }
static uint8_t twi_get(uint8_t more) { TWCR = (1 << TWINT) | (1 << TWEN) | (more ? 1 << TWEA : 0); twi_wait(); return TWDR; }
static void twi_stop(void) { TWCR = (1 << TWINT) | (1 << TWSTO) | (1 << TWEN); while (TWCR & (1 << TWSTO)) { } }
static uint8_t twi_write(uint8_t a, const uint8_t *data, uint8_t n) {
    uint8_t ok = twi_start(a << 1);
    while (ok && n--) ok = twi_put(*data++);
    twi_stop();
    return ok;
}
static uint8_t twi_read(uint8_t a, uint8_t *data, uint8_t n) {
    uint8_t ok = twi_start(a << 1 | 1);
    if (ok) while (n--) *data++ = twi_get(n != 0);
    twi_stop();
    return ok;
}
#define SEND(a, ...) ({ const uint8_t d_[] = {__VA_ARGS__}; twi_write(a, d_, sizeof d_); })
/* Register read with a repeated start. */
static uint8_t twi_regs(uint8_t a, uint8_t reg, uint8_t *data, uint8_t n) {
    if (!twi_start(a << 1) || !twi_put(reg)) { twi_stop(); return 0; }
    return twi_read(a, data, n);
}
static uint16_t be16(const uint8_t *p) { return (uint16_t)p[0] << 8 | p[1]; }
static uint16_t twi_word(uint8_t a, uint8_t reg) { uint8_t b[2] = {0xEE, 0xEE}; twi_regs(a, reg, b, 2); return be16(b); }

/* ---- SPI, SCK PB5, MOSI PB3, MISO PB4; PB2 has to be an output ---- */
static void spi_begin(uint8_t mode, uint8_t fast) {
    DDRB |= 0x2C;
    SPCR = (1 << SPE) | (1 << MSTR) | mode << CPHA | (fast ? 0 : 1 << SPR0);
    SPSR = 1 << SPI2X;
}
static uint8_t spi(uint8_t v) { SPDR = v; while (!(SPSR & (1 << SPIF))) { } return SPDR; }