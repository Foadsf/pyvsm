/* ATmega328P as TWI and SPI slave, by interrupts; it behaves as ../target.c does.
 *
 * I2C address 0x24: the first byte written is a register number, then come its contents; reading goes on from there.
 * It takes its time over a read address, so the clock is stretched. SPI: every byte comes back plus one. */
#include <avr/interrupt.h>
#include <avr/io.h>
#include <util/delay_basic.h>

static volatile uint8_t memory[16] = {0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0xA6, 0xA7};
static volatile uint8_t pointer, first, stops, refused, spi_count;

ISR(TWI_vect) {
    uint8_t status = TWSR & 0xF8;
    if (status == 0x60) first = 1;
    else if (status == 0x80) {
        uint8_t v = TWDR;
        if (first) { pointer = v & 15; first = 0; }
        else memory[pointer++ & 15] = v;
    } else if (status == 0xA8 || status == 0xB8) {
        if (status == 0xA8) _delay_loop_2(600);         /* SCL is held meanwhile */
        TWDR = memory[pointer++ & 15];
    } else if (status == 0xC0) refused++;
    else if (status == 0xA0) stops++;
    TWCR = _BV(TWINT) | _BV(TWEA) | _BV(TWEN) | _BV(TWIE);
}

ISR(SPI_STC_vect) {
    SPDR = SPDR + 1;
    spi_count++;
}

static void put(char c) { while (!(UCSR0A & _BV(UDRE0))) { } UDR0 = c; }
static void text(const char *s) { while (*s) put(*s++); }
static void hex(uint8_t v) { put("0123456789ABCDEF"[v >> 4]); put("0123456789ABCDEF"[v & 15]); }

int main(void) {
    UBRR0 = 12;                                         /* 38400 baud at 8 MHz */
    UCSR0B = _BV(TXEN0);
    TWAR = 0x24 << 1;
    TWCR = _BV(TWEA) | _BV(TWEN) | _BV(TWIE);
    DDRB = _BV(PB4);                                    /* MISO */
    SPCR = _BV(SPE) | _BV(SPIE);
    SPDR = 0x5A;
    sei();
    uint8_t told = 0, mode = 0;
    for (;;) {
        if (!mode && spi_count >= 18 && PINB & _BV(PB2)) {
            mode = 3;
            SPCR = _BV(SPE) | _BV(SPIE) | _BV(CPOL) | _BV(CPHA);
            SPDR = 0x5A;
        }
        if (spi_count >= 36 && (uint8_t)(stops + spi_count) != told) {
            told = stops + spi_count;
            text("stops "); hex(stops); text(" refused "); hex(refused); text(" spi "); hex(spi_count); put('\n');
            text("memory");
            for (uint8_t i = 0; i < 6; i++) { put(' '); hex(memory[i]); }
            put('\n');
        }
    }
}
