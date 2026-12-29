/* Twenty devices on one I2C bus at 400 kHz. Prints what it reads; the test knows what is on the board. */
#include "bus.h"

static const uint8_t PROGMEM addresses[] = {0x18, 0x20, 0x27, 0x29, 0x2C, 0x3C, 0x40, 0x41, 0x42, 0x44, 0x48, 0x49, 0x4C, 0x50,
                                            0x51, 0x60, 0x61, 0x68, 0x76, 0x77};

static int16_t ads(uint8_t channel) {           /* single conversion, 4.096 V full scale, 860 per second */
    SEND(0x48, 1, 0xC3 | channel << 4, 0xE3);
    uint8_t b[2];
    do twi_regs(0x48, 1, b, 2); while (!(b[0] & 0x80));
    return twi_word(0x48, 0);
}

/* 32-bit integer compensation from the BMP280 / BME280 data sheets */
static int32_t t_fine;
static uint16_t le16(const uint8_t *p) { return (uint16_t)p[1] << 8 | p[0]; }
static int32_t bosch_t(const uint8_t *c, int32_t adc) {
    int32_t T1 = le16(c), T2 = (int16_t)le16(c + 2), T3 = (int16_t)le16(c + 4);
    int32_t v1 = (((adc >> 3) - (T1 << 1)) * T2) >> 11;
    int32_t v2 = (((((adc >> 4) - T1) * ((adc >> 4) - T1)) >> 12) * T3) >> 14;
    t_fine = v1 + v2;
    return (t_fine * 5 + 128) >> 8;
}
static uint32_t bosch_p(const uint8_t *c, int32_t adc) {
#define P(n) ((int32_t)(int16_t)le16(c + 4 + 2 * n))
    int32_t v1 = (t_fine >> 1) - 64000L, v2 = (((v1 >> 2) * (v1 >> 2)) >> 11) * P(6);
    v2 += (v1 * P(5)) << 1;
    v2 = (v2 >> 2) + (P(4) << 16);
    v1 = (((P(3) * (((v1 >> 2) * (v1 >> 2)) >> 13)) >> 3) + ((P(2) * v1) >> 1)) >> 18;
    v1 = ((32768L + v1) * (int32_t)le16(c + 6)) >> 15;
    uint32_t p = ((uint32_t)(1048576L - adc) - (v2 >> 12)) * 3125;
    p = p < 0x80000000UL ? (p << 1) / (uint32_t)v1 : (p / (uint32_t)v1) * 2;
    v1 = (P(9) * (int32_t)(((p >> 3) * (p >> 3)) >> 13)) >> 12;
    v2 = ((int32_t)(p >> 2) * P(8)) >> 13;
    return p + ((v1 + v2 + P(7)) >> 4);
}
static uint32_t bosch_h(const uint8_t *e, uint8_t H1, int32_t adc) {
    int32_t H2 = (int16_t)le16(e), H3 = e[2], H4 = (int32_t)(int8_t)e[3] << 4 | (e[4] & 15), H5 = (int32_t)(int8_t)e[5] << 4 | e[4] >> 4;
    int32_t H6 = (int8_t)e[6], x = t_fine - 76800L;
    x = (((adc << 14) - (H4 << 20) - H5 * x + 16384L) >> 15) *
        (((((((x * H6) >> 10) * (((x * H3) >> 11) + 32768L)) >> 10) + 2097152L) * H2 + 8192L) >> 14);
    x -= ((((x >> 15) * (x >> 15)) >> 7) * (int32_t)H1) >> 4;
    x = x < 0 ? 0 : x > 419430400L ? 419430400L : x;
    return x >> 12;
}
static void bosch(uint8_t a) {
    uint8_t id, c[25], e[7], d[8];
    twi_regs(a, 0xD0, &id, 1);
    twi_regs(a, 0x88, c, 24);
    twi_regs(a, 0xA1, c + 24, 1);
    twi_regs(a, 0xE1, e, 7);
    if (id == 0x60) SEND(a, 0xF2, 1);
    SEND(a, 0xF4, 0x25);                        /* forced mode, all oversampling 1 */
    do twi_regs(a, 0xF3, d, 1); while (d[0] & 8);
    twi_regs(a, 0xF7, d, 8);
    int32_t t = bosch_t(c, (int32_t)d[3] << 12 | (uint16_t)d[4] << 4 | d[5] >> 4);
    uint32_t p = bosch_p(c, (int32_t)d[0] << 12 | (uint16_t)d[1] << 4 | d[2] >> 4);
    uint32_t h = id == 0x60 ? bosch_h(e, c[24], be16(d + 6)) : 0;
    SAY("bosch %02X id %02X t %ld p %lu h %lu", a, id, t, p, h);
}

int main(void) {
    uint8_t b[8], i, n = 0;
    uart_begin(16, 0);                          /* 115200 */
    twi_begin(12);
    for (i = 8; i < 0x78; i++) { if (twi_start(i << 1)) n++; twi_stop(); }
    SAY("found %u", n);
    for (i = 0; i < sizeof addresses; i++) if (!twi_write(pgm_read_byte(addresses + i), 0, 0)) SAY("missing %02X", pgm_read_byte(addresses + i));

    SEND(0x60, 0x0A, 0x00);                     /* MCP4725: 2560 / 4096 of the supply, wired to A1 */
    SEND(0x61, 0x40, 0x04, 0x00, 0x42, 0x98, 0x00);      /* MCP4728: A = supply / 4, B = 2048 with 2.048 V, gain 2 */
    SEND(0x2C, 0x00, 64);                       /* AD5241 as a divider: W at 1/4, wired to A2 */
    _delay_ms(2);
    SAY("ads %d %d %d", ads(0), ads(1), ads(2));

    SEND(0x40, 0, 0x39, 0x9F); SEND(0x40, 5, 0x10, 0x00);        /* INA219: 0.1 mA per bit with 0.1 ohm */
    SAY("ina219 %d %u %d %u", (int)twi_word(0x40, 1), twi_word(0x40, 2) >> 3, (int)twi_word(0x40, 4), twi_word(0x40, 3));
    SAY("ina260 %d %u %u id %04X", (int)twi_word(0x41, 1), twi_word(0x41, 2), twi_word(0x41, 3), twi_word(0x41, 0xFE));
    SAY("pac1921 %u %u", twi_word(0x4C, 0x10) >> 6, twi_word(0x4C, 0x12) >> 6);

    bosch(0x76); bosch(0x77);
    SAY("lm75 %d", (int)twi_word(0x49, 0) >> 5);
    SAY("mcp9808 %04X id %04X", twi_word(0x18, 5), twi_word(0x18, 6));
    SEND(0x44, 0x24, 0x00);                     /* SHT31: single shot without holding the clock */
    i = twi_read(0x44, b, 6);                   /* too early: no acknowledge */
    _delay_ms(16);
    twi_read(0x44, b, 6);
    SAY("sht31 early %u t %u h %u crc %02X %02X", i, be16(b), be16(b + 3), b[2], b[5]);
    twi_regs(0x29, 0x03, b, 1); SAY("cap1188 %02X pin %u", b[0], !(PIND & 0x10));
    SEND(0x29, 0x00, 0x00);

    twi_regs(0x68, 0, b, 7);
    SAY("ds3231 20%02x-%02x-%02x %02x:%02x:%02x day %u", b[6], b[5] & 0x1F, b[4], b[2], b[1], b[0], b[3]);
    twi_regs(0x68, 0x11, b, 2); SAY("ds3231 t %d", (int)(int8_t)b[0] * 4 + (b[1] >> 6));
    twi_regs(0x51, 2, b, 7);
    SAY("pcf8563 20%02x-%02x-%02x %02x:%02x:%02x day %u", b[6], b[5] & 0x1F, b[3] & 0x3F, b[2] & 0x3F, b[1] & 0x7F, b[0] & 0x7F, b[4]);

    SEND(0x50, 0x01, 0x3E, 'P', 'y', 'V', 'S', 'M');     /* EEPROM: the write wraps within the page of 64 bytes */
    for (n = 0; !twi_write(0x50, 0, 0); n++) _delay_us(100);
    uint8_t at[2] = {0x01, 0x00};
    twi_write(0x50, at, 2); twi_read(0x50, b, 3);
    SAY("eeprom %c%c%c polls %u", b[0], b[1], b[2], n);
    at[1] = 0x3E; twi_write(0x50, at, 2); twi_read(0x50, b, 2); SAY("eeprom %c%c", b[0], b[1]);

    SEND(0x20, 0x00, 0x00, 0xFF); SEND(0x20, 0x0D, 0xFF); SEND(0x20, 0x14, 0xA5);    /* MCP23017: A out, B in with pull-ups */
    twi_regs(0x20, 0x12, b, 2); SAY("mcp23017 %02X %02X", b[0], b[1]);
    SEND(0x27, 0x0F); twi_read(0x27, b, 1); SAY("pcf8574 %02X", b[0]);

    SEND(0x42, 0x00, 0x10); SEND(0x42, 0xFE, 121); SEND(0x42, 0x00, 0x20);           /* PCA9685: 50 Hz, auto increment */
    SEND(0x42, 0x06, 0, 0, 0x33, 0x01);         /* channel 0: 307 / 4096 = 1.5 ms */
    SEND(0x42, 0x0A, 0x00, 0x04, 0x00, 0x0C);   /* channel 1: from 1024 to 3072 */

    static const uint8_t PROGMEM setup[] = {0x00, 0xAE, 0x20, 0x00, 0x8D, 0x14, 0xA1, 0xC8, 0xAF, 0x21, 0, 127, 0x22, 0, 7};
    twi_start(0x3C << 1);
    for (i = 0; i < sizeof setup; i++) twi_put(pgm_read_byte(setup + i));
    twi_stop();
    twi_start(0x3C << 1); twi_put(0x40);
    for (uint16_t k = 0; k < 1024; k++) twi_put(k < 128 ? 0xFF : k / 128 == 7 ? 0x80 : (k & 7) == 0 ? 0x18 : 0);
    twi_stop();
    SAY("done");
    for (;;) { }
}