/* Signal generator on SPI: the potentiometer at the MCP3008 sets the frequency of the AD9833, the MAX7219 shows it. */
#include "bus.h"

enum { ADC_CS = 1 << 0, DDS_CS = 1 << 1, LED_CS = 1 << 2 };             /* PD5, PD6, PD7 */
#define SELECT(cs) (PORTD &= ~((cs) << 5))
#define RELEASE(cs) (PORTD |= (cs) << 5)

static uint16_t read_adc(void) {
    SELECT(ADC_CS);
    spi(1);                                             /* start bit */
    uint8_t high = spi(0x80), low;                      /* single-ended, channel 0 */
    low = spi(0);
    RELEASE(ADC_CS);
    return (high & 3) << 8 | low;
}
static void dds(uint16_t word) { SELECT(DDS_CS); spi(word >> 8); spi(word); RELEASE(DDS_CS); }
static void led(uint8_t reg, uint8_t v) { SELECT(LED_CS); spi(reg); spi(v); RELEASE(LED_CS); }

int main(void) {
    uint16_t last = 0;
    PORTD |= 0xE0; DDRD |= 0xE0;
    uart_begin(16, 0);
    spi_begin(0, 0);
    led(0x0F, 0); led(0x0B, 7); led(0x09, 0xFF); led(0x0A, 10); led(0x0C, 1);
    dds(0x2100);                                        /* in reset, frequency in two halves */
    for (;;) {
        uint16_t hz = 100 + 2 * read_adc();             /* 100..2146 Hz */
        if (hz != last) {
            last = hz;
            uint32_t word = (((uint64_t)hz << 28) + 12500000) / 25000000;       /* master clock 25 MHz */
            SPCR = (1 << SPE) | (1 << MSTR) | (1 << CPOL) | (1 << SPR0);        /* the AD9833 needs mode 2 */
            dds(0x4000 | (word & 0x3FFF)); dds(0x4000 | word >> 14); dds(0x2000);
            SPCR = (1 << SPE) | (1 << MSTR) | (1 << SPR0);
            SAY("%u Hz", hz);
            for (uint8_t digit = 1; digit <= 8; digit++, hz /= 10) led(digit, hz ? hz % 10 : 0x0F);
        }
        _delay_ms(20);
    }
}