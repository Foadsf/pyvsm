/* I2C and SPI made with the USI of the ATtiny chips, as Microchip's application notes AVR310 and AVR319 do.
 *
 * GPL-3.0-or-later. Built by `python scripts/compare_simavr.py --build-small`; tests/test_avr_small.py connects a
 * PCF8574 port expander (address 0x27, P0 to GND) and an MCP3008 converter to the three wires of the USI.
 * simavr has no USI, so the devices are the referee. The results are bytes at the start of the SRAM.
 */
#include <avr/io.h>
#include <util/delay.h>

#define RESULT ((volatile uint8_t *)RAMSTART)
enum { ACK, PINS, NOBODY, ADC_HIGH, ADC_LOW, FAST_HIGH, FAST_LOW, DONE = 15 };

#if defined(__AVR_ATtiny85__)
#define BUS_PORT PORTB
#define BUS_DDR DDRB
#define BUS_PIN PINB
#define DI PB0                                      /* SDA */
#define DO PB1
#define CLOCK PB2                                   /* SCL */
#define SELECT_DDR DDRB
#define SELECT_PORT PORTB
#define SELECT PB3
#elif defined(__AVR_ATtiny84__)
#define BUS_PORT PORTA
#define BUS_DDR DDRA
#define BUS_PIN PINA
#define DI PA6
#define DO PA5
#define CLOCK PA4
#define SELECT_DDR DDRA
#define SELECT_PORT PORTA
#define SELECT PA3
#elif defined(__AVR_ATtiny4313__)
#define BUS_PORT PORTB
#define BUS_DDR DDRB
#define BUS_PIN PINB
#define DI PB5
#define DO PB6
#define CLOCK PB7
#define SELECT_DDR DDRB
#define SELECT_PORT PORTB
#define SELECT PB4
#else
#error "no such chip here"
#endif

/* ------------------------------------------------------------------- I2C */
#define TWO_WIRE (_BV(USIWM1) | _BV(USICS1) | _BV(USICLK))
#define FLAGS (_BV(USISIF) | _BV(USIOIF) | _BV(USIPF) | _BV(USIDC))

static uint8_t clock_bits(uint8_t status)
{
    USISR = status;
    do {
        _delay_us(5);
        USICR = TWO_WIRE | _BV(USITC);              /* SCL high */
        while (!(BUS_PIN & _BV(CLOCK)))
            ;
        _delay_us(4);
        USICR = TWO_WIRE | _BV(USITC);              /* SCL low */
    } while (!(USISR & _BV(USIOIF)));
    _delay_us(5);
    status = USIDR;
    USIDR = 0xFF;
    BUS_DDR |= _BV(DI);
    return status;
}

static void start(void)
{
    BUS_PORT |= _BV(CLOCK);
    while (!(BUS_PIN & _BV(CLOCK)))
        ;
    _delay_us(5);
    BUS_PORT &= ~_BV(DI);
    _delay_us(4);
    BUS_PORT &= ~_BV(CLOCK);
    BUS_PORT |= _BV(DI);
}

static void stop(void)
{
    BUS_PORT &= ~_BV(DI);
    BUS_PORT |= _BV(CLOCK);
    while (!(BUS_PIN & _BV(CLOCK)))
        ;
    _delay_us(4);
    BUS_PORT |= _BV(DI);
    _delay_us(5);
}

/* 1 if a device acknowledged */
static uint8_t send(uint8_t byte)
{
    BUS_PORT &= ~_BV(CLOCK);
    USIDR = byte;
    clock_bits(FLAGS);                              /* 16 edges */
    BUS_DDR &= ~_BV(DI);
    return !(clock_bits(FLAGS | 0x0E) & 1);         /* 2 edges */
}

static uint8_t receive(void)
{
    uint8_t byte;
    BUS_DDR &= ~_BV(DI);
    byte = clock_bits(FLAGS);
    USIDR = 0xFF;                                   /* not acknowledged: the last one */
    clock_bits(FLAGS | 0x0E);
    return byte;
}

static void i2c(void)
{
    BUS_PORT |= _BV(DI) | _BV(CLOCK);
    BUS_DDR |= _BV(DI) | _BV(CLOCK);
    USIDR = 0xFF;
    USICR = TWO_WIRE;
    USISR = FLAGS;
    start();
    RESULT[ACK] = send(0x27 << 1);
    send(0xA5);                                     /* P7..P0 */
    stop();
    start();
    send(0x27 << 1 | 1);
    RESULT[PINS] = receive();
    stop();
    start();
    RESULT[NOBODY] = send(0x50 << 1);
    stop();
    USICR = 0;
    BUS_DDR &= ~(_BV(DI) | _BV(CLOCK));
    BUS_PORT &= ~(_BV(DI) | _BV(CLOCK));
}

/* ------------------------------------------------------------------- SPI */
/* The clock from the software strobe of USITC, counted by the unit; DI is sampled on the rising edge. */
static uint8_t exchange(uint8_t byte)
{
    USIDR = byte;
    USISR = _BV(USIOIF);
    do
        USICR = _BV(USIWM0) | _BV(USICS1) | _BV(USICLK) | _BV(USITC);
    while (!(USISR & _BV(USIOIF)));
    return USIDR;
}

/* The fastest way: the second write of each pair toggles the clock back and shifts. */
static uint8_t exchange_fast(uint8_t byte)
{
    uint8_t i;
    USIDR = byte;
    for (i = 0; i < 8; i++) {
        USICR = _BV(USIWM0) | _BV(USITC);
        USICR = _BV(USIWM0) | _BV(USITC) | _BV(USICLK);
    }
    return USIDR;
}

static void spi(void)
{
    SELECT_PORT |= _BV(SELECT);
    SELECT_DDR |= _BV(SELECT);
    BUS_DDR |= _BV(DO) | _BV(CLOCK);
    SELECT_PORT &= ~_BV(SELECT);                    /* MCP3008, channel 0 against ground */
    exchange(0x01);
    RESULT[ADC_HIGH] = exchange(0x80) & 3;
    RESULT[ADC_LOW] = exchange(0);
    SELECT_PORT |= _BV(SELECT);
    _delay_us(5);
    SELECT_PORT &= ~_BV(SELECT);
    exchange_fast(0x01);
    RESULT[FAST_HIGH] = exchange_fast(0x80) & 3;
    RESULT[FAST_LOW] = exchange_fast(0);
    SELECT_PORT |= _BV(SELECT);
    USICR = 0;
}

int main(void)
{
    uint8_t i;
    for (i = 0; i < 16; i++)
        RESULT[i] = 0;
    _delay_us(100);
    i2c();
    spi();
    RESULT[DONE] = 0xA5;
    for (;;)
        ;
}
