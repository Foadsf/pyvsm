/* Persistent libsimavr GPIO harness, GPL-3.0-or-later.
 * Adapted from shipped simavr examples/board_ledramp/ledramp.c,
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

static FILE *protocol;
static void no_sleep(avr_t *avr, avr_cycle_count_t cycles) {(void)avr; (void)cycles;}
static int fail(const char *message) {
    fprintf(protocol, "PYVSM {\"error\":\"%s\"}\n", message);
    fflush(protocol);
    return 1;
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
    fprintf(protocol, "]}\n");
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
    snapshot(avr);
    char line[512];
    while (fgets(line, sizeof line, stdin)) {
        /* Windows text-mode pipes send CRLF; accept either line ending. */
        line[strcspn(line, "\r\n")] = 0;
        if (!strcmp(line, "QUIT")) break;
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
