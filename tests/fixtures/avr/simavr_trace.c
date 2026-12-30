/* Instruction trace of libsimavr for scripts/compare_simavr.py. GPL-3.0-or-later.
 *
 * usage: simavr_trace CHIP FIRMWARE FREQUENCY CYCLES ADC0_MV PINB PINC PIND UART_CYCLE UART_HEX
 * Writes one 44-byte record per executed instruction, taken before the instruction:
 *   uint32 pc (bytes), uint32 cycle, uint8 sreg, uint8 0, uint16 sp, uint8 r[32]
 * and at the end the marker 0xFFFFFFFF, the data space and the pin changes
 * (uint32 count, then count times uint32 cycle, uint8 port 0 = A, uint8 bit, uint8 level, uint8 0).
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "sim_avr.h"
#include "sim_elf.h"
#include "sim_hex.h"
#include "avr_ioport.h"
#include "avr_adc.h"
#include "avr_uart.h"

typedef struct { uint32_t cycle; uint8_t port, bit, level, pad; } change_t;
static change_t changes[1 << 20];
static uint32_t change_count;
static avr_t *avr;
static uint32_t adc_mv;

static void pin_cb(struct avr_irq_t *irq, uint32_t value, void *param) {
    (void)irq;
    uintptr_t id = (uintptr_t)param;
    if (change_count < sizeof changes / sizeof changes[0])
        changes[change_count++] = (change_t){(uint32_t)avr->cycle, (uint8_t)(id >> 3), (uint8_t)(id & 7), value & 1, 0};
}

static void adc_cb(struct avr_irq_t *irq, uint32_t value, void *param) {
    (void)irq; (void)value; (void)param;
    avr_irq_t *input = avr_io_getirq(avr, AVR_IOCTL_ADC_GETIRQ, ADC_IRQ_ADC0);
    if (input) avr_raise_irq(input, adc_mv);
}

static void no_sleep(avr_t *a, avr_cycle_count_t cycles) { (void)a; (void)cycles; }

int main(int argc, char **argv) {
    if (argc < 9) return 2;
    const char *chip = argv[1];
    ++argv, --argc;
    FILE *out = fdopen(dup(STDOUT_FILENO), "wb");
    dup2(STDERR_FILENO, STDOUT_FILENO);             /* the library prints to stdout */
    avr = avr_make_mcu_by_name(chip);
    if (!avr) return 4;
    avr_init(avr);
    avr->log = LOG_NONE;
    const char *suffix = strrchr(argv[1], '.');
    if (suffix && !strcmp(suffix, ".elf")) {
        elf_firmware_t firmware = {0};
        if (elf_read_firmware(argv[1], &firmware)) return 3;
        avr_load_firmware(avr, &firmware);
    } else {
        ihex_chunk_p chunks = NULL;
        int count = read_ihex_chunks(argv[1], &chunks);
        if (count <= 0) return 3;
        for (int i = 0; i < count; ++i) avr_loadcode(avr, chunks[i].data, chunks[i].size, chunks[i].baseaddr);
    }
    avr->frequency = (uint32_t)atol(argv[2]);
    avr->vcc = avr->avcc = avr->aref = 5000;
    avr->sleep = no_sleep;
    avr->run_cycle_limit = 1;
    uint64_t end = strtoull(argv[3], NULL, 10);
    adc_mv = (uint32_t)atol(argv[4]);
    avr_irq_t *trigger = avr_io_getirq(avr, AVR_IOCTL_ADC_GETIRQ, ADC_IRQ_OUT_TRIGGER);
    if (trigger) avr_irq_register_notify(trigger, adc_cb, NULL);      /* some chips have no ADC, or no UART */
    uint32_t flags = 0;
    avr_ioctl(avr, AVR_IOCTL_UART_GET_FLAGS('0'), &flags);
    flags &= ~(AVR_UART_FLAG_STDIO | AVR_UART_FLAG_POLL_SLEEP);
    avr_ioctl(avr, AVR_IOCTL_UART_SET_FLAGS('0'), &flags);
    for (int p = 0; p < 3; ++p) {
        unsigned levels = (unsigned)atol(argv[5 + p]);
        avr_ioport_external_t external = {.name = 'B' + p, .mask = p == 1 ? 0x7F : 0xFF, .value = levels};
        avr_ioctl(avr, AVR_IOCTL_IOPORT_SET_EXTERNAL('B' + p), &external);
        for (int bit = 0; bit < (p == 1 ? 7 : 8); ++bit) {
            avr_irq_t *pin = avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('B' + p), bit);
            if (pin) avr_raise_irq(pin, levels >> bit & 1);
        }
    }
    for (int p = 0; p < 12; ++p)
        for (int bit = 0; bit < 8; ++bit) {
            avr_irq_t *irq = avr_io_getirq(avr, AVR_IOCTL_IOPORT_GETIRQ('A' + p), bit);
            if (irq) avr_irq_register_notify(irq, pin_cb, (void *)(uintptr_t)(p << 3 | bit));
        }
    uint64_t uart_at = argc > 9 ? strtoull(argv[8], NULL, 10) : UINT64_MAX;
    const char *hex = argc > 9 ? argv[9] : "";
    avr_irq_t *uart = avr_io_getirq(avr, AVR_IOCTL_UART_GETIRQ('0'), UART_IRQ_INPUT);
    while (avr->cycle < end) {
        if (avr->cycle >= uart_at) {
            for (; hex[0] && hex[1]; hex += 2) {
                char byte[3] = {hex[0], hex[1], 0};
                avr_raise_irq(uart, (uint32_t)strtoul(byte, NULL, 16));
            }
            uart_at = UINT64_MAX;
        }
        uint8_t sreg = 0;
        for (int i = 0; i < 8; ++i) sreg |= (uint8_t)((avr->sreg[i] & 1) << i);
        if (avr->state == cpu_Running) {
            uint32_t head[2] = {avr->pc, (uint32_t)avr->cycle};
            uint8_t tail[4] = {sreg, 0, avr->data[0x5D], avr->data[0x5E]};
            fwrite(head, 1, 8, out);
            fwrite(tail, 1, 4, out);
            fwrite(avr->data, 1, 32, out);
        }
        avr->run_cycle_count = 1;
        int state = avr_run(avr);
        if (state == cpu_Crashed || state == cpu_Done) break;
    }
    uint32_t marker = 0xFFFFFFFFu;
    fwrite(&marker, 1, 4, out);
    fwrite(avr->data, 1, avr->ramend + 1, out);
    fwrite(&change_count, 1, 4, out);
    fwrite(changes, sizeof changes[0], change_count, out);
    return 0;
}
