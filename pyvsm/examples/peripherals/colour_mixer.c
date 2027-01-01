/* Colour mixer: an encoder sets the hue, a colour TFT shows it and a strip of WS2812B LEDs lights up in it.
   Pressing the encoder changes between one colour and a rainbow. */
#include "bus.h"

/* PB0 reset, PB1 D/C, PB2 chip select of the ST7735; PD2 CLK, PD3 DT, PD4 SW of the encoder; PD6 data of the LEDs. */
#define LEDS 16
static volatile int16_t hue = 30;
static volatile uint8_t turned = 1;

ISR(INT0_vect) {                                /* CLK has closed: DT tells the direction */
    int16_t h = hue + (PIND & 1 << 3 ? 10 : -10);
    hue = h < 0 ? h + 360 : h >= 360 ? h - 360 : h;
    turned = 1;
}

static void colour_of(int16_t h, uint8_t *rgb) {
    uint8_t sector = h / 60, rise = (uint16_t)(h % 60) * 255 / 60, fall = 255 - rise;
    rgb[0] = sector == 0 || sector == 5 ? 255 : sector == 1 ? fall : sector == 4 ? rise : 0;
    rgb[1] = sector == 1 || sector == 2 ? 255 : sector == 3 ? fall : sector == 0 ? rise : 0;
    rgb[2] = sector == 3 || sector == 4 ? 255 : sector == 5 ? fall : sector == 2 ? rise : 0;
}
static uint16_t packed(const uint8_t *c) { return (uint16_t)(c[0] & 0xF8) << 8 | (uint16_t)(c[1] & 0xFC) << 3 | c[2] >> 3; }

/* ---- ST7735, upright ---- */
static void command(uint8_t c) { PORTB &= ~2; spi(c); PORTB |= 2; }
static void window(uint8_t x, uint8_t y, uint8_t w, uint8_t h) {
    command(0x2A); spi(0); spi(x); spi(0); spi(x + w - 1);
    command(0x2B); spi(0); spi(y); spi(0); spi(y + h - 1);
    command(0x2C);
}
static void fill(uint8_t x, uint8_t y, uint8_t w, uint8_t h, uint16_t c) {
    window(x, y, w, h);
    for (uint16_t n = (uint16_t)w * h; n; n--) { spi(c >> 8); spi(c); }
}
static const uint8_t digits[10][5] PROGMEM = {     /* columns of 7 dots, the lowest bit on top */
    {0x3E, 0x51, 0x49, 0x45, 0x3E}, {0x00, 0x42, 0x7F, 0x40, 0x00}, {0x62, 0x51, 0x49, 0x49, 0x46}, {0x22, 0x41, 0x49, 0x49, 0x36},
    {0x18, 0x14, 0x12, 0x7F, 0x10}, {0x27, 0x45, 0x45, 0x45, 0x39}, {0x3C, 0x4A, 0x49, 0x49, 0x30}, {0x01, 0x71, 0x09, 0x05, 0x03},
    {0x36, 0x49, 0x49, 0x49, 0x36}, {0x06, 0x49, 0x49, 0x29, 0x1E}};
static void digit(uint8_t x, uint8_t y, uint8_t n) {        /* five times as large */
    window(x, y, 25, 35);
    for (uint8_t row = 0; row < 35; row++)
        for (uint8_t column = 0; column < 5; column++) {
            uint8_t on = pgm_read_byte(&digits[n][column]) >> row / 5 & 1 ? 0xFF : 0;
            for (uint8_t k = 0; k < 10; k++) spi(on);
        }
}

/* ---- WS2812B at 16 MHz: 0.375 us high for a zero, 0.8125 us for a one ---- */
static void led(const uint8_t *rgb, uint8_t shift) {
    uint8_t grb[3] = {rgb[1] >> shift, rgb[0] >> shift, rgb[2] >> shift}, high = PORTD | 0x40, low = PORTD & ~0x40;
    for (uint8_t k = 0; k < 3; k++) {
        uint8_t v = grb[k];
        for (uint8_t i = 8; i; i--, v <<= 1) {
            if (v & 0x80) asm volatile("out %0,%1\n rjmp .+0\n rjmp .+0\n rjmp .+0\n rjmp .+0\n rjmp .+0\n rjmp .+0\n out %0,%2\n rjmp .+0\n"
                                       :: "I"(_SFR_IO_ADDR(PORTD)), "r"(high), "r"(low));
            else asm volatile("out %0,%1\n rjmp .+0\n rjmp .+0\n nop\n out %0,%2\n rjmp .+0\n rjmp .+0\n rjmp .+0\n rjmp .+0\n"
                              :: "I"(_SFR_IO_ADDR(PORTD)), "r"(high), "r"(low));
        }
    }
}

int main(void) {
    uint8_t c[3], rainbow = 0, was = 1;
    DDRB |= 0x07; DDRD |= 0x40; PORTD |= 1 << 4;
    PORTB = 0x06; _delay_us(20); PORTB |= 1;
    spi_begin(0, 1);
    _delay_ms(6);
    PORTB &= ~4;                                            /* the display is alone on the bus */
    command(0x11); _delay_ms(120);
    command(0x3A); spi(0x05);
    command(0x36); spi(0xC0);
    fill(0, 0, 128, 160, 0);
    window(0, 8, 128, 20);
    for (uint8_t y = 0; y < 20; y++)
        for (uint8_t x = 0; x < 128; x++) {
            colour_of((uint16_t)x * 45 / 16, c);
            uint16_t v = packed(c);
            spi(v >> 8); spi(v);
        }
    command(0x29);
    EICRA = 1 << ISC01; EIMSK = 1 << INT0; sei();
    for (;;) {
        uint8_t sw = PIND >> 4 & 1;
        if (!sw && was) { rainbow = !rainbow; turned = 1; }
        was = sw;
        if (turned) {
            turned = 0;
            cli(); int16_t h = hue; sei();
            uint8_t x = (uint16_t)h * 16 / 45;
            fill(0, 30, 128, 6, 0);
            fill(x > 124 ? 124 : x, 30, 4, 6, 0xFFFF);
            colour_of(h, c);
            fill(14, 44, 100, 50, packed(c));
            digit(18, 108, h / 100); digit(51, 108, h / 10 % 10); digit(84, 108, h % 10);
            cli();
            for (uint8_t n = 0; n < LEDS; n++) {
                if (rainbow) colour_of((h + n * 22) % 360, c);
                led(c, 2);
            }
            sei();
            _delay_us(60);
        }
        _delay_ms(2);
    }
}
