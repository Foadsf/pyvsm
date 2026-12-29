/* Weather station on I2C: BME280, DS3231 and an SSD1306 display. Compensation formulas as in the data sheet of the BME280. */
#include "bus.h"
#include <stdlib.h>
#include <string.h>

enum { RTC = 0x68, OLED = 0x3C, SENSOR = 0x76 };

/* 5 x 7 dots, one byte per column, bit 0 on top */
static const char glyphs[] PROGMEM = "0123456789:.-%ChPa'";
static const uint8_t font[][5] PROGMEM = {
    {0x3E, 0x51, 0x49, 0x45, 0x3E}, {0x00, 0x42, 0x7F, 0x40, 0x00}, {0x42, 0x61, 0x51, 0x49, 0x46}, {0x22, 0x41, 0x49, 0x49, 0x36},
    {0x18, 0x14, 0x12, 0x7F, 0x10}, {0x27, 0x45, 0x45, 0x45, 0x39}, {0x3C, 0x4A, 0x49, 0x49, 0x30}, {0x01, 0x71, 0x09, 0x05, 0x03},
    {0x36, 0x49, 0x49, 0x49, 0x36}, {0x06, 0x49, 0x49, 0x29, 0x1E}, {0x00, 0x36, 0x36, 0x00, 0x00}, {0x00, 0x60, 0x60, 0x00, 0x00},
    {0x08, 0x08, 0x08, 0x08, 0x08}, {0x23, 0x13, 0x08, 0x64, 0x62}, {0x3E, 0x41, 0x41, 0x41, 0x22}, {0x7F, 0x08, 0x04, 0x04, 0x78},
    {0x7F, 0x09, 0x09, 0x09, 0x06}, {0x20, 0x54, 0x54, 0x54, 0x78}, {0x00, 0x07, 0x05, 0x07, 0x00}};

static uint16_t twice(uint8_t v) {                      /* every dot becomes two dots high */
    uint16_t out = 0;
    for (uint8_t i = 0; i < 8; i++) if (v >> i & 1) out |= 3u << 2 * i;
    return out;
}

static void show(uint8_t page, const char *text) {      /* ten characters of 12 x 16 dots */
    SEND(OLED, 0x00, 0x21, 0, 127, 0x22, page, page + 1, 0x20, 0x00);
    for (uint8_t half = 0; half < 2; half++) {
        twi_start(OLED << 1);
        twi_put(0x40);
        const char *c = text;
        for (uint8_t n = 0; n < 10; n++) {
            const char *at = *c ? strchr_P(glyphs, *c++) : 0;
            for (uint8_t x = 0; x < 6; x++) {
                uint8_t bits = at && x < 5 ? pgm_read_byte(&font[at - glyphs][x]) : 0;
                uint8_t v = twice(bits) >> 8 * half;
                twi_put(v); twi_put(v);
            }
        }
        for (uint8_t x = 0; x < 8; x++) twi_put(0);
        twi_stop();
    }
}

static uint16_t T1, P1;
static int16_t T2, T3, P[10], H2, H4, H5;
static uint8_t H1, H3;
static int8_t H6;
static int32_t fine;

static void calibration(void) {
    uint8_t d[26];
    twi_regs(SENSOR, 0x88, d, 26);
    T1 = d[0] | d[1] << 8; T2 = d[2] | d[3] << 8; T3 = d[4] | d[5] << 8;
    P1 = d[6] | d[7] << 8;
    for (uint8_t i = 2; i < 10; i++) P[i] = d[4 + 2 * i] | d[5 + 2 * i] << 8;
    H1 = d[25];
    twi_regs(SENSOR, 0xE1, d, 7);
    H2 = d[0] | d[1] << 8; H3 = d[2];
    H4 = (int8_t)d[3] * 16 | (d[4] & 15); H5 = (int8_t)d[5] * 16 | d[4] >> 4; H6 = d[6];
}
static int32_t temperature(int32_t adc) {               /* 0.01 C */
    int32_t a = (((adc >> 3) - ((int32_t)T1 << 1)) * T2) >> 11, b = (adc >> 4) - (int32_t)T1;
    fine = a + ((((b * b) >> 12) * T3) >> 14);
    return (fine * 5 + 128) >> 8;
}
static uint32_t pressure(int32_t adc) {                 /* Pa / 256 */
    int64_t a = (int64_t)fine - 128000, b = a * a * P[6];
    b += (a * P[5]) << 17;
    b += (int64_t)P[4] << 35;
    a = ((a * a * P[3]) >> 8) + ((a * P[2]) << 12);
    a = ((((int64_t)1 << 47) + a) * P1) >> 33;
    if (!a) return 0;
    int64_t p = ((((int64_t)(1048576 - adc)) << 31) - b) * 3125 / a;
    a = ((int64_t)P[9] * (p >> 13) * (p >> 13)) >> 25;
    b = ((int64_t)P[8] * p) >> 19;
    return ((p + a + b) >> 8) + ((int64_t)P[7] << 4);
}
static uint32_t humidity(int32_t adc) {                 /* % / 1024 */
    int32_t v = fine - 76800;
    v = ((((adc << 14) - ((int32_t)H4 << 20) - (int32_t)H5 * v) + 16384) >> 15) *
        (((((((v * H6) >> 10) * (((v * (int32_t)H3) >> 11) + 32768)) >> 10) + 2097152) * H2 + 8192) >> 14);
    v -= ((((v >> 15) * (v >> 15)) >> 7) * (int32_t)H1) >> 4;
    v = v < 0 ? 0 : v > 419430400 ? 419430400 : v;
    return v >> 12;
}

int main(void) {
    uint8_t d[8], last = 0xFF;
    char line[14];
    uart_begin(16, 0);
    twi_begin(12);
    SEND(OLED, 0x00, 0xAE, 0x8D, 0x14, 0xA1, 0xC8, 0xAF);
    calibration();
    SEND(SENSOR, 0xF2, 1);
    SEND(SENSOR, 0xF4, 0x27);                           /* all three quantities, normal mode */
    for (;;) {
        twi_regs(RTC, 0, d, 7);
        if (d[0] == last) { _delay_ms(20); continue; }
        last = d[0];
        sprintf_P(line, PSTR(" %02x:%02x:%02x"), d[2], d[1], d[0]);
        show(0, line);
        printf_P(PSTR("20%02x-%02x-%02x%s"), d[6], d[5] & 0x1F, d[4], line);
        twi_regs(SENSOR, 0xF7, d, 8);
        int32_t t = temperature((int32_t)d[3] << 12 | (int32_t)d[4] << 4 | d[5] >> 4);
        uint32_t p = pressure((int32_t)d[0] << 12 | (int32_t)d[1] << 4 | d[2] >> 4) / 256;
        uint32_t h = humidity((int32_t)d[6] << 8 | d[7]);
        uint16_t tenths = (labs(t) + 5) / 10;
        sprintf_P(line, PSTR("%c%3u.%u'C"), t < 0 ? '-' : ' ', tenths / 10, tenths % 10);
        show(2, line); printf(" %s", line);
        tenths = (h * 10 + 512) / 1024;
        sprintf_P(line, PSTR(" %3u.%u %%"), tenths / 10, tenths % 10);
        show(4, line); printf(" %s", line);
        tenths = (p + 5) / 10;
        sprintf_P(line, PSTR("%4u.%u hPa"), tenths / 10, tenths % 10);
        show(6, line); printf(" %s\n", line);
    }
}