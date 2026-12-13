/* CHC-102WR Industrial Control System V1.0 — ATmega328P Firmware (GPL-3.0-or-later)
 *
 * Runs natively on libsimavr inside PyVSM, coupled to an ngspice thermal/I/O plant:
 *   PC0 (ADC0) : Analog temperature sensor (0..5 V -> 32.0..132.0 degF; 2.125 V = 74.5 degF)
 *   PB0        : Heater drive output (HIGH = heating, LOW = off)
 *   PB1        : OUT 34 digital output (active when dial >= 50% or P3.0 manual interlock)
 *   PB2        : OUT 35 digital output (active when dial >= 50% or P3.1 manual interlock)
 *   PD2        : P3.0 slide switch input (manual heater enable when in MANUAL mode)
 *   PD3        : P3.1 slide switch input (auxiliary interlock / OUT 35 override)
 *   PD0 / PD1  : UART0 (38400 baud 8N1) bidirectional ASCII HMI telemetry & command link
 */
#include <avr/io.h>
#include <stdint.h>

#ifndef F_CPU
#define F_CPU 16000000UL
#endif

#define MODE_MANUAL 0
#define MODE_RUN    1
#define MODE_TIMER  2
#define MODE_RESET  3

static uint16_t setup_temp_x10 = 780;  /* 78.0 degF default (matches CHC-102WR HMI) */
static int16_t  temp_offset_x10 = 0;   /* calibration/offset in tenths of degF */
static uint8_t  mode = MODE_MANUAL;
static uint8_t  out34_pct = 30;
static uint8_t  out35_pct = 30;
static uint16_t timer_ticks = 0;
static uint8_t  heater_on = 0;

static void uart_init(void) {
    /* 38400 baud @ 16 MHz (U2X0=0 -> UBRR0 = 25) */
    UBRR0H = 0;
    UBRR0L = 25;
    UCSR0A = 0;
    UCSR0B = (1 << RXEN0) | (1 << TXEN0);
    UCSR0C = (1 << UCSZ01) | (1 << UCSZ00);
}

static void uart_putc(char c) {
    while (!(UCSR0A & (1 << UDRE0))) {
    }
    UDR0 = (uint8_t)c;
}

static void uart_puts(const char *s) {
    while (*s) {
        uart_putc(*s++);
    }
}

static void uart_put_u16(uint16_t v) {
    char buf[6];
    uint8_t i = 0;
    if (v == 0) {
        uart_putc('0');
        return;
    }
    while (v > 0 && i < 5) {
        buf[i++] = (char)('0' + (v % 10));
        v /= 10;
    }
    while (i > 0) {
        uart_putc(buf[--i]);
    }
}

static void adc_init(void) {
    /* AVCC reference (5 V), channel ADC0 (PC0) */
    ADMUX = (1 << REFS0);
    /* Enable ADC, prescaler /128 -> 125 kHz ADC clock */
    ADCSRA = (1 << ADEN) | (1 << ADPS2) | (1 << ADPS1) | (1 << ADPS0);
}

static uint16_t adc_read0(void) {
    ADMUX = (1 << REFS0);
    ADCSRA |= (1 << ADSC);
    while (ADCSRA & (1 << ADSC)) {
    }
    return ADC;
}

static uint16_t adc_to_temp_x10(uint16_t adc_raw) {
    /* 0..1023 -> 32.0..132.0 degF (tenths) + user calibration offset */
    int32_t t = 320L + (int32_t)(((uint32_t)adc_raw * 1000UL + 511UL) / 1023UL);
    t += temp_offset_x10;
    if (t < 0) t = 0;
    if (t > 2000) t = 2000;
    return (uint16_t)t;
}

static uint16_t parse_u16(const char *s) {
    uint16_t v = 0;
    while (*s >= '0' && *s <= '9') {
        v = (uint16_t)(v * 10u + (uint16_t)(*s - '0'));
        s++;
    }
    return v;
}

static int16_t parse_i16(const char *s) {
    int8_t sign = 1;
    if (*s == '-') {
        sign = -1;
        s++;
    } else if (*s == '+') {
        s++;
    }
    return (int16_t)(sign * (int16_t)parse_u16(s));
}

static void send_telemetry(uint16_t temp_x10, uint16_t adc_raw) {
    uint8_t p30 = (PIND & (1 << PD2)) ? 1 : 0;
    uint8_t p31 = (PIND & (1 << PD3)) ? 1 : 0;
    uint8_t d34 = (PORTB & (1 << PB1)) ? 1 : 0;
    uint8_t d35 = (PORTB & (1 << PB2)) ? 1 : 0;

    uart_puts("T=");
    uart_put_u16(temp_x10);
    uart_puts(",S=");
    uart_put_u16(setup_temp_x10);
    uart_puts(",H=");
    uart_putc(heater_on ? '1' : '0');
    uart_puts(",M=");
    if (mode == MODE_RUN) uart_puts("RUN");
    else if (mode == MODE_TIMER) uart_puts("TMR");
    else if (mode == MODE_RESET) uart_puts("RST");
    else uart_puts("MAN");
    uart_puts(",P=");
    uart_putc(p30 ? '1' : '0');
    uart_putc(p31 ? '1' : '0');
    uart_puts(",A=");
    uart_put_u16(out34_pct);
    uart_puts(",B=");
    uart_put_u16(out35_pct);
    uart_puts(",D=");
    uart_putc(d34 ? '1' : '0');
    uart_putc(d35 ? '1' : '0');
    uart_puts(",C=");
    uart_put_u16(timer_ticks);
    uart_puts(",E=");
    uart_put_u16(adc_raw);
    uart_putc('\n');
}

static void update_outputs(uint16_t temp_x10) {
    uint8_t p30 = (PIND & (1 << PD2)) ? 1 : 0;
    uint8_t p31 = (PIND & (1 << PD3)) ? 1 : 0;

    if (mode == MODE_RUN) {
        /* Closed-loop thermostat with +/- 0.5 degF hysteresis */
        if (temp_x10 + 5u <= setup_temp_x10) {
            heater_on = 1;
        } else if (temp_x10 >= setup_temp_x10 + 5u) {
            heater_on = 0;
        }
    } else if (mode == MODE_TIMER) {
        if (timer_ticks > 0) {
            timer_ticks--;
            if (temp_x10 + 5u <= setup_temp_x10) {
                heater_on = 1;
            } else if (temp_x10 >= setup_temp_x10 + 5u) {
                heater_on = 0;
            }
        } else {
            heater_on = 0;
        }
    } else if (mode == MODE_MANUAL) {
        /* Manual mode: P3.0 directly controls heater relay */
        heater_on = p30;
    } else {
        /* MODE_RESET */
        heater_on = 0;
    }

    uint8_t out34_hi = (out34_pct >= 50u) || (mode == MODE_MANUAL && p30);
    uint8_t out35_hi = (out35_pct >= 50u) || p31;

    uint8_t portb = 0;
    if (heater_on) portb |= (1 << PB0);
    if (out34_hi)  portb |= (1 << PB1);
    if (out35_hi)  portb |= (1 << PB2);
    PORTB = portb;
}

static void handle_command(const char *cmd, uint16_t temp_x10, uint16_t adc_raw) {
    switch (cmd[0]) {
        case 'M':
            mode = MODE_MANUAL;
            break;
        case 'R':
            mode = MODE_RUN;
            break;
        case 'T':
            mode = MODE_TIMER;
            timer_ticks = (cmd[1] >= '0' && cmd[1] <= '9') ? parse_u16(cmd + 1) : 60u;
            break;
        case 'X':
            mode = MODE_RESET;
            setup_temp_x10 = 780u;
            temp_offset_x10 = 0;
            out34_pct = 30u;
            out35_pct = 30u;
            timer_ticks = 0;
            heater_on = 0;
            break;
        case 'S': {
            uint16_t v = parse_u16(cmd + 1);
            if (v < 320u) v = 320u;
            if (v > 1300u) v = 1300u;
            setup_temp_x10 = v;
            break;
        }
        case 'O':
            temp_offset_x10 = parse_i16(cmd + 1);
            break;
        case 'A': {
            uint16_t v = parse_u16(cmd + 1);
            out34_pct = (uint8_t)(v > 100u ? 100u : v);
            break;
        }
        case 'B': {
            uint16_t v = parse_u16(cmd + 1);
            out35_pct = (uint8_t)(v > 100u ? 100u : v);
            break;
        }
        case 'Q':
            update_outputs(temp_x10);
            send_telemetry(temp_x10, adc_raw);
            return;
        default:
            break;
    }
    update_outputs(temp_x10);
}

int main(void) {
    /* PB0 (Heater), PB1 (OUT 34), PB2 (OUT 35) as outputs */
    DDRB = (1 << PB0) | (1 << PB1) | (1 << PB2);
    PORTB = 0;
    /* PD2 (P3.0), PD3 (P3.1) as inputs */
    DDRD &= (uint8_t)~((1 << PD2) | (1 << PD3));
    PORTD &= (uint8_t)~((1 << PD2) | (1 << PD3));

    adc_init();
    uart_init();

    char line[32];
    uint8_t len = 0;
    uint16_t loop_div = 0;

    for (;;) {
        while (UCSR0A & (1 << RXC0)) {
            char c = (char)UDR0;
            if (c == '\r' || c == '\n') {
                if (len > 0) {
                    line[len] = '\0';
                    uint16_t raw = adc_read0();
                    uint16_t temp = adc_to_temp_x10(raw);
                    handle_command(line, temp, raw);
                    len = 0;
                }
            } else if (len < sizeof(line) - 1) {
                line[len++] = c;
            }
        }

        if (++loop_div >= 200u) {
            loop_div = 0;
            uint16_t raw = adc_read0();
            uint16_t temp = adc_to_temp_x10(raw);
            update_outputs(temp);
        }
    }
}
