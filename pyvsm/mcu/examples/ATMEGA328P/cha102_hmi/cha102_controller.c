/*
 * CHA-102WR Status & I/O Controller firmware for ATmega328P @ 16 MHz.
 * Executes on real libsimavr coupled to a real ngspice analog/LED plant.
 *
 * Pin map:
 *   PC0 (ADC0)  : Analog process/load feedback sensor (0..5 V -> 0.0..20.0 %)
 *   PB0 (OUT 1) : Main actuator drive (charges RC process load through D1 + R1)
 *   PB1 (OUT 2) : OK pass indicator LED (330 ohm load)
 *   PB2 (OUT 3) : NG reject indicator LED (330 ohm load)
 *   PB3 (OUT 4) : Alarm indicator LED (330 ohm load)
 *   PB4 (OUT 5) : High-mode active output
 *   PB5 (OUT 6) : Run-state output
 *   PC1 (OUT 7) : External device strobe (mirrors IN 1 when running)
 *   PD2..PD7    : Controller Inputs 1..6 (real digital pins)
 *   PC2         : Controller Input 7 (real digital pin)
 *   PD0 / PD1   : UART0 38400 baud 8N1 ASCII command/telemetry link
 *
 * UART0 commands (newline-terminated):
 *   G        -> Start cycle (running = 1)
 *   P        -> Stop cycle  (running = 0)
 *   H        -> Mode Select Switch = High
 *   L        -> Mode Select Switch = Low
 *   T<num>   -> Time Limit in tenths of % (e.g. T80 -> 8.0 %)
 *   K<num>   -> High Limit in tenths of % (e.g. K51 -> 5.1 %)
 *   I<hex>   -> Virtual/HMI input bitmask (00..7F) ORed with live PD2..PD7/PC2 pins
 *   Z        -> Reset counters (OK=0, NG=0, TOTAL=0) and clear alarm
 *   A        -> Acknowledge / clear alarm latch
 *   Q        -> Emit telemetry line:
 *               R=<0|1>,M=<H|L>,IN=<hex>,OUT=<hex>,OK=<n>,NG=<n>,TOT=<n>,TL=<t>,HL=<t>,PV=<t>,AL=<0|1>,E=<adc>
 */

#include <avr/io.h>
#include <stdint.h>

#define F_CPU 16000000UL
#define BAUD_UBRR 25 /* 16 MHz / (16 * 38400) - 1 = 25.04 */

static uint8_t running = 0;
static uint8_t mode_high = 1;
static uint16_t ok_count = 4000;
static uint16_t ng_count = 4000;
static uint16_t total_count = 3645;
static uint16_t time_limit_tenths = 80; /* 8.0 % */
static uint16_t high_limit_tenths = 51; /* 5.1 % */
static uint16_t last_adc = 102;         /* ~0.50 V = 2.0 % */
static uint16_t pv_tenths = 20;         /* 2.0 % */
static uint8_t virtual_in_mask = 0;
static uint8_t in_mask = 0;
static uint8_t out_mask = 0;
static uint8_t last_ok = 1;
static uint8_t last_ng = 0;
static uint8_t alarm_active = 0;
static uint16_t cycle_accum = 0;

static char rx_buf[24];
static uint8_t rx_len = 0;

static void uart_init(void) {
    UBRR0H = (uint8_t)(BAUD_UBRR >> 8);
    UBRR0L = (uint8_t)(BAUD_UBRR & 0xFF);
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
    char tmp[6];
    uint8_t n = 0;
    if (v == 0) {
        uart_putc('0');
        return;
    }
    while (v > 0 && n < 5) {
        tmp[n++] = (char)('0' + (v % 10));
        v /= 10;
    }
    while (n > 0) {
        uart_putc(tmp[--n]);
    }
}

static void uart_put_hex2(uint8_t v) {
    static const char hex[] = "0123456789ABCDEF";
    uart_putc(hex[(v >> 4) & 0x0F]);
    uart_putc(hex[v & 0x0F]);
}

static void adc_init(void) {
    ADMUX = (1 << REFS0); /* AVcc = 5 V reference, channel ADC0 */
    ADCSRA = (1 << ADEN) | (1 << ADPS2) | (1 << ADPS1) | (1 << ADPS0);
}

static uint16_t adc_read0(void) {
    ADMUX = (1 << REFS0);
    ADCSRA |= (1 << ADSC);
    while (ADCSRA & (1 << ADSC)) {
    }
    return ADC;
}

static uint16_t parse_u16(const char *s) {
    uint16_t val = 0;
    while (*s >= '0' && *s <= '9') {
        val = (uint16_t)(val * 10u + (uint16_t)(*s - '0'));
        s++;
    }
    return val;
}

static uint8_t parse_hex(const char *s) {
    uint8_t val = 0;
    while (*s) {
        char c = *s++;
        uint8_t d;
        if (c >= '0' && c <= '9') {
            d = (uint8_t)(c - '0');
        } else if (c >= 'A' && c <= 'F') {
            d = (uint8_t)(10 + c - 'A');
        } else if (c >= 'a' && c <= 'f') {
            d = (uint8_t)(10 + c - 'a');
        } else {
            break;
        }
        val = (uint8_t)((val << 4) | d);
    }
    return (uint8_t)(val & 0x7F);
}

static uint8_t read_inputs(void) {
    uint8_t hw = (uint8_t)((PIND >> 2) & 0x3F); /* PD2..PD7 -> bits 0..5 */
    if (PINC & (1 << PC2)) {
        hw |= (1 << 6); /* PC2 -> bit 6 (IN 7) */
    }
    return (uint8_t)((hw | virtual_in_mask) & 0x7F);
}

static void update_control_and_outputs(uint8_t advance_cycle) {
    last_adc = adc_read0();
    /* Map ADC 0..1023 (0..5.0 V) -> 0..200 tenths of % (0.0..20.0 %) */
    uint32_t scaled = ((uint32_t)last_adc * 200UL + 511UL) / 1023UL;
    pv_tenths = (uint16_t)scaled;

    in_mask = read_inputs();

    uint8_t out = 0;
    if (running) {
        /* OUT 1 (PB0): energize actuator load toward process target */
        if (mode_high) {
            if (pv_tenths < time_limit_tenths) {
                out |= (1 << 0);
            }
        } else {
            /* Low mode regulates more conservatively below high limit */
            uint16_t low_target = high_limit_tenths > 10 ? (uint16_t)(high_limit_tenths - 10) : high_limit_tenths;
            if (pv_tenths < low_target) {
                out |= (1 << 0);
            }
        }

        if (advance_cycle) {
            cycle_accum++;
            uint16_t period = mode_high ? 4 : 8;
            if (cycle_accum >= period) {
                cycle_accum = 0;
                total_count++;
                if (pv_tenths > high_limit_tenths) {
                    ng_count++;
                    last_ok = 0;
                    last_ng = 1;
                    alarm_active = 1;
                } else {
                    ok_count++;
                    last_ok = 1;
                    last_ng = 0;
                }
            }
        }

        if (last_ok) {
            out |= (1 << 1); /* OUT 2 (PB1): OK */
        }
        if (last_ng) {
            out |= (1 << 2); /* OUT 3 (PB2): NG */
        }
        if (alarm_active) {
            out |= (1 << 3); /* OUT 4 (PB3): Alarm */
        }
        if (mode_high) {
            out |= (1 << 4); /* OUT 5 (PB4): High mode */
        }
        out |= (1 << 5);     /* OUT 6 (PB5): Running */
        if (in_mask & 0x01) {
            out |= (1 << 6); /* OUT 7 (PC1): External device mirror of IN 1 */
        }
    } else {
        cycle_accum = 0;
        if (mode_high) {
            out |= (1 << 4);
        }
        if (alarm_active) {
            out |= (1 << 3);
        }
    }

    out_mask = out;
    PORTB = (uint8_t)((PORTB & ~0x3F) | (out & 0x3F));
    if (out & (1 << 6)) {
        PORTC |= (1 << PC1);
    } else {
        PORTC &= (uint8_t)~(1 << PC1);
    }
}

static void emit_telemetry(void) {
    uart_puts("R=");
    uart_putc(running ? '1' : '0');
    uart_puts(",M=");
    uart_putc(mode_high ? 'H' : 'L');
    uart_puts(",IN=");
    uart_put_hex2(in_mask);
    uart_puts(",OUT=");
    uart_put_hex2(out_mask);
    uart_puts(",OK=");
    uart_put_u16(ok_count);
    uart_puts(",NG=");
    uart_put_u16(ng_count);
    uart_puts(",TOT=");
    uart_put_u16(total_count);
    uart_puts(",TL=");
    uart_put_u16(time_limit_tenths);
    uart_puts(",HL=");
    uart_put_u16(high_limit_tenths);
    uart_puts(",PV=");
    uart_put_u16(pv_tenths);
    uart_puts(",AL=");
    uart_putc(alarm_active ? '1' : '0');
    uart_puts(",E=");
    uart_put_u16(last_adc);
    uart_putc('\n');
}

static void handle_command(const char *cmd) {
    if (!cmd[0]) {
        return;
    }
    switch (cmd[0]) {
        case 'G':
            running = 1;
            break;
        case 'P':
            running = 0;
            break;
        case 'H':
            mode_high = 1;
            break;
        case 'L':
            mode_high = 0;
            break;
        case 'T': {
            uint16_t v = parse_u16(cmd + 1);
            if (v <= 999) {
                time_limit_tenths = v;
            }
            break;
        }
        case 'K': {
            uint16_t v = parse_u16(cmd + 1);
            if (v <= 999) {
                high_limit_tenths = v;
            }
            break;
        }
        case 'I':
            virtual_in_mask = parse_hex(cmd + 1);
            break;
        case 'Z':
            ok_count = 0;
            ng_count = 0;
            total_count = 0;
            alarm_active = 0;
            break;
        case 'A':
            alarm_active = 0;
            break;
        case 'Q':
            update_control_and_outputs(1);
            emit_telemetry();
            return;
        default:
            break;
    }
    update_control_and_outputs(0);
}

int main(void) {
    /* Outputs: PB0..PB5 (OUT 1..6), PC1 (OUT 7) */
    DDRB = 0x3F;
    PORTB = 0x00;
    DDRC = (1 << PC1);
    PORTC = 0x00;
    /* Inputs: PD2..PD7 (IN 1..6), PC2 (IN 7) */
    DDRD &= (uint8_t)~0xFC;
    PORTD &= (uint8_t)~0xFC;

    uart_init();
    adc_init();
    update_control_and_outputs(0);

    for (;;) {
        if (UCSR0A & (1 << RXC0)) {
            char c = (char)UDR0;
            if (c == '\r' || c == '\n') {
                if (rx_len > 0) {
                    rx_buf[rx_len] = '\0';
                    handle_command(rx_buf);
                    rx_len = 0;
                }
            } else if (rx_len < (sizeof(rx_buf) - 1)) {
                rx_buf[rx_len++] = c;
            }
        }
    }
    return 0;
}
