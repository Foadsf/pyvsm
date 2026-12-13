/* Persistent libsimavr GPIO + ADC + UART0 harness, GPL-3.0-or-later.
 * Adapted from shipped simavr examples/board_ledramp/ledramp.c and uart_udp.c,
 * Copyright 2008, 2009 Michel Pollet; retains its native core/IRQ idiom.
 * No instruction interpreter or MCU approximation is implemented here.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>
#include "sim_avr.h"
#include "sim_elf.h"
#include "sim_hex.h"
#include "sim_io.h"
#include "avr_ioport.h"
#include "avr_adc.h"
#include "avr_uart.h"

static FILE *protocol;
static uint32_t adc_mv[8] = {0};

#define TX_BUF_CAP 4096
static uint8_t tx_buf[TX_BUF_CAP];
static size_t tx_len = 0;

#define RX_BUF_CAP 1024
static uint8_t rx_buf[RX_BUF_CAP];
static size_t rx_head = 0;
static size_t rx_tail = 0;
static int rx_xoff = 0;
static avr_irq_t *uart_in_irq = NULL;

static void no_sleep(avr_t *avr, avr_cycle_count_t cycles) {(void)avr; (void)cycles;}

static int fail(const char *message) {
    fprintf(protocol, "PYVSM {\"error\":\"%s\"}\n", message);
    fflush(protocol);
    return 1;
}

static void adc_trigger_cb(struct avr_irq_t *irq, uint32_t value, void *param) {
    (void)irq;
    (void)value;
    avr_t *avr = (avr_t *)param;
    for (int ch = 0; ch < 6; ++ch) {
        avr_irq_t *ch_irq = avr_io_getirq(avr, AVR_IOCTL_ADC_GETIRQ, ADC_IRQ_ADC0 + ch);
        if (ch_irq) {
            avr_raise_irq(ch_irq, adc_mv[ch]);
        }
    }
}

static void uart_tx_cb(struct avr_irq_t *irq, uint32_t value, void *param) {
    (void)irq;
    (void)param;
    if (tx_len < TX_BUF_CAP) {
        tx_buf[tx_len++] = (uint8_t)(value & 0xFFu);
    }
}

static void drain_rx(void) {
    while (!rx_xoff && rx_head != rx_tail && uart_in_irq) {
        uint8_t b = rx_buf[rx_head];
        rx_head = (rx_head + 1) % RX_BUF_CAP;
        avr_raise_irq(uart_in_irq, b);
    }
}

static void uart_xon_cb(struct avr_irq_t *irq, uint32_t value, void *param) {
    (void)irq;
    (void)value;
    (void)param;
    rx_xoff = 0;
    drain_rx();
}

static void uart_xoff_cb(struct avr_irq_t *irq, uint32_t value, void *param) {
    (void)irq;
    (void)value;
    (void)param;
    rx_xoff = 1;
}

static int hex_nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static void snapshot(avr_t *avr) {
    fprintf(protocol, "PYVSM {\"cycles\":%llu,\"pc\":%u,\"frequency\":%u,\"ports\":[",
            (unsigned long long)avr->cycle, avr->pc, avr->frequency);
    for (int p = 0; p < 3; ++p) {
        avr_ioport_state_t state = {0};
        avr_ioctl(avr, AVR_IOCTL_IOPORT_GETSTATE('B' + p), &state);
        fprintf(protocol, "%s[%u,%u,%u]", p ? "," : "", (unsigned)state.ddr,
                (unsigned)state.port, (unsigned)state.pin);
    }
    fprintf(protocol, "],\"uart_tx\":\"");
    for (size_t i = 0; i < tx_len; ++i) {
        fprintf(protocol, "%02x", tx_buf[i]);
    }
    tx_len = 0;
    fprintf(protocol, "\"}\n");
    fflush(protocol);
}

int main(int argc, char **argv) {
    protocol = fdopen(dup(STDOUT_FILENO), "w");
    if (!protocol) return 1;
    /* Library loader/firmware UART diagnostics must not corrupt the protocol. */
    dup2(STDERR_FILENO, STDOUT_FILENO);
    if (argc != 4) return fail("expected firmware, frequency, supply millivolts");
    avr_t *avr = avr_make_mcu_by_name("atmega328p");
    if (!avr || avr_init(avr)) return fail("libsimavr ATmega328P core initialization failed");
    avr->log = LOG_NONE;
    const char *suffix = strrchr(argv[1], '.');
    if (suffix && !strcasecmp(suffix, ".elf")) {
        elf_firmware_t firmware = {0};
        if (elf_read_firmware(argv[1], &firmware) || !firmware.flash ||
            !firmware.flashsize || firmware.flashbase > avr->flashend ||
            firmware.flashsize > avr->flashend + 1 - firmware.flashbase)
            return fail("ELF has no valid ATmega328P flash program");
        if (firmware.mmcu[0] && strcmp(firmware.mmcu, "atmega328p"))
            return fail("ELF MCU metadata does not match atmega328p");
        avr_load_firmware(avr, &firmware);
    } else if (suffix && !strcasecmp(suffix, ".hex")) {
        ihex_chunk_p chunks = NULL;
        int count = read_ihex_chunks(argv[1], &chunks), loaded = 0;
        if (count <= 0) return fail("HEX contains no readable program");
        for (int i = 0; i < count; ++i) {
            if (!chunks[i].size || chunks[i].baseaddr > avr->flashend ||
                chunks[i].size > avr->flashend + 1 - chunks[i].baseaddr)
                return fail("HEX program exceeds ATmega328P flash");
            avr_loadcode(avr, chunks[i].data, chunks[i].size, chunks[i].baseaddr);
            loaded += chunks[i].size;
        }
        free_ihex_chunks(chunks);
        if (!loaded) return fail("HEX contains no flash bytes");
    } else return fail("firmware must be HEX or ELF");
    avr->frequency = (uint32_t)strtoul(argv[2], NULL, 10);
    avr->vcc = avr->avcc = avr->aref = (uint32_t)strtoul(argv[3], NULL, 10);
    avr->sleep = no_sleep;
    avr->run_cycle_limit = 1;

    /* Hook native ADC conversion trigger so ADC0..ADC5 sample live voltages */
    avr_irq_t *adc_trig = avr_io_getirq(avr, AVR_IOCTL_ADC_GETIRQ, ADC_IRQ_OUT_TRIGGER);
    if (adc_trig) {
        avr_irq_register_notify(adc_trig, adc_trigger_cb, avr);
    }

    /* Hook native UART0 TX/RX and disable simavr poll-sleep/stdio side effects */
    uint32_t uflags = 0;
    avr_ioctl(avr, AVR_IOCTL_UART_GET_FLAGS('0'), &uflags);
    uflags &= ~(AVR_UART_FLAG_STDIO | AVR_UART_FLAG_POLL_SLEEP);
    avr_ioctl(avr, AVR_IOCTL_UART_SET_FLAGS('0'), &uflags);

    uart_in_irq = avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_INPUT);
    avr_irq_t *uart_out_irq = avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_OUTPUT);
    avr_irq_t *uart_xon_irq = avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_OUT_XON);
    avr_irq_t *uart_xoff_irq = avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_OUT_XOFF);
    if (uart_out_irq) avr_irq_register_notify(uart_out_irq, uart_tx_cb, avr);
    if (uart_xon_irq) avr_irq_register_notify(uart_xon_irq, uart_xon_cb, avr);
    if (uart_xoff_irq) avr_irq_register_notify(uart_xoff_irq, uart_xoff_cb, avr);

    snapshot(avr);
    char line[2048];
    while (fgets(line, sizeof line, stdin)) {
        /* Windows text-mode pipes send CRLF; accept either line ending. */
        line[strcspn(line, "\r\n")] = 0;
        if (!strcmp(line, "QUIT")) break;
        if (!strncmp(line, "ADC ", 4)) {
            unsigned v[6]; char extra;
            if (sscanf(line + 4, "%u %u %u %u %u %u %c",
                       &v[0], &v[1], &v[2], &v[3], &v[4], &v[5], &extra) != 6)
                return fail("invalid ADC request");
            for (int ch = 0; ch < 6; ++ch) {
                adc_mv[ch] = v[ch] > 6000u ? 6000u : v[ch];
            }
            fprintf(protocol, "PYVSM {\"adc\":[%u,%u,%u,%u,%u,%u]}\n",
                    adc_mv[0], adc_mv[1], adc_mv[2], adc_mv[3], adc_mv[4], adc_mv[5]);
            fflush(protocol);
            continue;
        }
        if (!strncmp(line, "UART_RX ", 8)) {
            const char *hex = line + 8;
            size_t len = strlen(hex);
            if (len % 2 != 0) return fail("invalid odd-length UART_RX hex");
            size_t queued = 0;
            for (size_t i = 0; i < len; i += 2) {
                int hi = hex_nibble(hex[i]);
                int lo = hex_nibble(hex[i + 1]);
                if (hi < 0 || lo < 0) return fail("invalid UART_RX hex digit");
                size_t next_tail = (rx_tail + 1) % RX_BUF_CAP;
                if (next_tail != rx_head) {
                    rx_buf[rx_tail] = (uint8_t)((hi << 4) | lo);
                    rx_tail = next_tail;
                    queued++;
                }
            }
            drain_rx();
            fprintf(protocol, "PYVSM {\"uart_rx_queued\":%zu}\n", queued);
            fflush(protocol);
            continue;
        }
        unsigned long long delta;
        unsigned mask[3], value[3]; char extra;
        if (sscanf(line, "STEP %llu %u %u %u %u %u %u %c", &delta,
                   &mask[0], &value[0], &mask[1], &value[1], &mask[2], &value[2], &extra) != 7 ||
            delta > 10000000) return fail("invalid or excessive STEP request");
        for (int p = 0; p < 3; ++p) {
            if (mask[p] > 255 || value[p] > 255) return fail("invalid pin mask");
            avr_ioport_external_t external = {.name = 'B' + p, .mask = mask[p], .value = value[p]};
            avr_ioctl(avr, AVR_IOCTL_IOPORT_SET_EXTERNAL('B' + p), &external);
            for (int bit = 0; bit < (p == 1 ? 7 : 8); ++bit) {
                if (!(mask[p] & (1u << bit))) continue;
                avr_irq_t *irq = avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('B' + p), bit);
                if (!irq) return fail("native GPIO IRQ is unavailable");
                /* No AVR_IOPORT_OUTPUT flag: update the pad, never PORT.
                 * Native v1.6 masks output bits to PORT when firmware reads
                 * PIN; GPIO drive intent therefore comes from PORT/DDR.
                 */
                avr_raise_irq(irq, (value[p] >> bit) & 1u);
            }
        }
        avr_cycle_count_t target = avr->cycle + delta;
        while (avr->cycle < target) {
            int state = avr_run(avr);
            if (state == cpu_Crashed || state == cpu_Done)
                return fail("native AVR stopped or crashed while advancing");
        }
        snapshot(avr);
    }
    avr_terminate(avr);
    fclose(protocol);
    return 0;
}
